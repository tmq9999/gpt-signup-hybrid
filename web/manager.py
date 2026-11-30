"""Job manager: queue + concurrency control + broadcast events."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal

from config import load_settings, proxy_env_defaults, runtime_session_dir
from mail_providers import OutlookCombo, OutlookComboError
from gmail94_integration import Gmail94Gateway, Gmail94MailProvider, Gmail94Purchase
from multilogin_integration import load_multilogin_config
from mfa_phase import MfaError, enable_2fa
from models import SignupRequest, SignupResult
from signup import (
    run_signup,
    await_with_extendable_deadline,
    make_otp_grace_checkpoint,
    SIGNUP_BASE_TIMEOUT_FLOOR,
    SIGNUP_POST_OTP_GRACE,
)
from _browser_retry import NETWORK_ERROR_MARKERS
from .mail_modes import MailModeParseError, ParsedLine, get_spec
from .proxy_health import _acquire_kwargs, _load_proxy_knobs, acquire_live_proxy
from .proxy_format import has_template
from .proxy_pool import get_proxy_pool

if TYPE_CHECKING:
    from db.repositories import ComboRepository, JobRepository, SessionResultRepository, SettingsRepository
    from .sse_mux import SseMux

_log = logging.getLogger(__name__)

# ── Unified SSE Mux hook (set by server.py at startup to avoid circular import) ──
_sse_mux: "SseMux | None" = None


def set_sse_mux(mux: "SseMux") -> None:
    """Inject the SseMux singleton from server.py (avoids circular import)."""
    global _sse_mux
    _sse_mux = mux


_NO_RETRY_ERROR_KEYS = (
    "OutlookComboError",
    "AccountAlreadyExistsError",
    "invalid_auth_step",
    "user_already_exists",
    "invalid_grant",
    "service abuse",
    "AADSTS70000",
    "AADSTS50173",
    "AADSTS70008",
    "AADSTS50034",
    "AADSTS50057",
    "combo dead",
    "xác minh SĐT (/add-phone)",
    "không có hộp thư tự động",
)


def _is_fatal_error(error: str | None) -> bool:
    if not error:
        return False
    error_lower = error.lower()
    return any(k.lower() in error_lower for k in _NO_RETRY_ERROR_KEYS)


# ── Aggregated log helpers ────────────────────────────────────────────


def _append_account_log(
    *, session_dir: Path, email: str, password: str, totp_secret: str,
) -> None:
    """Append 1 dòng email|password|totp_secret vào accounts.txt tổng hợp."""
    log_path = session_dir / "accounts.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    line = f"{email}|{password}|{totp_secret}\n"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(line)


def _append_link_log(*, session_dir: Path, payment_link: str) -> None:
    """Append payment_link vào links.txt."""
    log_path = session_dir / "links.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(f"{payment_link}\n")


# _safe_email_slug gom về session_store (DRY). UPI token artifacts giờ lưu qua
# Session_Store (session_cache per-instance) thay cho runtime/upi_tokens global
# (vốn collision giữa các instance) — xem _run_job + session_provider.
from session_store import safe_email_slug as _safe_email_slug  # noqa: E402,F401


# ── Load .env riêng của gpt_signup_hybrid ─────────────────────────────
def _load_hybrid_env() -> dict[str, str]:
    """Đọc gpt_signup_hybrid/.env (cùng thư mục package root)."""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip().strip("'\"")
    return values


_HYBRID_ENV = _load_hybrid_env()


def _env(key: str, default: str) -> str:
    """Ưu tiên: os.environ > .env file > default."""
    return os.environ.get(key) or _HYBRID_ENV.get(key) or default


# Parsed constants
_MAX_CONCURRENT = min(max(int(_env("HYBRID_MAX_CONCURRENT", "2")), 1), 10)
_DEFAULT_JOB_TIMEOUT = min(max(float(_env("HYBRID_JOB_TIMEOUT", "240")), 30), 600)
_DEFAULT_PROXY = _env("HYBRID_OUTLOOK_PROXY", "") or None

# Mail modes dùng Outlook combo 4 phần (email|password|refresh_token|client_id) →
# tracked qua outlook_combos table. Cả "outlook" (cascade Microsoft+DongVanFB) và
# "dongvanfb" (direct DongVanFB) đều cần mark_success/mark_failure.
_OUTLOOK_COMBO_MODES = frozenset({"outlook", "dongvanfb"})


class ProxyUnavailableError(RuntimeError):
    """Pool proxy có cấu hình nhưng không còn proxy dùng được; job không được chạy direct."""


def _mask_proxy(proxy: str | None) -> str:
    """Mask user:pass trong proxy URL cho log — delegate canonical (DRY).

    Canonical ``proxy_format.mask_proxy`` mask cả shape không scheme (``u:p@h:1``)
    lẫn SID-username, chặt hơn impl cũ (không regression cho URL có scheme).
    """
    from .proxy_format import mask_proxy
    return mask_proxy(proxy)


def _is_proxy_network_error(exc_or_msg) -> bool:
    """True nếu lỗi là network/proxy → đáng để mark proxy chết.

    Nhận exception hoặc string message. Dùng cho proxy pool rotation: khi 1 job
    fail vì proxy không kết nối được, loại proxy đó khỏi vòng xoay để job sau
    không dính lại.
    """
    if exc_or_msg is None:
        return False
    msg = str(exc_or_msg)
    if not msg:
        return False
    return any(marker in msg for marker in NETWORK_ERROR_MARKERS)


# Proxy knob cache — set ở apply_settings (startup + on-change). Load 1 lần,
# tránh đọc .env per acquire-retry. None = chưa hydrate → fallback defaults.
_PROXY_KNOBS_CACHE: dict | None = None


def _hydrate_proxy_knobs_from_settings(settings: dict) -> None:
    """Cache 6 proxy knob từ Settings store (UI) + .env defaults. Idempotent."""
    global _PROXY_KNOBS_CACHE  # noqa: PLW0603
    _PROXY_KNOBS_CACHE = _load_proxy_knobs(settings, env_defaults=proxy_env_defaults())


def _current_proxy_knobs() -> dict:
    """Knob hiện hành cho 1 job.

    Đọc TƯƠI từ Settings store mỗi lần gọi (1 lần/job — caller cache trên
    ``job._proxy_knobs``, retry reuse nên không đọc DB per-retry).
    Store không sẵn → fallback cache (apply_settings) → default + .env.
    """
    try:
        from db import get_engine, get_settings_repo
        store = get_settings_repo(get_engine()).list()
        return _load_proxy_knobs(store, env_defaults=proxy_env_defaults())
    except Exception:  # noqa: BLE001 — DB chưa mở / lỗi → fallback
        if _PROXY_KNOBS_CACHE is not None:
            return _PROXY_KNOBS_CACHE
        return _load_proxy_knobs({}, env_defaults=proxy_env_defaults())


async def _resolve_job_proxy(log=None, *, knobs: dict | None = None) -> tuple[str | None, str | None]:
    """Resolve proxy cho 1 job — gate theo ``pool.rotation_mode``.

    - ``probe`` → ``acquire_live_proxy`` (health-check + SID-rotate). Url cho
      replay cùng IP, raw line cho mark_dead key.
    - ``round_robin`` / ``random`` → ``pool.pick()`` straight, materialize
      ``{SID}`` placeholder hoặc gọi API KiotProxy nếu là ``kiotproxy://<KEY>``.
      Format rác → mark_dead + return None.

    Pool rỗng / toàn-dead / cạn max_tries → ``(None, None)`` (caller → direct).
    """
    from .kiotproxy import KiotProxyError, get_kiotproxy_rotator, is_kiotproxy_line
    from .proxy_format import materialize_proxy

    pool = get_proxy_pool()
    if pool.mode == "probe":
        knobs = knobs or _current_proxy_knobs()
        return await acquire_live_proxy(pool, log=log, **_acquire_kwargs(knobs))

    # round_robin / random — pick straight, với KiotProxy resolve async.
    max_picks = max(1, len(pool.live_entries()))
    for _ in range(max_picks):
        line = pool.pick()
        if not line:
            return (None, None)
        if is_kiotproxy_line(line):
            try:
                url = await get_kiotproxy_rotator().resolve_key_async(line, log=log)
                return (url, line)
            except KiotProxyError as exc:
                if log:
                    log(f"[kiotproxy] {exc} — thử key/proxy kế tiếp")
                continue
        try:
            url = materialize_proxy(line)
        except ValueError:
            if log:
                log(f"[proxy] bad format {_mask_proxy(line)} — drop line")
            pool.mark_dead(line)
            return (None, None)
        return (url, line)
    return (None, None)


async def run_with_proxy_rotation(
    func,
    *,
    log=None,
    max_attempts: int | None = None,
):
    """Chạy ``func(proxy)`` với proxy xoay từ pool, tự loại proxy chết.

    Dùng cho các luồng HTTP API one-shot (không phải job worker) cần proxy —
    vd endpoint extension GoPay snap-token. Khác với JobManager worker đã có
    ``_begin_job_proxy`` / ``_note_proxy_failure``, helper này gom logic đó lại
    cho caller ngoài worker.

    Cơ chế:
      - Pool rỗng/không active → gọi ``func(None)`` đúng 1 lần (direct).
      - Pool active → pick proxy live, gọi ``func(proxy)``. Nếu raise lỗi
        network/proxy (``_is_proxy_network_error``) → mark-dead proxy đó rồi thử
        proxy live kế tiếp. Lỗi KHÔNG phải network (vd Stripe decline) → raise
        ngay, không retry (fail-fast, không che lỗi nghiệp vụ).
      - Hết proxy live mà vẫn lỗi network → raise lỗi cuối cùng.

    Args:
        func: async callable nhận 1 tham số ``proxy: str | None``.
        log: optional callable(str) để log proxy đang dùng (đã mask).
        max_attempts: giới hạn số proxy thử (default = số proxy live trong pool).

    Returns:
        Giá trị trả về của ``func`` ở lần thành công đầu tiên.
    """
    from .proxy_format import materialize_proxy

    pool = get_proxy_pool()
    if not pool.is_active():
        return await func(None)

    attempts = max_attempts if max_attempts is not None else max(1, len(pool.live_entries()))
    last_exc: Exception | None = None

    for _ in range(attempts):
        proxy = pool.pick()  # raw line/template
        if proxy is None:
            break  # hết proxy live
        # Pool lưu raw line → materialize concrete URL trước khi feed curl_cffi (F-C).
        try:
            url = materialize_proxy(proxy)
        except ValueError:
            if log:
                log(f"[proxy] bad format {_mask_proxy(proxy)} — loại khỏi pool")
            pool.mark_dead(proxy)  # mark_dead key = raw line
            continue
        if log:
            log(f"[proxy] dùng {_mask_proxy(url)}")
        try:
            return await func(url)
        except Exception as exc:  # noqa: BLE001
            if not _is_proxy_network_error(exc):
                # Lỗi nghiệp vụ (Stripe decline, session expired...) → không retry.
                raise
            last_exc = exc
            if pool.mark_dead(proxy) and log:  # mark_dead key = raw line
                log(f"[proxy] {_mask_proxy(proxy)} lỗi network — loại khỏi pool")

    if last_exc is not None:
        raise last_exc
    # Hết proxy live ngay từ đầu (pick trả None) → chạy direct fail-fast.
    return await func(None)


def _hydrate_proxy_pool_from_settings(settings: dict) -> None:
    """Cấu hình ProxyPool + KiotProxyRotator singleton từ settings dict (gọi 1 lần lúc startup).

    Idempotent — các manager đều gọi nhưng configure() ghi đè cùng giá trị.
    """
    proxies = settings.get("proxy.pool") if "proxy.pool" in settings else None
    mode = settings.get("proxy.rotation_mode") if "proxy.rotation_mode" in settings else None
    if proxies is not None or mode is not None:
        get_proxy_pool().configure(proxies, mode=mode)
    if any(k.startswith("kiotproxy.") for k in settings):
        from .kiotproxy import get_kiotproxy_rotator

        get_kiotproxy_rotator().configure(
            enabled=settings.get("kiotproxy.enabled"),
            keys=settings.get("kiotproxy.keys"),
            region=settings.get("kiotproxy.region"),
            protocol=settings.get("kiotproxy.protocol"),
            auth_mode=settings.get("kiotproxy.auth_mode"),
            rotation_policy=settings.get("kiotproxy.rotation_policy"),
            sync_pool=True,
        )
    # Cache 7 proxy health/acquire knob (UI store > .env > default) — load 1 lần.
    _hydrate_proxy_knobs_from_settings(settings)


def _seed_proxy_pool_from_env() -> None:
    """Seed pool với env ``HYBRID_OUTLOOK_PROXY`` (backward-compat).

    Chỉ seed khi pool đang rỗng. Settings Store (``proxy.pool``) sẽ ghi đè khi
    ``apply_settings`` chạy lúc startup nếu DB đã có cấu hình.
    """
    if _DEFAULT_PROXY and get_proxy_pool().size == 0:
        get_proxy_pool().configure([_DEFAULT_PROXY])


_seed_proxy_pool_from_env()




def _make_on_enroll_callback(
    session_repo: "SessionResultRepository | None",
    *,
    email: str,
    log,
):
    """Tạo callback persist mfa_pending vào DB sau khi enroll OK.

    Best-effort: callback raise → log warning, NHƯNG vẫn tiếp tục activate.
    `enable_2fa` đã wrap callback trong try/except.

    Trả về None nếu session_repo không khả dụng — caller pass None vào
    `enable_2fa` thay vì pass callback no-op.
    """
    if session_repo is None:
        return None

    async def _on_enroll(state: dict) -> None:
        # set_mfa_pending là sync DB write — chạy trong thread pool để không
        # block event loop trên SQLite I/O.
        await asyncio.to_thread(session_repo.set_mfa_pending, email, state)
        log(
            f"[mfa] pending enrollment persisted "
            f"factor_id={(state.get('factor_id') or '')[:20]} secret_len={len(state.get('secret') or '')}"
        )

    return _on_enroll


def _persist_partial_state_sync(
    session_repo: "SessionResultRepository | None",
    *,
    email: str,
    partial_state: dict | None,
    log,
) -> None:
    """Persist partial_state từ MfaError vào mfa_pending (sync, dùng trong except).

    Best-effort: lỗi DB → log warning. Mục đích chỉ để tránh mất secret khi
    activate fail (on_enroll có thể đã chạy rồi nhưng chạy lại cũng idempotent).
    """
    if session_repo is None or not partial_state or not partial_state.get("secret"):
        return
    try:
        session_repo.set_mfa_pending(email, {
            "secret": partial_state["secret"],
            "factor_id": partial_state.get("factor_id"),
            "session_id": partial_state.get("session_id"),
            "status": "enrolled",
        })
        log(
            f"[mfa] partial_state persisted (activate fail recovery) "
            f"secret_len={len(partial_state['secret'])}"
        )
    except Exception as exc:
        _log.warning("persist partial mfa state for %s failed: %s", email, exc)


_CAMPAIGN_PCT_OFF_RE = re.compile(r"(?:^|[-_])(\d{1,2})[-_]pct[-_]off(?:$|[-_])", re.I)


def _normalize_coupon_badges_from_info(
    badges: list[str],
    coupon_info: dict[str, Any] | None,
) -> list[str]:
    """Chuẩn hóa badge đã lưu từ bản cũ nếu campaign thực tế là giảm X% (vd plus-1-month-50-pct-off)."""
    if not badges or not isinstance(coupon_info, dict):
        return badges
    cid = str(coupon_info.get("campaign_id") or "").strip()
    m = _CAMPAIGN_PCT_OFF_RE.search(cid)
    if not m:
        return badges
    pct = int(m.group(1))
    if not (0 < pct < 100):
        return badges
    discount_badge = f"plus_{pct}_off"
    out: list[str] = []
    for b in badges:
        if b in ("trial_0d", "momo_trial"):
            if discount_badge not in out:
                out.append(discount_badge)
        elif b not in out:
            out.append(b)
    return out


JobStatus = str  # queued | running | success | error | cancelled


@dataclass
class Job:
    id: str
    email: str
    combo: str  # raw combo line
    mail_mode: str = "outlook"
    mail_order_id: str | None = None
    mail_service: str | None = None
    reg_mode: str = "browser"  # "pure_request" or "browser"
    status: JobStatus = "queued"
    log_lines: list[str] = field(default_factory=list)
    error: str | None = None
    # Output sau khi success
    password: str | None = None
    secret: str | None = None
    first_code: str | None = None
    user_id: str | None = None
    session_path: str | None = None
    # Post-reg optional results
    session_data: dict[str, Any] | None = None  # post-reg session JSON
    payment_link: str | None = None  # post-reg payment URL
    region: str | None = None  # region để fetch payment link (snapshot tại lúc add_jobs)
    coupon_badges: list[str] = field(default_factory=list)
    coupon_info: dict[str, Any] | None = None
    retry_count: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def _resolved_coupon_badges(self) -> list[str]:
        ci = self._resolved_coupon_info()
        if self.coupon_badges:
            return _normalize_coupon_badges_from_info(list(self.coupon_badges), ci)
        if isinstance(ci, dict) and isinstance(ci.get("badges"), list):
            raw = [str(b) for b in ci["badges"] if str(b).strip()]
            return _normalize_coupon_badges_from_info(raw, ci)
        return []

    def _resolved_coupon_info(self) -> dict[str, Any] | None:
        if isinstance(self.coupon_info, dict):
            return self.coupon_info
        if isinstance(self.session_data, dict) and isinstance(self.session_data.get("coupon_info"), dict):
            return self.session_data["coupon_info"]
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "mail_mode": self.mail_mode,
            "mail_order_id": self.mail_order_id,
            "mail_service": self.mail_service,
            "reg_mode": self.reg_mode,
            "status": self.status,
            "error": self.error,
            "user_id": self.user_id,
            "has_password": bool(self.password),
            "has_secret": bool(self.secret),
            "has_first_code": bool(self.first_code),
            "has_session_path": bool(self.session_path),
            "has_session": self.session_data is not None,
            "payment_link": self.payment_link,
            "region": self.region,
            "coupon_badges": self._resolved_coupon_badges(),
            "coupon_info": self._resolved_coupon_info(),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "retry_count": self.retry_count,
            "duration": (
                (self.finished_at or time.time()) - self.started_at if self.started_at else None
            ),
            "log_count": len(self.log_lines),
        }

    def to_dict_secrets(self) -> dict[str, Any]:
        """Chỉ password + secret + first_code + session_path. Dùng cho /api/jobs/secrets."""
        return {
            "password": self.password,
            "secret": self.secret,
            "first_code": self.first_code,
            "session_path": self.session_path,
        }

    def to_dict_full(self) -> dict[str, Any]:
        """Detail endpoint — bao gồm cả secrets + session_data + log_lines."""
        d = self.to_dict()
        d.update(self.to_dict_secrets())
        d["log_lines"] = list(self.log_lines)
        d["session_data"] = self.session_data
        return d


class JobManager:
    """Quản lý jobs + concurrency thông qua worker pool pattern.

    Thay vì spawn task riêng cho mỗi job (race condition khi thay đổi
    max_concurrent giữa chừng), dùng N worker coroutine lấy job từ queue.
    Khi thay đổi max_concurrent → scale worker pool lên/xuống.
    """

    def __init__(
        self,
        *,
        max_concurrent: int = 1,
        job_repo: "JobRepository | None" = None,
        combo_repo: "ComboRepository | None" = None,
        session_repo: "SessionResultRepository | None" = None,
        settings_repo: "SettingsRepository | None" = None,
        gmail94_gateway_factory: Callable[[str], Gmail94Gateway] = Gmail94Gateway,
    ):
        self.jobs: dict[str, Job] = {}
        self.order: list[str] = []  # giữ thứ tự tạo
        self._max = max_concurrent
        self._headless = True
        self._debug = False
        self._job_timeout = _DEFAULT_JOB_TIMEOUT
        self._tasks: dict[str, asyncio.Task] = {}  # job_id → running task (for cancel)
        # Worker pool
        self._job_queue: asyncio.Queue[str] = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._worker_started = False
        # Shutdown guard: khi True, CancelledError handler không persist 'cancelled'
        # vì shutdown() đã ghi running→queued rồi.
        self._shutting_down: bool = False
        # Bounded retry khi persist "running" fail (transient SQLite error)
        self._persist_running_retries: dict[str, int] = {}
        self._persist_running_max_retries = 3
        # Detached delayed-requeue tasks (sống ngoài wait_for() để không bị
        # job_timeout cancel khi đang sleep) — track theo job_id để:
        #   1. shutdown cancel sạch
        #   2. retry_job/remove_job cancel ownership tránh duplicate enqueue
        self._delayed_requeue_tasks: dict[str, asyncio.Task] = {}
        # SQLite persistence (optional)
        self._job_repo: "JobRepository | None" = job_repo
        self._combo_repo: "ComboRepository | None" = combo_repo
        self._session_repo: "SessionResultRepository | None" = session_repo
        self._settings_repo: "SettingsRepository | None" = settings_repo
        self._gmail94_gateway_factory = gmail94_gateway_factory
        # Post-reg optional toggles
        self._post_reg_get_session: bool = False
        self._post_reg_get_link: bool = False
        # Region cho post-reg get-link (snapshot vào job.region khi add_jobs)
        self._post_reg_link_region: str = "VN"
        # Auto-retry: tự requeue jobs bị failed
        self._auto_retry: bool = False
        self._auto_retry_max: int = 3
        self._auto_retry_delay: float = 15.0
        # MFA inline: enroll 2FA ngay trong context vừa tạo account (CF-clean).
        # Default True — fix bug curl_cffi spawn-sau bị CF 403 → mất acc.
        self._mfa_inline: bool = True
        # Toggle áp dụng proxy pool cho job (per-Reg). False = job chạy direct
        # (no proxy) — bỏ qua acquire ở _begin_job_proxy / rerun / 2FA branch.
        # Default True để giữ behavior cũ.
        self._use_proxy: bool = True
        # Stagger: tránh nhiều browser khởi tạo cùng 1 lúc → random 5-10s giữa các start
        self._stagger_lock = asyncio.Lock()
        self._last_start_ts: float = 0.0
        self._stagger_min_seconds = 5.0
        self._stagger_max_seconds = 10.0
        # Bump khi có action add/remove/retry → job đang đợi stagger re-random delay.
        self._stagger_gen: int = 0

    def _ensure_workers(self) -> None:
        """Đảm bảo đủ worker theo max_concurrent. Gọi mỗi khi thêm job hoặc đổi config."""
        if not self._worker_started:
            self._worker_started = True
        # Prune worker đã chết (bị cancel khi stop_all hoặc exit do exception).
        # Nếu không prune, len(self._workers) vẫn = _max → không spawn worker mới
        # → job enqueue sau stop_all sẽ nằm yên trong queue mãi.
        self._workers = [t for t in self._workers if not t.done()]
        # Scale lên nếu cần thêm worker
        while len(self._workers) < self._max:
            task = asyncio.create_task(self._worker_loop())
            self._workers.append(task)
        # Scale xuống: cancel worker thừa (chúng sẽ tự exit khi bị cancel ở chỗ queue.get)
        while len(self._workers) > self._max:
            task = self._workers.pop()
            task.cancel()

    async def _worker_loop(self) -> None:
        """Worker lấy job từ queue, chạy tuần tự từng cái một.

        Stagger: trước mỗi start, đợi tới ít nhất `_stagger_min_seconds` sau lần
        start gần nhất + random jitter — tránh spawn nhiều browser cùng tick.

        Job execution wrap trong inner task để `stop_all` cancel job mà không
        kill luôn worker. Nếu worker bị kill, các job add lại sau đó sẽ kẹt
        trong queue vì không ai pick lên.
        """
        try:
            while True:
                job_id = await self._job_queue.get()
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue  # job đã bị remove/cancel trước khi tới lượt
                # Stagger start nếu max_concurrent > 1 (single mode không cần).
                # Reserve slot trong lock (serialize worker); clamp mốc reserve
                # ≤ now + max_seconds → KHÔNG tích luỹ mốc tương lai ảo (fix wait
                # phình hàng trăm giây khi job fail nhanh / bị xoá giữa chừng) +
                # chặn burst (RAM). Mọi action add/remove/retry bump _stagger_gen
                # → job đang đợi tính lại delay random mới (force re-random).
                if self._max > 1:
                    while True:
                        async with self._stagger_lock:
                            gen = self._stagger_gen
                            wait = self._reserve_next_start()
                        if wait <= 0:
                            break
                        self._job_log(job, f"[stagger] đợi {wait:.1f}s trước khi start")
                        deadline = time.monotonic() + wait
                        rerandom = False
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(min(0.25, remaining))
                            cur = self.jobs.get(job_id)
                            if cur is None or cur.status != "queued":
                                break
                            if self._stagger_gen != gen:
                                rerandom = True  # action add/xoá/retry → tính lại delay
                                break
                        cur = self.jobs.get(job_id)
                        if cur is None or cur.status != "queued":
                            break
                        if rerandom:
                            continue
                        break
                    cur = self.jobs.get(job_id)
                    if cur is None or cur.status != "queued":
                        continue
                inner = asyncio.create_task(self._run_job_with_timeout(job))
                self._tasks[job_id] = inner
                try:
                    await inner
                except asyncio.CancelledError:
                    # Nếu chính worker bị cancel → re-raise (dù inner cũng cancelled).
                    current = asyncio.current_task()
                    if current is not None and current.cancelled():
                        raise
                    # Inner job bị cancel (stop_all/remove_job) — worker đi tiếp.
                    if inner.cancelled():
                        continue
                    raise
                finally:
                    self._tasks.pop(job_id, None)
        except asyncio.CancelledError:
            pass

    @property
    def max_concurrent(self) -> int:
        return self._max

    def set_max_concurrent(self, n: int) -> None:
        if n < 1 or n > 5:
            raise ValueError("max_concurrent phải trong [1, 5]")
        self._max = n
        self._ensure_workers()

    @property
    def headless(self) -> bool:
        return self._headless

    def set_headless(self, value: bool) -> None:
        self._headless = bool(value)

    @property
    def debug(self) -> bool:
        return self._debug

    def set_debug(self, value: bool) -> None:
        self._debug = bool(value)

    @property
    def job_timeout(self) -> float:
        return self._job_timeout

    def set_job_timeout(self, seconds: float) -> None:
        if seconds < 30 or seconds > 600:
            raise ValueError("job_timeout phải trong [30, 600]")
        self._job_timeout = float(seconds)

    async def _begin_job_proxy(self, job: "Job", log) -> str | None:
        """Resolve proxy live qua health-check; set transient fields cho job.

        ``_active_proxy`` = concrete URL (replay cùng IP); ``_active_proxy_line`` =
        raw line (mark_dead key, F-J). Knob load 1 lần/job → cache ``_proxy_knobs``
        (F-H). acquire_live_proxy tự log live/rotate/dead qua ``log``.

        Toggle ``self._use_proxy`` = False → skip acquire, set transient fields
        = None để runner build session direct (no proxy).
        """
        knobs = getattr(job, "_proxy_knobs", None) or _current_proxy_knobs()
        job._proxy_knobs = knobs  # type: ignore[attr-defined]
        url, _line = await self._resolve_proxy_for_job(job, log)
        return url

    def _note_proxy_failure(self, job: "Job", exc_or_msg) -> None:
        """Mark proxy line chết nếu lỗi network → key = raw line (_active_proxy_line, F-J).

        Line có template ``{SID}`` KHÔNG bị loại: mỗi job tạo SID mới = IP mới nên một lỗi mạng
        không nói gì về cả line (loại nó làm pool 1 dòng chết hẳn và các job sau chạy direct).
        """
        line = getattr(job, "_active_proxy_line", None)
        if line and _is_proxy_network_error(exc_or_msg):
            if has_template(line):
                self._job_log(job, f"[proxy] {_mask_proxy(line)} lỗi network — template SID, giữ trong pool")
                return
            if get_proxy_pool().mark_dead(line):
                self._job_log(
                    job, f"[proxy] {_mask_proxy(line)} lỗi network — loại khỏi pool"
                )

    @property
    def post_reg_get_session(self) -> bool:
        return self._post_reg_get_session

    def set_post_reg_get_session(self, value: bool) -> None:
        self._post_reg_get_session = bool(value)

    @property
    def post_reg_get_link(self) -> bool:
        return self._post_reg_get_link

    def set_post_reg_get_link(self, value: bool) -> None:
        self._post_reg_get_link = bool(value)

    @property
    def post_reg_link_region(self) -> str:
        return self._post_reg_link_region

    def set_post_reg_link_region(self, value: str) -> None:
        from payment_link import REGION_BILLING
        v = (value or "").strip().upper()
        if v not in REGION_BILLING:
            raise ValueError(f"invalid region: {value}. Must be one of: {list(REGION_BILLING.keys())}")
        self._post_reg_link_region = v

    @property
    def auto_retry(self) -> bool:
        return self._auto_retry

    @property
    def auto_retry_max(self) -> int:
        return self._auto_retry_max

    @property
    def auto_retry_delay(self) -> float:
        return self._auto_retry_delay

    def set_auto_retry(self, enabled: bool, *, max_retries: int | None = None, delay: float | None = None) -> None:
        self._auto_retry = bool(enabled)
        if max_retries is not None:
            self._auto_retry_max = max(1, min(max_retries, 10))
        if delay is not None:
            self._auto_retry_delay = max(5.0, min(delay, 120.0))

    @property
    def use_proxy(self) -> bool:
        return self._use_proxy

    def set_use_proxy(self, value: bool) -> None:
        """Bật/tắt áp dụng proxy pool cho job mới. Job đang chạy KHÔNG bị ảnh
        hưởng (đã acquire proxy lúc start). Ảnh hưởng job mới + retry attempt."""
        self._use_proxy = bool(value)

    async def _resolve_proxy_for_job(
        self, job: "Job", log
    ) -> tuple[str | None, str | None]:
        """Wrapper gate `_use_proxy` trước khi acquire proxy.

        Tắt proxy → return (None, None), set transient fields = None để
        runner build session direct (không proxy). Bật proxy → delegate
        ``_resolve_job_proxy`` (probe/round_robin/random như cũ).

        Set ``job._active_proxy`` (URL) + ``job._active_proxy_line`` (raw —
        mark_dead key) ở cả 2 nhánh để `_note_proxy_failure` hoạt động đúng.
        """
        if not self._use_proxy:
            job._active_proxy = None  # type: ignore[attr-defined]
            job._active_proxy_line = None  # type: ignore[attr-defined]
            if log:
                log("[proxy] disabled — chạy direct (no proxy)")
            return None, None
        url, line = await _resolve_job_proxy(
            log, knobs=getattr(job, "_proxy_knobs", None)
        )
        if url is None:
            pool = get_proxy_pool()
            if pool.size:
                # Có cấu hình proxy mà không còn proxy dùng được: dừng job thay vì lặng lẽ chạy direct
                # (lộ IP thật, và OpenAI/Cloudflare chặn khác hẳn).
                raise ProxyUnavailableError(
                    f"Proxy pool có {pool.size} dòng nhưng không lấy được proxy dùng được "
                    f"({len(pool.live_entries())} live). Kiểm tra proxy hoặc reset trạng thái chết "
                    f"trong Settings > Proxy; tắt `use proxy` nếu muốn chạy direct."
                )
            if log:
                log("[proxy] pool rỗng — chạy direct (no proxy)")
        job._active_proxy = url  # type: ignore[attr-defined]
        job._active_proxy_line = line  # type: ignore[attr-defined]
        return url, line

    def apply_settings(self, settings: dict) -> None:
        """Hydrate fields from settings dict (startup boot). Only set if key present."""
        if "reg.headless" in settings:
            self._headless = bool(settings["reg.headless"])
        if "reg.job_timeout" in settings:
            val = float(settings["reg.job_timeout"])
            if 30 <= val <= 600:
                self._job_timeout = val
        if "reg.debug" in settings:
            self._debug = bool(settings["reg.debug"])
        if "reg.max_concurrent" in settings:
            val = int(settings["reg.max_concurrent"])
            # Cap về 5 — Reg cap [1, 5]. Giá trị cũ trong DB > 5 vẫn silent
            # clamp xuống thay vì bỏ qua, giữ behavior nhất quán với set_config.
            if val >= 1:
                self._max = max(1, min(val, 5))
        if "reg.use_proxy" in settings:
            self._use_proxy = bool(settings["reg.use_proxy"])
        _hydrate_proxy_pool_from_settings(settings)
        if "reg.post_reg_get_session" in settings:
            self._post_reg_get_session = bool(settings["reg.post_reg_get_session"])
        if "reg.post_reg_get_link" in settings:
            self._post_reg_get_link = bool(settings["reg.post_reg_get_link"])
        if "reg.post_reg_link_region" in settings:
            v = str(settings["reg.post_reg_link_region"]).strip().upper()
            if v:
                self._post_reg_link_region = v
        if "reg.auto_retry" in settings:
            self._auto_retry = bool(settings["reg.auto_retry"])
        if "reg.auto_retry_max" in settings:
            val = int(settings["reg.auto_retry_max"])
            if 0 <= val <= 10:
                self._auto_retry_max = val
        if "reg.auto_retry_delay" in settings:
            val = float(settings["reg.auto_retry_delay"])
            if val >= 5.0:
                self._auto_retry_delay = val
        if "reg.mfa_inline" in settings:
            self._mfa_inline = bool(settings["reg.mfa_inline"])

    async def _maybe_auto_retry(self, job: Job) -> bool:
        """If auto-retry enabled and retries < max, requeue job after delay.

        Returns True if job was requeued.
        """
        if not self._auto_retry:
            return False
        if job.reg_mode == "multilogin" and not (job.session_path and not job.secret):
            self._job_log(
                job,
                "[auto-retry] [Multilogin] tài khoản đã được tạo — cần retry thủ công",
            )
            return False
        if job.mail_mode == "gmail94" and getattr(job, "_gmail94_purchase_suppressed", False):
            self._job_log(
                job,
                "[auto-retry] Gmail94 purchase chưa xác định — cần retry thủ công",
            )
            return False
        if _is_fatal_error(job.error):
            self._job_log(job, f"[auto-retry] combo lỗi fatal — không retry")
            return False
        if job.retry_count >= self._auto_retry_max:
            self._job_log(job, f"[auto-retry] đã retry {job.retry_count}/{self._auto_retry_max} lần — dừng")
            return False
        # Nếu signup đã thành công (có session_path) nhưng 2FA chưa enable
        # (chưa có secret) → chỉ retry Phase 2 (enable_2fa). Tránh signup lại
        # tạo account thứ 2 hoặc trigger login flow trong khi account hiện tại
        # đã reg xong nhưng thiếu 2FA. Cùng logic với manual `retry_job`.
        retry_2fa_only = bool(job.session_path and not job.secret)
        job.retry_count += 1
        delay = self._auto_retry_delay * job.retry_count
        label = "auto-retry-2fa" if retry_2fa_only else "auto-retry"
        self._job_log(
            job,
            f"[{label}] sẽ retry {job.retry_count}/{self._auto_retry_max} sau {delay:.0f}s"
            + (" (chỉ Phase 2, signup giữ nguyên)" if retry_2fa_only else ""),
        )
        # Khi retry 2fa-only phải preserve session_path + user_id trong DB,
        # ngược lại update_status sẽ clear NULL theo behaviour mặc định.
        persist_kwargs: dict[str, object] = {}
        if retry_2fa_only:
            persist_kwargs["session_path"] = job.session_path
            persist_kwargs["user_id"] = job.user_id
        if not await self._persist_status(job, "queued", **persist_kwargs):
            return False
        job.status = "queued"
        job.error = None
        job.started_at = None
        job.finished_at = None
        if not retry_2fa_only:
            # Full retry: clear partial state in-memory để khớp với DB.
            job.session_path = None
            job.user_id = None
        self._broadcast_job(job)
        self._schedule_delayed_requeue(job.id, delay, retry_2fa_only=retry_2fa_only)
        return True

    def _broadcast(self, event: dict[str, Any]) -> None:
        if _sse_mux is not None:
            _sse_mux.publish("reg", event)

    def _job_log(self, job: Job, msg: str, *, persisted: bool = False) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        job.log_lines.append(line)
        if len(job.log_lines) > 500:
            job.log_lines = job.log_lines[-500:]
        # Persist log line to SQLite BEFORE broadcasting.
        # Nếu persist fail: vẫn broadcast (UX > strict consistency cho log lines).
        # State transitions (success/error/cancelled) luôn persist atomic qua
        # _persist_status — nếu ĐÓNG persist fail → job không chuyển state.
        if not persisted and self._job_repo is not None and job.id in self.jobs:
            try:
                self._job_repo.append_log(job.id, line)
            except Exception as exc:
                _log.warning("SQLite append_log failed for job %s: %s", job.id, exc)
        self._broadcast({"type": "log", "job_id": job.id, "line": line})

    def _broadcast_job(self, job: Job) -> None:
        self._broadcast({"type": "job", "job": job.to_dict()})

    async def _persist_status(self, job: Job, status: str, **kwargs: object) -> bool:
        """Persist status transition to SQLite — non-blocking (runs in thread pool).

        Nếu `log_line` trong kwargs → insert log trong cùng transaction với status update.
        Returns True if persist succeeded (or no repo). Returns False if persist failed.
        On failure: caller must NOT update in-memory state or broadcast SSE.
        """
        if self._job_repo is None:
            return True
        try:
            repo = self._job_repo
            job_id = job.id
            await repo.engine.run_sync(lambda: repo.update_status(job_id, status, **kwargs))
            return True
        except Exception as exc:
            _log.warning("SQLite update_status failed for job %s → %s: %s", job.id, status, exc)
            return False

    def _schedule_delayed_requeue(
        self,
        job_id: str,
        delay: float,
        *,
        retry_2fa_only: bool = False,
    ) -> None:
        """Spawn detached task để requeue job sau `delay` giây.

        Tách ra ngoài cây gọi của `wait_for(job_timeout)` — nếu để
        `await asyncio.sleep + put_nowait` ngay trong _run_job(), timeout cancel
        có thể nuốt cả requeue khi `delay >= job_timeout` (worst case 30s).
        """
        async def _runner() -> None:
            try:
                await asyncio.sleep(delay)
                if self._shutting_down:
                    return
                job = self.jobs.get(job_id)
                if job is None:
                    return  # job đã bị remove
                # Chống duplicate enqueue: helper chạy song song với worker, có thể
                # 1 worker khác đã pickup job này (qua retry hoặc cycle khác). Chỉ
                # re-enqueue khi job vẫn ở trạng thái queued.
                if job.status != "queued":
                    return
                if retry_2fa_only:
                    job._retry_2fa_only = True  # type: ignore[attr-defined]
                self._job_queue.put_nowait(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover — defensive
                _log.error("delayed requeue for %s failed: %s", job_id, exc)

        if self._shutting_down:
            return
        # Cancel pending helper cùng job_id (nếu có) để tránh duplicate enqueue:
        # khi cycle exhausted lặp lại hoặc retry_job chạy trong khi sleep.
        existing = self._delayed_requeue_tasks.get(job_id)
        if existing is not None and not existing.done():
            existing.cancel()
        task = asyncio.create_task(_runner())
        self._delayed_requeue_tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._delayed_requeue_tasks.pop(jid, None) if self._delayed_requeue_tasks.get(jid) is _t else None)

    def _reserve_next_start(self) -> float:
        """Reserve mốc start kế tiếp — PHẢI gọi trong ``_stagger_lock``. Trả wait (s).

        start_at = max(now, last + random_gap), clamp ≤ now + max_seconds để
        KHÔNG tích luỹ mốc tương lai ảo (fix wait phình hàng trăm giây) + chặn
        burst. Cập nhật _last_start_ts = start_at.
        """
        now = time.monotonic()
        gap = random.uniform(self._stagger_min_seconds, self._stagger_max_seconds)
        start_at = max(now, self._last_start_ts + gap)
        cap = now + self._stagger_max_seconds
        if start_at > cap:
            start_at = cap
        self._last_start_ts = start_at
        return start_at - now

    def _bump_stagger(self) -> None:
        """Force re-random stagger khi có action tác động hàng đợi (add/remove/retry).

        Reset baseline (_last_start_ts=0) để xoá 'nợ' stagger tích luỹ + bump
        generation để job đang đợi stagger tính lại delay random mới (không kẹt
        theo mốc cũ khi item giữa bị xoá). Anti-burst vẫn đảm bảo: job kế tiếp
        reserve lại tuần tự trong lock, clamp ≤ max_seconds.
        """
        self._last_start_ts = 0.0
        self._stagger_gen += 1

    def add_jobs(self, combos: list[str], *, default_password: str | None = None, mail_mode: str = "outlook", worker_config: dict[str, str] | None = None, reg_mode: str = "browser") -> list[Job]:
        """Thêm jobs từ list combo/email strings. Skip đã có trong list (dedup theo email)."""
        if reg_mode not in ("browser", "multilogin", "pure_request"):
            raise ValueError("reg_mode không hợp lệ")
        spec = get_spec(mail_mode)  # KeyError nếu mode lạ — server chặn trước
        existing_emails = {j.email.lower() for j in self.jobs.values() if j.status != "cancelled"}
        out: list[Job] = []
        for raw in combos:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                parsed = spec.parse_line(line)
            except (OutlookComboError, MailModeParseError) as exc:
                jid = uuid.uuid4().hex[:12]
                job = Job(
                    id=jid,
                    email="<invalid>",
                    combo=line[:80],
                    mail_mode=spec.id,
                    reg_mode=reg_mode,
                    status="error",
                    error=f"parse fail: {exc}",
                    finished_at=time.time(),
                )
                # Persist to SQLite before adding to memory
                if self._job_repo is not None:
                    try:
                        self._job_repo.create({
                            "id": job.id,
                            "email": job.email,
                            "combo": job.combo,
                            "mail_mode": job.mail_mode,
                            "reg_mode": job.reg_mode,
                            "mail_order_id": job.mail_order_id,
                            "mail_service": job.mail_service,
                            "status": job.status,
                            "error": job.error,
                            "created_at": job.created_at,
                            "finished_at": job.finished_at,
                            "job_type": "signup",
                        })
                    except Exception as exc_db:
                        _log.warning("SQLite persist failed for job %s: %s", jid, exc_db)
                        continue  # skip — don't add to memory, don't broadcast
                self.jobs[jid] = job
                self.order.append(jid)
                self._broadcast_job(job)
                out.append(job)
                continue

            if parsed.email.lower() in existing_emails:
                continue  # dedup
            existing_emails.add(parsed.email.lower())

            jid = uuid.uuid4().hex[:12]
            job = Job(id=jid, email=parsed.email, combo=line, mail_mode=spec.id, reg_mode=reg_mode)
            # Snapshot region tại lúc add_jobs — đổi region sau đó không ảnh hưởng job cũ.
            # Chỉ lưu khi user bật fetch-link (region không liên quan nếu không fetch).
            if self._post_reg_get_link:
                job.region = self._post_reg_link_region
            job._default_password = default_password  # type: ignore[attr-defined]
            job._worker_config = worker_config  # type: ignore[attr-defined]
            # Pre-ensure Outlook combo row tồn tại trong DB — nhưng PRESERVE
            # refresh_token đã rotate. Chỉ explicit import-pool mới overwrite token.
            if self._combo_repo is not None and spec.id in _OUTLOOK_COMBO_MODES:
                try:
                    combo_obj = OutlookCombo.parse(parsed.raw)
                    self._combo_repo.ensure_exists({
                        "email": combo_obj.email,
                        "password": combo_obj.password,
                        "refresh_token": combo_obj.refresh_token,
                        "client_id": combo_obj.client_id,
                    })
                except Exception as exc_db:
                    _log.warning("combo ensure_exists failed for %s: %s — skipping job", parsed.email, exc_db)
                    continue  # Không enqueue khi row chưa tồn tại — token rotation sẽ fail
            # Persist to SQLite before adding to memory
            if self._job_repo is not None:
                try:
                    self._job_repo.create({
                        "id": job.id,
                        "email": job.email,
                        "combo": job.combo,
                        "mail_mode": job.mail_mode,
                        "reg_mode": job.reg_mode,
                        "mail_order_id": job.mail_order_id,
                        "mail_service": job.mail_service,
                        "status": job.status,
                        "region": job.region,
                        "created_at": job.created_at,
                        "job_type": "signup",
                    })
                except Exception as exc_db:
                    _log.warning("SQLite persist failed for job %s: %s", jid, exc_db)
                    continue  # skip — don't add to memory, don't broadcast
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)
        # Enqueue jobs → workers sẽ pick lên theo thứ tự
        self._ensure_workers()
        for j in out:
            if j.status == "queued":
                self._job_queue.put_nowait(j.id)
        # Action add → force re-random stagger (xoá nợ tích luỹ, job đợi tính lại).
        self._bump_stagger()
        return out

    def add_gmail94_jobs(
        self,
        count: int,
        *,
        default_password: str | None = None,
        reg_mode: str = "browser",
    ) -> list[Job]:
        """Create durable placeholders; no Gmail94 purchase happens here."""
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 200:
            raise ValueError("gmail94 count phải là số nguyên trong [1, 200]")
        if reg_mode not in ("browser", "multilogin", "pure_request"):
            raise ValueError("reg_mode không hợp lệ")

        out: list[Job] = []
        for _ in range(count):
            jid = uuid.uuid4().hex[:12]
            placeholder = f"pending+{jid}@gmail94.invalid"
            job = Job(
                id=jid,
                email=placeholder,
                combo=f"gmail94:{jid}",
                mail_mode="gmail94",
                reg_mode=reg_mode,
            )
            job._default_password = default_password  # type: ignore[attr-defined]
            if self._post_reg_get_link:
                job.region = self._post_reg_link_region
            if self._job_repo is not None:
                try:
                    self._job_repo.create({
                        "id": job.id,
                        "email": job.email,
                        "combo": job.combo,
                        "mail_mode": job.mail_mode,
                        "reg_mode": job.reg_mode,
                        "mail_order_id": None,
                        "mail_service": None,
                        "status": job.status,
                        "region": job.region,
                        "created_at": job.created_at,
                        "job_type": "signup",
                    })
                except Exception as exc:
                    _log.warning("SQLite persist failed for Gmail94 job %s: %s", jid, exc)
                    continue
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)

        self._ensure_workers()
        for job in out:
            self._job_queue.put_nowait(job.id)
        self._bump_stagger()
        return out

    def remove_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        # Persist deletion to SQLite FIRST (prevent resurrection on restart)
        if self._job_repo is not None:
            try:
                self._job_repo.delete(job_id)
            except Exception as exc:
                _log.warning("SQLite delete failed for job %s: %s — abort remove", job_id, exc)
                return False
        # SQLite succeeded (or no repo) → safe to mutate memory state
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        self.jobs.pop(job_id, None)
        if job_id in self.order:
            self.order.remove(job_id)
        self._tasks.pop(job_id, None)
        self._broadcast({"type": "remove", "job_id": job_id})
        # Action xoá → force re-random stagger (item sau không kẹt theo mốc cũ).
        self._bump_stagger()
        return True

    async def stop_all(self) -> int:
        """Cancel tất cả jobs đang running/queued. Return số job đã cancel."""
        # Drain queue trước — tránh worker pick job mới
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        count = 0
        for job_id, job in list(self.jobs.items()):
            if job.status in ("running", "queued"):
                # Persist to SQLite first — skip job if persist fails
                if not await self._persist_status(job, "cancelled"):
                    continue
                task = self._tasks.get(job_id)
                if task and not task.done():
                    task.cancel()
                job.status = "cancelled"
                job.finished_at = time.time()
                self._broadcast_job(job)
                count += 1
        # Reset stagger debt — batch jobs mới sau stop_all không phải đợi
        # khoảng cách stagger tính từ batch cũ.
        self._last_start_ts = 0.0
        return count

    def clear_finished(self) -> int:
        """Xoá tất cả jobs đã xong (success/error) khỏi memory và SQLite.

        Cascade xoá job_logs trong SQLite tự động qua FK ON DELETE CASCADE.
        Nếu SQLite delete fail: abort — KHÔNG clear memory (giữ nhất quán).
        """
        # Persist deletion to SQLite first (fail → abort)
        if self._job_repo is not None:
            try:
                self._job_repo.delete_finished(job_type="signup")
            except Exception as exc:
                _log.warning("SQLite delete_finished failed: %s — memory not cleared", exc)
                return -1

        # Clear from memory (only if SQLite succeeded or no repo)
        removed = 0
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job.status in ("success", "error"):
                self.jobs.pop(jid, None)
                self.order.remove(jid)
                self._tasks.pop(jid, None)
                removed += 1
        if removed:
            self._broadcast({"type": "clear_finished", "removed": removed})
        return removed

    async def clear_all(self) -> int:
        """Xoá TẤT CẢ jobs (mọi status) khỏi memory và SQLite.

        Cancel running tasks trước khi xoá. Drain queue.
        """
        # Drain queue — tránh worker pick job mới
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        # Cancel tất cả running tasks
        for job_id, task in list(self._tasks.items()):
            if task and not task.done():
                task.cancel()
        # Cancel delayed-requeue tasks
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()

        # Persist deletion to SQLite first
        if self._job_repo is not None:
            try:
                self._job_repo.delete_all(job_type="signup")
            except Exception as exc:
                _log.warning("SQLite delete_all failed: %s — memory not cleared", exc)
                return -1

        # Clear from memory
        removed = len(self.jobs)
        self.jobs.clear()
        self.order.clear()
        self._tasks.clear()
        self._last_start_ts = 0.0

        if removed:
            self._broadcast({"type": "clear_all", "removed": removed})
        return removed

    async def retry_failed(self) -> int:
        """Retry tất cả jobs có status error hoặc cancelled.

        Return số job đã retry thành công.
        """
        retried = 0
        targets = [
            jid for jid, job in self.jobs.items()
            if job.status in ("error", "cancelled")
        ]
        for jid in targets:
            ok = await self.retry_job(jid)
            if ok:
                retried += 1
        return retried

    def shutdown(self) -> None:
        """Mark all running jobs as queued in SQLite for recovery on next startup.

        Gọi khi nhận SIGINT/SIGTERM. Đảm bảo jobs đang chạy sẽ được recover
        ở lần khởi động tiếp theo thông qua recover_interrupted().
        Cancel worker tasks để event loop có thể thoát sạch.

        Sequence quan trọng:
        1. Set _shutting_down = True → CancelledError handler skip persist 'cancelled'
        2. recover_interrupted() → DB: running → queued
        3. Cancel workers → CancelledError fires nhưng không ghi đè DB
        """
        self._shutting_down = True
        if self._job_repo is not None:
            try:
                self._job_repo.recover_interrupted()
                _log.info("shutdown: marked running jobs as queued for recovery")
            except Exception as exc:
                _log.error("shutdown: failed to mark running jobs as queued: %s", exc)
        # Cancel pending delayed-requeue tasks (sleep 30s rồi put_nowait) — chúng
        # detached khỏi worker tasks nên cần cancel riêng để event loop thoát sạch.
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()
        # Cancel all worker tasks — cho phép event loop thoát sạch
        for w in self._workers:
            if not w.done():
                w.cancel()
        self._workers.clear()

    async def retry_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        if job.mail_mode == "gmail94":
            # Explicit user action authorizes one new attempt. If a purchase
            # already succeeded in this process but persistence failed, the
            # pending purchase is reused instead of calling create again.
            job._gmail94_purchase_suppressed = False  # type: ignore[attr-defined]
        # Cancel task hiện tại nếu running
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        # Cancel pending delayed-requeue helper (nếu đang sleep) để retry_job
        # không bị duplicate enqueue khi helper wake.
        pending = self._delayed_requeue_tasks.pop(job_id, None)
        if pending is not None and not pending.done():
            pending.cancel()

        # Nếu signup đã thành công (có session_path) nhưng 2FA fail,
        # retry chỉ Phase 2 — không signup lại (tránh trigger login flow + duplicate).
        retry_2fa_only = bool(job.session_path and not job.secret)

        # Persist status reset to SQLite first
        # retry-2fa-only giữ session_path trong DB; full retry clear hết
        persist_kwargs: dict[str, object] = {}
        if retry_2fa_only:
            persist_kwargs["session_path"] = job.session_path
            persist_kwargs["user_id"] = job.user_id
        if not await self._persist_status(job, "queued", **persist_kwargs):
            return False  # SQLite fail → don't mutate memory

        # Reset state — giữ password đã gen (không gen lại khi retry)
        job.status = "queued"
        job.error = None
        job.secret = None
        job.first_code = None
        # KHÔNG reset job.password — dùng lại password đã gen ban đầu
        if not retry_2fa_only:
            job.user_id = None
            job.session_path = None
        job.started_at = None
        job.finished_at = None
        retry_label = "retry-2fa" if retry_2fa_only else "retry"
        retry_line = f"[{datetime.now():%H:%M:%S}] -- {retry_label} --"
        # Persist retry marker log to SQLite (recovery cần thấy retry đã xảy ra)
        if self._job_repo is not None:
            try:
                self._job_repo.append_log(job.id, retry_line)
            except Exception as exc:
                _log.warning("SQLite append_log (retry marker) failed for job %s: %s", job.id, exc)
        job.log_lines.append(retry_line)
        self._broadcast_job(job)
        self._broadcast({"type": "log", "job_id": job_id, "line": retry_line})
        # Mark để worker biết cần chạy 2fa-only
        job._retry_2fa_only = retry_2fa_only  # type: ignore[attr-defined]
        self._ensure_workers()
        self._job_queue.put_nowait(job_id)
        # Action retry → force re-random stagger.
        self._bump_stagger()
        return True

    async def rerun_link_for_job(self, job_id: str, *, region: str | None = None) -> bool:
        """Re-fetch payment link cho job đã có session (success hoặc 2fa-failed-after-signup).

        Read access_token từ session.json (file đã save). Không re-login, không
        cancel job khác. Region = arg ưu tiên > job.region (snapshot lúc add_jobs)
        > config hiện tại.

        Trả True nếu đã chạy (kết quả thành công hay không thì check job.payment_link
        + broadcast SSE). False nếu không thể bắt đầu (job không có session_path,
        đang chạy, không có access_token).
        """
        job = self.jobs.get(job_id)
        if job is None:
            return False
        if job.status == "running":
            return False  # đang chạy signup/2fa, không chen ngang
        if not job.session_path or not Path(job.session_path).exists():
            self._job_log(job, "[rerun-link] không có session_path, bỏ qua")
            self._broadcast_job(job)
            return False

        # Resolve region
        from payment_link import REGION_BILLING
        if region:
            region_resolved = region.strip().upper()
            if region_resolved not in REGION_BILLING:
                self._job_log(job, f"[rerun-link] region không hợp lệ: {region}")
                self._broadcast_job(job)
                return False
        else:
            region_resolved = job.region or self._post_reg_link_region

        # Đọc access_token từ session file
        try:
            sdata = json.loads(Path(job.session_path).read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            self._job_log(job, f"[rerun-link] session file đọc fail: {exc}")
            self._broadcast_job(job)
            return False

        access_token = sdata.get("access_token")
        if not access_token:
            self._job_log(job, "[rerun-link] session thiếu access_token")
            self._broadcast_job(job)
            return False

        self._job_log(job, f"[rerun-link] region={region_resolved}, fetching...")
        from payment_link import get_checkout_url, SessionExpiredError, PaymentLinkError, CloudflareBlockedError

        url: str | None = None
        last_err: Exception | None = None
        # Acquire proxy live 1 lần TRƯỚC loop (F-H/F-M): reuse cho cả 2 attempt,
        # KHÔNG re-acquire mỗi attempt (tránh 2×max_tries probe). Set transient fields
        # để _note_proxy_failure mark_dead đúng raw line. Helper gate `use_proxy`.
        rerun_url, rerun_line = await self._resolve_proxy_for_job(
            job, lambda m: self._job_log(job, m),
        )
        # 2 attempts × 30s timeout × 1.5s sleep
        for attempt in range(1, 3):
            try:
                url = await asyncio.wait_for(
                    get_checkout_url(
                        access_token, proxy=rerun_url, region=region_resolved,
                    ),
                    timeout=30.0,
                )
                break
            except asyncio.TimeoutError:
                last_err = TimeoutError("timeout 30s")
                self._job_log(job, f"[rerun-link] attempt {attempt}/2 timeout 30s")
            except SessionExpiredError as exc:
                last_err = exc
                self._job_log(job, f"[rerun-link] session expired — no retry: {exc}")
                break
            except CloudflareBlockedError as exc:
                last_err = exc
                self._job_log(job, f"[rerun-link] cloudflare block — no retry: {exc}")
                break
            except PaymentLinkError as exc:
                last_err = exc
                self._job_log(job, f"[rerun-link] attempt {attempt}/2 failed: {exc}")
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                self._job_log(job, f"[rerun-link] attempt {attempt}/2 unexpected: {exc}")
            if attempt < 2:
                await asyncio.sleep(1.5)

        if url:
            job.payment_link = url
            job.region = region_resolved
            self._job_log(job, f"[rerun-link] success: {url}")
            # Persist payment_link + region (status không đổi)
            if self._job_repo is not None:
                try:
                    repo = self._job_repo
                    jid = job.id
                    new_link = url
                    new_region = region_resolved

                    def _persist():
                        with repo.engine.transaction() as conn:
                            conn.execute(
                                "UPDATE jobs SET payment_link = ?, region = ? WHERE id = ?",
                                (new_link, new_region, jid),
                            )

                    await repo.engine.run_sync(_persist)
                except Exception as exc:
                    _log.warning("rerun-link: persist payment_link failed for %s: %s", job_id, exc)
            self._broadcast_job(job)
            try:
                settings = load_settings()
                _append_link_log(
                    session_dir=runtime_session_dir(settings),
                    payment_link=url,
                )
            except Exception:
                pass
            return True

        msg = f"[rerun-link] failed: {last_err}" if last_err else "[rerun-link] failed: unknown"
        self._job_log(job, msg)
        self._broadcast_job(job)
        return True

    def list_jobs(self) -> list[dict[str, Any]]:
        return [self.jobs[jid].to_dict() for jid in self.order if jid in self.jobs]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return job.to_dict_full() if job else None

    def get_log(self, job_id: str) -> list[str]:
        job = self.jobs.get(job_id)
        return list(job.log_lines) if job else []

    def get_secrets_map(self) -> dict[str, dict[str, Any]]:
        """Trả map job_id → {password, secret, first_code, session_path} cho mọi job.

        Dùng cho UI render Success pane một lần thay vì fetch detail từng job.
        Endpoint gọi method này phải có auth gate.
        """
        return {
            jid: self.jobs[jid].to_dict_secrets()
            for jid in self.order
            if jid in self.jobs
        }

    def _spawn(self, job: Job) -> None:
        """Legacy: chỉ dùng cho internal retry trực tiếp (không qua queue)."""
        task = asyncio.create_task(self._run_job_with_timeout(job))
        self._tasks[job.id] = task

    async def _run_job_with_timeout(self, job: Job) -> None:
        """Wrap _run_job với timeout. Kill nếu vượt job_timeout."""
        # Track task để có thể cancel từ bên ngoài
        self._tasks[job.id] = asyncio.current_task()  # type: ignore[arg-type]
        try:
            # Kiểm tra nếu là retry-2fa-only
            retry_2fa_only = getattr(job, '_retry_2fa_only', False)
            if hasattr(job, '_retry_2fa_only'):
                del job._retry_2fa_only  # type: ignore[attr-defined]

            # Debug mode + headed → không timeout (chờ user cancel)
            timeout = None if (self._debug and not self._headless) else self._job_timeout

            if retry_2fa_only:
                await asyncio.wait_for(self._run_2fa_only_inner(job), timeout=timeout)
            elif timeout is None:
                await self._run_job(job)
            else:
                # Signup path: deadline GIA HẠN theo checkpoint OTP. base phủ trọn
                # thời gian chờ OTP; sau khi lấy được OTP, job luôn còn
                # SIGNUP_POST_OTP_GRACE giây để hoàn tất → không kill ngay sau khi
                # đã có OTP. Raise asyncio.TimeoutError như cũ nếu vượt deadline.
                loop = asyncio.get_event_loop()
                base = max(float(timeout), SIGNUP_BASE_TIMEOUT_FLOOR)
                job._effective_timeout = base  # type: ignore[attr-defined]
                deadline_holder = [loop.time() + base]
                job._on_checkpoint = make_otp_grace_checkpoint(  # type: ignore[attr-defined]
                    deadline_holder, SIGNUP_POST_OTP_GRACE, loop
                )
                try:
                    await await_with_extendable_deadline(
                        self._run_job(job), deadline_holder, loop=loop,
                    )
                finally:
                    job._on_checkpoint = None  # type: ignore[attr-defined]
        except asyncio.TimeoutError:
            _eff = getattr(job, "_effective_timeout", self._job_timeout)
            error_msg = f"timeout {_eff:.0f}s exceeded — killed (post-OTP grace {SIGNUP_POST_OTP_GRACE:.0f}s)"
            fatal_line = f"[fatal] job timeout {_eff:.0f}s — killed"
            if await self._persist_status(job, "error", error=error_msg, log_line=fatal_line):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, fatal_line, persisted=True)
                self._broadcast_job(job)
        except asyncio.CancelledError:
            # Shutdown path: recover_interrupted() đã ghi running→queued,
            # KHÔNG ghi đè cancelled vào DB.
            if not self._shutting_down and job.id in self.jobs:
                if await self._persist_status(job, "cancelled"):
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    self._broadcast_job(job)
            raise
        finally:
            self._tasks.pop(job.id, None)
            if job.status == "error" and job.id in self.jobs:
                await self._maybe_auto_retry(job)

    def _spawn_2fa_only(self, job: Job) -> None:
        """Legacy — không dùng trực tiếp nữa, retry qua queue."""
        job._retry_2fa_only = True  # type: ignore[attr-defined]
        self._ensure_workers()
        self._job_queue.put_nowait(job.id)

    async def _run_2fa_only_inner(self, job: Job) -> None:
        """Chạy Phase 2 (enable 2FA) khi signup đã có session_path."""
        try:
            if job.id not in self.jobs:
                return
            if not await self._persist_status(job, "running"):
                # Transient SQLite fail — requeue với bounded retry
                retries = self._persist_running_retries.get(job.id, 0) + 1
                if retries <= self._persist_running_max_retries:
                    self._persist_running_retries[job.id] = retries
                    _log.warning(
                        "persist running failed for 2fa-only job %s — requeue (attempt %d/%d)",
                        job.id, retries, self._persist_running_max_retries,
                    )
                    await asyncio.sleep(min(retries * 2.0, 6.0))
                    job._retry_2fa_only = True  # type: ignore[attr-defined]
                    self._job_queue.put_nowait(job.id)
                else:
                    # Exhausted retries — re-enqueue so job isn't permanently stuck.
                    # Job stays queued in both memory and DB (Req 10.3/10.4 respected).
                    # Reset counter so next pickup starts fresh — gives SQLite time to recover.
                    _log.critical(
                        "persist running failed for 2fa-only job %s after %d retries — "
                        "re-enqueueing with extended delay (SQLite may recover)",
                        job.id, retries,
                    )
                    self._persist_running_retries.pop(job.id, None)
                    # Detached task — không bị wait_for(job_timeout) cancel khi sleep.
                    self._schedule_delayed_requeue(job.id, 30.0, retry_2fa_only=True)
                return
            self._persist_running_retries.pop(job.id, None)
            job.status = "running"
            job.started_at = time.time()
            self._broadcast_job(job)

            def log(msg: str) -> None:
                self._job_log(job, msg)

            # Đọc access_token từ session.json đã save
            if not job.session_path or not Path(job.session_path).exists():
                error_msg = "session file mất, không retry 2FA được"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                return

            try:
                sdata = json.loads(Path(job.session_path).read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                error_msg = f"session file corrupt: {exc}"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                return

            access_token = sdata.get("access_token")
            if not access_token:
                error_msg = "session file thiếu access_token"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                return

            log("[2fa] retry-only: dùng session đã có")
            # Đọc pending enrollment từ DB — nếu enroll trước đó đã OK nhưng
            # activate fail → tái dùng secret/factor_id thay vì enroll lại
            # (server đã có active factor → conflict loop).
            pending: dict | None = None
            if self._session_repo is not None:
                try:
                    pending = await asyncio.to_thread(
                        self._session_repo.get_mfa_pending, job.email,
                    )
                    if pending:
                        log(
                            f"[2fa] dùng pending enrollment factor_id="
                            f"{(pending.get('factor_id') or '')[:20]}"
                        )
                except Exception as exc_pending:
                    _log.warning(
                        "load mfa_pending for %s failed: %s — sẽ enroll mới",
                        job.email, exc_pending,
                    )

            on_enroll_cb = _make_on_enroll_callback(
                self._session_repo, email=job.email, log=log,
            )
            # Branch B resumable: KHÔNG chạy _begin_job_proxy → acquire 1 lần ở đây
            # (giữ proxy invariant trên resume, F-T). Helper gate `use_proxy` +
            # set transient fields cho mark_dead.
            twofa_url, _twofa_line = await self._resolve_proxy_for_job(job, log)
            try:
                mfa_result = await enable_2fa(
                    access_token=access_token,
                    cookies=sdata.get("cookies"),
                    proxy=twofa_url,
                    pending_enrollment=pending,
                    on_enroll=on_enroll_cb,
                    log=log,
                )
            except MfaError as exc:
                # Persist partial_state nếu enroll OK nhưng activate fail.
                # Lần retry sau sẽ tái dùng pending để bypass enroll.
                _persist_partial_state_sync(
                    self._session_repo,
                    email=job.email,
                    partial_state=exc.partial_state,
                    log=log,
                )
                error_msg = f"2fa: {exc}"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                return

            session_path = Path(job.session_path)
            two_fa_path = session_path.with_suffix(".2fa.json")
            two_fa_path.write_text(
                json.dumps({
                    "email": job.email,
                    "user_id": job.user_id,
                    "two_factor": mfa_result,
                }, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            # Merge two_factor vào file session chính (1 file/account, dễ downstream parse)
            try:
                existing = json.loads(session_path.read_text(encoding="utf-8"))
                existing["two_factor"] = mfa_result
                session_path.write_text(
                    json.dumps(existing, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception as exc_merge:
                _log.warning("merge two_factor into session JSON failed for %s: %s", job.email, exc_merge)

            # Persist 2FA vào session_results SQLite (fail-fast)
            if self._session_repo is not None:
                try:
                    self._session_repo.update_2fa(job.email, mfa_result)
                except Exception as exc_db:
                    error_msg = f"2fa persist failed: {exc_db}"
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._broadcast_job(job)
                    return
                # 2FA đã persist OK → clear mfa_pending (idempotent, best-effort).
                try:
                    await asyncio.to_thread(
                        self._session_repo.clear_mfa_pending, job.email,
                    )
                except Exception as exc_clear:
                    _log.warning(
                        "clear_mfa_pending for %s failed (non-fatal): %s",
                        job.email, exc_clear,
                    )

            job.secret = mfa_result.get("secret")
            job.first_code = mfa_result.get("first_code")

            # Append to aggregated accounts.txt (best-effort, không fail job nếu IO lỗi)
            if job.secret and job.password:
                try:
                    settings = load_settings()
                    _append_account_log(
                        session_dir=runtime_session_dir(settings),
                        email=job.email,
                        password=job.password,
                        totp_secret=job.secret,
                    )
                except Exception as exc_log:
                    _log.warning("append accounts.txt failed for %s: %s", job.email, exc_log)

            # Check eligible coupons & payment methods (TRIAL 0Đ, MOMO TRIAL 0Đ, APPLE PAY, GPAY, CARD, LINK)
            await self._check_job_coupons(
                job,
                access_token=access_token,
                cookies=sdata.get("cookies"),
            )

            if await self._persist_status(
                job,
                "success",
                secret=job.secret,
                first_code=job.first_code,
                session_data=json.dumps(job.session_data, ensure_ascii=False) if job.session_data else None,
            ):
                job.status = "success"
                job.finished_at = time.time()
                self._broadcast_job(job)

        except asyncio.CancelledError:
            if not self._shutting_down and job.id in self.jobs:
                if await self._persist_status(job, "cancelled"):
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    self._broadcast_job(job)
            raise
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            fatal_line = f"[fatal] {error_msg}"
            if await self._persist_status(job, "error", error=error_msg, log_line=fatal_line):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, fatal_line, persisted=True)
                self._broadcast_job(job)

    async def _persist_signup_failure(self, job: Job, error_msg: str) -> None:
        """Mark job error sau signup fail. Fail-safe 3 tầng:

        Tầng 1 (preferred): atomic combo.mark_failure + job.update_status trong 1 tx.
        Tầng 2 (fallback):  _persist_status(error) đơn lẻ, kèm log warning combo.
        Tầng 3 (last resort): UPDATE memory + broadcast SSE để UI không kẹt "running".
                              DB sẽ tự recover ở lần restart kế (running → queued).

        Tránh trường hợp memory state = "running" mãi khi DB transient down.
        """
        # Tầng 1: atomic
        atomic_ok = False
        if self._job_repo is not None:
            try:
                engine = self._job_repo.engine
                combo_repo = self._combo_repo
                mail_mode = job.mail_mode
                email = job.email
                jid = job.id

                def _persist_failure_atomic() -> None:
                    with engine.transaction():
                        if combo_repo is not None and mail_mode in _OUTLOOK_COMBO_MODES:
                            combo_repo.mark_failure(email, error_msg)
                        self._job_repo.update_status(jid, "error", error=error_msg)

                await engine.run_sync(_persist_failure_atomic)
                atomic_ok = True
            except Exception as exc_db:
                _log.warning(
                    "atomic signup failure persist failed for job %s (%s): %s — fallback split persist",
                    job.id, job.email, exc_db,
                )

        if atomic_ok:
            job.status = "error"
            job.error = error_msg
            job.finished_at = time.time()
            self._broadcast_job(job)
            return

        # Tầng 2: split persist (combo best-effort, job status fail-safe)
        if self._combo_repo is not None and job.mail_mode in _OUTLOOK_COMBO_MODES:
            try:
                self._combo_repo.mark_failure(job.email, error_msg)
            except Exception as exc_db:
                _log.warning(
                    "combo mark_failure (fallback) failed for %s: %s",
                    job.email, exc_db,
                )

        if await self._persist_status(job, "error", error=error_msg):
            job.status = "error"
            job.error = error_msg
            job.finished_at = time.time()
            self._broadcast_job(job)
            return

        # Tầng 3: DB hoàn toàn fail → mutate memory + broadcast để UI không kẹt.
        # Recovery (running→queued) ở lần restart sẽ đưa job về queued, user retry.
        _log.critical(
            "DB persist totally failed for job %s (%s) — marking memory error to unstick UI. "
            "Restart sẽ recover qua running→queued: %s",
            job.id, job.email, error_msg,
        )
        job.status = "error"
        job.error = f"{error_msg} [DB persist failed — sẽ recover khi restart]"
        job.finished_at = time.time()
        self._broadcast_job(job)

    @staticmethod
    def _is_gmail94_placeholder(email: str | None) -> bool:
        value = (email or "").strip().lower()
        return not value or value.endswith("@gmail94.invalid")

    async def _prepare_gmail94_job(self, job: Job, log) -> Gmail94MailProvider | None:
        """Buy or reuse Gmail94 mail before any proxy/browser work begins."""
        if job.mail_mode != "gmail94":
            return None

        row = self._job_repo.get_by_id(job.id) if self._job_repo is not None else None
        if self._job_repo is not None and row is None:
            raise RuntimeError("Gmail94 job không tồn tại trong DB; manual review required")
        if row is not None:
            job.email = row.get("email") or job.email
            job.mail_order_id = row.get("mail_order_id")
            job.mail_service = row.get("mail_service")

        api_key = self._settings_repo.get("mail_mode.gmail94_api_key") if self._settings_repo else None
        if not isinstance(api_key, str) or not api_key.strip():
            raise RuntimeError("Chưa cấu hình API key Gmail94 trong Settings")
        gateway = self._gmail94_gateway_factory(api_key)

        if job.mail_order_id:
            if self._is_gmail94_placeholder(job.email):
                raise RuntimeError(
                    "Gmail94 order có email placeholder; manual review required, không mua lại"
                )
            service = job.mail_service or "chatgpt"
            if service != "chatgpt":
                raise RuntimeError("Gmail94 service không hợp lệ; manual review required")
            log(f"[gmail94] reuse order {job.mail_order_id}")
            return Gmail94MailProvider(gateway, order_id=job.mail_order_id, service=service)

        purchase: Gmail94Purchase | None = getattr(job, "_pending_gmail94_purchase", None)
        if purchase is None:
            job._gmail94_purchase_suppressed = True  # type: ignore[attr-defined]
            log("[gmail94] purchasing email")
            purchase = await gateway.purchase_email()
            job._pending_gmail94_purchase = purchase  # type: ignore[attr-defined]

        if self._job_repo is not None:
            self._job_repo.attach_mail_order(
                job.id,
                email=purchase.email,
                order_id=purchase.order_id,
                service=purchase.service,
            )
        job.email = purchase.email
        job.mail_order_id = purchase.order_id
        job.mail_service = purchase.service
        job._gmail94_purchase_suppressed = False  # type: ignore[attr-defined]
        if hasattr(job, "_pending_gmail94_purchase"):
            del job._pending_gmail94_purchase  # type: ignore[attr-defined]
        self._broadcast_job(job)
        log(f"[gmail94] order persisted for {job.email}")
        return Gmail94MailProvider(
            gateway,
            order_id=job.mail_order_id,
            service=job.mail_service or "chatgpt",
        )

    async def _run_job(self, job: Job) -> None:
        try:
            if job.id not in self.jobs:
                return  # đã bị remove trước khi tới lượt
            if not await self._persist_status(job, "running"):
                # Transient SQLite fail — requeue với bounded retry
                retries = self._persist_running_retries.get(job.id, 0) + 1
                if retries <= self._persist_running_max_retries:
                    self._persist_running_retries[job.id] = retries
                    _log.warning(
                        "persist running failed for job %s — requeue (attempt %d/%d)",
                        job.id, retries, self._persist_running_max_retries,
                    )
                    await asyncio.sleep(min(retries * 2.0, 6.0))  # backoff
                    self._job_queue.put_nowait(job.id)
                else:
                    # Exhausted retries — do NOT mutate memory or broadcast (Req 10.3/10.4).
                    # Re-enqueue so job isn't permanently stuck in dead state.
                    # Job stays queued in both memory and DB (Req 10.3/10.4 respected).
                    # Reset counter — gives SQLite time to recover between cycles.
                    _log.critical(
                        "persist running failed for job %s after %d retries — "
                        "re-enqueueing with extended delay (SQLite may recover)",
                        job.id, retries,
                    )
                    self._persist_running_retries.pop(job.id, None)
                    # Detached task — không bị wait_for(job_timeout) cancel khi sleep.
                    self._schedule_delayed_requeue(job.id, 30.0)
                return
            # Persist succeeded — clear retry counter
            self._persist_running_retries.pop(job.id, None)
            job.status = "running"
            job.started_at = time.time()
            self._broadcast_job(job)

            def log(msg: str) -> None:
                self._job_log(job, msg)

            log(f"[mode] {job.mail_mode}")
            gmail94_provider = await self._prepare_gmail94_job(job, log)
            job_proxy = await self._begin_job_proxy(job, log)

            # Build SignupRequest qua registry spec
            spec = get_spec(job.mail_mode)
            parsed = (
                ParsedLine(email=job.email, raw=job.email)
                if job.mail_mode == "gmail94"
                else spec.parse_line(job.combo)
            )
            request = spec.build_request(
                parsed,
                worker_config=getattr(job, '_worker_config', None),
                password=job.password or getattr(job, '_default_password', None),
                headless=self._headless,
                keep_browser_open=self._debug and not self._headless,
                proxy=job_proxy,
                reg_mode=job.reg_mode,
            )
            # Hydrate mfa_inline từ Settings Store (single source of truth).
            request.mfa_inline = self._mfa_inline
            multilogin_config = None
            if job.reg_mode == "multilogin":
                if self._settings_repo is None:
                    raise RuntimeError("[Multilogin] Settings Store chưa sẵn sàng")
                # Token chỉ đi qua tham số run_signup, không nằm trong SignupRequest.
                multilogin_config = load_multilogin_config(self._settings_repo)
            result: SignupResult = await run_signup(
                request, log=log, combo_repo=self._combo_repo,
                on_checkpoint=getattr(job, "_on_checkpoint", None),
                mail_provider_override=gmail94_provider,
                multilogin_config=multilogin_config,
            )

            # Update job email nếu đã resolve từ API (URL-only gmail_advanced)
            if result.email and result.email != job.email:
                old_email = job.email
                # Persist resolved email vào SQLite TRƯỚC khi mutate memory/broadcast.
                # Nếu persist fail → giữ email cũ (nhất quán DB↔memory).
                if self._job_repo is not None:
                    try:
                        self._job_repo.update_email(job.id, result.email)
                    except Exception as exc:
                        _log.error(
                            "Failed to persist resolved email %s→%s for job %s: %s — keeping old email",
                            old_email, result.email, job.id, exc,
                        )
                        # Don't mutate memory, don't broadcast — email stays as old
                        result.email = old_email  # ensure downstream uses consistent email
                    else:
                        job.email = result.email
                        self._broadcast_job(job)
                else:
                    job.email = result.email
                    self._broadcast_job(job)

            if not result.success:
                error_msg = result.error or "signup failed"
                self._note_proxy_failure(job, error_msg)
                await self._persist_signup_failure(job, error_msg)
                return

            # Lưu session JSON
            settings = load_settings()
            session_path = (
                runtime_session_dir(settings)
                / f"signup-{datetime.now():%Y%m%d-%H%M%S}-{job.email.replace('@', '_at_')}.json"
            )
            session_path.write_text(
                json.dumps(result.model_dump(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            job.session_path = str(session_path)
            job.user_id = result.user_id
            job.password = result.password

            # Persist session result + mark combo success vào SQLite (atomic)
            # Fail-safe 3 tầng để job không kẹt "running" khi DB transient down.
            # Session file đã save (line trên) — DB fail không mất session data.
            if self._session_repo is not None:
                engine = self._session_repo.engine
                session_repo = self._session_repo
                combo_repo = self._combo_repo
                mail_mode = job.mail_mode
                email = job.email
                session_data = {
                    "email": result.email,
                    "password": result.password,
                    "name": result.name,
                    "age": result.age,
                    "user_id": result.user_id,
                    "account_id": result.account_id,
                    "session_token": result.session_token,
                    "access_token": result.access_token,
                    "cookies": result.cookies,
                    "phase1_seconds": result.phase1_seconds,
                    "phase2_seconds": result.phase2_seconds,
                    "otp_seconds": result.otp_seconds,
                }

                def _persist_success():
                    with engine.transaction():
                        session_repo.create(session_data)
                        if combo_repo is not None and mail_mode in _OUTLOOK_COMBO_MODES:
                            combo_repo.mark_success(email)

                try:
                    await engine.run_sync(_persist_success)
                except Exception as exc_db:
                    # Session file đã save xuống disk → vẫn có thể recover.
                    # Mark job error trong DB nếu được; nếu không, mark memory error
                    # để UI không kẹt running. Restart sẽ đưa lại queued cho retry.
                    error_msg = f"session persist failed: {exc_db}"
                    _log.error(
                        "session_results persist failed for job %s (%s): %s",
                        job.id, job.email, exc_db,
                    )
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._broadcast_job(job)
                    else:
                        _log.critical(
                            "DB totally failed for job %s — memory error fallback to unstick UI",
                            job.id,
                        )
                        job.status = "error"
                        job.error = f"{error_msg} [DB persist failed — sẽ recover khi restart]"
                        job.finished_at = time.time()
                        self._broadcast_job(job)
                    return

                # session-cookie-cache: lưu record để lần sau tái dùng (SAVE-ONLY,
                # reg không reuse). Best-effort — lỗi cache KHÔNG làm fail job.
                try:
                    from session_provider import get_session_provider
                    _prov = get_session_provider()
                    if _prov is not None:
                        _prov.save_login_result(result, proxy=None,
                                                log=lambda m: self._job_log(job, m))
                except Exception as exc_sc:  # noqa: BLE001
                    _log.warning("session-cache save (reg) failed for %s: %s", job.email, exc_sc)
            elif self._combo_repo is not None and job.mail_mode in _OUTLOOK_COMBO_MODES:
                try:
                    self._combo_repo.mark_success(job.email)
                except Exception as exc_db:
                    _log.warning("combo mark_success failed for %s: %s", job.email, exc_db)

            # Phase 2: enable 2FA
            log("[2fa] enabling…")
            if not result.access_token:
                error_msg = "missing access_token, không thể enable 2FA"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                return

            try:
                mfa_result = result.two_factor
                if mfa_result is not None:
                    log("[2fa] dùng enroll inline (CF-clean) — skip enable_2fa Phase 2")
                else:
                    # Inline tắt / enroll fail → check coupon TRƯỚC khi enable_2fa (tránh activate_enrollment revoke token)
                    if result.coupon_info is None:
                        await self._check_job_coupons(
                            job,
                            access_token=result.access_token,
                            cookies=result.cookies,
                            account_id=result.account_id,
                        )
                    # Nếu inline đã enroll OK nhưng activate fail → pending để activate-only.
                    inline_partial = result.two_factor_partial
                    if inline_partial:
                        _persist_partial_state_sync(
                            self._session_repo,
                            email=job.email,
                            partial_state=inline_partial,
                            log=log,
                        )
                    mfa_result = await enable_2fa(
                        access_token=result.access_token,
                        cookies=result.cookies,
                        proxy=getattr(job, "_active_proxy", None),
                        pending_enrollment=inline_partial,
                        on_enroll=_make_on_enroll_callback(
                            self._session_repo, email=job.email, log=log,
                        ),
                        log=log,
                    )
            except MfaError as exc:
                _persist_partial_state_sync(
                    self._session_repo,
                    email=job.email,
                    partial_state=exc.partial_state,
                    log=log,
                )
                error_msg = f"2fa: {exc}"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._broadcast_job(job)
                return

            # Lưu .2fa.json kèm
            two_fa_path = session_path.with_suffix(".2fa.json")
            two_fa_path.write_text(
                json.dumps({
                    "email": job.email,
                    "user_id": job.user_id,
                    "two_factor": mfa_result,
                }, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            # Merge two_factor vào file session chính (1 file/account, dễ downstream parse)
            try:
                existing = json.loads(session_path.read_text(encoding="utf-8"))
                existing["two_factor"] = mfa_result
                session_path.write_text(
                    json.dumps(existing, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception as exc_merge:
                _log.warning("merge two_factor into session JSON failed for %s: %s", job.email, exc_merge)

            # Persist 2FA vào session_results SQLite (fail-fast: 2FA persist failure → job error)
            if self._session_repo is not None:
                try:
                    self._session_repo.update_2fa(job.email, mfa_result)
                except Exception as exc_db:
                    error_msg = f"2fa persist failed: {exc_db}"
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._broadcast_job(job)
                    return
                # 2FA đã persist OK → clear mfa_pending (idempotent, best-effort).
                try:
                    await asyncio.to_thread(
                        self._session_repo.clear_mfa_pending, job.email,
                    )
                except Exception as exc_clear:
                    _log.warning(
                        "clear_mfa_pending for %s failed (non-fatal): %s",
                        job.email, exc_clear,
                    )

            job.secret = mfa_result.get("secret")
            job.first_code = mfa_result.get("first_code")

            # Append to aggregated accounts.txt
            if job.secret and job.password:
                try:
                    settings = load_settings()
                    _append_account_log(
                        session_dir=runtime_session_dir(settings),
                        email=job.email,
                        password=job.password,
                        totp_secret=job.secret,
                    )
                except Exception as exc_log:
                    _log.warning("append accounts.txt failed for %s: %s", job.email, exc_log)

            # Post-reg optional steps
            if self._post_reg_get_session or self._post_reg_get_link:
                await self._post_reg_steps(job, result)

            # Check eligible coupons & payment methods (Plus + Team 1M Free)
            if job.coupon_info is None:
                await self._check_job_coupons(
                    job,
                    access_token=result.access_token,
                    cookies=result.cookies,
                    account_id=result.account_id,
                    precomputed=result.coupon_info,
                )

            if await self._persist_status(
                job, "success",
                password=job.password, secret=job.secret,
                first_code=job.first_code, user_id=job.user_id,
                session_path=job.session_path, payment_link=job.payment_link,
                region=job.region,
                session_data=json.dumps(job.session_data, ensure_ascii=False) if job.session_data else None,
            ):
                job.status = "success"
                job.finished_at = time.time()
                self._broadcast_job(job)

        except asyncio.CancelledError:
            if not self._shutting_down and job.id in self.jobs:
                if await self._persist_status(job, "cancelled"):
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    self._broadcast_job(job)
            raise
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            fatal_line = f"[fatal] {error_msg}"
            if await self._persist_status(job, "error", error=error_msg, log_line=fatal_line):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, fatal_line, persisted=True)
                self._broadcast_job(job)

    async def _check_job_coupons(
        self,
        job: Job,
        *,
        access_token: str | None,
        cookies: list | None,
        account_id: str | None = None,
        precomputed: dict[str, Any] | None = None,
    ) -> None:
        """Kiểm tra eligible coupon (Plus + Team 1M Free) và phương thức thanh toán."""
        try:
            c_info: dict[str, Any] | None = precomputed if isinstance(precomputed, dict) else None
            if c_info is None:
                if not access_token:
                    return
                self._job_log(job, "[coupon] checking eligible coupons & payment methods (Plus + Team 1M Free)...")
                from coupon_check import check_account_coupons

                c_info = await check_account_coupons(
                    access_token,
                    cookies=cookies,
                    proxy=getattr(job, "_active_proxy", None),
                    region=job.region or self._post_reg_link_region or "VN",
                    account_id=account_id,
                    timeout=20.0,
                    log=lambda m: self._job_log(job, m),
                )
            if isinstance(c_info, dict):
                job.coupon_info = c_info
                job.coupon_badges = [str(b) for b in (c_info.get("badges") or []) if str(b).strip()]
                if not isinstance(job.session_data, dict):
                    job.session_data = {}
                job.session_data["coupon_info"] = c_info
                if job.session_path and Path(job.session_path).exists():
                    try:
                        p = Path(job.session_path)
                        existing = json.loads(p.read_text(encoding="utf-8"))
                        if isinstance(existing, dict):
                            existing["coupon_info"] = c_info
                            p.write_text(
                                json.dumps(existing, indent=2, ensure_ascii=False),
                                encoding="utf-8",
                            )
                    except Exception:
                        pass
        except Exception as exc:
            self._job_log(job, f"[coupon] check skipped: {exc}")

    async def _post_reg_steps(self, job: Job, result: SignupResult) -> None:
        """Execute enabled post-reg toggles — song song khi cả 2 bật.

        Mỗi step độc lập: lỗi 1 step không ảnh hưởng step khác và không làm fail
        overall job (reg+2FA đã thành công).
        """
        coros = []
        if self._post_reg_get_session:
            coros.append(self._post_reg_fetch_session(job, result.cookies))
        if self._post_reg_get_link:
            coros.append(self._post_reg_fetch_link(job, result.access_token))
        if coros:
            await asyncio.gather(*coros)

    async def _post_reg_fetch_session(self, job: Job, cookies: list | None) -> None:
        """Post-reg: GET /api/auth/session bằng cookies đã có (HTTP only, không re-login)."""
        try:
            self._job_log(job, "[post-reg] fetching session...")
            from session_phase import fetch_session_via_http
            data = None
            for ses_attempt in range(1, 4):
                try:
                    data = await fetch_session_via_http(
                        cookies=cookies,
                        proxy=getattr(job, "_active_proxy", None),
                        timeout=30.0,
                    )
                    break
                except Exception as exc:
                    self._job_log(job, f"[post-reg] get-session attempt {ses_attempt} failed: {exc}")
                    if ses_attempt < 3:
                        await asyncio.sleep(2.0)
            if data:
                job.session_data = data
                user_email = (data.get("user") or {}).get("email", "?")
                self._job_log(job, f"[post-reg] session OK — user: {user_email}")
            else:
                self._job_log(job, "[post-reg] get-session failed after 3 attempts")
        except Exception as exc:
            self._job_log(job, f"[post-reg] get-session failed: {exc}")

    async def _post_reg_fetch_link(self, job: Job, access_token: str | None) -> None:
        """Post-reg: lấy payment link bằng access_token đã có (không re-login)."""
        try:
            self._job_log(job, "[post-reg] fetching payment link...")
            if not access_token:
                raise RuntimeError("access_token rỗng từ SignupResult")
            from payment_link import get_checkout_url, SessionExpiredError, CloudflareBlockedError
            region = job.region or self._post_reg_link_region
            self._job_log(job, f"[post-reg] region={region}")
            url = None
            for attempt in range(1, 3):
                try:
                    url = await asyncio.wait_for(
                        get_checkout_url(access_token, proxy=getattr(job, "_active_proxy", None), region=region),
                        timeout=30.0,
                    )
                    break
                except asyncio.TimeoutError:
                    self._job_log(job, f"[post-reg] get-link attempt {attempt}/2 timeout 30s")
                except SessionExpiredError as exc:
                    self._job_log(job, f"[post-reg] get-link: session expired — no retry: {exc}")
                    break
                except CloudflareBlockedError as exc:
                    self._job_log(job, f"[post-reg] get-link: cloudflare block — no retry: {exc}")
                    break
                except Exception as exc:
                    self._job_log(job, f"[post-reg] get-link attempt {attempt}/2 failed: {exc}")
                if attempt < 2:
                    await asyncio.sleep(1.5)
            if url:
                job.payment_link = url
                self._job_log(job, f"[post-reg] payment link: {url}")
                try:
                    settings = load_settings()
                    _append_link_log(
                        session_dir=runtime_session_dir(settings),
                        payment_link=url,
                    )
                except Exception:
                    pass
        except Exception as exc:
            self._job_log(job, f"[post-reg] get-link failed: {exc}")


# Singleton
_manager: JobManager | None = None


def get_manager(
    job_repo: "JobRepository | None" = None,
    combo_repo: "ComboRepository | None" = None,
    session_repo: "SessionResultRepository | None" = None,
    settings_repo: "SettingsRepository | None" = None,
) -> JobManager:
    global _manager
    if _manager is None:
        _manager = JobManager(
            max_concurrent=1,
            job_repo=job_repo,
            combo_repo=combo_repo,
            session_repo=session_repo,
            settings_repo=settings_repo,
        )
        # Recovery: load persisted SIGNUP jobs from SQLite on first creation
        if job_repo is not None:
            try:
                recovered = job_repo.recover_interrupted()
            except Exception as exc:
                _log.warning("Job recovery from SQLite failed: %s", exc)
                recovered = []
            # Load completed jobs (success/error/cancelled) for UI history
            try:
                completed = job_repo.list_completed()
            except Exception as exc:
                _log.warning("Loading completed jobs from SQLite failed: %s", exc)
                completed = []
            # Add completed jobs first (historical), then recovered (active)
            # Filter by job_type='signup' — session/link jobs handled by their own managers
            # Sort ALL toàn cục theo created_at để preserve original creation order
            all_rows: list[tuple[dict, bool]] = [
                (row, False) for row in completed if row.get("job_type", "signup") == "signup"
            ] + [
                (row, True) for row in recovered if row.get("job_type", "signup") == "signup"
            ]
            all_rows.sort(key=lambda x: x[0].get("created_at", 0))

            for row, is_recovered in all_rows:
                # Deserialize session_data JSON nếu có
                raw_sd = row.get("session_data")
                _session_data: dict[str, Any] | None = None
                if raw_sd and isinstance(raw_sd, str):
                    try:
                        _session_data = json.loads(raw_sd)
                    except (json.JSONDecodeError, ValueError):
                        pass

                _reg_mode = row.get("reg_mode", "browser")
                if _reg_mode not in ("browser", "multilogin", "pure_request"):
                    _reg_mode = "browser"

                if is_recovered:
                    job = Job(
                        id=row["id"],
                        email=row["email"],
                        combo=row["combo"],
                        mail_mode=row.get("mail_mode", "outlook"),
                        reg_mode=_reg_mode,
                        mail_order_id=row.get("mail_order_id"),
                        mail_service=row.get("mail_service"),
                        status="queued",
                        error=row.get("error"),
                        password=row.get("password"),
                        secret=row.get("secret"),
                        first_code=row.get("first_code"),
                        user_id=row.get("user_id"),
                        session_path=row.get("session_path"),
                        payment_link=row.get("payment_link"),
                        region=row.get("region"),
                        session_data=_session_data,
                        created_at=row["created_at"],
                        started_at=None,
                        finished_at=row.get("finished_at"),
                    )
                    # B6 fix: nếu Phase1+2 đã xong (session_path đã lưu) nhưng
                    # 2FA chưa enroll (secret rỗng) → recovery phải resume vào
                    # nhánh 2FA-only thay vì chạy lại full signup. Không gán
                    # flag này → worker sẽ register email đã tồn tại → 409 →
                    # loop screen detection cho tới khi timeout 240s.
                    if row.get("session_path") and not row.get("secret"):
                        job._retry_2fa_only = True  # type: ignore[attr-defined]
                else:
                    job = Job(
                        id=row["id"],
                        email=row["email"],
                        combo=row["combo"],
                        mail_mode=row.get("mail_mode", "outlook"),
                        reg_mode=_reg_mode,
                        mail_order_id=row.get("mail_order_id"),
                        mail_service=row.get("mail_service"),
                        status=row["status"],
                        error=row.get("error"),
                        password=row.get("password"),
                        secret=row.get("secret"),
                        first_code=row.get("first_code"),
                        user_id=row.get("user_id"),
                        session_path=row.get("session_path"),
                        payment_link=row.get("payment_link"),
                        region=row.get("region"),
                        session_data=_session_data,
                        created_at=row["created_at"],
                        started_at=row.get("started_at"),
                        finished_at=row.get("finished_at"),
                    )
                # Load log lines for this job
                try:
                    log_rows = job_repo.get_logs(row["id"])
                    job.log_lines = [lr["line"] for lr in log_rows]
                except Exception as exc:
                    _log.warning("Failed to load logs for job %s: %s", row["id"], exc)
                _manager.jobs[job.id] = job
                _manager.order.append(job.id)
                if is_recovered:
                    _manager._job_queue.put_nowait(job.id)
            loaded_total = len(completed) + len(recovered)
            if loaded_total:
                _log.info(
                    "Loaded %d job(s) from SQLite (%d completed, %d to recover)",
                    loaded_total, len(completed), len(recovered),
                )
                _manager._ensure_workers()
    return _manager


# ─────────────────────────────────────────────────────────────────────
# SessionJobManager — Get Session feature
# ─────────────────────────────────────────────────────────────────────

from session_phase import SessionError, get_session  # noqa: E402


@dataclass
class SessionJob:
    id: str
    email: str
    password: str
    secret: str | None = None
    reg_mode: str = "browser"  # "pure_request" or "browser"
    status: JobStatus = "queued"
    log_lines: list[str] = field(default_factory=list)
    error: str | None = None
    session_data: dict[str, Any] | None = None  # full /api/auth/session JSON
    retry_count: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def _extract_plan_type(self) -> str | None:
        """Lấy account.planType từ session_data (nếu có).

        ChatGPT /api/auth/session trả về object có thể chứa `account.planType`
        ('free' / 'plus' / 'team' / ...). Chỉ trả về str non-empty, ngược lại None.
        """
        if not isinstance(self.session_data, dict):
            return None
        account = self.session_data.get("account")
        if not isinstance(account, dict):
            return None
        pt = account.get("planType")
        if not isinstance(pt, str):
            return None
        pt = pt.strip()
        return pt or None

    def _extract_coupon_badges(self) -> list[str]:
        if not isinstance(self.session_data, dict):
            return []
        ci = self.session_data.get("coupon_info")
        if isinstance(ci, dict) and isinstance(ci.get("badges"), list):
            raw = [str(b) for b in ci["badges"] if str(b).strip()]
            return _normalize_coupon_badges_from_info(raw, ci)
        return []

    def _extract_cpa_file(self) -> str | None:
        if not isinstance(self.session_data, dict):
            return None
        cf = self.session_data.get("cpa_file")
        return str(cf).strip() if isinstance(cf, str) and cf.strip() else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "status": self.status,
            "error": self.error,
            "has_session": self.session_data is not None,
            "plan_type": self._extract_plan_type(),
            "coupon_badges": self._extract_coupon_badges(),
            "cpa_file": self._extract_cpa_file(),
            "retry_count": self.retry_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": (
                (self.finished_at or time.time()) - self.started_at if self.started_at else None
            ),
            "log_count": len(self.log_lines),
        }

    def to_dict_full(self) -> dict[str, Any]:
        d = self.to_dict()
        d["log_lines"] = list(self.log_lines)
        d["session_data"] = self.session_data
        return d

    def to_dict_secrets(self) -> dict[str, Any]:
        access_tok = (
            self.session_data.get("accessToken")
            if isinstance(self.session_data, dict)
            else None
        )
        return {
            "password": self.password,
            "secret": self.secret,
            "access_token": access_tok if isinstance(access_tok, str) else None,
        }


class SessionJobManager:
    """Quản lý Get Session jobs — worker pool pattern tương tự JobManager.

    Persist vào SQLite qua JobRepository (job_type='session').
    Recovery sau restart qua recover_interrupted().
    """

    def __init__(self, *, max_concurrent: int = 1, job_repo: "JobRepository | None" = None):
        self.jobs: dict[str, SessionJob] = {}
        self.order: list[str] = []
        self._max = max_concurrent
        self._headless = True
        self._debug = False
        self._job_timeout = _DEFAULT_JOB_TIMEOUT
        self._tasks: dict[str, asyncio.Task] = {}
        self._job_queue: asyncio.Queue[str] = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._worker_started = False
        self._shutting_down: bool = False
        self._persist_running_retries: dict[str, int] = {}
        self._persist_running_max_retries = 3
        self._delayed_requeue_tasks: dict[str, asyncio.Task] = {}
        self._job_repo: "JobRepository | None" = job_repo
        # Auto-retry & internal login attempts (cấu hình riêng trên tab Get Session)
        self._auto_retry: bool = False
        self._auto_retry_max: int = 0
        self._auto_retry_delay: float = 15.0
        self._login_attempts: int = 3
        self._cpa_export_enabled: bool = False
        self._cpa_auths_dir: str = r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths"
        # Stagger: random 5-10s giữa các start
        self._stagger_lock = asyncio.Lock()
        self._last_start_ts: float = 0.0
        self._stagger_min_seconds = 5.0
        self._stagger_max_seconds = 10.0

    @property
    def headless(self) -> bool:
        return self._headless

    def set_headless(self, value: bool) -> None:
        self._headless = bool(value)

    @property
    def debug(self) -> bool:
        return self._debug

    def set_debug(self, value: bool) -> None:
        self._debug = bool(value)

    @property
    def auto_retry(self) -> bool:
        return self._auto_retry

    @property
    def auto_retry_max(self) -> int:
        return self._auto_retry_max

    @property
    def auto_retry_delay(self) -> float:
        return self._auto_retry_delay

    @property
    def login_attempts(self) -> int:
        return self._login_attempts

    def set_login_attempts(self, n: int) -> None:
        if n < 1 or n > 5:
            raise ValueError("login_attempts phải trong [1, 5]")
        self._login_attempts = int(n)

    @property
    def cpa_export_enabled(self) -> bool:
        return self._cpa_export_enabled

    @property
    def cpa_auths_dir(self) -> str:
        return self._cpa_auths_dir

    def set_cpa_config(
        self,
        *,
        enabled: bool | None = None,
        auths_dir: str | None = None,
    ) -> None:
        if enabled is not None:
            self._cpa_export_enabled = bool(enabled)
        if auths_dir is not None and auths_dir.strip():
            self._cpa_auths_dir = auths_dir.strip()

    def set_auto_retry(self, enabled: bool, *, max_retries: int | None = None, delay: float | None = None) -> None:
        if max_retries is not None:
            clamped_max = max(0, min(int(max_retries), 10))
            self._auto_retry_max = clamped_max
            self._auto_retry = bool(enabled) and clamped_max > 0
        else:
            self._auto_retry = bool(enabled)
            if self._auto_retry and self._auto_retry_max <= 0:
                self._auto_retry_max = 1
        if delay is not None:
            self._auto_retry_delay = max(5.0, min(float(delay), 120.0))

    def apply_settings(self, settings: dict) -> None:
        """Hydrate fields from settings dict (startup boot). Prefer session.* over reg.*."""
        if "reg.headless" in settings:
            self._headless = bool(settings["reg.headless"])
        if "reg.debug" in settings:
            self._debug = bool(settings["reg.debug"])
        if "session.job_timeout" in settings:
            val = float(settings["session.job_timeout"])
            if 30 <= val <= 600:
                self._job_timeout = val
        elif "reg.job_timeout" in settings:
            val = float(settings["reg.job_timeout"])
            if 30 <= val <= 600:
                self._job_timeout = val
        _hydrate_proxy_pool_from_settings(settings)
        if "session.max_concurrent" in settings:
            val = int(settings["session.max_concurrent"])
            if 1 <= val <= 10:
                self._max = val
        elif "reg.max_concurrent" in settings:
            val = int(settings["reg.max_concurrent"])
            if 1 <= val <= 10:
                self._max = val
        if "session.auto_retry" in settings:
            self._auto_retry = bool(settings["session.auto_retry"])
        if "session.auto_retry_max" in settings:
            val = int(settings["session.auto_retry_max"])
            if 0 <= val <= 10:
                self._auto_retry_max = val
                if val == 0:
                    self._auto_retry = False
        if "session.auto_retry_delay" in settings:
            val = float(settings["session.auto_retry_delay"])
            if 5.0 <= val <= 120.0:
                self._auto_retry_delay = val
        if "session.login_attempts" in settings:
            val = int(settings["session.login_attempts"])
            if 1 <= val <= 5:
                self._login_attempts = val
        if "session.cpa_export_enabled" in settings:
            self._cpa_export_enabled = bool(settings["session.cpa_export_enabled"])
        if "session.cpa_auths_dir" in settings:
            val_dir = str(settings["session.cpa_auths_dir"] or "").strip()
            if val_dir:
                self._cpa_auths_dir = val_dir

    async def _maybe_auto_retry(self, job: SessionJob) -> bool:
        if not self._auto_retry:
            return False
        if _is_fatal_error(job.error):
            self._job_log(job, f"[auto-retry] combo lỗi fatal — không retry")
            return False
        if job.retry_count >= self._auto_retry_max:
            self._job_log(job, f"[auto-retry] đã retry {job.retry_count}/{self._auto_retry_max} lần — dừng")
            return False
        job.retry_count += 1
        delay = self._auto_retry_delay * job.retry_count
        self._job_log(job, f"[auto-retry] sẽ retry {job.retry_count}/{self._auto_retry_max} sau {delay:.0f}s")
        if not await self._persist_status(job, "queued"):
            return False
        job.status = "queued"
        job.error = None
        job.started_at = None
        job.finished_at = None
        self._broadcast_job(job)
        self._schedule_delayed_requeue(job.id, delay)
        return True

    def _ensure_workers(self) -> None:
        if not self._worker_started:
            self._worker_started = True
        self._workers = [t for t in self._workers if not t.done()]
        while len(self._workers) < self._max:
            task = asyncio.create_task(self._worker_loop())
            self._workers.append(task)
        while len(self._workers) > self._max:
            task = self._workers.pop()
            task.cancel()

    async def _worker_loop(self) -> None:
        try:
            while True:
                job_id = await self._job_queue.get()
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                if self._max > 1:
                    async with self._stagger_lock:
                        now = time.monotonic()
                        wait_min = self._last_start_ts + self._stagger_min_seconds - now
                        if wait_min > 0:
                            jitter = random.uniform(
                                self._stagger_min_seconds, self._stagger_max_seconds,
                            )
                            wait = max(wait_min, jitter)
                            self._last_start_ts = now + wait
                        else:
                            wait = 0.0
                            self._last_start_ts = now
                    if wait > 0:
                        self._job_log(job, f"[stagger] đợi {wait:.1f}s trước khi start")
                        deadline = time.monotonic() + wait
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(min(0.25, remaining))
                            cur = self.jobs.get(job_id)
                            if cur is None or cur.status != "queued":
                                break
                    cur = self.jobs.get(job_id)
                    if cur is None or cur.status != "queued":
                        continue
                inner = asyncio.create_task(self._run_job(job))
                self._tasks[job_id] = inner
                try:
                    await inner
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelled():
                        raise
                    if inner.cancelled():
                        # job bị cancel — worker tiếp tục vòng kế
                        continue
                    raise
                finally:
                    self._tasks.pop(job_id, None)
        except asyncio.CancelledError:
            pass

    @property
    def max_concurrent(self) -> int:
        return self._max

    def set_max_concurrent(self, n: int) -> None:
        if n < 1 or n > 10:
            raise ValueError("max_concurrent phải trong [1, 10]")
        self._max = n
        self._ensure_workers()

    @property
    def job_timeout(self) -> float:
        return self._job_timeout

    def set_job_timeout(self, seconds: float) -> None:
        if seconds < 30 or seconds > 600:
            raise ValueError("job_timeout phải trong [30, 600]")
        self._job_timeout = float(seconds)

    def _broadcast(self, event: dict[str, Any]) -> None:
        if _sse_mux is not None:
            _sse_mux.publish("session", event)

    def _schedule_delayed_requeue(self, job_id: str, delay: float) -> None:
        """SessionMgr: spawn detached task để requeue job sau `delay` giây.

        Tách ra ngoài cây gọi của `wait_for(job_timeout)` để timeout cancel
        không nuốt requeue khi delay >= job_timeout.
        """
        async def _runner() -> None:
            try:
                await asyncio.sleep(delay)
                if self._shutting_down:
                    return
                job = self.jobs.get(job_id)
                if job is None:
                    return
                # Chống duplicate enqueue (xem JobManager._schedule_delayed_requeue).
                if job.status != "queued":
                    return
                self._job_queue.put_nowait(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover
                _log.error("SessionMgr: delayed requeue for %s failed: %s", job_id, exc)

        if self._shutting_down:
            return
        existing = self._delayed_requeue_tasks.get(job_id)
        if existing is not None and not existing.done():
            existing.cancel()
        task = asyncio.create_task(_runner())
        self._delayed_requeue_tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._delayed_requeue_tasks.pop(jid, None) if self._delayed_requeue_tasks.get(jid) is _t else None)

    def _job_log(self, job: SessionJob, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        job.log_lines.append(line)
        if len(job.log_lines) > 500:
            job.log_lines = job.log_lines[-500:]
        if self._job_repo is not None and job.id in self.jobs:
            try:
                self._job_repo.append_log(job.id, line)
            except Exception as exc:
                _log.warning("SessionMgr: append_log failed for %s: %s", job.id, exc)
        self._broadcast({"type": "log", "job_id": job.id, "line": line})

    def _broadcast_job(self, job: SessionJob) -> None:
        self._broadcast({"type": "job", "job": job.to_dict()})

    async def _persist_status(self, job: SessionJob, status: str, **kwargs: object) -> bool:
        if self._job_repo is None:
            return True
        try:
            repo = self._job_repo
            job_id = job.id
            await repo.engine.run_sync(lambda: repo.update_status(job_id, status, **kwargs))
            return True
        except Exception as exc:
            _log.warning("SessionMgr: update_status failed for %s → %s: %s", job.id, status, exc)
            return False

    def add_jobs(self, combos: list[str], reg_mode: str = "browser") -> list[SessionJob]:
        """Parse input lines: email|password|secret. Dedup theo email."""
        existing_emails = {j.email.lower() for j in self.jobs.values() if j.status != "cancelled"}
        out: list[SessionJob] = []
        for raw in combos:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            if len(parts) < 2:
                jid = uuid.uuid4().hex[:12]
                job = SessionJob(
                    id=jid, email="<invalid>", password="",
                    status="error", error=f"format sai, cần email|password|secret: {line[:60]}",
                    finished_at=time.time(),
                )
                if self._job_repo is not None:
                    try:
                        self._job_repo.create({
                            "id": job.id, "email": job.email, "combo": line[:80],
                            "mail_mode": "outlook", "status": job.status,
                            "password": job.password, "secret": job.secret,
                            "error": job.error, "created_at": job.created_at,
                            "finished_at": job.finished_at, "job_type": "session",
                        })
                    except Exception as exc_db:
                        _log.warning("SessionMgr: persist failed for %s: %s", jid, exc_db)
                        continue
                self.jobs[jid] = job
                self.order.append(jid)
                self._broadcast_job(job)
                out.append(job)
                continue

            email = parts[0].strip()
            password = parts[1].strip()
            secret = parts[2].strip() if len(parts) >= 3 else None

            if email.lower() in existing_emails:
                continue
            existing_emails.add(email.lower())

            jid = uuid.uuid4().hex[:12]
            job = SessionJob(id=jid, email=email, password=password, secret=secret, reg_mode=reg_mode)
            if self._job_repo is not None:
                try:
                    self._job_repo.create({
                        "id": job.id, "email": job.email,
                        "combo": f"{email}|{password}|{secret or ''}",
                        "mail_mode": "outlook", "status": job.status,
                        "password": password, "secret": secret,
                        "created_at": job.created_at, "job_type": "session",
                    })
                except Exception as exc_db:
                    _log.warning("SessionMgr: persist failed for %s: %s", jid, exc_db)
                    continue
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)

        self._ensure_workers()
        for j in out:
            if j.status == "queued":
                self._job_queue.put_nowait(j.id)
        return out

    async def stop_all(self) -> int:
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        count = 0
        for job_id, job in list(self.jobs.items()):
            if job.status in ("running", "queued"):
                if not await self._persist_status(job, "cancelled"):
                    continue
                task = self._tasks.get(job_id)
                if task and not task.done():
                    task.cancel()
                job.status = "cancelled"
                job.finished_at = time.time()
                self._broadcast_job(job)
                count += 1
        self._last_start_ts = 0.0
        return count

    def shutdown(self) -> None:
        """Cancel worker tasks để event loop thoát sạch khi app shutdown."""
        self._shutting_down = True
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()
        for w in self._workers:
            if not w.done():
                w.cancel()
        self._workers.clear()

    def clear_finished(self) -> int:
        """Xoá mọi session job đã kết thúc (success / error / cancelled) khỏi RAM & SQLite."""
        if self._job_repo is not None:
            try:
                self._job_repo.delete_terminal(job_type="session")
            except Exception as exc:
                _log.warning("SessionMgr: delete_terminal failed: %s", exc)
                return -1
        removed = 0
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job.status in ("success", "error", "cancelled"):
                self.jobs.pop(jid, None)
                self.order.remove(jid)
                self._tasks.pop(jid, None)
                removed += 1
        if removed:
            self._broadcast({"type": "clear_finished", "removed": removed})
        return removed

    async def clear_all(self) -> int:
        """Xoá TẤT CẢ session jobs (mọi status) khỏi memory và SQLite."""
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        for task in list(self._tasks.values()):
            if task and not task.done():
                task.cancel()
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()

        if self._job_repo is not None:
            try:
                self._job_repo.delete_all(job_type="session")
            except Exception as exc:
                _log.warning("SessionMgr: delete_all failed: %s", exc)
                return -1

        removed = len(self.jobs)
        self.jobs.clear()
        self.order.clear()
        self._tasks.clear()
        self._last_start_ts = 0.0
        if removed:
            self._broadcast({"type": "clear_all", "removed": removed})
        return removed

    async def retry_failed(self) -> int:
        """Retry tất cả session jobs có status error hoặc cancelled."""
        retried = 0
        targets = [
            jid for jid, job in self.jobs.items()
            if job.status in ("error", "cancelled")
        ]
        for jid in targets:
            ok = await self.retry_job(jid)
            if ok:
                retried += 1
        return retried

    def get_secrets_map(self) -> dict[str, dict[str, Any]]:
        """Trả map job_id -> {password, secret, access_token} cho Success output pane."""
        return {
            jid: self.jobs[jid].to_dict_secrets()
            for jid in self.order
            if jid in self.jobs
        }

    def remove_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        # Persist deletion to SQLite FIRST
        if self._job_repo is not None:
            try:
                self._job_repo.delete(job_id)
            except Exception as exc:
                _log.warning("SessionMgr: delete failed for %s: %s", job_id, exc)
                return False
        # SQLite succeeded (or no repo) → safe to mutate memory state
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        self.jobs.pop(job_id, None)
        if job_id in self.order:
            self.order.remove(job_id)
        self._tasks.pop(job_id, None)
        self._broadcast({"type": "remove", "job_id": job_id})
        return True

    async def retry_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        # Cancel pending delayed-requeue helper để tránh duplicate enqueue.
        pending = self._delayed_requeue_tasks.pop(job_id, None)
        if pending is not None and not pending.done():
            pending.cancel()
        if not await self._persist_status(job, "queued", password=job.password, secret=job.secret):
            return False
        job.status = "queued"
        job.error = None
        job.session_data = None
        job.started_at = None
        job.finished_at = None
        retry_line = f"[{datetime.now():%H:%M:%S}] -- retry --"
        if self._job_repo is not None:
            try:
                self._job_repo.append_log(job.id, retry_line)
            except Exception as exc:
                _log.warning("SessionMgr: SQLite append_log (retry marker) failed for %s: %s", job.id, exc)
        job.log_lines.append(retry_line)
        self._broadcast_job(job)
        self._broadcast({"type": "log", "job_id": job_id, "line": retry_line})
        self._ensure_workers()
        self._job_queue.put_nowait(job_id)
        return True

    def list_jobs(self) -> list[dict[str, Any]]:
        return [self.jobs[jid].to_dict() for jid in self.order if jid in self.jobs]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return job.to_dict_full() if job else None

    def get_log(self, job_id: str) -> list[str]:
        job = self.jobs.get(job_id)
        return list(job.log_lines) if job else []

    async def _begin_job_proxy(self, job: SessionJob, log) -> str | None:
        """Resolve proxy live qua health-check; set _active_proxy (URL) +
        _active_proxy_line (raw, mark_dead key F-J); cache _proxy_knobs (F-H)."""
        knobs = getattr(job, "_proxy_knobs", None) or _current_proxy_knobs()
        job._proxy_knobs = knobs  # type: ignore[attr-defined]
        url, line = await _resolve_job_proxy(log, knobs=knobs)
        job._active_proxy = url  # type: ignore[attr-defined]
        job._active_proxy_line = line  # type: ignore[attr-defined]
        return url

    def _note_proxy_failure(self, job: SessionJob, exc_or_msg) -> None:
        """Mark proxy line chết nếu lỗi network → key = raw line (_active_proxy_line, F-J)."""
        line = getattr(job, "_active_proxy_line", None)
        if line and _is_proxy_network_error(exc_or_msg):
            if get_proxy_pool().mark_dead(line):
                self._job_log(
                    job, f"[proxy] {_mask_proxy(line)} lỗi network — loại khỏi pool"
                )

    async def _run_job(self, job: SessionJob) -> None:
        self._tasks[job.id] = asyncio.current_task()  # type: ignore[arg-type]
        try:
            if job.id not in self.jobs:
                return
            if not await self._persist_status(job, "running"):
                # Transient SQLite fail — requeue với bounded retry
                retries = self._persist_running_retries.get(job.id, 0) + 1
                if retries <= self._persist_running_max_retries:
                    self._persist_running_retries[job.id] = retries
                    _log.warning(
                        "SessionMgr: persist running failed for job %s — requeue (attempt %d/%d)",
                        job.id, retries, self._persist_running_max_retries,
                    )
                    await asyncio.sleep(min(retries * 2.0, 6.0))
                    self._job_queue.put_nowait(job.id)
                else:
                    # Re-enqueue so job isn't permanently stuck in dead state.
                    # Job stays queued in both memory and DB (Req 10.3/10.4 respected).
                    _log.critical(
                        "SessionMgr: persist running failed for job %s after %d retries — "
                        "re-enqueueing with extended delay (SQLite may recover)",
                        job.id, retries,
                    )
                    self._persist_running_retries.pop(job.id, None)
                    # Detached task — không bị wait_for(job_timeout) cancel khi sleep.
                    self._schedule_delayed_requeue(job.id, 30.0)
                return
            self._persist_running_retries.pop(job.id, None)
            job.status = "running"
            job.started_at = time.time()
            self._broadcast_job(job)

            def log(msg: str) -> None:
                self._job_log(job, msg)

            # Get Session fix cứng dùng pure_request (HTTP-only, không browser).
            # Login DIRECT mặc định (proxy=None) — pattern y upi_runner Step 1
            # với `proxy_from_step=3`: auth.openai.com / chatgpt.com chấp nhận
            # IP host, route qua proxy datacenter dễ bị Cloudflare flag → HTTP
            # 403 ngay GET /auth/login (prime). Get Session không có Stripe
            # steps cần proxy IN nên DIRECT là chuẩn.
            #
            # Login retry 3 attempts (initial + 2 retry) với phân biệt:
            #   - Retryable (transient): WARNING_BANNER, no accessToken,
            #     callback URL, session-token cookie, prime 403 — Cloudflare/
            #     proxy/server flaky, callback set-cookie chậm → retry sau 3s.
            #   - Non-retryable (fatal): password fail, MFA fail, no secret,
            #     OTP empty, no mail provider — không retry để tránh login spam
            #     → lockout / mail provider rate-limit.
            from session_phase import get_session_pure_request, is_fatal_login_error
            from session_provider import (
                get_session_provider,
                strip_cookies as _strip_session_cookies,
            )
            LOGIN_MAX_ATTEMPTS = max(1, int(self._login_attempts))
            LOGIN_RETRY_DELAY = 3.0

            def _is_login_error_retryable(exc_msg: str) -> bool:
                return not is_fatal_login_error(exc_msg)

            async def _login_with_retry() -> dict[str, Any]:
                last_exc: SessionError | None = None
                for attempt in range(1, LOGIN_MAX_ATTEMPTS + 1):
                    try:
                        data = await get_session_pure_request(
                            email=job.email,
                            password=job.password,
                            secret=job.secret,
                            proxy=None,
                            log=log,
                        )
                        if attempt > 1:
                            log(
                                f"[session] login OK ở attempt "
                                f"{attempt}/{LOGIN_MAX_ATTEMPTS}"
                            )
                        return data
                    except SessionError as exc:
                        last_exc = exc
                        err_msg = str(exc)
                        if not _is_login_error_retryable(err_msg):
                            log(
                                f"[session] login fail (non-retryable): "
                                f"{err_msg[:200]}"
                            )
                            raise
                        if attempt >= LOGIN_MAX_ATTEMPTS:
                            log(
                                f"[session] login fail after "
                                f"{LOGIN_MAX_ATTEMPTS} attempts: {err_msg[:200]}"
                            )
                            raise
                        log(
                            f"[session] login transient error "
                            f"(attempt {attempt}/{LOGIN_MAX_ATTEMPTS}): "
                            f"{err_msg[:140]} — retry sau "
                            f"{LOGIN_RETRY_DELAY:g}s..."
                        )
                        await asyncio.sleep(LOGIN_RETRY_DELAY)
                # Defensive: vòng lặp luôn return/raise; nhánh này chỉ tồn tại
                # để type-checker không cảnh báo "missing return".
                if last_exc is not None:
                    raise last_exc
                raise SessionError("login failed without specific error")

            async def _acquire_session() -> dict[str, Any]:
                # SessionProvider: reuse cookie cũ (revalidate HTTP) → bỏ qua login.
                # Provider None (chưa init) → fallback login trực tiếp (degrade an toàn).
                provider = get_session_provider()
                if provider is None:
                    return await _login_with_retry()
                return await provider.acquire(
                    email=job.email,
                    proxy=None,
                    login_fn=_login_with_retry,
                    log=log,
                )

            session_data = await asyncio.wait_for(
                _acquire_session(),
                timeout=self._job_timeout,
            )

            # strip __cookies trước khi persist DB jobs / broadcast SSE (R4.5).
            raw_cookies = session_data.get("__cookies") if isinstance(session_data, dict) else None
            job.session_data = _strip_session_cookies(session_data)

            # Check eligible coupons & payment methods cho session vừa lấy
            access_tok = (job.session_data or {}).get("accessToken") if isinstance(job.session_data, dict) else None
            if access_tok:
                try:
                    from coupon_check import check_account_coupons
                    c_info = await check_account_coupons(
                        str(access_tok),
                        cookies=raw_cookies if isinstance(raw_cookies, list) else None,
                        proxy=getattr(job, "_active_proxy", None),
                        timeout=20.0,
                        log=log,
                    )
                    if isinstance(c_info, dict) and isinstance(job.session_data, dict):
                        job.session_data["coupon_info"] = c_info
                except Exception as exc_cp:
                    log(f"[coupon] check skipped: {exc_cp}")

            # Export CPA Codex OAuth JSON file nếu bật `cpa_export_enabled`
            if self._cpa_export_enabled:
                await self._export_cpa_for_job(job, log=log)

            if await self._persist_status(
                job, "success",
                session_data=json.dumps(job.session_data, ensure_ascii=False) if job.session_data else None,
            ):
                job.status = "success"
                job.finished_at = time.time()
                self._broadcast_job(job)

        except asyncio.TimeoutError:
            error_msg = f"timeout {self._job_timeout:.0f}s exceeded"
            if await self._persist_status(job, "error", error=error_msg):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, f"[fatal] timeout {self._job_timeout:.0f}s")
                self._broadcast_job(job)
        except asyncio.CancelledError:
            if not self._shutting_down and job.id in self.jobs:
                if await self._persist_status(job, "cancelled"):
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    self._broadcast_job(job)
            raise
        except SessionError as exc:
            error_msg = str(exc)
            self._note_proxy_failure(job, exc)
            if await self._persist_status(job, "error", error=error_msg):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, f"[error] {exc}")
                self._broadcast_job(job)
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            self._note_proxy_failure(job, exc)
            if await self._persist_status(job, "error", error=error_msg):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, f"[fatal] {error_msg}")
                self._broadcast_job(job)
        finally:
            self._tasks.pop(job.id, None)
            if job.status == "error" and job.id in self.jobs:
                await self._maybe_auto_retry(job)

    async def _export_cpa_for_job(self, job: SessionJob, *, log: Callable[[str], None]) -> dict[str, Any] | None:
        """Chạy luồng CPA Codex OAuth PKCE cho job hiện tại và lưu file .json chuẩn CPA."""
        try:
            from codex_auth.cpa import acquire_cpa_codex_pure_request

            fallback_plan = job._extract_plan_type() or ""
            fallback_acc_id = ""
            if isinstance(job.session_data, dict):
                acc = job.session_data.get("account")
                if isinstance(acc, dict) and isinstance(acc.get("id"), str):
                    fallback_acc_id = acc["id"]

            res = await acquire_cpa_codex_pure_request(
                email=job.email,
                password=job.password,
                secret=job.secret,
                proxy=getattr(job, "_active_proxy", None),
                auths_dir=self._cpa_auths_dir,
                fallback_plan=fallback_plan,
                fallback_account_id=fallback_acc_id,
                log=log,
            )
            if not isinstance(job.session_data, dict):
                job.session_data = {}
            job.session_data["cpa_file"] = res["file_name"]
            job.session_data["cpa_saved_path"] = res["saved_path"]
            job.session_data["cpa_storage"] = res["storage"]
            return res
        except Exception as exc:
            log(f"[cpa-oauth] export skipped/failed: {exc}")
            return None

    async def build_cpa_for_job(self, job_id: str) -> dict[str, Any]:
        """On-demand CPA Codex OAuth JSON build cho một job trên tab Get Session."""
        from codex_auth.cpa import CpaCodexError, acquire_cpa_codex_pure_request

        job = self.jobs.get(job_id)
        if job is None:
            raise CpaCodexError("Job không tồn tại")

        def log(msg: str) -> None:
            self._job_log(job, msg)

        fallback_plan = job._extract_plan_type() or ""
        fallback_acc_id = ""
        if isinstance(job.session_data, dict):
            acc = job.session_data.get("account")
            if isinstance(acc, dict) and isinstance(acc.get("id"), str):
                fallback_acc_id = acc["id"]

        res = await acquire_cpa_codex_pure_request(
            email=job.email,
            password=job.password,
            secret=job.secret,
            proxy=getattr(job, "_active_proxy", None),
            auths_dir=self._cpa_auths_dir,
            fallback_plan=fallback_plan,
            fallback_account_id=fallback_acc_id,
            log=log,
        )
        if not isinstance(job.session_data, dict):
            job.session_data = {}
        job.session_data["cpa_file"] = res["file_name"]
        job.session_data["cpa_saved_path"] = res["saved_path"]
        job.session_data["cpa_storage"] = res["storage"]
        await self._persist_status(
            job,
            job.status if job.status == "success" else "success",
            session_data=json.dumps(job.session_data, ensure_ascii=False),
        )
        if job.status != "success":
            job.status = "success"
            job.error = None
            job.finished_at = time.time()
        self._broadcast_job(job)
        self._broadcast({"type": "cpa_saved", "result": res, "job_id": job.id})
        return res


# Singleton
_session_manager: SessionJobManager | None = None


def get_session_manager(job_repo: "JobRepository | None" = None) -> SessionJobManager:
    global _session_manager
    if _session_manager is None:
        _session_manager = SessionJobManager(max_concurrent=1, job_repo=job_repo)
        # Recovery: load persisted session jobs
        if job_repo is not None:
            try:
                recovered = job_repo.recover_interrupted()
                completed = job_repo.list_completed()
                # Filter by job_type='session'
                all_rows = [
                    (row, False) for row in completed if row.get("job_type") == "session"
                ] + [
                    (row, True) for row in recovered if row.get("job_type") == "session"
                ]
                all_rows.sort(key=lambda t: t[0]["created_at"])
                for row, is_recovered in all_rows:
                    password = row.get("password") or ""
                    secret = row.get("secret")
                    combo = row.get("combo") or ""
                    parts = combo.split("|") if isinstance(combo, str) else []
                    if not password and len(parts) >= 2:
                        password = parts[1].strip()
                    if secret is None and len(parts) >= 3:
                        secret = parts[2].strip() or None
                    # Deserialize session_data JSON
                    raw_sd = row.get("session_data")
                    _sd: dict[str, Any] | None = None
                    if raw_sd and isinstance(raw_sd, str):
                        try:
                            _sd = json.loads(raw_sd)
                        except (json.JSONDecodeError, ValueError):
                            pass
                    job = SessionJob(
                        id=row["id"],
                        email=row["email"],
                        password=password,
                        secret=secret,
                        status="queued" if is_recovered else row["status"],
                        error=row.get("error"),
                        session_data=_sd,
                        created_at=row["created_at"],
                        started_at=row.get("started_at"),
                        finished_at=row.get("finished_at"),
                    )
                    try:
                        log_rows = job_repo.get_logs(row["id"])
                        job.log_lines = [lr["line"] for lr in log_rows]
                    except Exception:
                        pass
                    _session_manager.jobs[job.id] = job
                    _session_manager.order.append(job.id)
                    if is_recovered:
                        _session_manager._job_queue.put_nowait(job.id)
                if all_rows:
                    _session_manager._ensure_workers()
            except Exception as exc:
                _log.warning("SessionMgr recovery failed: %s", exc)
    return _session_manager

# ─────────────────────────────────────────────────────────────────────
# LinkJobManager — Get Link feature
# ─────────────────────────────────────────────────────────────────────

from payment_link import get_checkout_url, PaymentLinkError  # noqa: E402


LinkMode = Literal["combo", "session_json", "access_token"]


@dataclass
class LinkJob:
    id: str
    email: str
    password: str
    secret: str | None = None
    mode: LinkMode = "combo"
    reg_mode: str = "browser"  # "pure_request" or "browser"
    # Pre-provided token (dùng cho mode session_json / access_token)
    _access_token: str | None = field(default=None, repr=False)
    status: JobStatus = "queued"
    log_lines: list[str] = field(default_factory=list)
    error: str | None = None
    payment_link: str | None = None
    region: str = "VN"  # snapshot region tại lúc add_jobs (per-job, không đổi theo dropdown)
    retry_count: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "mode": self.mode,
            "status": self.status,
            "error": self.error,
            "payment_link": self.payment_link,
            "region": self.region,
            "retry_count": self.retry_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": (
                (self.finished_at or time.time()) - self.started_at if self.started_at else None
            ),
            "log_count": len(self.log_lines),
        }

    def to_dict_full(self) -> dict[str, Any]:
        d = self.to_dict()
        d["log_lines"] = list(self.log_lines)
        d["access_token"] = self._access_token
        return d


def _serialize_link_combo(job: LinkJob) -> str:
    """Store enough link-job input state in the existing jobs.combo column."""
    return json.dumps(
        {
            "mode": job.mode,
            "email": job.email,
            "password": job.password,
            "secret": job.secret,
            "access_token": job._access_token,
            "region": job.region,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _restore_link_fields(row: dict) -> tuple[LinkMode, str, str | None, str | None, str]:
    """Restore link mode/input state from persisted row, with legacy fallback.

    Returns: (mode, password, secret, access_token, region).
    region đọc từ jobs.region column (v4) nếu có, fallback từ combo JSON, fallback "VN".
    """
    combo = row.get("combo") or ""
    password = row.get("password") or ""
    secret = row.get("secret")
    mode: LinkMode = "combo"
    access_token: str | None = None
    region: str = row.get("region") or "VN"

    if isinstance(combo, str) and combo.startswith("{"):
        try:
            data = json.loads(combo)
        except json.JSONDecodeError:
            data = {}
        if isinstance(data, dict):
            raw_mode = data.get("mode")
            if raw_mode in ("combo", "session_json", "access_token"):
                mode = raw_mode
            password = password or data.get("password") or ""
            if secret is None:
                secret = data.get("secret")
            raw_token = data.get("access_token")
            if isinstance(raw_token, str) and raw_token:
                access_token = raw_token
            # Region từ column v4 ưu tiên; fallback combo JSON cho rows trước v4
            if not row.get("region"):
                region_from_combo = data.get("region")
                if isinstance(region_from_combo, str) and region_from_combo:
                    region = region_from_combo
            return mode, password, secret, access_token, region

    # Legacy rows stored combo as email|password|secret.
    parts = combo.split("|") if isinstance(combo, str) else []
    if len(parts) >= 2:
        password = password or parts[1].strip()
    if secret is None and len(parts) >= 3:
        secret = parts[2].strip() or None
    return mode, password, secret, access_token, region


class LinkJobManager:
    """Quản lý Get Link jobs — login via browser → get payment link.

    Persist vào SQLite qua JobRepository (job_type='link').
    Recovery sau restart qua recover_interrupted().
    """

    def __init__(self, *, max_concurrent: int = 1, job_repo: "JobRepository | None" = None):
        self.jobs: dict[str, LinkJob] = {}
        self.order: list[str] = []
        self._max = max_concurrent
        self._headless = True
        self._debug = False
        self._job_timeout = 180.0
        self._region: str = "VN"
        self._tasks: dict[str, asyncio.Task] = {}
        self._job_queue: asyncio.Queue[str] = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._worker_started = False
        self._shutting_down: bool = False
        self._persist_running_retries: dict[str, int] = {}
        self._persist_running_max_retries = 3
        self._delayed_requeue_tasks: dict[str, asyncio.Task] = {}
        self._job_repo: "JobRepository | None" = job_repo
        # Auto-retry & internal login attempts (cấu hình riêng trên tab Get Session)
        self._auto_retry: bool = False
        self._auto_retry_max: int = 0
        self._auto_retry_delay: float = 15.0
        self._login_attempts: int = 3
        self._cpa_export_enabled: bool = False
        self._cpa_auths_dir: str = r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths"
        # Stagger: random 5-10s giữa các start
        self._stagger_lock = asyncio.Lock()
        self._last_start_ts: float = 0.0
        self._stagger_min_seconds = 5.0
        self._stagger_max_seconds = 10.0

    @property
    def region(self) -> str:
        return self._region

    def set_region(self, value: str) -> None:
        from payment_link import REGION_BILLING
        if value not in REGION_BILLING:
            raise ValueError(f"invalid region: {value}. Must be one of: {list(REGION_BILLING.keys())}")
        self._region = value

    @property
    def headless(self) -> bool:
        return self._headless

    def set_headless(self, value: bool) -> None:
        self._headless = bool(value)

    @property
    def debug(self) -> bool:
        return self._debug

    def set_debug(self, value: bool) -> None:
        self._debug = bool(value)

    @property
    def auto_retry(self) -> bool:
        return self._auto_retry

    @property
    def auto_retry_max(self) -> int:
        return self._auto_retry_max

    @property
    def auto_retry_delay(self) -> float:
        return self._auto_retry_delay

    def set_auto_retry(self, enabled: bool, *, max_retries: int | None = None, delay: float | None = None) -> None:
        self._auto_retry = bool(enabled)
        if max_retries is not None:
            self._auto_retry_max = max(1, min(max_retries, 10))
        if delay is not None:
            self._auto_retry_delay = max(5.0, min(delay, 120.0))

    def apply_settings(self, settings: dict) -> None:
        """Hydrate fields from settings dict (startup boot). Only set if key present."""
        if "reg.headless" in settings:
            self._headless = bool(settings["reg.headless"])
        if "reg.debug" in settings:
            self._debug = bool(settings["reg.debug"])
        if "reg.job_timeout" in settings:
            val = float(settings["reg.job_timeout"])
            if 30 <= val <= 600:
                self._job_timeout = val
        _hydrate_proxy_pool_from_settings(settings)
        if "reg.max_concurrent" in settings:
            val = int(settings["reg.max_concurrent"])
            if 1 <= val <= 10:
                self._max = val
        if "reg.post_reg_link_region" in settings:
            v = str(settings["reg.post_reg_link_region"]).strip().upper()
            if v:
                self._region = v
        if "reg.auto_retry" in settings:
            self._auto_retry = bool(settings["reg.auto_retry"])
        if "reg.auto_retry_max" in settings:
            val = int(settings["reg.auto_retry_max"])
            if 0 <= val <= 10:
                self._auto_retry_max = val
        if "reg.auto_retry_delay" in settings:
            val = float(settings["reg.auto_retry_delay"])
            if val >= 5.0:
                self._auto_retry_delay = val

    async def _maybe_auto_retry(self, job: LinkJob) -> bool:
        if not self._auto_retry:
            return False
        if _is_fatal_error(job.error):
            self._job_log(job, f"[auto-retry] combo lỗi fatal — không retry")
            return False
        if job.retry_count >= self._auto_retry_max:
            self._job_log(job, f"[auto-retry] đã retry {job.retry_count}/{self._auto_retry_max} lần — dừng")
            return False
        job.retry_count += 1
        delay = self._auto_retry_delay * job.retry_count
        self._job_log(job, f"[auto-retry] sẽ retry {job.retry_count}/{self._auto_retry_max} sau {delay:.0f}s")
        if not await self._persist_status(job, "queued"):
            return False
        job.status = "queued"
        job.error = None
        job.payment_link = None
        job.started_at = None
        job.finished_at = None
        self._broadcast_job(job)
        self._schedule_delayed_requeue(job.id, delay)
        return True

    def _ensure_workers(self) -> None:
        if not self._worker_started:
            self._worker_started = True
        self._workers = [t for t in self._workers if not t.done()]
        while len(self._workers) < self._max:
            task = asyncio.create_task(self._worker_loop())
            self._workers.append(task)
        while len(self._workers) > self._max:
            task = self._workers.pop()
            task.cancel()

    async def _persist_status(self, job: LinkJob, status: str, **kwargs: object) -> bool:
        if self._job_repo is None:
            return True
        try:
            repo = self._job_repo
            job_id = job.id
            await repo.engine.run_sync(lambda: repo.update_status(job_id, status, **kwargs))
            return True
        except Exception as exc:
            _log.warning("LinkMgr: update_status failed for %s → %s: %s", job.id, status, exc)
            return False

    def _persist_job_create(self, job: LinkJob) -> bool:
        """Persist link job mới vào SQLite. Return False nếu fail."""
        if self._job_repo is None:
            return True
        try:
            self._job_repo.create({
                "id": job.id,
                "email": job.email,
                "combo": _serialize_link_combo(job),
                "mail_mode": "outlook",  # placeholder — job_type='link' phân biệt
                "status": job.status,
                "error": job.error,
                "password": job.password,
                "secret": job.secret,
                "payment_link": job.payment_link,
                "region": job.region,
                "created_at": job.created_at,
                "finished_at": job.finished_at,
                "job_type": "link",
            })
            return True
        except Exception as exc:
            _log.warning("LinkMgr: persist create failed for %s: %s", job.id, exc)
            return False

    async def _worker_loop(self) -> None:
        try:
            while True:
                job_id = await self._job_queue.get()
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                if self._max > 1:
                    async with self._stagger_lock:
                        now = time.monotonic()
                        wait_min = self._last_start_ts + self._stagger_min_seconds - now
                        if wait_min > 0:
                            jitter = random.uniform(
                                self._stagger_min_seconds, self._stagger_max_seconds,
                            )
                            wait = max(wait_min, jitter)
                            self._last_start_ts = now + wait
                        else:
                            wait = 0.0
                            self._last_start_ts = now
                    if wait > 0:
                        self._job_log(job, f"[stagger] đợi {wait:.1f}s trước khi start")
                        deadline = time.monotonic() + wait
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(min(0.25, remaining))
                            cur = self.jobs.get(job_id)
                            if cur is None or cur.status != "queued":
                                break
                    cur = self.jobs.get(job_id)
                    if cur is None or cur.status != "queued":
                        continue
                inner = asyncio.create_task(self._run_job(job))
                self._tasks[job_id] = inner
                try:
                    await inner
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelled():
                        raise
                    if inner.cancelled():
                        # job bị cancel — worker tiếp tục vòng kế
                        continue
                    raise
                finally:
                    self._tasks.pop(job_id, None)
        except asyncio.CancelledError:
            pass

    @property
    def max_concurrent(self) -> int:
        return self._max

    def set_max_concurrent(self, n: int) -> None:
        if n < 1 or n > 10:
            raise ValueError("max_concurrent phải trong [1, 10]")
        self._max = n
        self._ensure_workers()

    @property
    def job_timeout(self) -> float:
        return self._job_timeout

    def set_job_timeout(self, seconds: float) -> None:
        if seconds < 30 or seconds > 600:
            raise ValueError("job_timeout phải trong [30, 600]")
        self._job_timeout = float(seconds)

    def _broadcast(self, event: dict[str, Any]) -> None:
        if _sse_mux is not None:
            _sse_mux.publish("link", event)

    def _schedule_delayed_requeue(self, job_id: str, delay: float) -> None:
        """LinkMgr: spawn detached task để requeue job sau `delay` giây.

        Tách ra ngoài cây gọi của `wait_for(job_timeout)` để timeout cancel
        không nuốt requeue khi delay >= job_timeout.
        """
        async def _runner() -> None:
            try:
                await asyncio.sleep(delay)
                if self._shutting_down:
                    return
                job = self.jobs.get(job_id)
                if job is None:
                    return
                # Chống duplicate enqueue (xem JobManager._schedule_delayed_requeue).
                if job.status != "queued":
                    return
                self._job_queue.put_nowait(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover
                _log.error("LinkMgr: delayed requeue for %s failed: %s", job_id, exc)

        if self._shutting_down:
            return
        existing = self._delayed_requeue_tasks.get(job_id)
        if existing is not None and not existing.done():
            existing.cancel()
        task = asyncio.create_task(_runner())
        self._delayed_requeue_tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._delayed_requeue_tasks.pop(jid, None) if self._delayed_requeue_tasks.get(jid) is _t else None)

    def _job_log(self, job: LinkJob, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        job.log_lines.append(line)
        if len(job.log_lines) > 500:
            job.log_lines = job.log_lines[-500:]
        if self._job_repo is not None and job.id in self.jobs:
            try:
                self._job_repo.append_log(job.id, line)
            except Exception as exc:
                _log.warning("LinkMgr: append_log failed for %s: %s", job.id, exc)
        self._broadcast({"type": "log", "job_id": job.id, "line": line})

    def _broadcast_job(self, job: LinkJob) -> None:
        self._broadcast({"type": "job", "job": job.to_dict()})

    def add_jobs(self, lines: list[str], *, mode: LinkMode = "combo", region: str | None = None, reg_mode: str = "browser") -> list[LinkJob]:
        """Parse input based on mode. Dedup theo email.

        Region được snapshot vào từng job (per-job), không mutate state global.
        Dropdown region chỉ là default cho batch tiếp theo, không ảnh hưởng job
        đang chạy hoặc job đã add trước đó với region khác.
        """
        # Snapshot region cho batch này. Nếu caller không truyền, dùng default state.
        from payment_link import REGION_BILLING
        if region is not None:
            region_resolved = region.strip().upper()
            if region_resolved not in REGION_BILLING:
                raise ValueError(f"invalid region: {region}. Must be one of: {list(REGION_BILLING.keys())}")
            # Cập nhật default global cho UI snapshot tiếp theo
            self._region = region_resolved
        else:
            region_resolved = self._region

        existing_emails = {j.email.lower() for j in self.jobs.values() if j.status != "cancelled"}
        out: list[LinkJob] = []

        if mode == "combo":
            out = self._parse_combo(lines, existing_emails, region_resolved, reg_mode)
        elif mode == "session_json":
            out = self._parse_session_json(lines, existing_emails, region_resolved)
        elif mode == "access_token":
            out = self._parse_access_token(lines, existing_emails, region_resolved)
        else:
            return out

        self._ensure_workers()
        for j in out:
            if j.status == "queued":
                self._job_queue.put_nowait(j.id)
        return out

    def _parse_combo(self, lines: list[str], existing_emails: set[str], region: str, reg_mode: str = "browser") -> list[LinkJob]:
        """Mode combo: email|password|secret per line."""
        out: list[LinkJob] = []
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            if len(parts) < 2:
                jid = uuid.uuid4().hex[:12]
                job = LinkJob(
                    id=jid, email="<invalid>", password="",
                    mode="combo", region=region,
                    status="error", error=f"format sai, cần email|password|secret: {line[:60]}",
                    finished_at=time.time(),
                )
                if not self._persist_job_create(job):
                    continue
                self.jobs[jid] = job
                self.order.append(jid)
                self._broadcast_job(job)
                out.append(job)
                continue

            email = parts[0].strip()
            password = parts[1].strip()
            secret = parts[2].strip() if len(parts) >= 3 else None

            if email.lower() in existing_emails:
                continue
            existing_emails.add(email.lower())

            jid = uuid.uuid4().hex[:12]
            job = LinkJob(id=jid, email=email, password=password, secret=secret, mode="combo", region=region, reg_mode=reg_mode)
            if not self._persist_job_create(job):
                continue  # skip if SQLite persist fails
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)
        return out

    def _parse_session_json(self, lines: list[str], existing_emails: set[str], region: str) -> list[LinkJob]:
        """Mode session_json: toàn bộ input là 1 JSON object duy nhất chứa accessToken."""
        out: list[LinkJob] = []
        full_text = "\n".join(lines).strip()
        if not full_text:
            return out

        try:
            data = json.loads(full_text)
        except (json.JSONDecodeError, ValueError) as exc:
            jid = uuid.uuid4().hex[:12]
            job = LinkJob(
                id=jid, email="<invalid>", password="",
                mode="session_json", region=region,
                status="error", error=f"invalid JSON: {exc}",
                finished_at=time.time(),
            )
            if not self._persist_job_create(job):
                return out
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)
            return out

        if not isinstance(data, dict):
            jid = uuid.uuid4().hex[:12]
            job = LinkJob(
                id=jid, email="<invalid>", password="",
                mode="session_json", region=region,
                status="error", error="JSON phải là object, không phải array/primitive",
                finished_at=time.time(),
            )
            if not self._persist_job_create(job):
                return out
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)
            return out

        token = data.get("accessToken") or ""
        user = data.get("user") or {}
        email = user.get("email") or f"token_{uuid.uuid4().hex[:6]}"

        if not token:
            jid = uuid.uuid4().hex[:12]
            job = LinkJob(
                id=jid, email=email, password="",
                mode="session_json", region=region,
                status="error", error="session JSON thiếu accessToken",
                finished_at=time.time(),
            )
            if not self._persist_job_create(job):
                return out
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)
            return out

        if email.lower() in existing_emails:
            return out
        existing_emails.add(email.lower())

        jid = uuid.uuid4().hex[:12]
        job = LinkJob(
            id=jid, email=email, password="", mode="session_json", region=region,
            _access_token=token,
        )
        if not self._persist_job_create(job):
            return out  # skip if persist fails
        self.jobs[jid] = job
        self.order.append(jid)
        self._broadcast_job(job)
        out.append(job)
        return out

    def _parse_access_token(self, lines: list[str], existing_emails: set[str], region: str) -> list[LinkJob]:
        """Mode access_token: mỗi line là 1 raw JWT."""
        out: list[LinkJob] = []
        for raw in lines:
            token = raw.strip()
            if not token or token.startswith("#"):
                continue

            # Tạo label từ token (email nếu decode được, hoặc token prefix)
            email = self._extract_email_from_jwt(token) or f"token_...{token[-8:]}"

            if email.lower() in existing_emails:
                continue
            existing_emails.add(email.lower())

            jid = uuid.uuid4().hex[:12]
            job = LinkJob(
                id=jid, email=email, password="", mode="access_token", region=region,
                _access_token=token,
            )
            if not self._persist_job_create(job):
                continue  # skip if persist fails
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)
        return out

    @staticmethod
    def _extract_email_from_jwt(token: str) -> str | None:
        """Decode JWT payload (no verify) để lấy email."""
        import base64
        parts = token.split(".")
        if len(parts) < 2:
            return None
        try:
            payload_b64 = parts[1]
            # Fix padding
            padding = 4 - len(payload_b64) % 4
            if padding != 4:
                payload_b64 += "=" * padding
            payload_bytes = base64.urlsafe_b64decode(payload_b64)
            payload = json.loads(payload_bytes)
            return payload.get("email") or payload.get("https://api.openai.com/auth", {}).get("email")
        except Exception:
            return None

    async def stop_all(self) -> int:
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        count = 0
        for job_id, job in list(self.jobs.items()):
            if job.status in ("running", "queued"):
                if not await self._persist_status(job, "cancelled"):
                    continue
                task = self._tasks.get(job_id)
                if task and not task.done():
                    task.cancel()
                job.status = "cancelled"
                job.finished_at = time.time()
                self._broadcast_job(job)
                count += 1
        # Reset stagger debt — batch jobs mới sau stop_all không phải đợi
        # khoảng cách stagger tính từ batch cũ.
        self._last_start_ts = 0.0
        return count

    def shutdown(self) -> None:
        """Cancel worker tasks để event loop thoát sạch khi app shutdown."""
        self._shutting_down = True
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()
        for w in self._workers:
            if not w.done():
                w.cancel()
        self._workers.clear()

    def clear_finished(self) -> int:
        """Xoá jobs đã xong (success/error). Giữ cancelled để user retry."""
        if self._job_repo is not None:
            try:
                self._job_repo.delete_finished(job_type="link")
            except Exception as exc:
                _log.warning("LinkMgr: delete_finished failed: %s", exc)
                return -1
        removed = 0
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job.status in ("success", "error"):
                self.jobs.pop(jid, None)
                self.order.remove(jid)
                self._tasks.pop(jid, None)
                removed += 1
        if removed:
            self._broadcast({"type": "clear_finished", "removed": removed})
        return removed

    def remove_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        # Persist deletion to SQLite FIRST
        if self._job_repo is not None:
            try:
                self._job_repo.delete(job_id)
            except Exception as exc:
                _log.warning("LinkMgr: delete failed for %s: %s", job_id, exc)
                return False
        # SQLite succeeded (or no repo) → safe to mutate memory state
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        self.jobs.pop(job_id, None)
        if job_id in self.order:
            self.order.remove(job_id)
        self._tasks.pop(job_id, None)
        self._broadcast({"type": "remove", "job_id": job_id})
        return True

    async def retry_job(self, job_id: str, *, region: str | None = None) -> bool:
        """Re-queue link job để chạy lại. Cho phép từ mọi status trừ 'running'.

        Nếu `region` truyền vào — override region của job (lưu lại snapshot mới).
        """
        job = self.jobs.get(job_id)
        if job is None:
            return False
        if job.status == "running":
            return False
        # Resolve region (nếu user override)
        if region is not None:
            from payment_link import REGION_BILLING
            r = (region or "").strip().upper()
            if r not in REGION_BILLING:
                raise ValueError(f"invalid region: {region}")
            job.region = r
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        # Cancel pending delayed-requeue helper để tránh duplicate enqueue.
        pending = self._delayed_requeue_tasks.pop(job_id, None)
        if pending is not None and not pending.done():
            pending.cancel()
        # Persist: clear payment_link, update region, status=queued.
        # Cần update combo JSON để region snapshot mới được persist khi recovery.
        if self._job_repo is not None:
            try:
                repo = self._job_repo
                jid = job.id
                new_combo = _serialize_link_combo(job)

                def _persist():
                    with repo.engine.transaction() as conn:
                        # Clear status fields giống update_status('queued'), kèm combo JSON mới + region.
                        conn.execute(
                            """UPDATE jobs
                               SET status = 'queued',
                                   started_at = NULL,
                                   finished_at = NULL,
                                   error = NULL,
                                   payment_link = NULL,
                                   region = ?,
                                   combo = ?
                               WHERE id = ?""",
                            (job.region, new_combo, jid),
                        )
                await repo.engine.run_sync(_persist)
            except Exception as exc:
                _log.warning("LinkMgr: retry persist failed for %s: %s", job_id, exc)
                return False
        job.status = "queued"
        job.error = None
        job.payment_link = None
        job.started_at = None
        job.finished_at = None
        retry_line = f"[{datetime.now():%H:%M:%S}] -- retry (region={job.region}) --"
        if self._job_repo is not None:
            try:
                self._job_repo.append_log(job.id, retry_line)
            except Exception as exc:
                _log.warning("LinkMgr: SQLite append_log (retry marker) failed for %s: %s", job.id, exc)
        job.log_lines.append(retry_line)
        self._broadcast_job(job)
        self._broadcast({"type": "log", "job_id": job_id, "line": retry_line})
        self._ensure_workers()
        self._job_queue.put_nowait(job_id)
        return True

    def list_jobs(self) -> list[dict[str, Any]]:
        return [self.jobs[jid].to_dict() for jid in self.order if jid in self.jobs]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return job.to_dict_full() if job else None

    def get_log(self, job_id: str) -> list[str]:
        job = self.jobs.get(job_id)
        return list(job.log_lines) if job else []

    async def _begin_job_proxy(self, job: LinkJob, log) -> str | None:
        """Resolve proxy live qua health-check; set _active_proxy (URL) +
        _active_proxy_line (raw, mark_dead key F-J); cache _proxy_knobs (F-H)."""
        knobs = getattr(job, "_proxy_knobs", None) or _current_proxy_knobs()
        job._proxy_knobs = knobs  # type: ignore[attr-defined]
        url, line = await _resolve_job_proxy(log, knobs=knobs)
        job._active_proxy = url  # type: ignore[attr-defined]
        job._active_proxy_line = line  # type: ignore[attr-defined]
        return url

    def _note_proxy_failure(self, job: LinkJob, exc_or_msg) -> None:
        """Mark proxy line chết nếu lỗi network → key = raw line (_active_proxy_line, F-J)."""
        line = getattr(job, "_active_proxy_line", None)
        if line and _is_proxy_network_error(exc_or_msg):
            if get_proxy_pool().mark_dead(line):
                self._job_log(
                    job, f"[proxy] {_mask_proxy(line)} lỗi network — loại khỏi pool"
                )

    async def _run_job(self, job: LinkJob) -> None:
        self._tasks[job.id] = asyncio.current_task()  # type: ignore[arg-type]
        try:
            if job.id not in self.jobs:
                return
            if not await self._persist_status(job, "running"):
                # Transient SQLite fail — requeue với bounded retry
                retries = self._persist_running_retries.get(job.id, 0) + 1
                if retries <= self._persist_running_max_retries:
                    self._persist_running_retries[job.id] = retries
                    _log.warning(
                        "LinkMgr: persist running failed for job %s — requeue (attempt %d/%d)",
                        job.id, retries, self._persist_running_max_retries,
                    )
                    await asyncio.sleep(min(retries * 2.0, 6.0))
                    self._job_queue.put_nowait(job.id)
                else:
                    # Re-enqueue so job isn't permanently stuck in dead state.
                    # Job stays queued in both memory and DB (Req 10.3/10.4 respected).
                    _log.critical(
                        "LinkMgr: persist running failed for job %s after %d retries — "
                        "re-enqueueing with extended delay (SQLite may recover)",
                        job.id, retries,
                    )
                    self._persist_running_retries.pop(job.id, None)
                    # Detached task — không bị wait_for(job_timeout) cancel khi sleep.
                    self._schedule_delayed_requeue(job.id, 30.0)
                return
            self._persist_running_retries.pop(job.id, None)
            job.status = "running"
            job.started_at = time.time()
            self._broadcast_job(job)

            def log(msg: str) -> None:
                self._job_log(job, msg)

            job_proxy = await self._begin_job_proxy(job, log)

            # ── Resolve access_token theo mode ──
            access_token: str | None = None

            if job.mode == "combo":
                # Login via browser or pure_request → obtain token
                log("[login] starting")
                from config import env_insecure_tls
                keep_browser_open = self._debug and not self._headless
                # Debug + headed → bỏ timeout để user soi browser tới khi cancel
                timeout = None if keep_browser_open else self._job_timeout
                try:
                    async def _link_login() -> dict[str, Any]:
                        if job.reg_mode == "pure_request":
                            from session_phase import get_session_pure_request
                            return await get_session_pure_request(
                                email=job.email,
                                password=job.password,
                                secret=job.secret,
                                proxy=job_proxy,
                                log=log,
                            )
                        return await get_session(
                            email=job.email,
                            password=job.password,
                            secret=job.secret,
                            headless=self._headless,
                            proxy=job_proxy,
                            tls_insecure=env_insecure_tls(),
                            keep_browser_open=keep_browser_open,
                            log=log,
                        )

                    async def _link_acquire() -> dict[str, Any]:
                        # SessionProvider: reuse cookie cũ → bỏ qua login (cả 2 reg_mode).
                        from session_provider import get_session_provider
                        provider = get_session_provider()
                        if provider is None:
                            return await _link_login()
                        return await provider.acquire(
                            email=job.email, proxy=job_proxy,
                            login_fn=_link_login, log=log,
                        )

                    # pure_request luôn dùng job_timeout; browser headed-debug → None (chờ tới khi cancel).
                    _eff_timeout = self._job_timeout if job.reg_mode == "pure_request" else timeout
                    session_data = await asyncio.wait_for(_link_acquire(), timeout=_eff_timeout)
                except asyncio.TimeoutError:
                    error_msg = f"timeout {self._job_timeout:.0f}s exceeded (login phase)"
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._job_log(job, f"[fatal] timeout {self._job_timeout:.0f}s")
                        self._broadcast_job(job)
                    return
                except SessionError as exc:
                    error_msg = f"login: {exc}"
                    self._note_proxy_failure(job, exc)
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._job_log(job, f"[login] failed: {exc}")
                        self._broadcast_job(job)
                    return

                access_token = session_data.get("accessToken") if session_data else None
                if not access_token:
                    error_msg = "login: missing accessToken in session"
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._job_log(job, "[login] failed: no accessToken in response")
                        self._broadcast_job(job)
                    return
                log("[login] success")

            elif job.mode in ("session_json", "access_token"):
                # Token đã được parse sẵn
                access_token = job._access_token
                if not access_token:
                    error_msg = "no access_token provided"
                    if await self._persist_status(job, "error", error=error_msg):
                        job.status = "error"
                        job.error = error_msg
                        job.finished_at = time.time()
                        self._job_log(job, "[token] missing — nothing to do")
                        self._broadcast_job(job)
                    return
                log(f"[token] using pre-provided token (mode={job.mode})")

            # ── Get payment link ──
            log("[link] fetching payment URL")

            url: str | None = None
            last_link_exc: Exception | None = None
            log(f"[link] region={job.region}")
            # Cắt timeout 60→30s, attempts 3→2, sleep 3→1.5s.
            # checkout API + Stripe init + host replace thực tế <10s khi mạng OK.
            # 30s đủ cover chậm 1 chút mà không kéo loop quá lâu.
            link_t0 = time.monotonic()
            for link_attempt in range(1, 3):
                try:
                    url = await asyncio.wait_for(
                        get_checkout_url(access_token, proxy=job_proxy, region=job.region),
                        timeout=30.0,
                    )
                    break
                except asyncio.TimeoutError:
                    last_link_exc = TimeoutError("timeout 30s")
                    log(f"[link] attempt {link_attempt}/2 timeout 30s")
                except PaymentLinkError as exc:
                    last_link_exc = exc
                    # 401 = token expired — retry vô nghĩa
                    from payment_link import SessionExpiredError, CloudflareBlockedError
                    if isinstance(exc, SessionExpiredError):
                        log(f"[link] session expired — no retry: {exc}")
                        break
                    if isinstance(exc, CloudflareBlockedError):
                        # CF block sẽ tiếp tục block trong vài giây — retry liền vô ích.
                        log(f"[link] cloudflare block — no retry: {exc}")
                        break
                    log(f"[link] attempt {link_attempt}/2 failed: {exc}")

                if link_attempt < 2:
                    await asyncio.sleep(1.5)
            link_elapsed = time.monotonic() - link_t0

            if url is None:
                error_msg = f"payment_link: {last_link_exc}" if last_link_exc else "payment_link: unknown error"
                if await self._persist_status(job, "error", error=error_msg):
                    job.status = "error"
                    job.error = error_msg
                    job.finished_at = time.time()
                    self._job_log(job, f"[link] failed after 2 attempts ({link_elapsed:.1f}s): {last_link_exc}")
                    self._broadcast_job(job)
                return

            if await self._persist_status(job, "success", payment_link=url):
                job.payment_link = url
                job.status = "success"
                job.finished_at = time.time()
                log(f"[link] success: {url}")
                self._broadcast_job(job)
                # Append to aggregated links.txt
                try:
                    settings = load_settings()
                    _append_link_log(
                        session_dir=runtime_session_dir(settings),
                        payment_link=url,
                    )
                except Exception:
                    pass

        except asyncio.CancelledError:
            if not self._shutting_down and job.id in self.jobs:
                if await self._persist_status(job, "cancelled"):
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    self._broadcast_job(job)
            raise
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            if await self._persist_status(job, "error", error=error_msg):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, f"[fatal] {error_msg}")
                self._broadcast_job(job)
        finally:
            self._tasks.pop(job.id, None)
            if job.status == "error" and job.id in self.jobs:
                await self._maybe_auto_retry(job)


# Singleton
_link_manager: LinkJobManager | None = None


def get_link_manager(job_repo: "JobRepository | None" = None) -> LinkJobManager:
    global _link_manager
    if _link_manager is None:
        _link_manager = LinkJobManager(max_concurrent=1, job_repo=job_repo)
        # Recovery: load persisted link jobs
        if job_repo is not None:
            try:
                recovered = job_repo.recover_interrupted()
                completed = job_repo.list_completed()
                all_rows = [
                    (row, False) for row in completed if row.get("job_type") == "link"
                ] + [
                    (row, True) for row in recovered if row.get("job_type") == "link"
                ]
                all_rows.sort(key=lambda t: t[0]["created_at"])
                for row, is_recovered in all_rows:
                    mode, password, secret, access_token, region = _restore_link_fields(row)
                    job = LinkJob(
                        id=row["id"],
                        email=row["email"],
                        password=password,
                        secret=secret,
                        mode=mode,
                        region=region,
                        _access_token=access_token,
                        status="queued" if is_recovered else row["status"],
                        error=row.get("error"),
                        payment_link=row.get("payment_link"),
                        created_at=row["created_at"],
                        started_at=row.get("started_at"),
                        finished_at=row.get("finished_at"),
                    )
                    try:
                        log_rows = job_repo.get_logs(row["id"])
                        job.log_lines = [lr["line"] for lr in log_rows]
                    except Exception:
                        pass
                    _link_manager.jobs[job.id] = job
                    _link_manager.order.append(job.id)
                    if is_recovered:
                        _link_manager._job_queue.put_nowait(job.id)
                if all_rows:
                    _link_manager._ensure_workers()
            except Exception as exc:
                _log.warning("LinkMgr recovery failed: %s", exc)
    return _link_manager


# ─────────────────────────────────────────────────────────────────────
# UpiJobManager — Get UPI QR feature
# ─────────────────────────────────────────────────────────────────────
#
# Pattern clone từ SessionJobManager nhưng:
#   - Worker chạy upi_runner.run_upi_qr_probe (login + checkout + confirm + approve loop).
#   - Hardcoded: PROMO, PROXY_FROM_STEP, DO_CONFIRM, DO_APPROVE, APPROVE_DELAY,
#     APPROVE_PROXY_BATCH, APPROVE_BACKEND_EXCEPTION_CONSECUTIVE, CONFIRM_VARIANTS.
#   - Configurable: max_concurrent, job_timeout, approve_retries,
#     restart_threshold, max_restarts.
#   - Multi-mode → KHÔNG stagger giữa start (yêu cầu UI: "multi thì chạy luôn ko cần delay").
#   - In-memory only (không persist DB) — UPI jobs ngắn hạn, user chạy lại được.

from .upi_runner import UpiQrError, UpiQrResult, cycle_all_blocked, run_upi_qr_probe  # noqa: E402

_UPI_QR_DIR = Path(__file__).resolve().parents[1] / "runtime" / "upi_qr"


def _extract_plan_from_session(session_data: dict[str, Any] | None) -> str | None:
    """Lấy plan type từ /api/auth/session JSON.

    ChatGPT trả plan ở 1 trong 2 vị trí (varies theo NextAuth version):
        - top-level: ``accountPlan`` (e.g. "free", "plus")
        - nested:    ``account.planType`` (e.g. "free", "plus", "team")

    Trả str non-empty (lowercase-ed) hoặc None nếu cả 2 đều thiếu.
    """
    if not isinstance(session_data, dict):
        return None
    # 1. top-level accountPlan
    top = session_data.get("accountPlan")
    if isinstance(top, str) and top.strip():
        return top.strip().lower()
    # 2. account.planType
    account = session_data.get("account")
    if isinstance(account, dict):
        pt = account.get("planType")
        if isinstance(pt, str) and pt.strip():
            return pt.strip().lower()
    return None
_DEFAULT_UPI_JOB_TIMEOUT = 1800.0  # 30 phút — đủ cho 500 retries × 3s + buffer
_DEFAULT_UPI_APPROVE_RETRIES = 500
_DEFAULT_UPI_APPROVE_RETRY_DELAY = 5.0  # giây — Stripe approve floor để tránh `blocked` rate-limit
# Mặc định: mỗi `result=exception` LIÊN TIẾP là 1 lần restart checkout
# (theo yêu cầu UI). Quota 500 ≈ approve_retries default — không cạn giữa job.
# User có thể override qua Settings (UI input).
_DEFAULT_UPI_RESTART_THRESHOLD = 1
_DEFAULT_UPI_MAX_RESTARTS = 500
_DEFAULT_UPI_PROXY_FROM_STEP = 3     # giữ default cũ — step 1-2 DIRECT, 3-6 via proxy
# Số outer-cycle re-login tối đa khi MỌI approve attempt của 1 cycle đều
# IP/edge-reject. 1 = behavior cũ (không re-login). User override qua Settings.
_DEFAULT_UPI_MAX_OUTER_CYCLES = 1
# Cooldown (giây) giữa 2 outer-cycle re-login — phá burst-signature (tránh
# OpenAI/Cloudflare nhận diện chuỗi login dồn dập từ cùng account).
_UPI_INTER_CYCLE_COOLDOWN = 10.0
# Số approve attempt IP/edge-reject (blocked|403|429) LIÊN TIẾP để break cycle
# sớm → re-login (chỉ áp dụng khi max_outer_cycles>1). 0 = off (chạy hết
# approve_retries mới re-login). Default 12 ≈ 1 batch + buffer.
_DEFAULT_UPI_RELOGIN_BLOCK_STREAK = 12


@dataclass
class UpiJob:
    id: str
    email: str
    password: str
    secret: str | None = None
    status: JobStatus = "queued"
    log_lines: list[str] = field(default_factory=list)
    error: str | None = None
    qr_path: str | None = None
    qr_source: str | None = None
    qr_reason: str | None = None
    qr_expires_at: int | None = None
    payment_link: str | None = None
    amount: int = 0
    return_url: str | None = None
    checkout_session: str | None = None
    has_upi_uri: bool = False
    has_qr_image_url: bool = False
    backend_exception_count: int = 0
    confirm_attempts: list[dict[str, Any]] = field(default_factory=list)
    approve_attempts: list[dict[str, Any]] = field(default_factory=list)
    page_refresh_attempts: list[dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    # Auth artifacts giữ in-memory để endpoint check-session gọi /api/auth/session
    # khi user request (sau khi QR hết hạn). KHÔNG serialize ra to_dict() —
    # tránh leak credentials qua SSE/snapshot. Chỉ tồn tại trong RAM, mất khi
    # restart server (UpiJob vốn không persist DB).
    _access_token: str | None = field(default=None, repr=False)
    _session_cookies: list[dict[str, Any]] | None = field(default=None, repr=False)
    # Proxy concrete URL đã mint access_token (= IP login Step1, F-A). Lưu để
    # replay Bearer entitlement-check qua đúng IP (tránh 403/correlation) + ghi
    # vào token export. repr=False + KHÔNG vào to_dict() — không leak.
    _active_proxy: str | None = field(default=None, repr=False)
    # Raw pool line (mark_dead key, F-J) + knob cache (load 1 lần/job, F-H).
    _active_proxy_line: str | None = field(default=None, repr=False)
    _proxy_knobs: dict | None = field(default=None, repr=False)
    # Cache kết quả check-session gần nhất để frontend không phải re-fetch khi
    # user mở lại UI / re-render. None = chưa check bao giờ.
    plan_check: dict[str, Any] | None = None
    # Số outer-cycle re-login đã chạy (1 = không re-login; >1 = đã re-login khi
    # all-blocked). UI badge ↻ N/M chỉ hiện khi cycle_count > 1.
    cycle_count: int = 1
    rail: str = "cs"
    verdict_code: str | None = None
    verdict_label: str | None = None
    tg_message_id: int | None = field(default=None, repr=False)
    tg_plus_notified: bool = field(default=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "status": self.status,
            "error": self.error,
            "amount": self.amount,
            "return_url": self.return_url,
            "checkout_session": self.checkout_session,
            "has_qr": bool(self.qr_path),
            "qr_source": self.qr_source,
            "qr_reason": self.qr_reason,
            "qr_expires_at": self.qr_expires_at,
            "payment_link": self.payment_link,
            "has_upi_uri": self.has_upi_uri,
            "has_qr_image_url": self.has_qr_image_url,
            "backend_exception_count": self.backend_exception_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "plan_check": self.plan_check,
            "cycle_count": self.cycle_count,
            "rail": self.rail,
            "verdict_code": self.verdict_code,
            "verdict_label": self.verdict_label,
            "can_check_plan": bool(self._session_cookies),
            "duration": (
                (self.finished_at or time.time()) - self.started_at if self.started_at else None
            ),
            "log_count": len(self.log_lines),
        }

    def to_dict_full(self) -> dict[str, Any]:
        d = self.to_dict()
        d["log_lines"] = list(self.log_lines)
        d["confirm_attempts"] = list(self.confirm_attempts)
        d["approve_attempts"] = list(self.approve_attempts)
        d["page_refresh_attempts"] = list(self.page_refresh_attempts)
        d["qr_path"] = self.qr_path
        return d


def _serialize_upi_meta(job: UpiJob) -> str:
    """Serialize UPI-specific state into jobs.session_data JSON column."""
    return json.dumps(
        {
            "qr_path": job.qr_path,
            "qr_source": job.qr_source,
            "qr_reason": job.qr_reason,
            "qr_expires_at": job.qr_expires_at,
            "amount": job.amount,
            "return_url": job.return_url,
            "checkout_session": job.checkout_session,
            "has_upi_uri": job.has_upi_uri,
            "has_qr_image_url": job.has_qr_image_url,
            "backend_exception_count": job.backend_exception_count,
            "plan_check": job.plan_check,
            "cycle_count": job.cycle_count,
            "rail": job.rail,
            "verdict_code": job.verdict_code,
            "verdict_label": job.verdict_label,
            "tg_message_id": job.tg_message_id,
            "tg_plus_notified": job.tg_plus_notified,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


class UpiJobManager:
    """Quản lý UPI QR jobs.

    Hỗ trợ persist SQLite qua ``JobRepository`` (``job_type='upi'``) khi được
    truyền ``job_repo``; fallback in-memory thuần khi ``job_repo=None`` (unit test).
    Multi-mode = không stagger giữa job start (theo yêu cầu UI).
    """

    def __init__(self, *, max_concurrent: int = 1, job_repo: "JobRepository | None" = None):
        self.jobs: dict[str, UpiJob] = {}
        self.order: list[str] = []
        self._max = max_concurrent
        self._job_repo: "JobRepository | None" = job_repo
        self._job_timeout = _DEFAULT_UPI_JOB_TIMEOUT
        self._approve_retries = _DEFAULT_UPI_APPROVE_RETRIES
        self._approve_retry_delay = _DEFAULT_UPI_APPROVE_RETRY_DELAY
        self._restart_threshold = _DEFAULT_UPI_RESTART_THRESHOLD
        self._max_restarts = _DEFAULT_UPI_MAX_RESTARTS
        self._proxy_from_step = _DEFAULT_UPI_PROXY_FROM_STEP
        self._max_outer_cycles = _DEFAULT_UPI_MAX_OUTER_CYCLES
        self._relogin_block_streak = _DEFAULT_UPI_RELOGIN_BLOCK_STREAK
        self._confirm_mode: str = "pm_id"
        self._passive_captcha_enabled: bool = True
        self._browser_approve_fallback: bool = True
        self._verify_instructions: bool = True
        self._local_mandate_enabled: bool = True
        self._tasks: dict[str, asyncio.Task] = {}
        self._plan_watch_tasks: dict[str, asyncio.Task] = {}
        self._job_queue: asyncio.Queue[str] = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._worker_started = False
        self._shutting_down: bool = False
        # In-memory cache: email (lowercase) → {plan, verified_at, source,
        # active_proxy}. Lifecycle = process lifetime (mất khi restart server).
        # Thêm khi check_plan() trả is_plus=True; xoá khi recheck rớt khỏi Plus
        # hoặc user force-retry. add_jobs() check cache để skip flow probe khi
        # email đã verify Plus (frontend hiển thị status='success' ngay,
        # plan_check.from_cache=True).
        self._plus_cache: dict[str, dict[str, Any]] = {}

    # ── Properties ──────────────────────────────────────────────────────
    @property
    def max_concurrent(self) -> int:
        return self._max

    def set_max_concurrent(self, n: int) -> None:
        if n < 1 or n > 200:
            raise ValueError("max_concurrent phải trong [1, 200]")
        self._max = n
        self._ensure_workers()

    @property
    def job_timeout(self) -> float:
        return self._job_timeout

    def set_job_timeout(self, seconds: float) -> None:
        if seconds < 60 or seconds > 7200:
            raise ValueError("job_timeout phải trong [60, 7200]")
        self._job_timeout = float(seconds)

    @property
    def approve_retries(self) -> int:
        return self._approve_retries

    def set_approve_retries(self, n: int) -> None:
        if n < 1 or n > 2000:
            raise ValueError("approve_retries phải trong [1, 2000]")
        self._approve_retries = n

    @property
    def approve_retry_delay(self) -> float:
        return self._approve_retry_delay

    def set_approve_retry_delay(self, seconds: float) -> None:
        # Floor 2s. Cap 60s — > 60s vô nghĩa với QR expire 5 phút.
        if seconds < 2 or seconds > 60:
            raise ValueError("approve_retry_delay phải trong [2, 60] giây")
        self._approve_retry_delay = float(seconds)

    @property
    def restart_threshold(self) -> int:
        return self._restart_threshold

    def set_restart_threshold(self, n: int) -> None:
        if n < 0 or n > 1000:
            raise ValueError("restart_threshold phải trong [0, 1000]")
        self._restart_threshold = n

    @property
    def max_restarts(self) -> int:
        return self._max_restarts

    def set_max_restarts(self, n: int) -> None:
        if n < 0 or n > 2000:
            raise ValueError("max_restarts phải trong [0, 2000]")
        self._max_restarts = n

    @property
    def proxy_from_step(self) -> int:
        return self._proxy_from_step

    def set_proxy_from_step(self, n: int) -> None:
        if n < 1 or n > 6:
            raise ValueError("proxy_from_step phải trong [1, 6]")
        self._proxy_from_step = n

    @property
    def max_outer_cycles(self) -> int:
        return self._max_outer_cycles

    def set_max_outer_cycles(self, n: int) -> None:
        if n < 1 or n > 5:
            raise ValueError("max_outer_cycles phải trong [1, 5]")
        self._max_outer_cycles = n

    @property
    def relogin_block_streak(self) -> int:
        return self._relogin_block_streak

    def set_relogin_block_streak(self, n: int) -> None:
        if n < 0 or n > 1000:
            raise ValueError("relogin_block_streak phải trong [0, 1000]")
        self._relogin_block_streak = n

    @property
    def confirm_mode(self) -> str:
        return self._confirm_mode

    def set_confirm_mode(self, mode: str) -> None:
        if mode not in ("pm_id", "inline"):
            raise ValueError("confirm_mode phải là 'pm_id' hoặc 'inline'")
        self._confirm_mode = mode

    @property
    def passive_captcha_enabled(self) -> bool:
        return self._passive_captcha_enabled

    def set_passive_captcha_enabled(self, v: bool) -> None:
        self._passive_captcha_enabled = bool(v)

    @property
    def browser_approve_fallback(self) -> bool:
        return self._browser_approve_fallback

    def set_browser_approve_fallback(self, v: bool) -> None:
        self._browser_approve_fallback = bool(v)

    @property
    def verify_instructions(self) -> bool:
        return self._verify_instructions

    def set_verify_instructions(self, v: bool) -> None:
        self._verify_instructions = bool(v)

    @property
    def local_mandate_enabled(self) -> bool:
        return self._local_mandate_enabled

    def set_local_mandate_enabled(self, v: bool) -> None:
        self._local_mandate_enabled = bool(v)

    def apply_settings(self, settings: dict) -> None:
        """Hydrate fields từ settings dict (startup boot)."""
        _hydrate_proxy_pool_from_settings(settings)
        if "upi.max_concurrent" in settings:
            val = int(settings["upi.max_concurrent"])
            if 1 <= val <= 200:
                self._max = val
        if "upi.job_timeout" in settings:
            val = float(settings["upi.job_timeout"])
            if 60 <= val <= 7200:
                self._job_timeout = val
        if "upi.approve_retries" in settings:
            val = int(settings["upi.approve_retries"])
            if 1 <= val <= 2000:
                self._approve_retries = val
        if "upi.approve_retry_delay" in settings:
            val = float(settings["upi.approve_retry_delay"])
            if 2.0 <= val <= 60.0:
                self._approve_retry_delay = val
        if "upi.approve.restart_threshold" in settings:
            val = int(settings["upi.approve.restart_threshold"])
            if 0 <= val <= 1000:
                self._restart_threshold = val
        if "upi.approve.max_restarts" in settings:
            val = int(settings["upi.approve.max_restarts"])
            if 0 <= val <= 2000:
                self._max_restarts = val
        if "upi.proxy_from_step" in settings:
            val = int(settings["upi.proxy_from_step"])
            if 1 <= val <= 6:
                self._proxy_from_step = val
        if "upi.max_outer_cycles" in settings:
            val = int(settings["upi.max_outer_cycles"])
            if 1 <= val <= 5:
                self._max_outer_cycles = val
        if "upi.relogin_block_streak" in settings:
            val = int(settings["upi.relogin_block_streak"])
            if 0 <= val <= 1000:
                self._relogin_block_streak = val
        if "upi.confirm_mode" in settings:
            val = str(settings["upi.confirm_mode"])
            if val in ("pm_id", "inline"):
                self._confirm_mode = val
        if "upi.passive_captcha_enabled" in settings:
            self._passive_captcha_enabled = bool(settings["upi.passive_captcha_enabled"])
        if "upi.browser_approve_fallback" in settings:
            self._browser_approve_fallback = bool(settings["upi.browser_approve_fallback"])
        if "upi.verify_instructions" in settings:
            self._verify_instructions = bool(settings["upi.verify_instructions"])
        if "upi.local_mandate_enabled" in settings:
            self._local_mandate_enabled = bool(settings["upi.local_mandate_enabled"])

    # ── SSE broadcast ───────────────────────────────────────────────────
    def _broadcast(self, event: dict[str, Any]) -> None:
        if _sse_mux is not None:
            _sse_mux.publish("upi", event)

    def _broadcast_job(self, job: UpiJob) -> None:
        self._broadcast({"type": "job", "job": job.to_dict()})

    def _job_log(self, job: UpiJob, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        job.log_lines.append(line)
        if len(job.log_lines) > 2000:
            job.log_lines = job.log_lines[-2000:]
        if self._job_repo is not None:
            try:
                self._job_repo.append_log(job.id, line)
            except Exception as exc:  # noqa: BLE001
                _log.debug("UpiMgr: append_log failed for %s: %s", job.id, exc)
        self._broadcast({"type": "log", "job_id": job.id, "line": line})

    def _persist_upi_create(self, job: UpiJob) -> None:
        if self._job_repo is None:
            return
        try:
            combo_str = f"{job.email}|{job.password}|{job.secret}" if job.secret else f"{job.email}|{job.password}"
            self._job_repo.create({
                "id": job.id,
                "email": job.email,
                "combo": combo_str,
                "mail_mode": "outlook",
                "reg_mode": "pure_request",
                "status": job.status,
                "error": job.error,
                "password": job.password,
                "secret": job.secret,
                "payment_link": job.payment_link,
                "created_at": job.created_at,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "job_type": "upi",
            })
            if job.plan_check is not None or job.qr_path:
                self._job_repo.update_status(
                    job.id,
                    job.status,
                    error=job.error,
                    payment_link=job.payment_link,
                    session_data=_serialize_upi_meta(job),
                )
        except Exception as exc:  # noqa: BLE001
            _log.warning("UpiMgr: persist create failed for %s: %s", job.id, exc)

    def _persist_upi_sync(self, job: UpiJob) -> None:
        if self._job_repo is None:
            return
        try:
            self._job_repo.update_status(
                job.id,
                job.status,
                error=job.error,
                password=job.password,
                secret=job.secret,
                payment_link=job.payment_link,
                session_data=_serialize_upi_meta(job),
            )
        except Exception as exc:  # noqa: BLE001
            _log.debug("UpiMgr: persist sync failed for %s: %s", job.id, exc)

    # ── Worker pool (no stagger) ───────────────────────────────────────
    def _ensure_workers(self) -> None:
        if not self._worker_started:
            self._worker_started = True
        self._workers = [t for t in self._workers if not t.done()]
        while len(self._workers) < self._max:
            task = asyncio.create_task(self._worker_loop())
            self._workers.append(task)
        while len(self._workers) > self._max:
            task = self._workers.pop()
            task.cancel()

    async def _worker_loop(self) -> None:
        try:
            while True:
                job_id = await self._job_queue.get()
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                inner = asyncio.create_task(self._run_job(job))
                self._tasks[job_id] = inner
                try:
                    await inner
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelled():
                        raise
                    if inner.cancelled():
                        continue
                    raise
                finally:
                    self._tasks.pop(job_id, None)
        except asyncio.CancelledError:
            pass

    # ── Public CRUD ─────────────────────────────────────────────────────
    def add_jobs(self, combos: list[str]) -> list[UpiJob]:
        existing_emails = {j.email.lower() for j in self.jobs.values() if j.status != "cancelled"}
        out: list[UpiJob] = []
        for raw in combos:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 2:
                jid = uuid.uuid4().hex[:12]
                job = UpiJob(
                    id=jid, email="<invalid>", password="",
                    status="error",
                    error=f"format sai, cần email|password|secret: {line[:60]}",
                    finished_at=time.time(),
                )
                self.jobs[jid] = job
                self.order.append(jid)
                self._persist_upi_create(job)
                self._broadcast_job(job)
                out.append(job)
                continue
            email = parts[0]
            password = parts[1]
            secret = parts[2] if len(parts) >= 3 and parts[2] else None
            if "@" not in email:
                jid = uuid.uuid4().hex[:12]
                job = UpiJob(
                    id=jid, email=email or "<invalid>", password="",
                    status="error",
                    error=f"email không hợp lệ: {email!r}",
                    finished_at=time.time(),
                )
                self.jobs[jid] = job
                self.order.append(jid)
                self._persist_upi_create(job)
                self._broadcast_job(job)
                out.append(job)
                continue
            if email.lower() in existing_emails:
                continue
            existing_emails.add(email.lower())
            jid = uuid.uuid4().hex[:12]
            cached_plus = self._plus_cache.get(email.lower())
            if cached_plus is not None:
                now = time.time()
                job = UpiJob(
                    id=jid,
                    email=email,
                    password=password,
                    secret=secret,
                    status="success",
                    error=None,
                    finished_at=now,
                    plan_check={
                        "ok": True,
                        "plan": cached_plus.get("plan"),
                        "is_plus": True,
                        "expires": None,
                        "checked_at": int(cached_plus.get("verified_at", now)),
                        "error": None,
                        "from_cache": True,
                        "source": cached_plus.get("source") or "check_plan",
                    },
                )
                self.jobs[jid] = job
                self.order.append(jid)
                self._persist_upi_create(job)
                self._broadcast_job(job)
                self._job_log(
                    job,
                    f"[plus-cache] hit — skip flow (verified at "
                    f"{int(cached_plus.get('verified_at', now))}, "
                    f"plan={cached_plus.get('plan') or '?'})",
                )
                out.append(job)
                continue
            job = UpiJob(id=jid, email=email, password=password, secret=secret)
            self.jobs[jid] = job
            self.order.append(jid)
            self._persist_upi_create(job)
            self._broadcast_job(job)
            out.append(job)

        self._ensure_workers()
        for j in out:
            if j.status == "queued":
                self._job_queue.put_nowait(j.id)
        return out

    def list_jobs(self) -> list[dict[str, Any]]:
        return [self.jobs[jid].to_dict() for jid in self.order if jid in self.jobs]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return job.to_dict_full() if job else None

    def get_log(self, job_id: str) -> list[str]:
        job = self.jobs.get(job_id)
        return list(job.log_lines) if job else []

    def get_qr_path(self, job_id: str) -> Path | None:
        job = self.jobs.get(job_id)
        if not job or not job.qr_path:
            return None
        path = Path(job.qr_path)
        return path if path.exists() else None

    async def stop_all(self) -> int:
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        count = 0
        for job_id, job in list(self.jobs.items()):
            if job.status in ("running", "queued"):
                task = self._tasks.get(job_id)
                if task and not task.done():
                    task.cancel()
                job.status = "cancelled"
                job.finished_at = time.time()
                self._persist_upi_sync(job)
                self._broadcast_job(job)
                count += 1
        return count

    def shutdown(self) -> None:
        self._shutting_down = True
        for w in self._workers:
            if not w.done():
                w.cancel()
        self._workers.clear()
        for t in list(self._plan_watch_tasks.values()):
            if t and not t.done():
                t.cancel()
        self._plan_watch_tasks.clear()

    def _cancel_plan_watch(self, job_id: str) -> None:
        wtask = self._plan_watch_tasks.pop(job_id, None)
        if wtask and not wtask.done():
            wtask.cancel()

    def clear_finished(self) -> int:
        if self._job_repo is not None:
            try:
                self._job_repo.delete_finished(job_type="upi")
            except Exception as exc:  # noqa: BLE001
                _log.warning("UpiMgr: delete_finished SQLite failed: %s", exc)
        removed = 0
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job.status in ("success", "error"):
                self._cancel_plan_watch(jid)
                # Cleanup QR file để không tích tụ.
                if job.qr_path:
                    try:
                        Path(job.qr_path).unlink(missing_ok=True)
                    except OSError as exc:
                        _log.warning("UpiMgr: unlink QR %s failed: %s", job.qr_path, exc)
                self.jobs.pop(jid, None)
                self.order.remove(jid)
                self._tasks.pop(jid, None)
                removed += 1
        if removed:
            self._broadcast({"type": "clear_finished", "removed": removed})
        return removed

    async def clear_all(self) -> int:
        """Xoá TẤT CẢ jobs (mọi status) khỏi memory + SQLite (job_type='upi')."""
        # Drain queue — tránh worker pick job mới
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        # Cancel tất cả running tasks + plan watchers
        for _jid, task in list(self._tasks.items()):
            if task and not task.done():
                task.cancel()
        for _jid, wtask in list(self._plan_watch_tasks.items()):
            if wtask and not wtask.done():
                wtask.cancel()

        if self._job_repo is not None:
            try:
                self._job_repo.delete_all(job_type="upi")
            except Exception as exc:  # noqa: BLE001
                _log.warning("UpiMgr: delete_all SQLite failed: %s", exc)

        # Cleanup QR file cho mọi job (không chỉ done) — clear_all xoá hết
        # nên file QR cũng đi theo, tránh tích tụ trên đĩa.
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job.qr_path:
                try:
                    Path(job.qr_path).unlink(missing_ok=True)
                except OSError as exc:
                    _log.warning(
                        "UpiMgr: unlink QR %s failed: %s", job.qr_path, exc
                    )

        removed = len(self.jobs)
        self.jobs.clear()
        self.order.clear()
        self._tasks.clear()
        self._plan_watch_tasks.clear()

        if removed:
            self._broadcast({"type": "clear_all", "removed": removed})
        return removed

    def remove_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        self._cancel_plan_watch(job_id)
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        if self._job_repo is not None:
            try:
                self._job_repo.delete(job_id)
            except Exception as exc:  # noqa: BLE001
                _log.warning("UpiMgr: delete job %s SQLite failed: %s", job_id, exc)
        if job.qr_path:
            try:
                Path(job.qr_path).unlink(missing_ok=True)
            except OSError as exc:
                _log.warning("UpiMgr: unlink QR %s failed: %s", job.qr_path, exc)
        self.jobs.pop(job_id, None)
        if job_id in self.order:
            self.order.remove(job_id)
        self._tasks.pop(job_id, None)
        self._broadcast({"type": "remove", "job_id": job_id})
        return True

    async def check_plan(self, job_id: str) -> dict[str, Any]:
        """Gọi /api/auth/session bằng cookies đã lưu để biết plan hiện tại.

        Dùng khi QR đã hết hạn — user muốn xác nhận giao dịch UPI có pump
        account lên Plus chưa. Cookies được lưu vào job._session_cookies sau
        khi step 1 (login) thành công, KHÔNG persist DB nên mất khi restart
        server.

        Plan đọc LIVE từ /backend-api entitlement (Bearer accessToken), fallback
        về plan trong /api/auth/session cache nếu live fail.

        Trả dict với keys:
            ok: bool
            plan: str | None     (e.g. "plus", "free", "team")
            is_plus: bool        (live: strict Plus-only; fallback: plan chứa "plus")
            expires: str | None  (ISO timestamp từ session.expires)
            checked_at: int      (unix seconds)
            error: str | None    (chỉ khi ok=False)

        Không raise — fail-soft, lưu error message trong dict để frontend hiển
        thị bên cạnh badge HẾT HẠN. Cache vào job.plan_check để các request
        sau (re-render UI) không gọi lại.
        """
        job = self.jobs.get(job_id)
        if job is None:
            return {
                "ok": False,
                "plan": None,
                "is_plus": False,
                "expires": None,
                "checked_at": int(time.time()),
                "error": "job không tồn tại",
            }

        if not job._session_cookies:
            # Sau restart server: cookie in-memory mất → thử load từ Session_Store
            # (file cache bền) để vẫn check_plan được (GAP 6).
            try:
                from session_provider import get_session_store
                _rec = get_session_store().load(job.email)
                if _rec and _rec.get("cookies"):
                    job._session_cookies = _rec["cookies"]
                    if not job._access_token and _rec.get("access_token"):
                        job._access_token = _rec["access_token"]
            except Exception as exc:  # noqa: BLE001 — best-effort restore
                _log.debug("check_plan store restore failed for %s: %s", job.email, exc)

        if not job._session_cookies:
            result = {
                "ok": False,
                "plan": None,
                "is_plus": False,
                "expires": None,
                "checked_at": int(time.time()),
                "error": "không có session cookies (job chưa login thành công hoặc server đã restart)",
            }
            job.plan_check = result
            self._broadcast_job(job)
            return result

        try:
            from ..session_phase import (
                fetch_session_via_http,
                fetch_account_entitlement,
                SessionError,
            )
        except ImportError:
            from session_phase import (
                fetch_session_via_http,
                fetch_account_entitlement,
                SessionError,
            )

        try:
            data = await fetch_session_via_http(
                cookies=job._session_cookies,
                proxy=None,  # cookies-based auth không kén IP
                timeout=20.0,
            )
        except SessionError as exc:
            self._job_log(job, f"[check-plan] session fail: {exc}")
            result = {
                "ok": False,
                "plan": None,
                "is_plus": False,
                "expires": None,
                "checked_at": int(time.time()),
                "error": f"session error: {exc}",
            }
            job.plan_check = result
            self._broadcast_job(job)
            return result
        except Exception as exc:  # noqa: BLE001
            self._job_log(job, f"[check-plan] unexpected: {exc}")
            result = {
                "ok": False,
                "plan": None,
                "is_plus": False,
                "expires": None,
                "checked_at": int(time.time()),
                "error": f"unexpected: {exc}",
            }
            job.plan_check = result
            self._broadcast_job(job)
            return result

        # Plan đọc LIVE từ /backend-api entitlement (Bearer): phản ánh trạng thái
        # subscription thật trong DB, không bị trễ như planType cache trong
        # /api/auth/session JWT (badge kẹt FREE sau khi UPI pump lên Plus).
        # Ưu tiên accessToken tươi vừa mint từ /api/auth/session ở trên (token lúc
        # login có thể đã cũ/rotate sau khi user quét QR thanh toán).
        fresh_token = data.get("accessToken") if isinstance(data, dict) else None
        if isinstance(fresh_token, str) and fresh_token.strip():
            job._access_token = fresh_token.strip()
        token = job._access_token
        try:
            try:
                ent = await fetch_account_entitlement(
                    access_token=token,
                    proxy=job._active_proxy,  # None = IP trần (đã verify vẫn 200)
                    timeout=20.0,
                )
            except SessionError:
                if not job._active_proxy:
                    raise
                # Sticky proxy 5 phút (-sid-xxxx-t-5) có thể đã hết hạn lúc chờ quét QR
                # → retry direct (IP trần vẫn trả 200 với Bearer token hợp lệ).
                ent = await fetch_account_entitlement(
                    access_token=token,
                    proxy=None,
                    timeout=20.0,
                )
            plan = ent.get("plan")
            is_plus = bool(ent.get("is_plus"))
        except SessionError as exc:
            # Live fail → fallback đọc plan từ session cache (kém tươi nhưng còn
            # tốt hơn không có gì). exc đã scrub token + chỉ kèm status code.
            self._job_log(job, f"[check-plan] entitlement live fail, fallback session: {exc}")
            plan = _extract_plan_from_session(data)
            is_plus = bool(plan and "plus" in plan.lower())

        # `expires` giữ nguồn session-expiry như cũ — KHÔNG đổi sang subscription
        # expires_at để field không mang 2 nghĩa (frontend countdown đọc
        # qr_expires_at riêng, không dùng field này).
        expires_raw = data.get("expires") if isinstance(data, dict) else None
        expires_str = expires_raw if isinstance(expires_raw, str) else None
        result = {
            "ok": True,
            "plan": plan,
            "is_plus": is_plus,
            "expires": expires_str,
            "checked_at": int(time.time()),
            "error": None,
        }
        self._job_log(job, f"[check-plan] plan={plan or '?'} is_plus={is_plus}")
        job.plan_check = result
        # Plus cache write-through + self-heal:
        #   is_plus=True  → upsert cache (email lowercase) để lần paste sau
        #                   skip flow probe.
        #   is_plus=False → DELETE cache nếu có (recheck self-heal: acc bị
        #                   churn / rớt Plus → không trả false-positive nữa).
        # Wrap try/except defensive — cache fail KHÔNG break check_plan response.
        try:
            email_key = job.email.lower()
            if is_plus:
                self._plus_cache[email_key] = {
                    "plan": plan,
                    "verified_at": int(time.time()),
                    "source": "check_plan",
                    "active_proxy": job._active_proxy,
                }
            else:
                self._plus_cache.pop(email_key, None)
        except Exception as exc:  # noqa: BLE001 — cache best-effort
            _log.warning("UpiMgr: plus_cache update failed for %s: %s", job.email, exc)
        if is_plus and not job.tg_plus_notified:
            job.tg_plus_notified = True
            await self._notify_telegram_plus(job, plan=plan)
        self._persist_upi_sync(job)
        self._broadcast_job(job)
        return result

    async def retry_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        self._cancel_plan_watch(job_id)
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        # Clean QR cũ.
        if job.qr_path:
            try:
                Path(job.qr_path).unlink(missing_ok=True)
            except OSError:
                pass
        job.status = "queued"
        job.error = None
        job.qr_path = None
        job.qr_source = None
        job.qr_reason = None
        job.qr_expires_at = None
        job.amount = 0
        job.return_url = None
        job.checkout_session = None
        job.has_upi_uri = False
        job.has_qr_image_url = False
        job.backend_exception_count = 0
        job.confirm_attempts = []
        job.approve_attempts = []
        job.page_refresh_attempts = []
        job.started_at = None
        job.finished_at = None
        job.tg_message_id = None
        job.tg_plus_notified = False
        # Reset auth artifacts + plan check — cookies/token cũ không còn ý nghĩa
        # cho run mới (sẽ lấy lại từ login mới).
        job._access_token = None
        job._session_cookies = None
        job.plan_check = None
        self._persist_upi_sync(job)
        retry_line = f"[{datetime.now():%H:%M:%S}] -- retry --"
        job.log_lines.append(retry_line)
        if self._job_repo is not None:
            try:
                self._job_repo.append_log(job.id, retry_line)
            except Exception:  # noqa: BLE001
                pass
        self._broadcast_job(job)
        self._broadcast({"type": "log", "job_id": job_id, "line": retry_line})
        self._ensure_workers()
        self._job_queue.put_nowait(job_id)
        return True

    async def retry_failed(self) -> int:
        """Retry tất cả UPI jobs có status error hoặc cancelled.

        Return số job đã retry thành công.
        """
        retried = 0
        targets = [
            jid for jid, job in self.jobs.items()
            if job.status in ("error", "cancelled")
        ]
        for jid in targets:
            ok = await self.retry_job(jid)
            if ok:
                retried += 1
        return retried

    async def retry_expired_free(self) -> int:
        """Retry tất cả UPI jobs có QR đã hết hạn nhưng vẫn FREE (chưa lên Plus).

        Điều kiện match (tất cả phải đúng):
          - status == 'success' (đã ra QR thật, không phải error/cancelled).
          - qr_expires_at < time.time() (QR đã hết hạn).
          - plan_check.ok is True (đã verify thật, KHÔNG retry job chưa check
            kịp — tránh retry sớm khi plan có thể đang chuyển trạng thái).
          - plan_check.is_plus is False (vẫn Free — chính là case user muốn
            chạy lại flow để hy vọng promo / proxy / Stripe ổn hơn lần sau).

        Job cached (plan_check.from_cache=True) tự động bị loại vì cached
        nghĩa là is_plus=True → không match điều kiện trên.

        Return:
            Số job đã retry thành công.
        """
        now = time.time()
        targets: list[str] = []
        for jid, job in self.jobs.items():
            if job.status != "success":
                continue
            if not job.qr_expires_at or job.qr_expires_at >= now:
                continue
            pc = job.plan_check
            if not pc or pc.get("ok") is not True:
                continue
            if pc.get("is_plus"):
                continue
            targets.append(jid)

        retried = 0
        for jid in targets:
            ok = await self.retry_job(jid)
            if ok:
                retried += 1
        return retried

    # ── Telegram notify ─────────────────────────────────────────────────
    async def _notify_telegram(self, job: UpiJob) -> None:
        """Gửi QR + combo qua Telegram (best-effort). Không raise ra ngoài.

        Log mọi nhánh skip/fail vào job log để dễ debug khi user "không thấy
        tin về" — tránh silent fallback.
        """
        from .telegram_notifier import TelegramNotifyError, get_telegram_notifier

        notifier = get_telegram_notifier()
        if not notifier.enabled:
            self._job_log(job, "[tg]   skip            —  toggle 'Gửi Telegram' đang tắt")
            return
        if not notifier.configured:
            self._job_log(job, "[tg]   skip            —  bot_token/chat_id chưa cấu hình (Settings → Telegram)")
            return
        try:
            tg_meta: dict[str, Any] = {}
            sent = await notifier.notify_upi_qr(
                email=job.email,
                password=job.password,
                secret=job.secret,
                amount=job.amount,
                qr_path=job.qr_path,
                qr_expires_at=job.qr_expires_at,
                checkout_session=job.checkout_session,
                return_url=job.return_url,
                payment_link=job.payment_link,
                out_meta=tg_meta,
                log=lambda msg: self._job_log(job, msg),
            )
            if isinstance(tg_meta.get("message_id"), int):
                job.tg_message_id = tg_meta["message_id"]
                self._persist_upi_sync(job)
            if sent:
                self._broadcast_job(job)
        except TelegramNotifyError as exc:
            self._job_log(job, f"[tg]   send            ✗  {exc}")
        except Exception as exc:  # noqa: BLE001
            self._job_log(job, f"[tg]   send            ✗  {type(exc).__name__}: {exc}")

    async def _notify_telegram_plus(self, job: UpiJob, *, plan: str | None = "plus") -> None:
        """Gửi reply xác nhận nâng cấp Plus trên Telegram (best-effort)."""
        try:
            from .telegram_notifier import get_telegram_notifier

            notifier = get_telegram_notifier()
            if not notifier.enabled or not notifier.configured:
                return
            await notifier.notify_upi_plus_upgraded(
                email=job.email,
                password=job.password,
                secret=job.secret,
                plan=plan,
                reply_to_message_id=job.tg_message_id,
                log=lambda msg: self._job_log(job, msg),
            )
        except Exception as exc:  # noqa: BLE001
            self._job_log(job, f"[tg]   plus-notify     ✗  {exc}")

    # ── Run job ─────────────────────────────────────────────────────────
    async def _run_upi_cycles(
        self,
        job: UpiJob,
        *,
        leased_proxy: str | None,
        initial_raw_pool: list[str],
        qr_out_path: Path,
        log,
        auth_sink: dict[str, Any],
        login_fn=None,
    ) -> UpiQrResult:
        """Outer re-login loop: chạy ``run_upi_qr_probe`` tối đa ``_max_outer_cycles`` lần.

        Re-login (cycle kế) CHỈ khi cycle vừa rồi fail VÀ MỌI approve attempt
        đều IP/edge-reject (``cycle_all_blocked``) — lúc đó token + checkout +
        IP mới mới có ý nghĩa. result.ok hoặc fail-loại-khác (login fail /
        no-offer / transient/network) → dừng ngay, KHÔNG re-login spam.

        Cycle kế lấy ordering proxy tươi (round_robin advance / random reshuffle)
        → approve loop khởi đầu không lockstep cùng IP cycle trước. Inner runner
        (``run_upi_qr_probe``) giữ NGUYÊN: login→checkout→confirm→approve +
        restart-phase, network-recovery... Không đụng lõi.

        ``max_outer_cycles=1`` → loop chạy đúng 1 lần, hành vi y hệt bản cũ.
        """
        max_cycles = self._max_outer_cycles
        # Block-streak chỉ bật khi có re-login (>1 cycle) — single-cycle giữ
        # nguyên semantics approve loop (chạy hết approve_retries).
        block_streak = self._relogin_block_streak if max_cycles > 1 else 0
        job.cycle_count = 1  # reset đầu run (retry job reuse object — tránh badge cũ)
        budget = self._job_timeout * max_cycles  # = effective_timeout ở _run_job
        loop_started = time.monotonic()
        # Accumulate attempts qua các cycle (tag "cycle") — giữ full history cho
        # UI debug, KHÔNG đụng lõi run_upi_qr_probe (gộp ở manager).
        all_confirm: list[dict[str, Any]] = []
        all_approve: list[dict[str, Any]] = []
        all_refresh: list[dict[str, Any]] = []
        result: UpiQrResult | None = None
        for cycle in range(1, max_cycles + 1):
            if cycle == 1:
                raw_pool = initial_raw_pool
            else:
                # Budget guard: không start cycle mới nếu thời gian còn < 1 cycle
                # đầy đủ → tránh wait_for(effective_timeout) cancel giữa chừng
                # (mất token export/QR của cycle dở).
                remaining = budget - (time.monotonic() - loop_started)
                if remaining < self._job_timeout:
                    self._job_log(
                        job,
                        f"[cycle] còn {remaining:.0f}s < {self._job_timeout:.0f}s/cycle "
                        f"→ dừng, không re-login dở (giữ kết quả cycle {cycle - 1})",
                    )
                    break
                self._job_log(
                    job,
                    f"[cycle] re-login {cycle}/{max_cycles} — toàn bộ approve "
                    f"cycle trước bị IP/edge-reject → token + checkout + IP mới",
                )
                # Ordering tươi mỗi cycle: round_robin advance cursor / random
                # reshuffle → cycle mới spawn IP khác cycle cũ.
                raw_pool = list(get_proxy_pool().ordered_for_job(first=leased_proxy))
                # Cooldown phá burst-signature trước khi re-login (RT — anti-detect).
                await asyncio.sleep(_UPI_INTER_CYCLE_COOLDOWN)
            # mark_dead key cho network error trong cycle này (raw line đầu).
            job._active_proxy_line = raw_pool[0] if raw_pool else None
            result = await run_upi_qr_probe(
                email=job.email,
                password=job.password,
                secret=job.secret,
                proxy_pool=raw_pool,
                approve_retries=self._approve_retries,
                qr_out_path=qr_out_path,
                log=log,
                restart_threshold=self._restart_threshold,
                max_restarts=self._max_restarts,
                proxy_from_step=self._proxy_from_step,
                approve_retry_delay=self._approve_retry_delay,
                relogin_block_streak=block_streak,
                auth_sink=auth_sink,
                login_fn=login_fn,
                force_fresh=(cycle > 1),  # cycle re-login đổi IP → bỏ reuse cache (GAP 2)
                confirm_mode=self._confirm_mode,
                passive_captcha_enabled=self._passive_captcha_enabled,
                browser_approve_fallback=self._browser_approve_fallback,
                verify_instructions=self._verify_instructions,
                local_mandate_enabled=self._local_mandate_enabled,
            )
            job.cycle_count = cycle
            # Gộp attempts (tag cycle) — multi-cycle giữ full history.
            for _a in result.confirm_attempts:
                _a.setdefault("cycle", cycle)
            for _a in result.approve_attempts:
                _a.setdefault("cycle", cycle)
            for _a in result.page_refresh_attempts:
                _a.setdefault("cycle", cycle)
            all_confirm.extend(result.confirm_attempts)
            all_approve.extend(result.approve_attempts)
            all_refresh.extend(result.page_refresh_attempts)
            if cycle > 1:
                self._broadcast_job(job)  # update badge ↻ N/M live
            # Re-login khi cycle bị break sớm do block-streak HOẶC toàn bộ approve
            # đều IP/edge-reject. ok / fail-loại-khác (login fail, no-offer,
            # transient) → dừng.
            if result.ok or not (
                result.relogin_requested or cycle_all_blocked(result.approve_attempts)
            ):
                break
        assert result is not None  # loop chạy ≥1 lần (max_cycles clamp [1,5])
        # Gắn full accumulated history (mọi cycle) lên result cuối → _run_job
        # gán vào job. Single-cycle: all_* == result.* gốc nên không đổi.
        result.confirm_attempts = all_confirm
        result.approve_attempts = all_approve
        result.page_refresh_attempts = all_refresh
        return result

    async def _run_job(self, job: UpiJob) -> None:
        self._tasks[job.id] = asyncio.current_task()  # type: ignore[arg-type]
        # auth_sink: runner fill {access_token, session_cookies, active_proxy}
        # NGAY sau Step1 login OK. Khi wait_for(...) raise TimeoutError, sink
        # vẫn còn dữ liệu → set vào job + spawn check_plan để detect
        # "timeout-but-plus" case (acc đã upgrade nhưng approve loop bị kill).
        auth_sink: dict[str, Any] = {}
        try:
            if job.id not in self.jobs:
                return
            job.status = "running"
            job.started_at = time.time()
            self._persist_upi_sync(job)
            self._broadcast_job(job)

            def log(msg: str) -> None:
                self._job_log(job, msg)

            # UPI Step1 login luôn DIRECT (không qua proxy) — quyết định kiến
            # trúc: login direct giảm captcha trên ChatGPT auth; proxy chỉ
            # apply từ Step ``upi.proxy_from_step`` (default 3 — checkout).
            # raw_pool (templates) dùng cho approve lazy-materialize-per-batch
            # + giữ len>1 cho _proxy_advance_enabled. Hot-load: user vừa cập
            # nhật là dùng ngay.
            # ordered_for_job() HONOR pool mode (random → shuffle / round_robin
            # → rotate cursor) để 2 job UPI song song KHÔNG dùng cùng IP theo
            # lockstep. live_entries() cũ trả order cố định nên mode random vô
            # tác dụng với approve loop (consume pool theo batch index).
            #
            # acquire(): lease 1 proxy theo least-used → first_proxy của các job
            # ĐANG chạy song song được rải đều (≤N job/N proxy = mỗi job 1 IP
            # riêng; vượt N = tái dùng IP ít tải nhất). MUST release ở finally.
            leased_proxy = get_proxy_pool().acquire()
            job._leased_proxy = leased_proxy  # type: ignore[attr-defined]
            raw_pool = list(get_proxy_pool().ordered_for_job(first=leased_proxy))
            # Debug log: nếu pool rỗng, log lý do — giúp user phân biệt giữa
            # "chưa cấu hình proxy" vs "proxy bị mark_dead". Mask cả raw line
            # để không leak credentials.
            _pool_status = get_proxy_pool().status()
            self._job_log(
                job,
                f"[proxy] pool status: total={_pool_status.get('total')} "
                f"live={_pool_status.get('live')} dead={len(_pool_status.get('dead', []))} "
                f"mode={_pool_status.get('mode')!r}",
            )
            if not raw_pool:
                self._job_log(
                    job,
                    "[proxy] WARNING — live entries rỗng → flow sẽ chạy DIRECT toàn bộ. "
                    "Check Settings tab > Proxy Pool: (1) đã Save proxy chưa? "
                    "(2) format đúng host:port[:user[:pass]] chưa? "
                    "(3) proxy có bị mark_dead trong run trước không (Reset Dead)?",
                )
            # _active_proxy = first proxy materialized (= IP token-export
            # replay cho entitlement-check). first_proxy lấy ở runner —
            # ở đây chỉ cần record raw line đầu cho mark_dead.
            job._active_proxy = None  # set lại sau khi runner mint token
            job._active_proxy_line = raw_pool[0] if raw_pool else None

            _UPI_QR_DIR.mkdir(parents=True, exist_ok=True)
            qr_out_path = _UPI_QR_DIR / f"{job.id}.png"

            # SessionProvider login_fn: reuse cookie cũ → bỏ qua login. None khi
            # provider chưa init → runner fallback get_session_pure_request trực tiếp.
            from session_provider import get_session_provider as _get_sp
            _sp = _get_sp()
            _upi_login_fn = None
            if _sp is not None:
                from session_phase import get_session_pure_request as _gspr

                async def _upi_login_fn(*, force_fresh: bool = False, proxy: str | None = None):
                    async def _raw() -> dict[str, Any]:
                        return await _gspr(
                            email=job.email, password=job.password,
                            secret=job.secret, proxy=proxy, log=log,
                        )
                    return await _sp.acquire(
                        email=job.email, proxy=proxy, login_fn=_raw,
                        log=log, force_fresh=force_fresh,
                    )

            result: UpiQrResult = await asyncio.wait_for(
                self._run_upi_cycles(
                    job,
                    leased_proxy=leased_proxy,
                    initial_raw_pool=raw_pool,
                    qr_out_path=qr_out_path,
                    log=log,
                    auth_sink=auth_sink,
                    login_fn=_upi_login_fn,
                ),
                timeout=self._job_timeout * self._max_outer_cycles,
            )

            # Apply result vào job state.
            job.amount = result.amount
            job.return_url = result.return_url or None
            job.checkout_session = result.checkout_session or None
            job.qr_path = result.qr_path
            job.qr_source = result.qr_source
            job.qr_reason = result.qr_reason
            job.qr_expires_at = result.qr_expires_at
            job.payment_link = result.payment_link
            job.has_upi_uri = result.has_upi_uri
            job.has_qr_image_url = result.has_qr_image_url
            job.backend_exception_count = result.backend_exception_count
            job.rail = result.rail
            job.verdict_code = result.verdict_code
            job.verdict_label = result.verdict_label
            job.confirm_attempts = result.confirm_attempts
            job.approve_attempts = result.approve_attempts
            job.page_refresh_attempts = result.page_refresh_attempts
            # Lưu auth artifacts (chỉ khi login OK — result luôn có khi tới
            # đây). Ngay cả khi result.ok=False vì approve fail, login đã pass
            # nên cookies + token vẫn dùng để check plan.
            job._access_token = result.access_token
            job._session_cookies = result.session_cookies
            # Update _active_proxy = first_proxy concrete (Stripe Steps 2-5
            # đã dùng) → check_plan replay qua đúng IP.
            job._active_proxy = result.proxy_used
            # Reset plan_check cũ (có thể còn từ retry trước).
            job.plan_check = None

            # Export token artifacts ra file để check entitlement (Plus?) SAU khi
            # account upgrade — token chỉ sống trong RAM, mất khi restart. Export
            # mọi job có access_token (login OK, kể cả khi QR/approve fail) vì tỉ
            # lệ ra QR thấp. Best-effort: IO lỗi KHÔNG làm fail job; log không in
            # giá trị token (chỉ tên file).
            if result.access_token:
                try:
                    from session_store import session_token_from_cookies, now_iso
                    from session_provider import get_session_store
                    _cookies = result.session_cookies or []
                    get_session_store().save(job.email, {
                        "email": job.email,
                        "cookies": _cookies,
                        "access_token": result.access_token,
                        "session_token": session_token_from_cookies(_cookies),
                        "two_factor": None,
                        "proxy": job._active_proxy,  # Stripe IP — probe replay đúng IP
                        "created_at": now_iso(),
                        "last_validated_at": now_iso(),
                        # extra cho probe scripts (probe_account_entitlement, ...):
                        "checkout_session": result.checkout_session or None,
                        "amount": result.amount,
                        "qr_produced": bool(result.qr_path),
                        "job_ok": result.ok,
                    })
                    self._job_log(job, "[token] saved → session_cache")
                except Exception as exc:  # noqa: BLE001
                    self._job_log(job, f"[token] cache save fail: {type(exc).__name__}: {exc}")

            if result.ok:
                job.status = "success"
                job.error = None
            else:
                job.status = "error"
                job.error = result.error or "unknown error"
            job.finished_at = time.time()
            self._persist_upi_sync(job)
            self._broadcast_job(job)

            # Telegram notify (best-effort) — chỉ khi success + có QR. Không
            # break job nếu gửi fail; log vào job để user thấy.
            if result.ok and job.qr_path:
                await self._notify_telegram(job)
                self._cancel_plan_watch(job.id)
                self._plan_watch_tasks[job.id] = asyncio.create_task(
                    self._auto_poll_plan_until_plus(job.id)
                )

        except asyncio.TimeoutError:
            error_msg = f"timeout {self._job_timeout * self._max_outer_cycles:.0f}s exceeded"
            job.status = "error"
            job.error = error_msg
            job.finished_at = time.time()
            self._persist_upi_sync(job)
            self._job_log(job, f"[fatal] {error_msg}")
            # Lưu auth artifacts từ sink (nếu Step1 login đã OK trước khi
            # timeout). Cần để check_plan() tiếp cận entitlement endpoint —
            # acc có thể đã pump lên Plus dù approve loop bị kill bởi timeout.
            sink_token = auth_sink.get("access_token")
            sink_cookies = auth_sink.get("session_cookies")
            if isinstance(sink_token, str) and sink_token and sink_cookies:
                job._access_token = sink_token
                job._session_cookies = sink_cookies
                job._active_proxy = auth_sink.get("active_proxy")
                self._job_log(
                    job,
                    "[plus-probe] timeout với auth artifacts — spawn "
                    "check_plan để detect Plus state",
                )
                asyncio.create_task(self._post_timeout_check_plan(job.id))
            self._broadcast_job(job)
        except asyncio.CancelledError:
            if not self._shutting_down and job.id in self.jobs:
                job.status = "cancelled"
                job.finished_at = time.time()
                self._persist_upi_sync(job)
                self._broadcast_job(job)
            raise
        except UpiQrError as exc:
            job.status = "error"
            job.error = str(exc)
            job.finished_at = time.time()
            self._persist_upi_sync(job)
            self._job_log(job, f"[error] {exc}")
            self._broadcast_job(job)
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            if _is_proxy_network_error(exc):
                line = getattr(job, "_active_proxy_line", None)
                if line and get_proxy_pool().mark_dead(line):
                    self._job_log(job, f"[proxy] {_mask_proxy(line)} lỗi network — loại khỏi pool")
            job.status = "error"
            job.error = error_msg
            job.finished_at = time.time()
            self._persist_upi_sync(job)
            self._job_log(job, f"[fatal] {error_msg}")
            self._broadcast_job(job)
        finally:
            self._tasks.pop(job.id, None)
            # Trả lease proxy đã acquire ở đầu _run_job (least-used balancing).
            # Best-effort: không để release fail chặn cleanup task.
            leased = getattr(job, "_leased_proxy", None)
            if leased:
                try:
                    get_proxy_pool().release(leased)
                except Exception:  # noqa: BLE001
                    pass
                job._leased_proxy = None  # type: ignore[attr-defined]

    async def _post_timeout_check_plan(self, job_id: str) -> None:
        """Detached: gọi check_plan sau khi job timeout với auth artifacts.

        Tách method riêng để asyncio.create_task có Coroutine cleanup, đồng
        thời wrap try/except — exception trong detached task KHÔNG được
        loop unhandle (Python sẽ log warning nhưng không kill server).

        check_plan() đã handle mọi error path (SessionError, network) +
        write-through cache khi is_plus=True → ở đây chỉ cần await + log.
        """
        job = self.jobs.get(job_id)
        if job is None:
            return
        try:
            await self.check_plan(job_id)
        except Exception as exc:  # noqa: BLE001 — detached task, swallow
            _log.warning(
                "UpiMgr: post-timeout check_plan failed for %s: %s",
                job.email, exc,
            )

    async def _auto_poll_plan_until_plus(self, job_id: str) -> None:
        """Background watcher: tự động poll check_plan định kỳ khi job vừa ra QR
        để phát hiện ngay khi user quét QR nâng cấp lên Plus (kể cả khi user
        đóng/ẩn tab trình duyệt và quét QR từ Telegram).
        """
        try:
            job = self.jobs.get(job_id)
            if job is None:
                return
            base_exp = float(job.qr_expires_at or (time.time() + 360.0))
            deadline = base_exp + 120.0
            for _ in range(24):
                await asyncio.sleep(25.0)
                if self._shutting_down:
                    return
                cur = self.jobs.get(job_id)
                if cur is None or cur.status != "success":
                    return
                pc = cur.plan_check
                if isinstance(pc, dict) and pc.get("is_plus"):
                    return
                if time.time() > deadline:
                    return
                # Nếu frontend poller vừa mới check cách đây < 15s thì nhường, không gọi trùng.
                checked_at = pc.get("checked_at") if isinstance(pc, dict) else None
                if isinstance(checked_at, (int, float)) and (time.time() - checked_at) < 15.0:
                    continue
                res = await self.check_plan(job_id)
                if isinstance(res, dict) and res.get("is_plus"):
                    return
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            _log.debug("UpiMgr: _auto_poll_plan_until_plus stopped for %s: %s", job_id, exc)
        finally:
            self._plan_watch_tasks.pop(job_id, None)

    def clear_plus_cache(self, email: str) -> bool:
        """Xoá entry plus cache cho 1 email (lowercase key).

        Frontend gọi qua DELETE /api/upi/plus/{email} TRƯỚC khi force-retry
        một acc đã từng verify Plus (Q-A flow: Dialog.confirm → xoá cache →
        retry chạy probe lại).

        Returns:
            True nếu có entry và đã xoá; False nếu không có.
        """
        return self._plus_cache.pop(email.lower(), None) is not None

    def list_plus_cache(self) -> list[dict[str, Any]]:
        """Snapshot cache hiện tại — debug/admin dùng. Không expose qua public
        endpoint mặc định."""
        return [
            {"email": email, **entry}
            for email, entry in self._plus_cache.items()
        ]

    def get_secrets_map(self) -> dict[str, dict[str, str | None]]:
        """Trả map job_id → {email, password, secret} cho mọi job đang trong
        manager. Dùng cho frontend render Output list (`email|password|secret`)
        mà KHÔNG đưa secret vào job.to_dict() / SSE broadcast (tránh leak qua
        snapshot/SSE). Pattern giống JobManager.get_secrets_map().
        """
        return {
            jid: {
                "email": self.jobs[jid].email,
                "password": self.jobs[jid].password,
                "secret": self.jobs[jid].secret,
            }
            for jid in self.order
            if jid in self.jobs
        }


# Singleton
_upi_manager: UpiJobManager | None = None


def get_upi_manager(job_repo: "JobRepository | None" = None) -> UpiJobManager:
    global _upi_manager
    if _upi_manager is None:
        _upi_manager = UpiJobManager(max_concurrent=1, job_repo=job_repo)
        if job_repo is not None:
            try:
                recovered = job_repo.recover_interrupted()
                completed = job_repo.list_completed()
                all_rows = [
                    (row, False) for row in completed if row.get("job_type") == "upi"
                ] + [
                    (row, True) for row in recovered if row.get("job_type") == "upi"
                ]
                all_rows.sort(key=lambda t: t[0].get("created_at", 0))
                now_ts = time.time()
                for row, is_recovered in all_rows:
                    meta: dict[str, Any] = {}
                    raw_sd = row.get("session_data")
                    if isinstance(raw_sd, str) and raw_sd.startswith("{"):
                        try:
                            meta = json.loads(raw_sd)
                        except json.JSONDecodeError:
                            meta = {}
                    qr_path = meta.get("qr_path")
                    if isinstance(qr_path, str) and qr_path and not Path(qr_path).exists():
                        qr_path = None
                    plan_check = meta.get("plan_check") if isinstance(meta.get("plan_check"), dict) else None
                    job = UpiJob(
                        id=row["id"],
                        email=row["email"],
                        password=row.get("password") or "",
                        secret=row.get("secret"),
                        status="queued" if is_recovered else row["status"],
                        error=row.get("error"),
                        qr_path=qr_path,
                        qr_source=meta.get("qr_source"),
                        qr_reason=meta.get("qr_reason"),
                        qr_expires_at=meta.get("qr_expires_at"),
                        payment_link=row.get("payment_link"),
                        amount=int(meta.get("amount") or 0),
                        return_url=meta.get("return_url"),
                        checkout_session=meta.get("checkout_session"),
                        has_upi_uri=bool(meta.get("has_upi_uri")),
                        has_qr_image_url=bool(meta.get("has_qr_image_url")),
                        backend_exception_count=int(meta.get("backend_exception_count") or 0),
                        plan_check=plan_check,
                        cycle_count=int(meta.get("cycle_count") or 1),
                        rail=str(meta.get("rail") or "cs"),
                        verdict_code=meta.get("verdict_code"),
                        verdict_label=meta.get("verdict_label"),
                        tg_message_id=meta.get("tg_message_id") if isinstance(meta.get("tg_message_id"), int) else None,
                        tg_plus_notified=bool(meta.get("tg_plus_notified")),
                        created_at=row["created_at"],
                        started_at=row.get("started_at"),
                        finished_at=row.get("finished_at"),
                    )
                    try:
                        log_rows = job_repo.get_logs(row["id"])
                        job.log_lines = [lr["line"] for lr in log_rows]
                    except Exception:
                        pass
                    if plan_check and plan_check.get("is_plus") and "@" in job.email:
                        _upi_manager._plus_cache[job.email.lower()] = {
                            "plan": plan_check.get("plan") or "plus",
                            "verified_at": int(plan_check.get("checked_at") or now_ts),
                            "source": "db_recovery",
                            "active_proxy": None,
                        }
                    _upi_manager.jobs[job.id] = job
                    _upi_manager.order.append(job.id)
                    if is_recovered:
                        _upi_manager._job_queue.put_nowait(job.id)
                    elif (
                        job.status == "success"
                        and not (plan_check and plan_check.get("is_plus"))
                        and job.qr_expires_at
                        and float(job.qr_expires_at) + 120.0 > now_ts
                    ):
                        _upi_manager._plan_watch_tasks[job.id] = asyncio.create_task(
                            _upi_manager._auto_poll_plan_until_plus(job.id)
                        )
                if any(is_rec for _, is_rec in all_rows):
                    _upi_manager._ensure_workers()
            except Exception as exc:  # noqa: BLE001
                _log.warning("UpiMgr recovery failed: %s", exc)
    return _upi_manager


# ─────────────────────────────────────────────────────────────────────
# CpaJobManager — Dedicated CPA Codex OAuth JSON Builder Tab
# ─────────────────────────────────────────────────────────────────────


@dataclass
class CpaJob:
    id: str
    email: str
    password: str
    secret: str | None = None
    status: JobStatus = "queued"
    log_lines: list[str] = field(default_factory=list)
    error: str | None = None
    cpa_data: dict[str, Any] | None = None  # {file_name, saved_path, display_dir, plan_type, account_id, storage}
    retry_count: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def _extract_plan_type(self) -> str | None:
        if not isinstance(self.cpa_data, dict):
            return None
        pt = self.cpa_data.get("plan_type")
        if not isinstance(pt, str) or not pt.strip():
            storage = self.cpa_data.get("storage")
            if isinstance(storage, dict):
                pt = storage.get("plan_type")
        return str(pt).strip() if isinstance(pt, str) and pt.strip() else None

    def _extract_cpa_file(self) -> str | None:
        if not isinstance(self.cpa_data, dict):
            return None
        fn = self.cpa_data.get("file_name")
        return str(fn).strip() if isinstance(fn, str) and fn.strip() else None

    def _extract_account_id(self) -> str | None:
        if not isinstance(self.cpa_data, dict):
            return None
        aid = self.cpa_data.get("account_id")
        return str(aid).strip() if isinstance(aid, str) and aid.strip() else None

    def _has_refresh_token(self) -> bool:
        if not isinstance(self.cpa_data, dict):
            return False
        storage = self.cpa_data.get("storage")
        if not isinstance(storage, dict):
            return False
        from codex_auth.cpa import looks_like_codex_refresh_token

        return looks_like_codex_refresh_token(storage.get("refresh_token"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "status": self.status,
            "error": self.error,
            "has_cpa": self.cpa_data is not None,
            "has_refresh_token": self._has_refresh_token(),
            "plan_type": self._extract_plan_type(),
            "cpa_file": self._extract_cpa_file(),
            "account_id": self._extract_account_id(),
            "retry_count": self.retry_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": (
                (self.finished_at or time.time()) - self.started_at if self.started_at else None
            ),
            "log_count": len(self.log_lines),
        }

    def to_dict_full(self) -> dict[str, Any]:
        d = self.to_dict()
        d["log_lines"] = list(self.log_lines)
        d["cpa_data"] = self.cpa_data
        return d

    def to_dict_secrets(self) -> dict[str, Any]:
        storage = self.cpa_data.get("storage") if isinstance(self.cpa_data, dict) else None
        return {
            "password": self.password,
            "secret": self.secret,
            "cpa_file": self._extract_cpa_file(),
            "access_token": storage.get("access_token") if isinstance(storage, dict) else None,
        }


class CpaJobManager:
    """Quản lý tab CPA Auth — tự động chạy luồng OAuth Codex PKCE và sinh file .json chuẩn CPA."""

    def __init__(self, *, max_concurrent: int = 1, job_repo: "JobRepository | None" = None):
        self.jobs: dict[str, CpaJob] = {}
        self.order: list[str] = []
        self._max = max_concurrent
        self._job_timeout: float = 120.0
        self._tasks: dict[str, asyncio.Task] = {}
        self._job_queue: asyncio.Queue[str] = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._worker_started = False
        self._shutting_down: bool = False
        self._persist_running_retries: dict[str, int] = {}
        self._persist_running_max_retries = 3
        self._delayed_requeue_tasks: dict[str, asyncio.Task] = {}
        self._job_repo: "JobRepository | None" = job_repo
        self._auto_retry: bool = False
        self._auto_retry_max: int = 0
        self._auto_retry_delay: float = 15.0
        self._login_attempts: int = 2
        self._auths_dir: str = r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths"
        self._stagger_lock = asyncio.Lock()
        self._last_start_ts: float = 0.0
        self._stagger_min_seconds = 3.0
        self._stagger_max_seconds = 6.0

    @property
    def max_concurrent(self) -> int:
        return self._max

    def set_max_concurrent(self, n: int) -> None:
        if n < 1 or n > 10:
            raise ValueError("max_concurrent phải trong [1, 10]")
        self._max = int(n)
        self._ensure_workers()

    @property
    def job_timeout(self) -> float:
        return self._job_timeout

    def set_job_timeout(self, seconds: float) -> None:
        if seconds < 30 or seconds > 600:
            raise ValueError("job_timeout phải trong [30, 600]")
        self._job_timeout = float(seconds)

    @property
    def auto_retry(self) -> bool:
        return self._auto_retry

    @property
    def auto_retry_max(self) -> int:
        return self._auto_retry_max

    @property
    def auto_retry_delay(self) -> float:
        return self._auto_retry_delay

    @property
    def login_attempts(self) -> int:
        return self._login_attempts

    def set_login_attempts(self, n: int) -> None:
        if n < 1 or n > 5:
            raise ValueError("login_attempts phải trong [1, 5]")
        self._login_attempts = int(n)

    @property
    def auths_dir(self) -> str:
        return self._auths_dir

    def set_auths_dir(self, path: str) -> None:
        if path and path.strip():
            self._auths_dir = path.strip()

    def set_auto_retry(
        self,
        enabled: bool,
        *,
        max_retries: int | None = None,
        delay: float | None = None,
    ) -> None:
        if max_retries is not None:
            clamped_max = max(0, min(int(max_retries), 10))
            self._auto_retry_max = clamped_max
            self._auto_retry = bool(enabled) and clamped_max > 0
        else:
            self._auto_retry = bool(enabled)
            if self._auto_retry and self._auto_retry_max <= 0:
                self._auto_retry_max = 1
        if delay is not None:
            self._auto_retry_delay = max(5.0, min(float(delay), 120.0))

    def apply_settings(self, settings: dict) -> None:
        _hydrate_proxy_pool_from_settings(settings)
        if "cpa.max_concurrent" in settings:
            val = int(settings["cpa.max_concurrent"])
            if 1 <= val <= 10:
                self._max = val
                if self._worker_started:
                    self._ensure_workers()
        if "cpa.job_timeout" in settings:
            val = float(settings["cpa.job_timeout"])
            if 30 <= val <= 600:
                self._job_timeout = val
        if "cpa.auto_retry" in settings:
            self._auto_retry = bool(settings["cpa.auto_retry"])
        if "cpa.auto_retry_max" in settings:
            val = int(settings["cpa.auto_retry_max"])
            if 0 <= val <= 10:
                self._auto_retry_max = val
                if val == 0:
                    self._auto_retry = False
        if "cpa.auto_retry_delay" in settings:
            val = float(settings["cpa.auto_retry_delay"])
            if 5.0 <= val <= 120.0:
                self._auto_retry_delay = val
        if "cpa.login_attempts" in settings:
            val = int(settings["cpa.login_attempts"])
            if 1 <= val <= 5:
                self._login_attempts = val
        if "cpa.auths_dir" in settings:
            v_dir = str(settings["cpa.auths_dir"] or "").strip()
            if v_dir:
                self._auths_dir = v_dir

    def _broadcast(self, event: dict[str, Any]) -> None:
        if _sse_mux is not None:
            _sse_mux.publish("cpa", event)

    def _broadcast_job(self, job: CpaJob) -> None:
        self._broadcast({"type": "job", "job": job.to_dict()})

    def _job_log(self, job: CpaJob, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        job.log_lines.append(line)
        if len(job.log_lines) > 500:
            job.log_lines = job.log_lines[-500:]
        if self._job_repo is not None and job.id in self.jobs:
            try:
                self._job_repo.append_log(job.id, line)
            except Exception as exc:
                _log.warning("CpaMgr: append_log failed for %s: %s", job.id, exc)
        self._broadcast({"type": "log", "job_id": job.id, "line": line})

    async def _persist_status(self, job: CpaJob, status: str, **kwargs: object) -> bool:
        if self._job_repo is None:
            return True
        try:
            repo = self._job_repo
            job_id = job.id
            await repo.engine.run_sync(lambda: repo.update_status(job_id, status, **kwargs))
            return True
        except Exception as exc:
            _log.warning("CpaMgr: update_status failed for %s → %s: %s", job.id, status, exc)
            return False

    def _schedule_delayed_requeue(self, job_id: str, delay: float) -> None:
        async def _runner() -> None:
            try:
                await asyncio.sleep(delay)
                if self._shutting_down:
                    return
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    return
                self._job_queue.put_nowait(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _log.error("CpaMgr: delayed requeue for %s failed: %s", job_id, exc)

        if self._shutting_down:
            return
        existing = self._delayed_requeue_tasks.get(job_id)
        if existing is not None and not existing.done():
            existing.cancel()
        task = asyncio.create_task(_runner())
        self._delayed_requeue_tasks[job_id] = task
        task.add_done_callback(
            lambda _t, jid=job_id: self._delayed_requeue_tasks.pop(jid, None)
            if self._delayed_requeue_tasks.get(jid) is _t
            else None
        )

    async def _maybe_auto_retry(self, job: CpaJob) -> bool:
        from session_phase import is_fatal_login_error

        if not self._auto_retry:
            return False
        if _is_fatal_error(job.error) or (job.error and is_fatal_login_error(job.error)):
            self._job_log(job, "[auto-retry] combo lỗi fatal — không retry")
            return False
        if job.retry_count >= self._auto_retry_max:
            self._job_log(job, f"[auto-retry] đã retry {job.retry_count}/{self._auto_retry_max} lần — dừng")
            return False
        job.retry_count += 1
        delay = self._auto_retry_delay * job.retry_count
        self._job_log(job, f"[auto-retry] sẽ retry {job.retry_count}/{self._auto_retry_max} sau {delay:.0f}s")
        if not await self._persist_status(job, "queued"):
            return False
        job.status = "queued"
        job.error = None
        job.started_at = None
        job.finished_at = None
        self._broadcast_job(job)
        self._schedule_delayed_requeue(job.id, delay)
        return True

    def _ensure_workers(self) -> None:
        if not self._worker_started:
            self._worker_started = True
        self._workers = [t for t in self._workers if not t.done()]
        while len(self._workers) < self._max:
            task = asyncio.create_task(self._worker_loop())
            self._workers.append(task)
        while len(self._workers) > self._max:
            task = self._workers.pop()
            task.cancel()

    async def _worker_loop(self) -> None:
        try:
            while True:
                job_id = await self._job_queue.get()
                job = self.jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                if self._max > 1:
                    async with self._stagger_lock:
                        now = time.monotonic()
                        wait_min = self._last_start_ts + self._stagger_min_seconds - now
                        if wait_min > 0:
                            jitter = random.uniform(self._stagger_min_seconds, self._stagger_max_seconds)
                            wait = max(wait_min, jitter)
                            self._last_start_ts = now + wait
                        else:
                            wait = 0.0
                            self._last_start_ts = now
                    if wait > 0:
                        self._job_log(job, f"[stagger] đợi {wait:.1f}s trước khi start")
                        deadline = time.monotonic() + wait
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(min(0.25, remaining))
                            cur = self.jobs.get(job_id)
                            if cur is None or cur.status != "queued":
                                break
                    cur = self.jobs.get(job_id)
                    if cur is None or cur.status != "queued":
                        continue
                inner = asyncio.create_task(self._run_job(job))
                self._tasks[job_id] = inner
                try:
                    await inner
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelled():
                        raise
                    if inner.cancelled():
                        continue
                    raise
                finally:
                    self._tasks.pop(job_id, None)
        except asyncio.CancelledError:
            pass

    def add_jobs(self, combos: list[str]) -> list[CpaJob]:
        existing_emails = {j.email.lower() for j in self.jobs.values() if j.status != "cancelled"}
        out: list[CpaJob] = []
        for raw in combos:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("|")
            if len(parts) < 2:
                jid = uuid.uuid4().hex[:12]
                job = CpaJob(
                    id=jid,
                    email="<invalid>",
                    password="",
                    status="error",
                    error=f"format sai, cần email|password|secret: {line[:60]}",
                    finished_at=time.time(),
                )
                if self._job_repo is not None:
                    try:
                        self._job_repo.create({
                            "id": job.id,
                            "email": job.email,
                            "combo": line[:80],
                            "mail_mode": "outlook",
                            "status": job.status,
                            "password": job.password,
                            "secret": job.secret,
                            "error": job.error,
                            "created_at": job.created_at,
                            "finished_at": job.finished_at,
                            "job_type": "cpa",
                        })
                    except Exception as exc_db:
                        _log.warning("CpaMgr: persist failed for %s: %s", jid, exc_db)
                        continue
                self.jobs[jid] = job
                self.order.append(jid)
                self._broadcast_job(job)
                out.append(job)
                continue

            email = parts[0].strip()
            password = parts[1].strip()
            secret = parts[2].strip() if len(parts) >= 3 else None

            if email.lower() in existing_emails:
                continue
            existing_emails.add(email.lower())

            jid = uuid.uuid4().hex[:12]
            job = CpaJob(id=jid, email=email, password=password, secret=secret)
            if self._job_repo is not None:
                try:
                    self._job_repo.create({
                        "id": job.id,
                        "email": job.email,
                        "combo": f"{email}|{password}|{secret or ''}",
                        "mail_mode": "outlook",
                        "status": job.status,
                        "password": password,
                        "secret": secret,
                        "created_at": job.created_at,
                        "job_type": "cpa",
                    })
                except Exception as exc_db:
                    _log.warning("CpaMgr: persist failed for %s: %s", jid, exc_db)
                    continue
            self.jobs[jid] = job
            self.order.append(jid)
            self._broadcast_job(job)
            out.append(job)

        self._ensure_workers()
        for j in out:
            if j.status == "queued":
                self._job_queue.put_nowait(j.id)
        return out

    async def stop_all(self) -> int:
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        count = 0
        for job_id, job in list(self.jobs.items()):
            if job.status in ("running", "queued"):
                if not await self._persist_status(job, "cancelled"):
                    continue
                task = self._tasks.get(job_id)
                if task and not task.done():
                    task.cancel()
                job.status = "cancelled"
                job.finished_at = time.time()
                self._broadcast_job(job)
                count += 1
        self._last_start_ts = 0.0
        return count

    def shutdown(self) -> None:
        self._shutting_down = True
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()
        for w in self._workers:
            if not w.done():
                w.cancel()
        self._workers.clear()

    def clear_finished(self) -> int:
        if self._job_repo is not None:
            try:
                self._job_repo.delete_terminal(job_type="cpa")
            except Exception as exc:
                _log.warning("CpaMgr: delete_terminal failed: %s", exc)
                return -1
        removed = 0
        for jid in list(self.order):
            job = self.jobs.get(jid)
            if job and job.status in ("success", "error", "cancelled"):
                self.jobs.pop(jid, None)
                self.order.remove(jid)
                self._tasks.pop(jid, None)
                removed += 1
        if removed:
            self._broadcast({"type": "clear_finished", "removed": removed})
        return removed

    async def clear_all(self) -> int:
        while not self._job_queue.empty():
            try:
                self._job_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        for task in list(self._tasks.values()):
            if task and not task.done():
                task.cancel()
        for t in list(self._delayed_requeue_tasks.values()):
            if not t.done():
                t.cancel()
        self._delayed_requeue_tasks.clear()

        if self._job_repo is not None:
            try:
                self._job_repo.delete_all(job_type="cpa")
            except Exception as exc:
                _log.warning("CpaMgr: delete_all failed: %s", exc)
                return -1

        removed = len(self.jobs)
        self.jobs.clear()
        self.order.clear()
        self._tasks.clear()
        self._last_start_ts = 0.0
        if removed:
            self._broadcast({"type": "clear_all", "removed": removed})
        return removed

    async def retry_failed(self) -> int:
        retried = 0
        targets = [
            jid for jid, job in self.jobs.items()
            if job.status in ("error", "cancelled")
        ]
        for jid in targets:
            ok = await self.retry_job(jid)
            if ok:
                retried += 1
        return retried

    def get_secrets_map(self) -> dict[str, dict[str, Any]]:
        return {
            jid: self.jobs[jid].to_dict_secrets()
            for jid in self.order
            if jid in self.jobs
        }

    def remove_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        if self._job_repo is not None:
            try:
                self._job_repo.delete(job_id)
            except Exception as exc:
                _log.warning("CpaMgr: delete failed for %s: %s", job_id, exc)
                return False
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        self.jobs.pop(job_id, None)
        if job_id in self.order:
            self.order.remove(job_id)
        self._tasks.pop(job_id, None)
        self._broadcast({"type": "remove", "job_id": job_id})
        return True

    async def retry_job(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None:
            return False
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        pending = self._delayed_requeue_tasks.pop(job_id, None)
        if pending is not None and not pending.done():
            pending.cancel()
        if not await self._persist_status(job, "queued", password=job.password, secret=job.secret):
            return False
        job.status = "queued"
        job.error = None
        job.cpa_data = None
        job.started_at = None
        job.finished_at = None
        retry_line = f"[{datetime.now():%H:%M:%S}] -- retry --"
        if self._job_repo is not None:
            try:
                self._job_repo.append_log(job.id, retry_line)
            except Exception as exc:
                _log.warning("CpaMgr: append_log (retry) failed for %s: %s", job.id, exc)
        job.log_lines.append(retry_line)
        self._broadcast_job(job)
        self._broadcast({"type": "log", "job_id": job_id, "line": retry_line})
        self._ensure_workers()
        self._job_queue.put_nowait(job_id)
        return True

    def list_jobs(self) -> list[dict[str, Any]]:
        return [self.jobs[jid].to_dict() for jid in self.order if jid in self.jobs]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return job.to_dict_full() if job else None

    def get_log(self, job_id: str) -> list[str]:
        job = self.jobs.get(job_id)
        return list(job.log_lines) if job else []

    async def _begin_job_proxy(self, job: CpaJob, log) -> str | None:
        knobs = getattr(job, "_proxy_knobs", None) or _current_proxy_knobs()
        job._proxy_knobs = knobs  # type: ignore[attr-defined]
        url, line = await _resolve_job_proxy(log, knobs=knobs)
        job._active_proxy = url  # type: ignore[attr-defined]
        job._active_proxy_line = line  # type: ignore[attr-defined]
        return url

    def _note_proxy_failure(self, job: CpaJob, exc_or_msg) -> None:
        line = getattr(job, "_active_proxy_line", None)
        if line and _is_proxy_network_error(exc_or_msg):
            if get_proxy_pool().mark_dead(line):
                self._job_log(
                    job, f"[proxy] {_mask_proxy(line)} lỗi network — loại khỏi pool"
                )

    async def _run_job(self, job: CpaJob) -> None:
        from codex_auth.cpa import CpaCodexError, acquire_cpa_codex_pure_request
        from session_phase import is_fatal_login_error

        self._tasks[job.id] = asyncio.current_task()  # type: ignore[arg-type]
        try:
            if job.id not in self.jobs:
                return
            if not await self._persist_status(job, "running"):
                retries = self._persist_running_retries.get(job.id, 0) + 1
                if retries <= self._persist_running_max_retries:
                    self._persist_running_retries[job.id] = retries
                    await asyncio.sleep(min(retries * 2.0, 6.0))
                    self._job_queue.put_nowait(job.id)
                else:
                    self._persist_running_retries.pop(job.id, None)
                    self._schedule_delayed_requeue(job.id, 30.0)
                return

            self._persist_running_retries.pop(job.id, None)
            job.status = "running"
            job.started_at = time.time()
            self._broadcast_job(job)

            def log(msg: str) -> None:
                self._job_log(job, msg)

            max_attempts = max(1, int(self._login_attempts))

            async def _acquire_with_retry() -> dict[str, Any]:
                last_exc: Exception | None = None
                for attempt in range(1, max_attempts + 1):
                    job_proxy = await self._begin_job_proxy(job, log)
                    try:
                        res = await acquire_cpa_codex_pure_request(
                            email=job.email,
                            password=job.password,
                            secret=job.secret,
                            proxy=job_proxy,
                            auths_dir=self._auths_dir,
                            log=log,
                        )
                        if attempt > 1:
                            log(f"[cpa-oauth] thành công ở attempt {attempt}/{max_attempts}")
                        return res
                    except Exception as exc:
                        last_exc = exc
                        self._note_proxy_failure(job, exc)
                        err_msg = str(exc)
                        if is_fatal_login_error(err_msg) or attempt >= max_attempts:
                            raise
                        log(
                            f"[cpa-oauth] lỗi tạm thời (attempt {attempt}/{max_attempts}): "
                            f"{err_msg[:140]} — thử lại sau 3s..."
                        )
                        await asyncio.sleep(3.0)
                if last_exc is not None:
                    raise last_exc
                raise CpaCodexError("CPA OAuth failed")

            res = await asyncio.wait_for(_acquire_with_retry(), timeout=self._job_timeout)
            job.cpa_data = res

            if await self._persist_status(
                job,
                "success",
                session_data=json.dumps(job.cpa_data, ensure_ascii=False),
            ):
                job.status = "success"
                job.finished_at = time.time()
                self._broadcast_job(job)
                self._broadcast({"type": "cpa_saved", "result": res, "job_id": job.id})

        except asyncio.TimeoutError:
            error_msg = f"timeout {self._job_timeout:.0f}s exceeded"
            if await self._persist_status(job, "error", error=error_msg):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, f"[fatal] timeout {self._job_timeout:.0f}s")
                self._broadcast_job(job)
        except asyncio.CancelledError:
            if not self._shutting_down and job.id in self.jobs:
                if await self._persist_status(job, "cancelled"):
                    job.status = "cancelled"
                    job.finished_at = time.time()
                    self._broadcast_job(job)
            raise
        except Exception as exc:
            error_msg = str(exc)
            if await self._persist_status(job, "error", error=error_msg):
                job.status = "error"
                job.error = error_msg
                job.finished_at = time.time()
                self._job_log(job, f"[error] {error_msg}")
                self._broadcast_job(job)
        finally:
            self._tasks.pop(job.id, None)
            if job.status == "error" and job.id in self.jobs:
                await self._maybe_auto_retry(job)


_cpa_manager: CpaJobManager | None = None


def _cleanup_rtless_cpa_file(cpa_data: dict[str, Any] | None, fallback_auths_dir: str | None) -> bool:
    """Delete an already-written broken CPA .json file only if its on-disk refresh_token is empty."""
    from codex_auth.cpa import looks_like_codex_refresh_token, resolve_default_cpa_auths_dir

    if not isinstance(cpa_data, dict):
        return False
    candidates: list[Path] = []
    raw_saved = str(cpa_data.get("saved_path") or "").strip()
    if raw_saved:
        candidates.append(Path(raw_saved))
    fname = str(cpa_data.get("file_name") or "").strip()
    if fname:
        candidates.append(resolve_default_cpa_auths_dir(fallback_auths_dir) / fname)

    removed = False
    seen: set[str] = set()
    for p in candidates:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        try:
            if not p.is_file():
                continue
            parsed = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(parsed, dict) and not looks_like_codex_refresh_token(parsed.get("refresh_token")):
                p.unlink(missing_ok=True)
                removed = True
        except Exception:
            continue
    return removed


def get_cpa_manager(job_repo: "JobRepository | None" = None) -> CpaJobManager:
    global _cpa_manager
    if _cpa_manager is None:
        from codex_auth.cpa import looks_like_codex_refresh_token

        _cpa_manager = CpaJobManager(max_concurrent=1, job_repo=job_repo)
        if job_repo is not None:
            try:
                recovered = job_repo.recover_interrupted()
                completed = job_repo.list_completed()
                all_rows = [
                    (row, False) for row in completed if row.get("job_type") == "cpa"
                ] + [
                    (row, True) for row in recovered if row.get("job_type") == "cpa"
                ]
                all_rows.sort(key=lambda t: t[0]["created_at"])
                downgraded = 0
                removed_files = 0
                for row, is_recovered in all_rows:
                    password = row.get("password") or ""
                    secret = row.get("secret")
                    combo = row.get("combo") or ""
                    parts = combo.split("|") if isinstance(combo, str) else []
                    if not password and len(parts) >= 2:
                        password = parts[1].strip()
                    if secret is None and len(parts) >= 3:
                        secret = parts[2].strip() or None
                    raw_sd = row.get("session_data")
                    _cd: dict[str, Any] | None = None
                    if raw_sd and isinstance(raw_sd, str):
                        try:
                            _cd = json.loads(raw_sd)
                        except (json.JSONDecodeError, ValueError):
                            pass

                    eff_status = "queued" if is_recovered else row["status"]
                    eff_error = row.get("error")
                    if not is_recovered and eff_status == "success":
                        rt_val = (
                            ((_cd.get("storage") or {}) if isinstance(_cd, dict) else {}).get("refresh_token")
                            if isinstance(_cd, dict)
                            else None
                        )
                        if not looks_like_codex_refresh_token(rt_val):
                            if _cleanup_rtless_cpa_file(_cd, _cpa_manager.auths_dir):
                                removed_files += 1
                            _cd = None
                            eff_status = "error"
                            eff_error = (
                                "Bản cũ thiếu refresh_token (session_protocol) — "
                                "bấm Retry Failed để lấy OAuth refresh_token thật"
                            )
                            try:
                                job_repo.update_status(
                                    row["id"],
                                    "error",
                                    error=eff_error,
                                    session_data="",
                                )
                                downgraded += 1
                            except Exception as exc_up:
                                _log.warning("CpaMgr legacy downgrade update failed for %s: %s", row["id"], exc_up)

                    job = CpaJob(
                        id=row["id"],
                        email=row["email"],
                        password=password,
                        secret=secret,
                        status=eff_status,
                        error=eff_error,
                        cpa_data=_cd,
                        created_at=row["created_at"],
                        started_at=row.get("started_at"),
                        finished_at=row.get("finished_at"),
                    )
                    try:
                        log_rows = job_repo.get_logs(row["id"])
                        job.log_lines = [lr["line"] for lr in log_rows]
                    except Exception:
                        pass
                    _cpa_manager.jobs[job.id] = job
                    _cpa_manager.order.append(job.id)
                    if is_recovered:
                        _cpa_manager._job_queue.put_nowait(job.id)
                if downgraded or removed_files:
                    _log.info(
                        "CpaMgr recovery: downgraded %d legacy RT-less job(s), removed %d broken JSON file(s)",
                        downgraded, removed_files,
                    )
                if all_rows:
                    _cpa_manager._ensure_workers()
            except Exception as exc:
                _log.warning("CpaMgr recovery failed: %s", exc)
    return _cpa_manager
