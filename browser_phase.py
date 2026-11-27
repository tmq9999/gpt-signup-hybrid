"""Phase 1: Browser signup — register (email+pass) → OTP → /about-you → session.

Flow (theo HAR mới):
  1. chatgpt.com → bootstrap NextAuth (csrf + signin/openai) → authorize URL
  2. Navigate authorize → /email-verification page load
  3. Click "Continue with password" → /create-account/password
  4. Fill password → submit → POST /api/accounts/user/register {username, password}
  5. Server trigger OTP (GET /email-otp/send) → redirect /email-verification (OTP form)
  6. Poll OTP → submit → POST /email-otp/validate
  7. /about-you → fill name+age → POST /create_account
  8. Đợi session-token cookie (đã login)
  9. Exfil cookies → BrowserHandoff

Account đã tồn tại:
  - Chỉ login bằng password đã cung cấp
  - Password bị từ chối → fail-fast, không fallback OTP-only

Kết quả: BrowserHandoff đủ context để Phase 2 extract session/access_token.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from playwright.async_api import TimeoutError as PlaywrightTimeoutError


from config import Settings, ensure_runtime_dirs, prepare_profile_dir
from mail_providers import MailProvider, OutlookComboError
from models import BrowserHandoff, SignupRequest
from multilogin_integration import (
    MultiloginConfig,
    MultiloginIntegrationError,
    open_multilogin_signup_context,
)
from _nextauth_bootstrap import bootstrap_authorize_url
from _browser_retry import (
    DRIVER_DEAD_MARKERS as _DRIVER_DEAD_MARKERS,
    LAUNCH_RETRY_BACKOFF as _LAUNCH_RETRY_BACKOFF,
    LAUNCH_RETRY_MAX as _LAUNCH_RETRY_MAX,
    is_driver_dead_error as _is_driver_dead_error,
    is_navigation_abort_error as _is_navigation_abort_error,
    is_navigation_timeout as _is_navigation_timeout,
    is_network_error as _is_network_error,
    parse_proxy_for_playwright as _parse_proxy,
)
from user_agent_profile import CAMOUFOX_OS as _CAMOUFOX_OS


class BrowserPhaseError(Exception):
    """Phase 1 failed."""


class AccountAlreadyExistsError(BrowserPhaseError):
    """Server trả ``error_code: user_already_exists`` trên ``/about-you``.

    Fatal: account đã tồn tại trong hệ thống OpenAI — KHÔNG retry submit
    nữa, caller (signup runner) bỏ luôn account này, chuyển combo kế tiếp.
    Dùng subclass để caller có thể phân biệt nếu cần (vd mark "duplicate"
    riêng thay vì gộp chung "error"); mặc định caller chỉ catch
    ``BrowserPhaseError`` → tự nhiên propagate.
    """


# Các error_code của /about-you mà server commit là vĩnh viễn (retry không
# bao giờ pass). Detect → raise fatal, dừng retry submit ngay.
_ABOUT_YOU_FATAL_ERROR_CODES: tuple[str, ...] = (
    "user_already_exists",
)


# Cookies bắt buộc cho Phase 2 (chatgpt.com session).
_REQUIRED_AUTH_COOKIES = (
    "oai-did",
    "__cf_bm",
    "cf_clearance",
)


# ─────────────────────────────────────────────────────────────────────
# JS helpers
# ─────────────────────────────────────────────────────────────────────

# JS: fill /about-you (Sentinel monitor form interactions)
_PAGE_CREATE_ACCOUNT_JS = r"""
async ({name, birthdate}) => {
    const res = await fetch('/api/accounts/create_account', {
        method: 'POST',
        credentials: 'include',
        headers: {
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        },
        body: JSON.stringify({name, birthdate}),
    });
    const text = await res.text();
    let body = null;
    try { body = JSON.parse(text); } catch { body = text; }
    return {status: res.status, body};
}
"""


# ─────────────────────────────────────────────────────────────────────
# Helper functions
# ─────────────────────────────────────────────────────────────────────


def _browser_health(ctx, page) -> str:
    """Non-blocking snapshot trạng thái browser/context/page để log debug.

    Trả về chuỗi short, không raise — dùng trước/sau thao tác có thể fail
    do target closed (Plan D: observability).

    Format: 'page=open ctx_pages=2 browser=connected'
            'page=CLOSED ctx_pages=0 browser=disconnected'
    """
    try:
        page_closed = page.is_closed()
        page_state = "CLOSED" if page_closed else "open"
    except Exception as exc:
        page_state = f"ERR({type(exc).__name__})"

    try:
        pages = list(getattr(ctx, "pages", []) or [])
        live_pages = sum(1 for p in pages if not _safe_is_closed(p))
        ctx_state = f"{live_pages}/{len(pages)}"
    except Exception as exc:
        ctx_state = f"ERR({type(exc).__name__})"

    try:
        browser = getattr(ctx, "browser", None)
        if browser is None:
            br_state = "n/a"
        else:
            br_state = "connected" if browser.is_connected() else "DISCONNECTED"
    except Exception as exc:
        br_state = f"ERR({type(exc).__name__})"

    return f"page={page_state} ctx_pages_live={ctx_state} browser={br_state}"


def _safe_is_closed(p) -> bool:
    try:
        return bool(p.is_closed())
    except Exception:
        return True


_GEOIP_CACHE_MAX_AGE = 86400  # 24h


def _ensure_geoip_cache(runtime_dir: Path, *, log) -> None:
    """Cache GeoIP mmdb locally so camoufox doesn't re-download every launch."""
    try:
        from camoufox.locale import MMDB_FILE, download_mmdb
    except ImportError:
        return
    if MMDB_FILE.exists():
        return
    cache = runtime_dir / "geoip" / "GeoLite2-City.mmdb"
    if cache.exists() and (time.time() - cache.stat().st_mtime) < _GEOIP_CACHE_MAX_AGE:
        cache.parent.mkdir(parents=True, exist_ok=True)
        MMDB_FILE.parent.mkdir(parents=True, exist_ok=True)
        import shutil as _shutil
        _shutil.copy2(cache, MMDB_FILE)
        log(f"[geoip] restored from cache ({cache})")
        return
    log("[geoip] downloading GeoIP database (cached for 24h)...")
    download_mmdb()
    cache.parent.mkdir(parents=True, exist_ok=True)
    import shutil as _shutil
    _shutil.copy2(MMDB_FILE, cache)
    log(f"[geoip] cached to {cache}")


async def _bootstrap_oauth_url(page, *, email: str, device_id: str, logging_id: str, log) -> str:
    """Gọi /api/auth/csrf + POST /signin/openai trong page context chatgpt.com."""
    log("[browser] bootstrapping NextAuth (csrf + signin)...")
    url = await bootstrap_authorize_url(
        page,
        email=email,
        device_id=device_id,
        logging_id=logging_id,
    )
    log(f"[browser] authorize URL ready: {url[:120]}...")
    return url


_AUTHORIZE_NAV_ATTEMPTS = 5


async def _navigate_authorize(ctx, authorize_url: str, *, log):
    """Navigate OAuth authorize on a fresh tab, retrying transient Cloudflare 403 challenges."""
    page = await ctx.new_page()
    log("[browser] opening authorize URL in fresh page")
    for attempt in range(1, _AUTHORIZE_NAV_ATTEMPTS + 1):
        resp = await page.goto(
            authorize_url,
            referer="https://chatgpt.com/",
            wait_until="commit",
            timeout=60000,
        )
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception:
            pass

        status = getattr(resp, "status", None)
        settle_wait = 8.0 if status == 403 else 4.0
        settle_deadline = time.monotonic() + settle_wait
        while time.monotonic() < settle_deadline and "/oauth/authorize" in (page.url or ""):
            await asyncio.sleep(0.4)

        if "/oauth/authorize" not in (page.url or ""):
            return page

        if attempt < _AUTHORIZE_NAV_ATTEMPTS:
            log(
                f"[browser] authorize bị giữ lại (HTTP {status or '?'}) — "
                f"thử lại {attempt}/{_AUTHORIZE_NAV_ATTEMPTS - 1}"
            )
            await asyncio.sleep(2.5)
    return page


# Proxy residential chậm có thể làm frontend mất >3s mới tự gọi email-otp/send; goto thủ công
# lúc đó gây lần gọi thứ hai -> auth.openai.com/error invalid_state.
_FRONTEND_OTP_WAIT_SECONDS = 12.0
_FRONTEND_OTP_INFLIGHT_WAIT_SECONDS = 40.0
_WATCHED_NET_HOSTS = frozenset({"auth.openai.com", "chatgpt.com", "sentinel.openai.com"})
_REGISTER_CLICK_ATTEMPTS = 3
_REGISTER_FORM_LOADS = 3
_REGISTER_CLICK_WINDOW_SECONDS = 10.0
_REGISTER_RESPONSE_TIMEOUT_SECONDS = 30.0


_PASSWORD_INPUT_SELECTORS: tuple[str, ...] = (
    'input[type="password"]',
    'input[name="password"]',
    'input[autocomplete="new-password"]',
    'input[id*="password" i]',
)
_PASSWORD_VISIBLE_TIMEOUT_SECONDS = 25.0


async def _wait_visible_locator(
    page,
    selectors: tuple[str, ...],
    *,
    timeout_seconds: float,
):
    """Poll thực sự tới ``timeout_seconds`` cho tới khi 1 selector hiển thị.

    LƯU Ý QUAN TRỌNG: ``Locator.is_visible(timeout=...)`` trong Playwright KHÔNG chờ
    mà trả kết quả tức thì (~1ms); phải lặp poll để đợi SPA React hydrate hoặc
    Cloudflare interstitial tự giải xong.
    """
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    while True:
        for selector in selectors:
            candidate = page.locator(selector).first
            try:
                if await candidate.is_visible(timeout=200):
                    return candidate
            except Exception:
                continue
        if time.monotonic() >= deadline:
            return None
        if "/auth/error" in (getattr(page, "url", "") or ""):
            return None
        await asyncio.sleep(0.3)


async def _register_timeout_detail(page) -> str:
    """Trạng thái trang khi form mật khẩu lỗi hoặc POST /user/register không phản hồi."""
    try:
        info = await page.evaluate(
            r"""() => {
                const btn = document.querySelector('button[type="submit"]');
                const alert = document.querySelector('[role="alert"], [class*="error" i]');
                return {
                    path: location.pathname,
                    btnDisabled: btn ? btn.disabled : null,
                    alert: alert ? (alert.textContent || '').trim().slice(0, 120) : null,
                    cfFrame: !!document.querySelector('iframe[src*="challenges.cloudflare.com"]'),
                    sentinelSdk: typeof window.SentinelSDK,
                    title: document.title,
                    inputs: [...document.querySelectorAll('input')].map(i => (i.type || '') + ':' + (i.name || '')).slice(0, 8),
                    buttons: [...document.querySelectorAll('button')].map(b => (b.textContent || '').trim().slice(0, 30)).slice(0, 6),
                    body: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 200),
                };
            }"""
        )
    except Exception as exc:
        return f"page-state-unavailable: {type(exc).__name__}"
    return json.dumps(info, ensure_ascii=False)


async def _open_password_form(page, *, password: str, log, force_load: bool):
    """Mở form tạo mật khẩu (giữ nguyên query ``?auth_page=...`` nếu đã ở trang mật khẩu), đợi hydrate, điền mật khẩu."""
    password_url = "https://auth.openai.com/create-account/password"
    on_password_path = urlparse(page.url).path == "/create-account/password"
    if force_load or not on_password_path:
        target_url = page.url if on_password_path else password_url
        log("[browser] forcing password registration page before OTP")
        password_page = await page.goto(
            target_url,
            wait_until="domcontentloaded",
            timeout=30_000,
        )
        password_status = getattr(password_page, "status", None)
        if password_status is not None and not 200 <= password_status < 400:
            raise BrowserPhaseError(f"password page HTTP {password_status}")

    password_input = await _wait_visible_locator(
        page,
        _PASSWORD_INPUT_SELECTORS,
        timeout_seconds=_PASSWORD_VISIBLE_TIMEOUT_SECONDS,
    )
    if password_input is None:
        detail = await _register_timeout_detail(page)
        raise BrowserPhaseError(
            f"password page has no visible password input. URL: {page.url} ({detail})"
        )
    sentinel_ready = await _wait_sentinel_sdk(page, log=log)
    if not sentinel_ready:
        return page.locator('button[type="submit"], button:has-text("Continue")').first, False

    if hasattr(password_input, "press_sequentially"):
        try:
            await password_input.click(timeout=3_000)
        except Exception:
            pass
        await password_input.fill("")
        await password_input.press_sequentially(password, delay=45)
        await asyncio.sleep(0.35)
    else:
        await password_input.fill(password)
    return page.locator('button[type="submit"], button:has-text("Continue")').first, True


_SENTINEL_READY_TIMEOUT_SECONDS = 15.0

_SENTINEL_READY_PROBE_JS = r"""() => {
    if (typeof window.SentinelSDK === 'object' && window.SentinelSDK !== null) return true;
    try {
        if (window.wrappedJSObject && typeof window.wrappedJSObject.SentinelSDK === 'object') {
            return true;
        }
    } catch {}
    if (document.querySelector('iframe[src*="sentinel"]')) return true;
    try {
        const entries = performance.getEntriesByType('resource') || [];
        const loaded = entries.some(
            (e) => e && e.name && e.name.includes('sentinel') && (
                e.name.includes('sdk.js') || e.name.includes('frame') || e.name.includes('/req')
            )
        );
        if (loaded && document.readyState === 'complete') return true;
    } catch {}
    return false;
}"""


async def _wait_sentinel_sdk(page, *, log) -> bool:
    """Chờ Sentinel SDK sẵn sàng trên trang mật khẩu (hỗ trợ cả isolated world của Camoufox).

    Camoufox cô lập ``page.evaluate()`` khỏi main JS world nên ``window.SentinelSDK``
    có thể trả ``undefined`` dù ``sdk.js`` đã chạy thật; kết hợp kiểm tra DOM iframe
    ``sentinel`` và ``performance.getEntriesByType('resource')`` để tránh nạp lại oan.
    """
    t0 = time.monotonic()
    deadline = t0 + _SENTINEL_READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            if await page.evaluate(_SENTINEL_READY_PROBE_JS):
                log(f"[browser] Sentinel SDK sẵn sàng sau {time.monotonic() - t0:.1f}s")
                return True
        except Exception:
            pass  # trang đang điều hướng: thử lại ở vòng sau
        await asyncio.sleep(0.25)
    log(f"[browser] Sentinel SDK chưa nạp sau {_SENTINEL_READY_TIMEOUT_SECONDS:.0f}s")
    return False


async def _register_with_password(page, *, email: str, password: str, log) -> None:
    """Submit password form and require server acceptance before OTP."""
    cleanups: list = []
    try:
        await _register_with_password_inner(
            page, email=email, password=password, log=log, cleanups=cleanups
        )
    finally:
        for cleanup in cleanups:
            cleanup()


async def _register_with_password_inner(page, *, email: str, password: str, log, cleanups: list) -> None:

    def is_register_response(response) -> bool:
        parsed = urlparse(response.url)
        method = str(getattr(response.request, "method", "")).upper()
        return (
            method == "POST"
            and parsed.scheme == "https"
            and parsed.netloc == "auth.openai.com"
            and parsed.path == "/api/accounts/user/register"
        )

    net_trace: list[str] = []
    register_seen = False
    otp_send_seen = False
    register_done: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_request(request) -> None:
        nonlocal register_seen, otp_send_seen
        parsed = urlparse(request.url)
        net_trace.append(f"req {parsed.netloc}{parsed.path}")
        del net_trace[:-12]
        if parsed.netloc == "auth.openai.com" and parsed.path == "/api/accounts/email-otp/send":
            otp_send_seen = True
        if (
            str(request.method).upper() == "POST"
            and parsed.netloc == "auth.openai.com"
            and parsed.path == "/api/accounts/user/register"
        ):
            register_seen = True

    def on_failed(request) -> None:
        parsed = urlparse(request.url)
        net_trace.append(f"failed {parsed.netloc}{parsed.path}")
        del net_trace[:-12]

    def on_response(response) -> None:
        if is_register_response(response) and not register_done.done():
            register_done.set_result(response)

    page.on("request", on_request)
    cleanups.append(lambda: page.remove_listener("request", on_request))
    page.on("requestfailed", on_failed)
    page.on("response", on_response)
    try:
        # Trang proxy chậm: form chưa hydrate / script Sentinel chưa nạp thì click không phát sinh
        # request nào. Chưa thấy request thì click lại, rồi nạp lại form (an toàn: chưa gì được gửi).
        # Đã gửi request thì chỉ chờ phản hồi, không gửi lần hai.
        for load_no in range(1, _REGISTER_FORM_LOADS + 1):
            submit_button, sentinel_ready = await _open_password_form(
                page, password=password, log=log, force_load=load_no > 1
            )
            if not sentinel_ready and load_no < _REGISTER_FORM_LOADS:
                # Bấm lúc này sẽ không gửi request; nạp lại trang để tải lại sdk.js.
                log("[browser] register: nạp lại trang mật khẩu vì Sentinel SDK chưa sẵn sàng")
                continue
            log(f"[browser] submitting password form (email={email})")
            left_form = False
            for click_no in range(1, _REGISTER_CLICK_ATTEMPTS + 1):
                if click_no > 1 and urlparse(page.url).path != "/create-account/password":
                    log(f"[browser] register: trang đã rời form mật khẩu ({urlparse(page.url).path}), không click lại")
                    left_form = True
                    break
                try:
                    await submit_button.click(timeout=5_000)
                except PlaywrightTimeoutError:
                    if click_no == 1:
                        raise
                    log("[browser] register: nút Continue biến mất sau click trước, không click lại")
                    left_form = True
                    break
                window_end = time.monotonic() + _REGISTER_CLICK_WINDOW_SECONDS
                while time.monotonic() < window_end and not register_done.done():
                    if register_seen:
                        break
                    await asyncio.sleep(0.2)
                if register_done.done() or register_seen:
                    break
                log(f"[browser] register: click #{click_no} chưa phát sinh request")
            if register_done.done() or register_seen or left_form:
                break
            if load_no < _REGISTER_FORM_LOADS:
                log("[browser] register: form không gửi request sau mọi lần click, nạp lại trang mật khẩu")
        try:
            register_response = await asyncio.wait_for(
                asyncio.shield(register_done), timeout=_REGISTER_RESPONSE_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as exc:
            raise BrowserPhaseError(
                f"register: không có phản hồi POST /user/register "
                f"(request_sent={register_seen}; {await _register_timeout_detail(page)}; "
                f"net={net_trace[-8:]})"
            ) from exc
    finally:
        page.remove_listener("requestfailed", on_failed)
        page.remove_listener("response", on_response)
    register_status = register_response.status
    try:
        register_body = await register_response.json()
    except Exception:
        register_body = None

    if register_status != 200:
        err_code = (
            register_body.get("error", {}).get("code", "")
            if isinstance(register_body, dict) and isinstance(register_body.get("error"), dict)
            else ""
        )
        if register_status == 400 and err_code == "invalid_auth_step":
            raise AccountAlreadyExistsError(
                f"email {email} đã được đăng ký trên OpenAI (invalid_auth_step) — cần email mới để reg"
            )
        if register_status == 400 and err_code == "account_creation_failed":
            raise BrowserPhaseError(
                f"OpenAI từ chối tạo tài khoản cho email/domain này (HTTP 400 account_creation_failed): {email}"
            )

        detail = json.dumps(register_body) if isinstance(register_body, dict) else ""
        raise BrowserPhaseError(
            f"register failed HTTP {register_status}: {detail[:200]}"
        )
    if not isinstance(register_body, dict):
        raise BrowserPhaseError("register HTTP 200 without JSON body")

    continue_url = register_body.get("continue_url")
    if not isinstance(continue_url, str) or not continue_url:
        raise BrowserPhaseError("register HTTP 200 missing continue_url")
    if continue_url.startswith("/"):
        continue_url = f"https://auth.openai.com{continue_url}"
    _VALID_REGISTER_CONTINUE_PATHS = (
        "/api/accounts/email-otp/send",
        "/email-verification",
        "/email-otp",
        "/about-you",
    )
    parsed_continue = urlparse(continue_url)
    if (
        parsed_continue.scheme != "https"
        or parsed_continue.netloc != "auth.openai.com"
        or parsed_continue.path not in _VALID_REGISTER_CONTINUE_PATHS
    ):
        raise BrowserPhaseError(f"register returned invalid continue_url: {continue_url}")

    # Give the frontend a short chance to consume continue_url itself. This
    # avoids sending a second OTP when the native form handler already did it.
    frontend_deadline = time.monotonic() + _FRONTEND_OTP_WAIT_SECONDS
    while time.monotonic() < frontend_deadline:
        current_path = urlparse(page.url).path
        if current_path in ("/email-verification", "/email-otp", "/about-you"):
            log(f"[browser] register OK → frontend opened {current_path}")
            return
        await asyncio.sleep(0.1)

    if otp_send_seen:
        # Frontend đã tự gửi email-otp/send nhưng chưa xong (proxy chậm). Gửi lần hai sẽ bị
        # invalid_state vì state đã bị lần đầu dùng -> chỉ chờ thêm.
        log("[browser] frontend đã gửi email-otp/send, chờ thêm (không gửi lần hai)")
        inflight_deadline = time.monotonic() + _FRONTEND_OTP_INFLIGHT_WAIT_SECONDS
        while time.monotonic() < inflight_deadline:
            if urlparse(page.url).path in ("/email-verification", "/email-otp", "/about-you"):
                log("[browser] register OK → frontend opened OTP page (chậm)")
                return
            await asyncio.sleep(0.2)
        raise BrowserPhaseError(
            f"frontend đã gửi email-otp/send nhưng chưa tới trang OTP sau "
            f"{_FRONTEND_OTP_WAIT_SECONDS + _FRONTEND_OTP_INFLIGHT_WAIT_SECONDS:.0f}s. URL: {page.url}"
        )

    send_response = await page.goto(
        continue_url,
        wait_until="domcontentloaded",
        timeout=30_000,
    )
    send_status = getattr(send_response, "status", None)
    if send_status is None or not 200 <= send_status < 400:
        raise BrowserPhaseError(f"OTP send HTTP {send_status or 'unknown'}")
    if urlparse(page.url).path not in ("/email-verification", "/email-otp", "/about-you"):
        raise BrowserPhaseError(f"OTP send did not reach verification page: {page.url}")
    log("[browser] register OK → OTP send confirmed")


async def _wait_otp_form(page, *, timeout_seconds: float, log) -> str:
    """Đợi OTP form xuất hiện (poll song song mọi selector). Return selector."""
    selectors = (
        'input[name="code"]',
        'input[autocomplete="one-time-code"]',
        'input[inputmode="numeric"]',
        'input[type="tel"]',
    )
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    while True:
        for sel in selectors:
            try:
                if await page.locator(sel).first.is_visible(timeout=200):
                    log(f"[browser] OTP input ready ({sel})")
                    return sel
            except Exception:
                continue
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.3)
    raise BrowserPhaseError(f"OTP input không xuất hiện sau {timeout_seconds}s. URL: {page.url}")


async def _submit_otp(ctx, page, *, otp_code: str, otp_selector: str, log) -> None:
    """Fill OTP + click submit qua UI. Fallback: gọi validate API qua context request.

    Plan A — defensive:
      - Pre-check page.is_closed() trước khi fill
      - Nếu UI fill/click raise driver-dead error → fallback ctx.request.post()
        (không dùng page.evaluate vì page đã chết)
      - Mọi failure log kèm browser health snapshot (Plan D)
      - Cuối cùng vẫn fail → raise BrowserPhaseError với message rõ
    """
    log(f"[browser] typing OTP {otp_code} ({_browser_health(ctx, page)})")

    if _safe_is_closed(page):
        log(f"[browser] page closed before OTP fill — fallback API ({_browser_health(ctx, page)})")
        await _submit_otp_via_api(ctx, otp_code=otp_code, log=log)
        return

    # UI path: gõ tuần tự để kích hoạt React controlled input + Sentinel observer
    ui_failed_with: BaseException | None = None
    try:
        otp_loc = page.locator(otp_selector).first
        if hasattr(otp_loc, "press_sequentially"):
            try:
                await otp_loc.click(timeout=2_500)
            except Exception:
                pass
            await otp_loc.fill("")
            await otp_loc.press_sequentially(otp_code, delay=55)
            await asyncio.sleep(0.25)
        else:
            await page.fill(otp_selector, otp_code)
    except Exception as exc:
        ui_failed_with = exc
        if _is_driver_dead_error(exc):
            log(
                f"[browser] page.fill failed — driver/page dead "
                f"({type(exc).__name__}: {exc}) — fallback API "
                f"({_browser_health(ctx, page)})"
            )
            await _submit_otp_via_api(ctx, otp_code=otp_code, log=log)
            return
        # Lỗi non-driver-dead khi fill (vd: selector mismatch) — vẫn thử click button
        log(
            f"[browser] page.fill error (non-driver) "
            f"{type(exc).__name__}: {exc} — vẫn thử click submit"
        )

    if ui_failed_with is None:
        for btn in ('button[type="submit"]', 'button:has-text("Continue")', 'button:has-text("Verify")'):
            try:
                await page.click(btn, timeout=2000)
                log(f"[browser] clicked {btn}")
                return
            except Exception as exc:
                if _is_driver_dead_error(exc):
                    log(
                        f"[browser] click {btn} — driver dead "
                        f"({type(exc).__name__}: {exc}) — fallback API "
                        f"({_browser_health(ctx, page)})"
                    )
                    await _submit_otp_via_api(ctx, otp_code=otp_code, log=log)
                    return
                continue

    # Không click được button nào (hoặc fill fail non-driver-dead) → fallback API
    log(
        f"[browser] no submit button worked — fallback API "
        f"({_browser_health(ctx, page)})"
    )
    await _submit_otp_via_api(ctx, otp_code=otp_code, log=log)


async def _submit_otp_via_api(ctx, *, otp_code: str, log) -> None:
    """Submit OTP qua context.request — không phụ thuộc page sống.

    Dùng cookies từ context (đã chia sẻ với page) để giữ session.
    Fail-fast nếu HTTP status không OK.
    """
    request_ctx = getattr(ctx, "request", None)
    if request_ctx is None:
        raise BrowserPhaseError(
            "OTP fallback failed: context.request không khả dụng "
            "(Camoufox/Playwright version cũ?)"
        )
    url = "https://auth.openai.com/api/accounts/email-otp/validate"
    try:
        resp = await request_ctx.post(
            url,
            data={"code": otp_code},
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": "https://auth.openai.com",
                "Referer": "https://auth.openai.com/email-verification",
            },
        )
    except Exception as exc:
        raise BrowserPhaseError(
            f"OTP fallback API request failed: {type(exc).__name__}: {exc}"
        ) from exc

    status = resp.status
    try:
        body_text = await resp.text()
    except Exception:
        body_text = "<no body>"
    log(f"[browser] OTP fallback API → HTTP {status} body={body_text[:120]}")
    if status >= 400:
        raise BrowserPhaseError(
            f"OTP validate API rejected: HTTP {status}: {body_text[:200]}"
        )


async def _detect_screen(page, *, password_registered: bool = False) -> str:
    """Detect màn hình hiện tại từ URL + DOM. Return 1 trong:
      - 'chatgpt'              : đã login xong, page ở chatgpt.com
      - 'about_you'            : form name+age (auth.openai.com/about-you)
      - 'mfa_challenge'        : account có 2FA → cần TOTP code từ authenticator
      - 'turnstile_challenge'  : Cloudflare Turnstile challenge visible
      - 'otp_send_error'       : OpenAI rendered OTP form but did not send a code
      - 'otp'                  : OTP input visible (/email-verification or SPA)
      - 'password_create'      : /create-account/password (form set password mới)
      - 'password_login'       : /log-in/password (form login với account đã tồn tại)
      - 'continue'             : /email-verification trang chọn 'Continue with password'
      - 'auth_error'           : page lỗi /auth/error
      - 'unknown'              : không nhận diện được
    """
    cur = page.url
    if "/auth/error" in cur:
        return "auth_error"
    if "/oauth/authorize" in cur:
        return "turnstile_challenge"
    if "chatgpt.com" in cur and "auth.openai.com" not in cur:
        return "chatgpt"
    if "auth.openai.com/about-you" in cur:
        return "about_you"
    if "passkey" in cur.lower():
        return "passkey_enroll"
    # Nội dung SPA có thể đã render /about-you mà URL chưa đổi
    try:
        name_el = page.locator('input[name="name"], input[autocomplete="name"]').first
        if await name_el.is_visible(timeout=200):
            return "about_you"
    except Exception:
        pass

    # MFA challenge — phải check TRƯỚC OTP vì input selector trùng nhau
    # (cả MFA và OTP đều dùng input[name="code"] / inputmode=numeric).
    # Phân biệt qua URL pattern hoặc text marker đặc trưng MFA.
    if "/mfa" in cur or "/totp" in cur or "/two-factor" in cur:
        return "mfa_challenge"
    try:
        # Text marker: "authenticator app", "two-factor", "Enter the 6-digit code from your authenticator"
        mfa_text = page.locator(
            'text=/authenticator app/i, text=/two[- ]factor/i, text=/from your authenticator/i'
        ).first
        if await mfa_text.is_visible(timeout=200):
            return "mfa_challenge"
    except Exception:
        pass

    # Error text & Cloudflare interstitial check
    normalized_body = ""
    try:
        body_text = await page.locator("body").inner_text(timeout=500)
        normalized_body = (body_text or "").replace("’", "'").lower()
        if any(
            marker in normalized_body
            for marker in (
                "couldn't send code",
                "could not send code",
                "unable to send code",
            )
        ):
            return "otp_send_error"
    except Exception:
        pass

    if "/create-account/password" in cur:
        for sel in _PASSWORD_INPUT_SELECTORS:
            try:
                if await page.locator(sel).first.is_visible(timeout=200):
                    return "password_create"
            except Exception:
                continue
        if any(
            m in normalized_body
            for m in ("just a moment", "verify you are human", "checking your browser", "performing security verification")
        ):
            return "turnstile_challenge"
        try:
            turnstile_pw = page.locator(
                'iframe[src*="challenges.cloudflare.com"], #cf-turnstile, .cf-turnstile'
            ).first
            if await turnstile_pw.is_visible(timeout=200):
                return "turnstile_challenge"
        except Exception:
            pass
        # SPA /create-account/password?auth_page=... đang tải bundle JS/hydrate DOM
        return "unknown"
    if "/log-in/password" in cur:
        # SPA case: URL vẫn là /log-in/password nhưng content đã chuyển sang OTP form
        # hoặc "Check your inbox" page (email verification sau login)
        try:
            otp_input = page.locator('input[name="code"], input[autocomplete="one-time-code"]').first
            if await otp_input.is_visible(timeout=200):
                return "otp"
        except Exception:
            pass
        try:
            inbox_el = page.locator(
                'text="Check your inbox", text="Check your email", text="Enter the verification code"'
            ).first
            if await inbox_el.is_visible(timeout=200):
                return "otp"
        except Exception:
            pass
        return "password_login"
    # /email-verification: ƯU TIÊN button "password" để bắt buộc set password
    # Nếu cả OTP input và password button cùng visible (và chưa qua bước đăng ký mật khẩu), password button thắng
    _PWD_BTN_SELECTOR = (
        'button:has-text("password"), a:has-text("password"), '
        '[role="button"]:has-text("password")'
    )
    if not password_registered:
        if "/email-verification" in cur or "/email-otp" in cur or "/identifier" in cur:
            try:
                pwd_btn = page.locator(_PWD_BTN_SELECTOR).first
                if await pwd_btn.is_visible(timeout=800):
                    return "continue"
            except Exception:
                pass
        # Broad check: trên bất kỳ auth.openai.com page nào có nút password → ưu tiên click
        if "auth.openai.com" in cur:
            try:
                pwd_btn = page.locator(_PWD_BTN_SELECTOR).first
                if await pwd_btn.is_visible(timeout=300):
                    return "continue"
            except Exception:
                pass
    # Turnstile / Cloudflare challenge — check trước OTP vì có thể overlay trên OTP form
    try:
        turnstile = page.locator(
            'iframe[src*="challenges.cloudflare.com"], '
            'iframe[src*="turnstile"], '
            '#cf-turnstile, .cf-turnstile, '
            '[data-turnstile-callback]'
        ).first
        if await turnstile.is_visible(timeout=200):
            return "turnstile_challenge"
    except Exception:
        pass
    # OTP form (URL có thể là /email-verification, /email-otp, /log-in/email-verification, ...)
    try:
        otp_input = page.locator('input[name="code"], input[autocomplete="one-time-code"]').first
        if await otp_input.is_visible(timeout=200):
            return "otp"
    except Exception:
        pass
    if "/email-verification" in cur or "/email-otp" in cur:
        return "otp"  # fallback: chỉ có OTP form, không có password button
    return "unknown"


async def _skip_passkey(page, *, log, leave_timeout: float = 10.0) -> bool:
    """Skip passkey enrollment page. Returns True khi đã rời khỏi passkey URL.

    Strategy:
      1. Click explicit skip/dismiss buttons (text-based)
      2. Click any secondary/non-primary button or link
    Sau khi click, ĐỢI URL không còn chứa "passkey" (timeout `leave_timeout`s).
    Nếu click rồi mà page vẫn ở passkey → return False (caller xử lý).
    KHÔNG fallback goto chatgpt.com — sẽ cướp navigation OAuth callback inflight,
    làm Set-Cookie session-token bị abort.
    """
    async def _wait_leave_passkey() -> bool:
        try:
            await page.wait_for_url(
                lambda u: "passkey" not in (u or "").lower(),
                timeout=int(leave_timeout * 1000),
            )
            return True
        except Exception:
            return False

    # 1. Explicit skip buttons
    for sel in (
        'button:has-text("Skip")',
        'button:has-text("Maybe later")',
        'button:has-text("Do this later")',
        'button:has-text("Not now")',
        'button:has-text("I\'ll do this later")',
        'a:has-text("Skip")',
        'a:has-text("Maybe later")',
        'a:has-text("Do this later")',
        'a:has-text("Not now")',
        'a:has-text("I\'ll do this later")',
        '[data-testid*="skip" i]',
        '[data-testid*="dismiss" i]',
    ):
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=800):
                await btn.click(timeout=3000)
                log(f"[browser] clicked skip passkey: {sel}")
                if await _wait_leave_passkey():
                    log("[browser] passkey page left after skip click")
                    return True
                log("[browser] click landed but URL still passkey — continue trying")
                break  # đừng click thêm selector khác, page đã transition
        except Exception:
            continue

    # 2. Log page content for debugging
    try:
        buttons_info = await page.evaluate(r"""
            () => {
                const els = [...document.querySelectorAll('button, a[href], [role="button"]')];
                return els.slice(0, 10).map(e => ({
                    tag: e.tagName, text: (e.textContent || '').trim().substring(0, 60),
                    cls: (e.className || '').substring(0, 40),
                }));
            }
        """)
        log(f"[browser] passkey page elements: {json.dumps(buttons_info, ensure_ascii=False)}")
    except Exception:
        pass

    # 3. Try clicking non-primary buttons (secondary/tertiary)
    try:
        all_buttons = page.locator('button, a[role="button"]')
        count = await all_buttons.count()
        for i in range(count):
            btn = all_buttons.nth(i)
            text = ((await btn.text_content()) or "").strip().lower()
            if any(k in text for k in ("create", "set up", "enable", "passkey")):
                continue
            if text and await btn.is_visible(timeout=500):
                await btn.click(timeout=3000)
                log(f"[browser] clicked non-primary button on passkey page: {text!r}")
                if await _wait_leave_passkey():
                    log("[browser] passkey page left after non-primary click")
                    return True
                break
    except Exception:
        pass

    log("[browser] could not leave passkey page after click attempts")
    return False


# Khi đã LẤY ĐƯỢC OTP, đảm bảo còn tối thiểu ngần này giây để hoàn tất các bước
# ngắn còn lại (submit OTP + /about-you + chờ session) — KHÔNG để wall-clock kill
# job ngay sau khi đã có OTP (lãng phí email + code). Áp cho cả deadline nội bộ
# của flow lẫn watchdog bên ngoài (qua on_checkpoint).
_POST_OTP_GRACE_SECONDS = 150.0
# Budget cho các bước TRƯỚC khi có OTP (load trang + send + submit ban đầu),
# cộng thêm vào otp_timeout để overall flow deadline phủ trọn thời gian chờ mail.
_PRE_OTP_MARGIN_SECONDS = 60.0


async def _drive_signup_flow(
    *, ctx, page, request, mail_provider, callback_holder, otp_started_at, log,
    overall_timeout: float = 240.0,
    on_checkpoint=None,
    post_otp_grace: float = _POST_OTP_GRACE_SECONDS,
) -> tuple[str, float]:
    """State machine: check URL/DOM hiện tại, dispatch handler tương ứng.
    Lặp đến khi đến được chatgpt.com (có session) hoặc gặp lỗi không phục hồi.

    on_checkpoint: callback(stage:str) gọi khi vượt mốc quan trọng (đã lấy được
        OTP) để watchdog bên ngoài gia hạn deadline tương ứng.

    Returns: (callback_url, otp_seconds).
    """
    deadline = time.monotonic() + overall_timeout
    otp_seconds_total = 0.0
    otp_already_polled = False  # tránh poll OTP nhiều lần trong cùng batch
    signup_password_registered = False
    login_attempted = False
    otp_submitted = False
    _otp_submit_ts: float | None = None
    _otp_reclick_done = False
    _otp_js_submit_done = False
    _otp_api_done = False
    tried_codes: set[str] = set()  # codes đã submit + bị reject
    pending_codes: list[str] = []  # codes chưa submit (mail delay catch)
    last_screen = None
    same_screen_count = 0

    while time.monotonic() < deadline:
        try:
            screen = await _detect_screen(
                page,
                password_registered=(signup_password_registered or login_attempted),
            )
        except TypeError:
            screen = await _detect_screen(page)

        if screen != last_screen:
            log(f"[flow] screen={screen} url={page.url.split('?')[0]}")
            last_screen = screen
            same_screen_count = 0
        else:
            same_screen_count += 1

        if screen == "chatgpt":
            await _wait_chatgpt_session(ctx, page, timeout_seconds=30.0, log=log)
            return callback_holder.get("url") or page.url, otp_seconds_total

        if screen == "auth_error":
            raise BrowserPhaseError(f"auth error page: {page.url}")

        if screen == "turnstile_challenge":
            if same_screen_count == 0:
                log("[flow] Turnstile/Cloudflare challenge detected — waiting for auto-solve")
            if same_screen_count > 60:
                raise BrowserPhaseError(
                    f"Turnstile challenge stuck >60 iterations. URL: {page.url}"
                )
            await asyncio.sleep(1.0)
            continue

        if screen == "otp_send_error":
            try:
                body_text = await page.locator("body").inner_text(timeout=500)
                detail = " ".join((body_text or "").split())[:200]
            except Exception:
                detail = "Couldn't send code"
            detail = detail or "Couldn't send code"
            raise BrowserPhaseError(f"OpenAI không gửi được OTP: {detail}")

        if screen == "mfa_challenge":
            # Account đã enable 2FA từ trước (combo đã từng dùng signup + 2FA).
            # Signup flow KHÔNG có TOTP secret để pass — fail-fast với message
            # rõ ràng để user biết dùng "Get Session" flow (cung cấp secret) thay vì retry signup.
            raise BrowserPhaseError(
                f"account đã có 2FA enabled — signup flow không có TOTP secret. "
                f"Dùng Get Session flow với combo email|password|secret. URL: {page.url}"
            )

        if screen == "continue":
            if signup_password_registered or login_attempted:
                screen = "otp"
            else:
                await _register_with_password(
                    page,
                    email=request.email,
                    password=request.password,
                    log=log,
                )
                signup_password_registered = True
                await asyncio.sleep(1.0)
                continue

        if screen == "password_create":
            await _register_with_password(
                page,
                email=request.email,
                password=request.password,
                log=log,
            )
            signup_password_registered = True
            await asyncio.sleep(1.0)
            continue

        if screen == "password_login":
            if login_attempted:
                try:
                    err_el = page.locator('[role="alert"], [class*="error"]').first
                    err_text = await err_el.text_content(timeout=300)
                except Exception:
                    err_text = ""
                if err_text and any(
                    keyword in err_text.lower()
                    for keyword in ("incorrect", "wrong", "invalid")
                ):
                    raise BrowserPhaseError(f"login error: {err_text.strip()}")
                await asyncio.sleep(1.0)
                continue
            log("[flow] login with password")
            pwd_input = await _wait_visible_locator(
                page,
                ('input[type="password"]', 'input[name="password"]', 'input[autocomplete="current-password"]'),
                timeout_seconds=15.0,
            )
            if not pwd_input:
                raise BrowserPhaseError(f"login page but no password input. URL: {page.url}")
            await pwd_input.click(force=True, timeout=3000)
            await pwd_input.fill("")
            await pwd_input.type(request.password, delay=50)
            await asyncio.sleep(0.3)
            for btn in ('button[type="submit"]', 'button:has-text("Continue")'):
                try:
                    await page.click(btn, timeout=3000)
                    break
                except Exception:
                    continue
            log("[flow] submitted login password")
            login_attempted = True
            await asyncio.sleep(1.5)
            continue

        if screen == "otp":
            if not signup_password_registered and not login_attempted:
                await _register_with_password(
                    page,
                    email=request.email,
                    password=request.password,
                    log=log,
                )
                signup_password_registered = True
                await asyncio.sleep(1.0)
                continue

            # Detect "incorrect code" error → thử code kế (nếu có) hoặc resend + poll
            # Gate bằng `otp_submitted`: chỉ check error sau khi đã submit ít nhất 1 OTP.
            # Lý do: trang /email-verification fresh load có thể có element
            # `[role="alert"]` hoặc class chứa "error" với text khớp keyword
            # ("expired", "invalid"...) cho mục đích banner thông tin/validation hint
            # → false positive trigger Resend → gửi mail OTP thứ 2 dù chưa submit code nào.
            if otp_submitted:
                try:
                    err_el = page.locator('[role="alert"], [class*="error"]').first
                    err_text = await err_el.text_content(timeout=200)
                    if err_text and any(k in err_text.lower() for k in ("incorrect", "wrong", "invalid", "expired")):
                        # Clear input trước
                        try:
                            otp_inp = page.locator('input[name="code"]').first
                            await otp_inp.fill("")
                        except Exception:
                            pass
                        # Nếu còn pending code (mail delay) → thử ngay, không resend
                        if pending_codes:
                            next_code = pending_codes.pop(0)
                            log(f"[flow] OTP rejected: {err_text.strip()[:60]} — thử code kế: {next_code}")
                            otp_selector = await _wait_otp_form(page, timeout_seconds=5.0, log=log)
                            await _submit_otp(ctx, page, otp_code=next_code, otp_selector=otp_selector, log=log)
                            tried_codes.add(next_code)
                            otp_submitted = True
                            _otp_submit_ts = time.monotonic()
                            _otp_reclick_done = False
                            _otp_js_submit_done = False
                            _otp_api_done = False
                            same_screen_count = 0
                            await asyncio.sleep(2.0)
                            continue
                        # Không còn pending → resend
                        log(f"[flow] OTP rejected: {err_text.strip()[:80]} — resend email & poll lại")
                        try:
                            resend_btn = page.locator('button:has-text("Resend"), a:has-text("Resend")').first
                            await resend_btn.click(timeout=3000)
                            log("[flow] clicked 'Resend email'")
                        except Exception as exc:
                            log(f"[flow] resend button not found: {exc}")
                        # Reset state để poll code mới
                        otp_submitted = False
                        _otp_submit_ts = None
                        same_screen_count = 0
                        await asyncio.sleep(2.0)
                except Exception:
                    pass

            if otp_submitted:
                # Đã submit rồi, đợi page chuyển.
                # Dùng wall-clock time (không phải counter) vì mỗi iteration ~1-2s.
                if _otp_submit_ts is None:
                    _otp_submit_ts = time.monotonic()
                _otp_wait_elapsed = time.monotonic() - _otp_submit_ts

                if _otp_wait_elapsed > 10.0 and not _otp_reclick_done:
                    log(f"[flow] OTP screen vẫn ở đây sau {_otp_wait_elapsed:.0f}s — thử click submit lại (url={page.url})")
                    for btn in ('button[type="submit"]', 'button:has-text("Continue")', 'button:has-text("Verify")'):
                        try:
                            await page.click(btn, timeout=2000)
                            break
                        except Exception:
                            continue
                    _otp_reclick_done = True
                elif _otp_wait_elapsed > 18.0 and not _otp_js_submit_done:
                    log("[flow] OTP UI click không work — thử form.submit() qua JS")
                    try:
                        await page.evaluate("""() => {
                            const form = document.querySelector('form');
                            if (form) form.submit();
                        }""")
                    except Exception as exc:
                        log(f"[flow] JS form.submit() failed: {type(exc).__name__}: {exc}")
                    _otp_js_submit_done = True
                elif _otp_wait_elapsed > 25.0 and not _otp_api_done:
                    log("[flow] OTP UI+JS submit không work — thử validate qua API")
                    try:
                        otp_inp = page.locator('input[name="code"]').first
                        otp_val = await otp_inp.input_value()
                        if otp_val and len(otp_val) == 6:
                            await _submit_otp_via_api(ctx, otp_code=otp_val, log=log)
                    except Exception as exc:
                        log(f"[flow] API fallback failed: {type(exc).__name__}: {exc}")
                    _otp_api_done = True
                elif _otp_wait_elapsed > 35.0:
                    log("[flow] OTP stuck >35s — re-poll code mới")
                    otp_submitted = False
                    _otp_submit_ts = None
                    _otp_reclick_done = False
                    _otp_js_submit_done = False
                    _otp_api_done = False
                    try:
                        otp_inp = page.locator('input[name="code"]').first
                        await otp_inp.fill("")
                    except Exception:
                        pass
                await asyncio.sleep(0.5)
                continue
            # Đợi OTP input fully ready
            try:
                otp_selector = await _wait_otp_form(page, timeout_seconds=10.0, log=log)
            except BrowserPhaseError:
                await asyncio.sleep(0.5)
                continue
            await asyncio.sleep(1.0)
            # Reset timestamp khi sắp poll — bỏ qua code cũ trước thời điểm này
            poll_started = datetime.now(timezone.utc).replace(microsecond=0)
            t_otp = time.monotonic()
            recipient = request.source_email or request.email
            log(f"[flow] polling OTP (recipient={recipient}) since {poll_started.isoformat()}")
            
            # Poll OTP, skip codes đã thử.
            # Nếu đợi >resend_after_seconds chưa có code mới → click Resend rồi poll tiếp.
            # iCloud có thể gửi mail mới trước, mail cũ delay → lấy nhiều codes
            # rồi thử lần lượt trước khi resend.
            resend_after_seconds = float(request.otp_resend_after_seconds)
            resend_count = 0
            # Resend tối đa 1 lần: HME delay cao, resend nhiều chỉ vô hiệu mã đang
            # bay + spam → OpenAI rate-limit. Chỉ resend khi mail HOÀN TOÀN chưa về
            # sau resend_after_seconds, KHÔNG resend chỉ vì code cũ lặp lại.
            max_resends = 1
            stale_poll_count = 0  # đếm lần poll chỉ nhận code cũ (chỉ để log)
            while True:
                # Nếu có codes pending chưa submit → thử từng cái
                if pending_codes:
                    otp_code = pending_codes.pop(0)
                    break
                remaining = request.otp_timeout_seconds - (time.monotonic() - t_otp)
                if remaining <= 0:
                    raise BrowserPhaseError(f"OTP timeout {request.otp_timeout_seconds}s, chỉ nhận được codes cũ")
                # Poll với mini-timeout = min(resend_after_seconds, remaining)
                mini_timeout = min(resend_after_seconds, remaining)
                try:
                    otp_code = await mail_provider.poll_otp(
                        recipient=recipient,
                        started_at=poll_started,
                        timeout_seconds=mini_timeout,
                        poll_interval_seconds=request.otp_poll_interval_seconds,
                        log=log,
                    )
                except OutlookComboError:
                    raise
                except TimeoutError:
                    otp_code = None
                except Exception as exc:
                    # Gmail94 exposes its elapsed polling deadline as a typed
                    # integration error. Other failures must stop the job;
                    # treating API/data errors as timeouts triggers Resend.
                    if getattr(exc, "code", None) == "otp_timeout":
                        otp_code = None
                    else:
                        raise BrowserPhaseError(
                            f"OTP provider failed: {type(exc).__name__}"
                        ) from exc
                if otp_code and otp_code not in tried_codes:
                    # Nhận code mới → fetch lại tất cả codes để catch mail delay
                    await asyncio.sleep(3.0)
                    all_codes: list[str] = []
                    if hasattr(mail_provider, 'poll_all_codes'):
                        all_codes = await mail_provider.poll_all_codes(
                            recipient=recipient,
                            started_at=poll_started,
                            log=log,
                        )
                    # Lọc codes chưa thử, giữ thứ tự
                    new_codes = [c for c in all_codes if c not in tried_codes]
                    if not new_codes:
                        new_codes = [otp_code]
                    elif otp_code not in new_codes:
                        new_codes.insert(0, otp_code)
                    if len(new_codes) > 1:
                        log(f"[flow] got {len(new_codes)} OTP codes: {', '.join(new_codes)}")
                    pending_codes = new_codes
                    continue  # loop lại → pop từ pending_codes
                if otp_code and otp_code in tried_codes:
                    # Code cũ nằm lại mailbox là bình thường khi mail mới còn delay —
                    # KHÔNG resend (resend chỉ vô hiệu mã mới đang bay). Cứ poll tiếp
                    # cho tới khi code mới về hoặc hết otp_timeout.
                    stale_poll_count += 1
                    log(f"[flow] OTP={otp_code} đã thử rồi, chờ code mới... (lần {stale_poll_count})")
                    await asyncio.sleep(request.otp_poll_interval_seconds)
                    continue
                # otp_code is None → hết resend_after_seconds mà KHÔNG có mail nào về
                if resend_count < max_resends:
                    resend_count += 1
                    log(f"[flow] OTP chưa nhận sau {mini_timeout:.0f}s — click Resend ({resend_count}/{max_resends})")
                    try:
                        resend_btn = page.locator('button:has-text("Resend"), a:has-text("Resend")').first
                        await resend_btn.click(timeout=3000)
                        log("[flow] clicked 'Resend email'")
                    except Exception as exc:
                        log(f"[flow] resend button not found: {exc}")
                    # Reset poll_started để chỉ nhận code mới sau resend
                    await asyncio.sleep(2.0)
                    poll_started = datetime.now(timezone.utc).replace(microsecond=0)
                else:
                    # Đã resend hết hạn mức — không resend thêm, tiếp tục poll tới
                    # khi code về hoặc hết otp_timeout (tránh spam resend).
                    log(f"[flow] OTP chưa về sau {mini_timeout:.0f}s — đã resend {resend_count} lần, tiếp tục chờ...")
            
            otp_seconds_total += time.monotonic() - t_otp
            log(f"[flow] OTP={otp_code} got in {time.monotonic() - t_otp:.1f}s")
            # Đã LẤY ĐƯỢC OTP → gia hạn deadline nội bộ + báo watchdog ngoài, đảm bảo
            # đủ thời gian submit + /about-you + session, không bị kill giữa chừng.
            _grace_deadline = time.monotonic() + post_otp_grace
            if _grace_deadline > deadline:
                deadline = _grace_deadline
                log(f"[flow] OTP secured — gia hạn flow +{post_otp_grace:.0f}s để hoàn tất")
            if on_checkpoint is not None:
                try:
                    on_checkpoint("otp")
                except Exception:
                    pass
            tried_codes.add(otp_code)
            await _submit_otp(ctx, page, otp_code=otp_code, otp_selector=otp_selector, log=log)
            otp_submitted = True
            _otp_submit_ts = time.monotonic()
            _otp_reclick_done = False
            _otp_js_submit_done = False
            _otp_api_done = False
            otp_already_polled = True
            await asyncio.sleep(2.0)
            continue

        if screen == "passkey_enroll":
            log("[flow] passkey enrollment page — skipping")
            if await _skip_passkey(page, log=log):
                await asyncio.sleep(2.0)
            else:
                log("[flow] no skip button found on passkey page — waiting for page change")
                await asyncio.sleep(1.5)
            continue

        if screen == "about_you":
            if not signup_password_registered and not login_attempted:
                raise BrowserPhaseError(
                    "password not confirmed before about-you; refusing OTP-only signup"
                )
            try:
                await _wait_oai_sc(ctx, timeout_seconds=15, log=log)
            except BrowserPhaseError:
                pass  # cookie có thể chưa cần thiết, thử fill xem có pass không
            callback_url = await _fill_about_you(
                page, name=request.name, birthdate=request.birthdate,
                timeout_seconds=60.0, log=log,
            )
            # Sau /about-you có thể vẫn còn step (rare), tiếp tục loop để chờ chatgpt.com
            await _wait_chatgpt_session(ctx, page, timeout_seconds=60.0, log=log)
            return callback_url, otp_seconds_total

        # screen == 'unknown' → đợi page settle; nếu kẹt quá lâu trên /create-account/password thì ép nạp/chẩn đoán
        if "/create-account/password" in page.url and same_screen_count >= 25 and not signup_password_registered:
            await _register_with_password(
                page,
                email=request.email,
                password=request.password,
                log=log,
            )
            signup_password_registered = True
            await asyncio.sleep(1.0)
            continue
        await asyncio.sleep(0.7)

    raise BrowserPhaseError(f"flow timeout {overall_timeout}s. last URL: {page.url}, last screen: {last_screen}")


async def _check_about_you_extras(page, *, birthdate: str = "", log) -> None:
    """Check + handle các element bổ sung trên /about-you (checkbox TOS, Radix role=checkbox, React-Aria hidden select, etc.)."""
    # 1. Native input[type="checkbox"] — check tất cả unchecked checkboxes
    try:
        checkboxes = page.locator('input[type="checkbox"]')
        count = await checkboxes.count()
        for i in range(count):
            cb = checkboxes.nth(i)
            if await cb.is_visible(timeout=300) and not await cb.is_checked():
                await cb.check(timeout=2000)
                label = ""
                try:
                    parent = cb.locator("xpath=ancestor::label")
                    label = (await parent.text_content(timeout=500) or "").strip()[:60]
                except Exception:
                    pass
                log(f"[browser] /about-you checked checkbox: {label or f'#{i}'}")
    except Exception:
        pass

    # 2. Radix / React-Aria [role="checkbox"][aria-checked="false"]
    try:
        role_cbs = page.locator('[role="checkbox"]')
        rcount = await role_cbs.count()
        for i in range(rcount):
            rcb = role_cbs.nth(i)
            if await rcb.is_visible(timeout=250):
                aria_checked = (await rcb.get_attribute("aria-checked") or "").lower()
                if aria_checked in ("false", "mixed", ""):
                    await rcb.click(timeout=2000)
                    log(f"[browser] /about-you clicked role=checkbox #{i}")
    except Exception:
        pass

    # 3. React-Aria hidden <select> cho ngày/tháng/năm + select dropdowns thường
    if birthdate and "-" in birthdate:
        try:
            b_year, b_month, b_day = birthdate.split("-")
            await page.evaluate(
                """([y, m, d]) => {
                    const selects = document.querySelectorAll('[data-testid="hidden-select-container"] select, select');
                    for (const sel of selects) {
                        if (sel.value) continue;
                        const label = ((sel.name || '') + ' ' + (sel.id || '') + ' ' + (sel.getAttribute('aria-label') || '')).toLowerCase();
                        const opts = [...sel.options].map(o => o.value);
                        let target = null;
                        if (label.includes('year') || opts.includes(y)) target = opts.includes(y) ? y : null;
                        else if (label.includes('month') && (opts.includes(String(Number(m))) || opts.includes(m))) {
                            target = opts.includes(m) ? m : String(Number(m));
                        } else if (label.includes('day') && (opts.includes(String(Number(d))) || opts.includes(d))) {
                            target = opts.includes(d) ? d : String(Number(d));
                        }
                        if (target) {
                            sel.value = target;
                            sel.dispatchEvent(new Event('change', { bubbles: true }));
                        }
                    }
                }""",
                [b_year, b_month, b_day],
            )
        except Exception:
            pass

    # 4. Select dropdowns thường chưa có giá trị
    try:
        selects = page.locator("select")
        count = await selects.count()
        for i in range(count):
            sel = selects.nth(i)
            if await sel.is_visible(timeout=300):
                val = await sel.input_value()
                if not val:
                    first_option = await sel.evaluate("""
                        (el) => {
                            const opts = [...el.options].filter(o => o.value && o.value !== '');
                            return opts.length > 0 ? opts[0].value : null;
                        }
                    """)
                    if first_option:
                        await sel.select_option(first_option, timeout=2000)
                        log(f"[browser] /about-you selected option: {first_option}")
    except Exception:
        pass


async def _click_submit_about_you(page, *, log) -> None:
    """Click submit button trên /about-you form."""
    for btn in (
        'button[type="submit"]',
        'button:has-text("Continue")',
        'button:has-text("Agree")',
        'button:has-text("Next")',
        'button:has-text("Submit")',
    ):
        try:
            btn_el = page.locator(btn).first
            if await btn_el.is_visible(timeout=800) and await btn_el.is_enabled(timeout=500):
                await btn_el.click(timeout=3000)
                log(f"[browser] clicked {btn}")
                return
        except Exception:
            continue
    # Fallback: click bất kỳ button nào visible + enabled (trừ modal dismiss)
    try:
        all_btns = page.locator("button")
        count = await all_btns.count()
        for i in range(count):
            b = all_btns.nth(i)
            if await b.is_visible(timeout=300) and await b.is_enabled(timeout=300):
                text = ((await b.text_content(timeout=500)) or "").strip().lower()
                if text and not any(k in text for k in ("cancel", "back", "sign out", "log out")):
                    await b.click(timeout=3000)
                    log(f"[browser] fallback clicked button: {text[:40]}")
                    return
    except Exception:
        pass


async def _detect_about_you_form_error(page) -> str | None:
    """Detect validation error message trên /about-you form. Return message hoặc None."""
    try:
        for sel in (
            '[role="alert"]',
            '[class*="error"]',
            '[class*="Error"]',
            '[aria-invalid="true"]',
            '.field-error',
            '[data-testid*="error"]',
        ):
            el = page.locator(sel).first
            if await el.is_visible(timeout=200):
                text = (await el.text_content(timeout=500) or "").strip()
                if text:
                    return text[:200]
    except Exception:
        pass
    return None


async def _log_about_you_dom(page, *, log) -> None:
    """Log DOM snapshot nhẹ của /about-you form khi hết retry — giúp debug."""
    try:
        snapshot = await page.evaluate("""
            () => {
                const form = document.querySelector('form');
                if (!form) return {form: null, buttons: [], inputs: []};
                const inputs = [...form.querySelectorAll('input, select, textarea')].map(el => ({
                    tag: el.tagName, type: el.type || '', name: el.name || '',
                    value: el.value ? el.value.substring(0, 30) : '',
                    valid: el.validity ? el.validity.valid : true,
                    validationMsg: el.validationMessage || '',
                }));
                const buttons = [...form.querySelectorAll('button')].map(el => ({
                    text: (el.textContent || '').trim().substring(0, 40),
                    type: el.type || '', disabled: el.disabled,
                }));
                return {inputs, buttons, html: form.outerHTML.substring(0, 3500)};
            }
        """)
        log(f"[browser] /about-you DOM snapshot: {json.dumps(snapshot, ensure_ascii=False)[:4500]}")
    except Exception as exc:
        log(f"[browser] /about-you DOM snapshot failed: {exc}")


# Biến thể /about-you hiển thị ô ngày sinh định dạng MM/DD/YYYY (A/B test, thay cho ô tuổi):
#   - "segments": react-aria DateField, các [data-type=month|day|year] role=spinbutton
#   - "text"    : input text có placeholder MM/DD/YYYY hoặc name/aria-label chứa "birth"
_BIRTHDAY_PROBE_JS = r"""
() => {
    const month = document.querySelector('[data-type="month"]');
    if (month) return {kind: 'segments'};
    const cand = [...document.querySelectorAll('input')].find(el => {
        if (el.type === 'hidden' || el.type === 'date' || el.type === 'checkbox') return false;
        const ph = (el.placeholder || '').toLowerCase();
        const id = ((el.name || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('aria-label') || '')).toLowerCase();
        return /mm\s*\/\s*dd/.test(ph) || /birth/.test(id);
    });
    if (!cand) return null;
    cand.setAttribute('data-bd-probe', '1');
    return {kind: 'text', placeholder: cand.placeholder || ''};
}
"""

_BIRTHDAY_SEGMENTS_READ_JS = r"""
() => {
    const out = {};
    for (const t of ['month', 'day', 'year']) {
        const el = document.querySelector(`[data-type="${t}"]`);
        out[t] = el ? (el.getAttribute('aria-valuenow') || (el.textContent || '').trim()) : null;
    }
    return out;
}
"""


async def _fill_birthday_mmddyyyy(page, birthdate: str, *, log) -> bool:
    """Điền ô ngày sinh MM/DD/YYYY nếu form có; trả False nếu không phải biến thể này.

    Fail-fast: đã nhận diện ô ngày sinh mà giá trị đọc lại không khớp -> BrowserPhaseError.
    """
    probe = await page.evaluate(_BIRTHDAY_PROBE_JS)
    if not probe:
        return False
    year, month, day = birthdate.split("-")
    digits = f"{month}{day}{year}"
    if probe["kind"] == "segments":
        seg = page.locator('[data-type="month"]').first
        await seg.click(force=True, timeout=3000)
        await page.keyboard.type(digits, delay=90)
        await asyncio.sleep(0.3)
        got = await page.evaluate(_BIRTHDAY_SEGMENTS_READ_JS)
        try:
            ok = (int(got["month"]), int(got["day"]), int(got["year"])) == (int(month), int(day), int(year))
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise BrowserPhaseError(f"birthday segments không khớp sau khi gõ: {got} != {month}/{day}/{year}")
        log(f"[browser] filled birthday segments={month}/{day}/{year}")
        return True

    field = page.locator('input[data-bd-probe="1"]').first
    formatted = f"{month}/{day}/{year}"
    for attempt_text in (formatted, digits):  # slash trước: input thường cần, input có mask tự bỏ qua
        await field.click(force=True, timeout=3000)
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await page.keyboard.type(attempt_text, delay=90)
        await asyncio.sleep(0.3)
        value = await field.input_value()
        if re.sub(r"\D", "", value) == digits:
            log(f"[browser] filled birthday text={value!r} (typed {attempt_text!r})")
            return True
    raise BrowserPhaseError(f"birthday input không nhận giá trị {formatted} (đọc lại: {value!r})")


async def _fill_about_you(page, *, name: str, birthdate: str, timeout_seconds: float, log) -> str:
    """Điền form /about-you (name + age), submit, return callback URL.

    CALLBACK CAPTURE STRATEGY (thay đổi 2026-05):
      - Dùng RESPONSE listener thay vì REQUEST listener để xác nhận
        callback đã thật sự thành công (có Set-Cookie session-token).
      - Lý do: request listener fire NGAY khi request đi ra, chưa biết
        server có response 200/302 hay không, có set cookie hay chưa.
        Đây là root cause của bug "callback URL captured" rồi vẫn
        timeout waiting session-token (page kẹt /about-you).
      - Fail-fast: nếu response status >= 400 → raise (account creation failed).
    """
    log(f"[browser] /about-you: fill name={name!r}")

    # Capture callback URL via RESPONSE listener (xác nhận server đã commit cookie)
    callback_holder: dict[str, Any] = {}

    def _on_resp(response):
        url = response.url
        if "chatgpt.com/api/auth/callback/openai" not in url or "code=" not in url:
            return
        # Đã capture rồi — bỏ qua (chỉ giữ lần đầu)
        if "url" in callback_holder:
            return
        status = response.status
        callback_holder["status"] = status
        # Status 2xx/3xx → callback OK. NextAuth thường trả 302 redirect.
        if 200 <= status < 400:
            callback_holder["url"] = url
            # Probe Set-Cookie từ headers (best-effort, có thể không thấy
            # do Playwright không expose Set-Cookie trên cross-origin redirect).
            try:
                set_cookie = response.headers.get("set-cookie", "")
                has_session = "next-auth.session-token" in set_cookie
                callback_holder["has_session_in_setcookie"] = has_session
                log(
                    f"[browser] callback response OK: HTTP {status} "
                    f"set-cookie-has-session={has_session}"
                )
            except Exception:
                log(f"[browser] callback response OK: HTTP {status}")
        else:
            # 4xx/5xx — log để debug, không raise ngay (background event)
            callback_holder["error_status"] = status
            log(f"[browser] callback response FAILED: HTTP {status}")

    page.on("response", _on_resp)
    try:
        # Name input (poll song song cả biến thể 1 ô full name lẫn 2 ô first_name + last_name)
        _ANY_NAME_SELECTORS = (
            'input[name="first_name"]',
            'input[name="given-name"]',
            'input[autocomplete="given-name"]',
            'input[name="name"]',
            'input[autocomplete="name"]',
            'input[id*="name" i]',
        )
        await _wait_visible_locator(page, _ANY_NAME_SELECTORS, timeout_seconds=20.0)

        name_input = None
        for sel in ('input[name="name"]', 'input[autocomplete="name"]', 'input[id*="name" i]'):
            try:
                if await page.locator(sel).first.is_visible(timeout=250):
                    name_input = sel
                    break
            except Exception:
                continue

        parts = [p for p in (name or "Alex Smith").strip().split() if p]
        first_name = parts[0] if parts else "Alex"
        last_name = " ".join(parts[1:]) if len(parts) > 1 else "Smith"

        first_sel = None
        last_sel = None
        for sel in ('input[name="first_name"]', 'input[name="given-name"]', 'input[autocomplete="given-name"]'):
            try:
                if await page.locator(sel).first.is_visible(timeout=300):
                    first_sel = sel
                    break
            except Exception:
                continue
        for sel in ('input[name="last_name"]', 'input[name="family-name"]', 'input[autocomplete="family-name"]'):
            try:
                if await page.locator(sel).first.is_visible(timeout=300):
                    last_sel = sel
                    break
            except Exception:
                continue

        if first_sel and last_sel:
            await page.click(first_sel, force=True, timeout=3000)
            await page.fill(first_sel, "")
            await page.type(first_sel, first_name, delay=75)
            await page.click(last_sel, force=True, timeout=3000)
            await page.fill(last_sel, "")
            await page.type(last_sel, last_name, delay=75)
            await asyncio.sleep(0.2)
        elif name_input:
            await page.click(name_input, force=True, timeout=3000)
            await page.fill(name_input, "")
            await page.type(name_input, name, delay=80)
            await asyncio.sleep(0.2)
        else:
            raise BrowserPhaseError("không tìm thấy name input trên /about-you")

        # Age (parse from birthdate)
        try:
            year, month, day = birthdate.split("-")
            today = datetime.utcnow()
            age = today.year - int(year) - ((today.month, today.day) < (int(month), int(day)))
        except ValueError as exc:
            raise BrowserPhaseError(f"birthdate format sai: {birthdate}") from exc

        # Ô ngày sinh MM/DD/YYYY (biến thể mới) -> điền đủ; không có thì rơi xuống date/age như cũ
        birthday_done = await _fill_birthday_mmddyyyy(page, birthdate, log=log)

        # Try date input first, fallback to age number input
        date_input = None
        try:
            date_input = await page.wait_for_selector('input[type="date"]', state="visible", timeout=1500)
        except Exception:
            pass

        if birthday_done:
            pass
        elif date_input:
            await page.fill('input[type="date"]', birthdate)
            log(f"[browser] filled birthday={birthdate}")
        else:
            age_input = None
            for sel in ('input[name="age"]', 'input[type="number"]', 'input[inputmode="numeric"]'):
                try:
                    await page.wait_for_selector(sel, state="visible", timeout=1500)
                    age_input = sel
                    break
                except Exception:
                    continue
            if age_input:
                await page.click(age_input, force=True, timeout=3000)
                await page.fill(age_input, "")
                await page.type(age_input, str(age), delay=120)
                log(f"[browser] typed age={age}")
            else:
                await page.keyboard.press("Tab")
                await asyncio.sleep(0.4)
                await page.keyboard.type(str(age), delay=120)
                log(f"[browser] Tab + typed age={age}")

        await asyncio.sleep(0.3)

        # Handle unchecked checkboxes/TOS trước submit — OpenAI có thể thêm field mới
        await _check_about_you_extras(page, birthdate=birthdate, log=log)

        # Submit
        await _click_submit_about_you(page, log=log)

        # Đợi callback URL hoặc navigate đến chatgpt.com
        deadline = time.monotonic() + timeout_seconds
        next_retry_at = time.monotonic() + 8.0
        submit_attempts = 1
        max_submit_attempts = 5
        passkey_skip_attempted = False
        dom_logged = False
        while time.monotonic() < deadline:
            # Fail-fast nếu response callback trả error
            if "error_status" in callback_holder and "url" not in callback_holder:
                raise BrowserPhaseError(
                    f"callback /api/auth/callback/openai failed: "
                    f"HTTP {callback_holder['error_status']}"
                )
            if "url" in callback_holder:
                # Sleep ngắn để cookie jar commit (response → cookie store ghi)
                # trước khi return cho caller poll cookies.
                await asyncio.sleep(0.8)
                log(
                    f"[browser] callback URL captured "
                    f"(HTTP {callback_holder.get('status', '?')})"
                )
                return callback_holder["url"]
            cur = page.url
            if "auth/error" in cur:
                raise BrowserPhaseError(f"error page: {cur}")
            # Nếu page đã navigate ra khỏi /about-you → chatgpt.com
            if "chatgpt.com" in cur:
                log("[browser] navigated to chatgpt.com (no explicit callback)")
                return callback_holder.get("url") or cur
            # Detect consent/modal buttons mới
            for accept_btn in (
                'button:has-text("Okay")',
                'button:has-text("I agree")',
                'button:has-text("Accept")',
                'button:has-text("Got it")',
                'button:has-text("Let")',
            ):
                try:
                    btn_el = page.locator(accept_btn).first
                    if await btn_el.is_visible(timeout=200):
                        await btn_el.click(timeout=2000)
                        log(f"[browser] clicked modal button: {accept_btn}")
                        break
                except Exception:
                    continue
            # Passkey enrollment — skip
            if "passkey" in cur.lower():
                if not passkey_skip_attempted:
                    passkey_skip_attempted = True
                    if await _skip_passkey(page, log=log):
                        await asyncio.sleep(1.0)
                        continue
                    log("[browser] passkey skip failed — waiting for natural navigation")
                await asyncio.sleep(1.0)
                continue
            if passkey_skip_attempted and "passkey" not in cur.lower():
                passkey_skip_attempted = False
            # Retry submit nếu vẫn stuck /about-you — mỗi 8s, tối đa max_submit_attempts
            if "about-you" in cur and time.monotonic() > next_retry_at:
                if submit_attempts < max_submit_attempts:
                    submit_attempts += 1
                    # Detect form validation errors trước khi retry
                    form_err = await _detect_about_you_form_error(page)
                    if form_err:
                        log(f"[browser] /about-you form error: {form_err}")
                        # Fatal error_code (user_already_exists, …) → dừng luôn,
                        # KHÔNG retry. Server đã commit kết quả, retry vô ích.
                        err_lower = form_err.lower()
                        for fatal_code in _ABOUT_YOU_FATAL_ERROR_CODES:
                            if fatal_code in err_lower:
                                if fatal_code == "user_already_exists":
                                    raise AccountAlreadyExistsError(
                                        f"/about-you: user_already_exists — "
                                        f"account đã tồn tại, bỏ"
                                    )
                                raise BrowserPhaseError(
                                    f"/about-you fatal error_code: {fatal_code}"
                                )
                    # Re-check extras (checkbox/TOS xuất hiện sau render)
                    await _check_about_you_extras(page, birthdate=birthdate, log=log)
                    # Thử submit lại với chiến thuật escalating
                    if submit_attempts <= 3:
                        await _click_submit_about_you(page, log=log)
                    else:
                        # Escalate: Enter key + JS dispatch
                        log(f"[browser] /about-you submit attempt {submit_attempts} — trying Enter + JS")
                        try:
                            await page.keyboard.press("Enter")
                        except Exception:
                            pass
                        await asyncio.sleep(1.0)
                        if "about-you" in page.url:
                            try:
                                await page.evaluate("""
                                    () => {
                                        const form = document.querySelector('form');
                                        if (form) {
                                            form.requestSubmit
                                                ? form.requestSubmit()
                                                : form.submit();
                                        }
                                    }
                                """)
                                log("[browser] JS form.requestSubmit() dispatched")
                            except Exception as exc:
                                log(f"[browser] JS submit failed: {exc}")
                    next_retry_at = time.monotonic() + 8.0
                elif not dom_logged:
                    # Hết retry — log DOM snapshot 1 lần để debug
                    dom_logged = True
                    await _log_about_you_dom(page, log=log)
            await asyncio.sleep(0.5)

        # Fallback: page.url nếu đã navigate qua callback hoặc chatgpt.com
        if "chatgpt.com" in page.url:
            return callback_holder.get("url") or page.url
        if "callback" in page.url and "code=" in page.url:
            return page.url

        raise BrowserPhaseError(f"timeout {timeout_seconds}s waiting callback URL. URL: {page.url}")
    finally:
        try:
            page.remove_listener("response", _on_resp)
        except Exception:
            pass


async def _dismiss_post_login_onboarding(page, *, log) -> None:
    """Đóng các modal onboarding / cookie banner trên chatgpt.com sau khi đăng ký xong."""
    if "chatgpt.com" not in (page.url or ""):
        return
    for selector in (
        'button:has-text("Okay, let\'s go")',
        'button:has-text("Get started")',
        'button:has-text("Start using ChatGPT")',
        'button:has-text("Maybe later")',
        'button:has-text("Skip")',
        'button:has-text("Reject non-essential")',
    ):
        try:
            btn = page.locator(selector).first
            if await btn.is_visible(timeout=250):
                await btn.click(timeout=1500)
                log(f"[browser] dismissed post-login onboarding: {selector}")
                await asyncio.sleep(0.2)
        except Exception:
            continue


async def _wait_chatgpt_session(ctx, page, *, timeout_seconds: float, log) -> None:
    """Đợi cookie session-token xuất hiện trên chatgpt.com.

    STRATEGY (thay đổi 2026-05):
      - Yêu cầu cứng: `__Secure-next-auth.session-token` (hoặc chunk .0).
        Đây là cookie DUY NHẤT mà Phase 2 (http_phase) cần.
      - BỎ điều kiện `_account` — cookie này chỉ được set khi browser
        navigate top-level tới chatgpt.com, KHÔNG phải lúc nào cũng tự xảy ra
        sau callback (callback OAuth chạy qua fetch background, page có thể
        vẫn ở auth.openai.com/about-you). Yêu cầu `_account` từng gây
        timeout 60s waiting session-token mặc dù callback đã OK.
      - FALLBACK: sau ~8s không thấy session-token → chủ động
        page.goto("https://chatgpt.com/") để force browser load top-level
        (server sẽ set _account + commit cookies). Chỉ goto 1 lần.
      - Sau khi có session-token → return ngay (Phase 2 self-contained).
    """
    deadline = time.monotonic() + timeout_seconds
    fallback_goto_at = time.monotonic() + 8.0
    fallback_done = False
    last_log_at = 0.0
    while time.monotonic() < deadline:
        cookies = await ctx.cookies("https://chatgpt.com/")
        names = {c["name"] for c in cookies}
        has_session = (
            "__Secure-next-auth.session-token" in names
            or "__Secure-next-auth.session-token.0" in names
        )
        if has_session:
            has_account = "_account" in names
            log(
                f"[browser] chatgpt session ready "
                f"({len(cookies)} cookies, _account={has_account})"
            )
            await asyncio.sleep(0.3)
            return

        # Fallback: force navigate top-level để server commit cookies
        if not fallback_done and time.monotonic() > fallback_goto_at:
            fallback_done = True
            log(
                f"[browser] session-token chưa có sau 8s "
                f"(URL={page.url.split('?')[0]}) — force goto chatgpt.com"
            )
            try:
                await page.goto(
                    "https://chatgpt.com/",
                    wait_until="domcontentloaded",
                    timeout=20_000,
                )
                log(f"[browser] goto chatgpt.com done (URL={page.url.split('?')[0]})")
            except Exception as exc:
                log(
                    f"[browser] goto chatgpt.com failed "
                    f"({type(exc).__name__}: {exc}) — tiếp tục poll cookies"
                )

        # Log progress mỗi 5s để debug (không spam)
        now = time.monotonic()
        if now - last_log_at > 5.0:
            last_log_at = now
            chatgpt_names = sorted(n for n in names if not n.startswith("__cf"))[:8]
            log(
                f"[browser] still waiting session-token "
                f"(URL={page.url.split('?')[0]}, "
                f"{len(cookies)} cookies, top: {chatgpt_names})"
            )

        await asyncio.sleep(0.5)
    raise BrowserPhaseError(f"timeout {timeout_seconds}s waiting session-token. URL: {page.url}")


async def _wait_oai_sc(ctx, *, timeout_seconds: float, log) -> None:
    """Đợi cookie oai-sc (Sentinel SDK fired)."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        cookies = await ctx.cookies("https://auth.openai.com/")
        if any(c["name"] == "oai-sc" for c in cookies):
            log("[browser] sentinel cookie oai-sc ready")
            return
        await asyncio.sleep(0.5)
    raise BrowserPhaseError(f"timeout {timeout_seconds}s waiting oai-sc")



def _extract_state_from_authorize(url: str) -> str | None:
    """Parse state query param từ authorize URL."""
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    return qs["state"][0] if "state" in qs and qs["state"] else None


async def _extract_state_from_url(page, *, log) -> str | None:
    """Lấy state từ navigation history."""
    try:
        entries = await page.evaluate(
            "() => performance.getEntriesByType('navigation').concat(performance.getEntriesByType('resource'))"
            ".map(e => e.name).filter(u => u.includes('state='))"
        )
        for entry in entries or []:
            parsed = urlparse(entry)
            qs = parse_qs(parsed.query)
            if "state" in qs and qs["state"][0]:
                return qs["state"][0]
    except Exception as exc:
        log(f"[browser] state extract failed: {exc}")
    return None


_PROXY_AUTH_RETRY_ATTEMPTS = 3
# Lỗi mạng thoáng qua ở lần mở chatgpt.com đầu tiên. Bước này chưa gửi gì lên OpenAI nên
# điều hướng lại là an toàn; các bước sau (register, OTP) không dùng danh sách này.
_FIRST_PAGE_RETRY_MARKERS = (
    "ERR_INVALID_AUTH_CREDENTIALS",  # Mimic + HTTP proxy có auth: lỗi khởi động lần đầu
    "ERR_CONNECTION_CLOSED",
    "ERR_CONNECTION_RESET",
    "ERR_EMPTY_RESPONSE",
)


async def _goto_first_page(page, url: str, *, log) -> None:
    """Điều hướng đầu tiên sau khi mở trình duyệt, thử lại lỗi mạng thoáng qua."""
    for attempt in range(1, _PROXY_AUTH_RETRY_ATTEMPTS + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded")
            return
        except Exception as exc:
            marker = next((m for m in _FIRST_PAGE_RETRY_MARKERS if m in str(exc)), None)
            if marker is None or attempt == _PROXY_AUTH_RETRY_ATTEMPTS:
                raise
            log(
                f"[browser] lần mở đầu bị {marker}, điều hướng lại "
                f"{attempt}/{_PROXY_AUTH_RETRY_ATTEMPTS - 1}"
            )
            await asyncio.sleep(2.0)


async def _drive_signup_in_context(
    *,
    ctx,
    request: SignupRequest,
    mail_provider: MailProvider,
    otp_started_at: datetime,
    device_id: str,
    logging_id: str,
    log,
    on_checkpoint,
    mark_otp_started,
    enroll_2fa_inline,
    fetch_session_inline,
    check_coupons_inline=None,
) -> tuple[str, float, str, list[dict[str, Any]]]:
    """Drive the shared signup sequence inside an already-open context."""
    callback_holder: dict[str, str] = {}

    def _capture_callback(req) -> None:
        url = req.url
        if "chatgpt.com/api/auth/callback/openai" in url and "code=" in url:
            callback_holder.setdefault("url", url)

    ctx.on("request", _capture_callback)
    try:
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await _goto_first_page(page, "https://chatgpt.com/", log=log)
        log("[browser] chatgpt.com loaded")
        authorize_url = await _bootstrap_oauth_url(
            page,
            email=request.email,
            device_id=device_id,
            logging_id=logging_id,
            log=log,
        )
        # Keep the bootstrap tab isolated; Camoufox can detach its frame when
        # a cross-origin OAuth redirect replaces the original document.
        page = await _navigate_authorize(ctx, authorize_url, log=log)
        await asyncio.sleep(0.8)

        mark_otp_started()
        callback_url, otp_seconds = await _drive_signup_flow(
            ctx=ctx,
            page=page,
            request=request,
            mail_provider=mail_provider,
            callback_holder=callback_holder,
            otp_started_at=otp_started_at,
            log=log,
            overall_timeout=request.otp_timeout_seconds + _PRE_OTP_MARGIN_SECONDS,
            on_checkpoint=on_checkpoint,
        )
        state = (
            _extract_state_from_authorize(authorize_url)
            or await _extract_state_from_url(page, log=log)
        )
        cookies = await ctx.cookies()
        await _dismiss_post_login_onboarding(page, log=log)
        await fetch_session_inline(page)
        if check_coupons_inline is not None:
            await check_coupons_inline(page, cookies)
        await enroll_2fa_inline(page)
        return callback_url, otp_seconds, state or "", cookies
    finally:
        try:
            ctx.remove_listener("request", _capture_callback)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────────────

def _browser_proxy_kwargs(request: SignupRequest, settings: Settings, log) -> dict[str, Any]:
    """Proxy kwargs cho Camoufox/Chromium; multilogin để Multilogin tự áp dụng proxy.

    Với reg_mode='multilogin' proxy được ``multilogin_integration`` validate
    (``parse_custom_proxy``) và gán vào Mimic profile, nên không parse kiểu
    Playwright (sẽ từ chối SOCKS5 có xác thực) và không cần GeoIP cache.
    """
    if request.reg_mode == "multilogin" or not request.proxy:
        return {}
    kwargs: dict[str, Any] = {"proxy": _parse_proxy(request.proxy)}
    _ensure_geoip_cache(settings.runtime_dir, log=log)
    return kwargs


async def run_browser_phase(
    *,
    request: SignupRequest,
    settings: Settings,
    mail_provider: MailProvider,
    otp_started_at: datetime,
    log,
    on_checkpoint=None,
    multilogin_config: MultiloginConfig | None = None,
) -> tuple[BrowserHandoff, float]:
    """Phase 1: browser signup with password confirmed before OTP.

    on_checkpoint: callback(stage:str) — gọi khi đã lấy được OTP để watchdog
        bên ngoài gia hạn deadline (tránh kill job ngay sau khi có OTP).
    multilogin_config: bắt buộc khi reg_mode='multilogin' (hydrate từ Settings
        Store ở lớp gọi); không được đưa token vào SignupRequest.

    Returns: (handoff, otp_seconds).
    """
    # Fail-fast: không tạo profile/dir khi thiếu cấu hình Multilogin.
    if request.reg_mode == "multilogin" and multilogin_config is None:
        raise BrowserPhaseError("Multilogin chưa được cấu hình (thiếu multilogin_config)")

    if request.tls_insecure:
        from config import warn_insecure_tls
        warn_insecure_tls("browser_phase")
        log("[security] TLS verification DISABLED — debug mode")

    engine = settings.browser_engine or "chrome"
    job_id = f"hybrid_{uuid.uuid4().hex[:10]}"

    # Profile cục bộ chỉ cho Camoufox/Chromium; Multilogin tự quản profile (Quick Profile).
    profile_dir: Path | None = None
    template_dir: Path | None = None
    if request.reg_mode != "multilogin":
        if engine == "camoufox":
            profile_dir = settings.profiles_dir / f"camoufox_{job_id}"
            template_dir = settings.browser_camoufox_profile_dir
        else:
            profile_dir = settings.profile_dir_for(job_id)
            template_dir = settings.browser_profile_template_dir
        ensure_runtime_dirs(settings, extra=(profile_dir,))
        prepare_profile_dir(
            profile_dir=profile_dir,
            template_dir=template_dir,
            use_template=request.profile_template,
        )
    else:
        ensure_runtime_dirs(settings)

    # HAR capture
    har_kwargs: dict[str, Any] = {}
    if request.har_capture:
        har_dir = settings.runtime_dir / "har_hybrid"
        har_dir.mkdir(parents=True, exist_ok=True)
        har_path = har_dir / f"hybrid-{datetime.now():%Y%m%d-%H%M%S}-{job_id}.har"
        har_kwargs["record_har_path"] = str(har_path)
        har_kwargs["record_har_content"] = "embed"
        har_kwargs["record_har_mode"] = "full"
        log(f"[browser] HAR capture → {har_path}")

    device_id = str(uuid.uuid4())
    logging_id = str(uuid.uuid4())
    log(f"[browser] device_id={device_id} logging_id={logging_id}")

    w, h = settings.browser_viewport_width, settings.browser_viewport_height
    viewport = {"width": w, "height": h}

    proxy_kwargs = _browser_proxy_kwargs(request, settings, log)

    state_param: str | None = None
    handoff_cookies: list[dict[str, Any]] = []
    authorize_url: str | None = None
    otp_seconds = 0.0
    callback_url: str | None = None

    # Kết quả enroll 2FA inline (page còn sống — CF-clean). Runner ghi vào đây
    # sau khi login OK, trước khi đóng browser. NEVER raise để không phá flow
    # (account đã create — phải trả cookies cho fallback Phase 2).
    mfa_holder: dict[str, Any] = {}
    session_holder: dict[str, Any] = {}
    coupon_holder: dict[str, Any] = {}

    async def _fetch_session_inline(page) -> None:
        """Lấy access_token trong page (CF-clean, đúng IP proxy). Không raise; lỗi -> Phase 2 curl_cffi."""
        from mfa_phase import fetch_auth_session_in_page
        try:
            data = await fetch_auth_session_in_page(page, log=log)
        except Exception as exc:
            log(f"[browser] access_token trong page lỗi bất ngờ (fallback Phase 2): {type(exc).__name__}: {exc}")
            return
        if data:
            session_holder.update(data)
            log("[browser] access_token lấy trong page OK")
        else:
            log("[browser] không lấy được access_token trong page (fallback Phase 2)")

    async def _check_coupons_inline(page, cookies: list[dict[str, Any]]) -> None:
        """Kiểm tra coupon (Plus + Team 1M Free) NGAY TRƯỚC KHI activate 2FA (token chưa bị revoke, đúng IP browser)."""
        tok = session_holder.get("access_token")
        if not tok:
            return
        try:
            from coupon_check import check_account_coupons
            log("[coupon] checking eligible coupons & payment methods (Plus + Team 1M Free)...")
            c_info = await check_account_coupons(
                str(tok),
                cookies=cookies,
                proxy=request.proxy,
                page=page,
                timeout=20.0,
                log=log,
            )
            if isinstance(c_info, dict):
                coupon_holder["coupon_info"] = c_info
        except Exception as exc:
            log(f"[coupon] inline check warning (sẽ fallback Phase 2): {exc}")

    async def _enroll_2fa_inline(page) -> None:
        """Enroll 2FA bằng page đang login. Ghi kết quả vào mfa_holder, không raise."""
        if not getattr(request, "mfa_inline", False):
            return
        from mfa_phase import MfaError, enable_2fa_in_page
        try:
            mfa_holder["two_factor"] = await enable_2fa_in_page(page, log=log)
            log("[browser] 2FA enrolled inline OK (CF-clean)")
        except MfaError as exc:
            partial = getattr(exc, "partial_state", None)
            if partial and partial.get("secret"):
                mfa_holder["two_factor_partial"] = partial
                log(f"[browser] 2FA inline: enroll OK nhưng activate fail → partial saved: {exc}")
            else:
                log(f"[browser] 2FA inline fail (fallback Phase 2): {exc}")
        except Exception as exc:
            log(f"[browser] 2FA inline lỗi bất ngờ (fallback Phase 2): {exc}")

    # Track xem có đã chạm mốc OTP poll chưa. Sau mốc này, KHÔNG retry kể cả
    # khi driver chết — vì OTP đã được gửi, retry sẽ gây gửi OTP lần 2 và
    # consume mã không cần thiết.
    flow_progress = {"otp_started": False}

    def _mark_otp_started() -> None:
        flow_progress["otp_started"] = True

    # ─── Inner runners (mỗi runner là 1 lần launch + drive flow) ───
    async def _run_camoufox_once() -> tuple[str, float, str, list[dict[str, Any]]]:
        from _camoufox_compat import build_camoufox_stealth_kwargs, ensure_camoufox_compat
        from camoufox.async_api import AsyncCamoufox

        ensure_camoufox_compat()

        extra_config: dict = {"fonts:spacing_seed": 0} if request.off_font else {}
        stealth_kwargs = build_camoufox_stealth_kwargs(
            headless=request.headless,
            random_screen=settings.browser_random_screen,
            viewport_width=w,
            viewport_height=h,
            has_proxy=bool(request.proxy),
        )
        if request.off_font:
            stealth_kwargs["i_know_what_im_doing"] = True

        cf = AsyncCamoufox(
            headless=request.headless,
            persistent_context=True,
            user_data_dir=str(profile_dir),
            os=list(_CAMOUFOX_OS),
            ignore_https_errors=request.tls_insecure,
            geoip=bool(request.proxy),
            config=extra_config,
            **stealth_kwargs,
            **proxy_kwargs,
            **har_kwargs,
        )
        ctx = await cf.__aenter__()

        page = None
        try:
            page = ctx.pages[0] if ctx.pages else None
            return await _drive_signup_in_context(
                ctx=ctx,
                request=request,
                mail_provider=mail_provider,
                otp_started_at=otp_started_at,
                device_id=device_id,
                logging_id=logging_id,
                log=log,
                on_checkpoint=on_checkpoint,
                mark_otp_started=_mark_otp_started,
                enroll_2fa_inline=_enroll_2fa_inline,
                fetch_session_inline=_fetch_session_inline,
                check_coupons_inline=_check_coupons_inline,
            )
        except BaseException as exc:
            # Plan D: log health snapshot trước khi propagate để debug được
            # lý do page/ctx/browser chết.
            try:
                health = _browser_health(ctx, page) if page is not None else "page=NEVER_CREATED"
            except Exception as health_exc:
                health = f"health-snapshot-failed: {type(health_exc).__name__}: {health_exc}"
            log(
                f"[browser] camoufox runner exception: "
                f"{type(exc).__name__}: {exc} ({health})"
            )
            raise
        finally:
            if request.keep_browser_open and not request.headless:
                log("[browser] debug: giữ browser mở — cancel job để đóng")
            else:
                try:
                    await cf.__aexit__(None, None, None)
                except Exception:
                    pass

    async def _run_chromium_once() -> tuple[str, float, str, list[dict[str, Any]]]:
        from playwright.async_api import async_playwright

        playwright = await async_playwright().start()
        ctx = None
        page = None
        try:
            channel = settings.browser_channel or None
            ctx = await playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=request.headless,
                channel=channel,
                viewport=viewport,
                locale="en-US",
                ignore_https_errors=request.tls_insecure,
                **proxy_kwargs,
                **har_kwargs,
            )

            page = ctx.pages[0] if ctx.pages else None
            result = await _drive_signup_in_context(
                ctx=ctx,
                request=request,
                mail_provider=mail_provider,
                otp_started_at=otp_started_at,
                device_id=device_id,
                logging_id=logging_id,
                log=log,
                on_checkpoint=on_checkpoint,
                mark_otp_started=_mark_otp_started,
                enroll_2fa_inline=_enroll_2fa_inline,
                fetch_session_inline=_fetch_session_inline,
                check_coupons_inline=_check_coupons_inline,
            )
            if not (request.keep_browser_open and not request.headless):
                await ctx.close()
            return result
        except BaseException as exc:
            # Plan D: log health snapshot trước khi propagate.
            try:
                if ctx is None:
                    health = "ctx=NEVER_CREATED"
                elif page is None:
                    health = "page=NEVER_CREATED"
                else:
                    health = _browser_health(ctx, page)
            except Exception as health_exc:
                health = f"health-snapshot-failed: {type(health_exc).__name__}: {health_exc}"
            log(
                f"[browser] chromium runner exception: "
                f"{type(exc).__name__}: {exc} ({health})"
            )
            raise
        finally:
            if request.keep_browser_open and not request.headless:
                log("[browser] debug: giữ browser mở — cancel job để đóng")
            else:
                await playwright.stop()

    async def _run_multilogin_once() -> tuple[str, float, str, list[dict[str, Any]]]:
        # multilogin_config đã được kiểm tra non-None ở đầu run_browser_phase.
        ctx = None
        page = None
        try:
            async with open_multilogin_signup_context(
                config=multilogin_config,
                proxy=request.proxy,
                viewport=(w, h),
                log=log,
            ) as (ctx, profile_id):
                log(f"[Multilogin] quick profile started: {profile_id}")
                page = ctx.pages[0] if ctx.pages else None
                return await _drive_signup_in_context(
                    ctx=ctx,
                    request=request,
                    mail_provider=mail_provider,
                    otp_started_at=otp_started_at,
                    device_id=device_id,
                    logging_id=logging_id,
                    log=log,
                    on_checkpoint=on_checkpoint,
                    mark_otp_started=_mark_otp_started,
                    enroll_2fa_inline=_enroll_2fa_inline,
                    fetch_session_inline=_fetch_session_inline,
                    check_coupons_inline=_check_coupons_inline,
                )
        except BaseException as exc:
            try:
                if ctx is None:
                    health = "ctx=NEVER_CONNECTED"
                elif page is None:
                    health = "page=NEVER_CREATED"
                else:
                    health = _browser_health(ctx, page)
            except Exception as health_exc:
                health = f"health-snapshot-failed: {type(health_exc).__name__}: {health_exc}"
            where = ""
            if isinstance(exc, asyncio.CancelledError) and exc.__traceback__ is not None:
                # CancelledError không có message: ghi chỗ nó nổ ra để biết ai hủy task.
                frames = traceback.extract_tb(exc.__traceback__)
                where = " @ " + " > ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-3:])
            log(f"[browser] Multilogin runner exception: {type(exc).__name__}: {exc} ({health}){where}")
            if isinstance(exc, MultiloginIntegrationError):
                raise BrowserPhaseError(f"Multilogin [{exc.code}]: {exc}") from exc
            raise

    if request.reg_mode == "multilogin":
        runner = _run_multilogin_once
        launch_attempts = 1
    else:
        runner = _run_camoufox_once if engine == "camoufox" else _run_chromium_once
        launch_attempts = _LAUNCH_RETRY_MAX

    # Vòng retry: chỉ retry khi bắt được lỗi driver-pipe-dead VÀ flow chưa
    # tới mốc OTP send. Sau OTP send, lỗi driver vẫn fail-fast để tránh
    # spam mã OTP cho user.
    last_exc: BaseException | None = None
    success = False
    # B11 fix: try/finally đảm bảo profile_dir được dọn trên mọi exit path
    # (BrowserPhaseError raise giữa loop, CancelledError, KeyboardInterrupt).
    # Trừ debug mode keep_browser_open + headed (giữ profile để soi).
    try:
        for attempt in range(1, launch_attempts + 1):
            flow_progress["otp_started"] = False
            try:
                callback_url, otp_seconds, state_param, handoff_cookies = await runner()
                success = True
                last_exc = None
                break
            except BrowserPhaseError:
                raise
            except Exception as exc:
                last_exc = exc
                retryable = (
                    _is_driver_dead_error(exc)
                    or _is_network_error(exc)
                    or _is_navigation_abort_error(exc)
                    or _is_navigation_timeout(exc)
                )
                if not retryable:
                    raise BrowserPhaseError(
                        f"browser launch/driver error: {type(exc).__name__}: {exc}"
                    ) from exc
                if flow_progress["otp_started"]:
                    log(
                        f"[browser] lỗi sau khi đã trigger OTP — "
                        f"không retry để tránh gửi OTP lần 2: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    raise BrowserPhaseError(
                        f"lỗi giữa flow (OTP đã gửi, không retry): {exc}"
                    ) from exc
                err_kind = (
                    "network/proxy" if _is_network_error(exc)
                    else "navigation abort" if _is_navigation_abort_error(exc)
                    else "navigation timeout" if _is_navigation_timeout(exc)
                    else "driver pipe"
                )
                log(
                    f"[browser] {err_kind} error "
                        f"(attempt {attempt}/{launch_attempts}): "
                    f"{type(exc).__name__}: {exc}"
                )
                if attempt >= launch_attempts:
                    break
                if profile_dir is not None:
                    shutil.rmtree(profile_dir, ignore_errors=True)
                    prepare_profile_dir(
                        profile_dir=profile_dir,
                        template_dir=template_dir,
                        use_template=request.profile_template,
                    )
                await asyncio.sleep(_LAUNCH_RETRY_BACKOFF)
    finally:
        if profile_dir is not None and not (request.keep_browser_open and not request.headless):
            shutil.rmtree(profile_dir, ignore_errors=True)

    if not success:
        if last_exc is not None and (
            _is_driver_dead_error(last_exc)
            or _is_network_error(last_exc)
            or _is_navigation_abort_error(last_exc)
            or _is_navigation_timeout(last_exc)
        ):
            raise BrowserPhaseError(
                f"retryable error sau {launch_attempts} lần thử: {last_exc}"
            ) from last_exc
        # Defensive: không bao giờ xảy ra (đã raise trong loop)
        raise BrowserPhaseError("browser launch failed without specific error")

    if not state_param:
        raise BrowserPhaseError("không lấy được oauth state từ navigation history")

    # Sanity check required cookies
    auth_cookies = {c["name"] for c in handoff_cookies if "openai.com" in (c.get("domain") or "")}
    missing = [c for c in _REQUIRED_AUTH_COOKIES if c not in auth_cookies]
    if missing:
        raise BrowserPhaseError(f"thiếu cookies: {missing}. có: {sorted(auth_cookies)}")

    log(f"[browser] handoff: {len(handoff_cookies)} cookies, state={state_param[:20]}...")
    return (
        BrowserHandoff(
            cookies=handoff_cookies,
            state_param=state_param,
            device_id=device_id,
            auth_session_logging_id=logging_id,
            callback_url=callback_url,
            access_token=session_holder.get("access_token"),
            user_id=session_holder.get("user_id"),
            two_factor=mfa_holder.get("two_factor"),
            two_factor_partial=mfa_holder.get("two_factor_partial"),
            coupon_info=coupon_holder.get("coupon_info"),
        ),
        otp_seconds,
    )
