"""Post-registration Coupon & Payment Method Eligibility Checker.

Sau khi hoàn tất flow đăng ký + bật 2FA (đã có `access_token`), module này kiểm tra:
  1. `GET /backend-api/accounts/check/v4-2023-04-27` → `eligible_promo_campaigns`
     (`plus-1-month-free` hoặc campaign cụ thể của account) và `personal_account_id`.
  2. `GET /backend-api/promo_campaign/check_coupon?coupon=<campaign_id>&is_coupon_from_query_param=true`
     → xác nhận `state == "eligible"` và chưa redeem.
  3. Khi tài khoản đủ điều kiện coupon trial, gọi `POST /backend-api/payments/checkout`
     (kèm `promo_campaign`) và `POST https://api.stripe.com/v1/payment_pages/{cs_id}/init`
     (read-only, không tạo hay confirm payment method) để lấy danh sách phương thức
     thanh toán khả dụng (`momo`, `apple_pay`, `google_pay`, `card`, `link`, `gopay`,
     `paypal`, `upi`) cùng `amount_due == 0` và sinh danh sách badge cho Web UI:
       - `momo_trial` (`MOMO TRIAL 0Đ`)
       - `trial_0d`   (`TRIAL 0Đ`)
       - `apple_pay`  (`APPLE PAY`)
       - `gpay`       (`GPAY`)
       - `card`       (`CARD`)
       - `link`       (`LINK`)
       - `gopay`      (`GOPAY`)
       - `paypal`     (`PAYPAL`)
       - `upi`        (`UPI`)
       - `team_trial` (`TEAM 0Đ`)
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any, Callable

from curl_cffi.requests import AsyncSession

from user_agent_profile import (
    CURL_IMPERSONATE_PRIMARY as _IMPERSONATE,
    sec_ch_ua_for_impersonate,
    user_agent_for_impersonate,
)

CHATGPT_BASE = "https://chatgpt.com"
ACCOUNTS_CHECK_PATH = "/backend-api/accounts/check/v4-2023-04-27"
COUPON_CHECK_PATH = "/backend-api/promo_campaign/check_coupon"
CHECKOUT_PATH = "/backend-api/payments/checkout"
STRIPE_INIT_URL_TPL = "https://api.stripe.com/v1/payment_pages/{session_id}/init"

DEFAULT_PLUS_COUPON = "plus-1-month-free"
TEAM_TRIAL_COUPON = "team-1-month-free"

COUNTRY_CURRENCY_MAP: dict[str, str] = {
    "VN": "VND",
    "US": "USD",
    "ID": "IDR",
    "IN": "INR",
    "SG": "SGD",
    "TH": "THB",
    "PH": "PHP",
    "MY": "MYR",
    "JP": "JPY",
    "KR": "KRW",
    "GB": "GBP",
    "AU": "AUD",
    "CA": "CAD",
    "BR": "BRL",
    "DE": "EUR",
    "FR": "EUR",
    "NL": "EUR",
    "ES": "EUR",
    "IE": "EUR",
    "IT": "EUR",
    "PL": "PLN",
    "TR": "TRY",
}

_UUID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)


def _chatgpt_api_headers(
    access_token: str,
    *,
    referer: str = "https://chatgpt.com/",
    target_path: str = "",
    device_id: str = "",
    account_id: str = "",
) -> dict[str, str]:
    ua = user_agent_for_impersonate(_IMPERSONATE)
    ch_ua = sec_ch_ua_for_impersonate(_IMPERSONATE)
    headers: dict[str, str] = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": CHATGPT_BASE,
        "Referer": referer,
        "User-Agent": ua,
        "oai-language": "en-US",
    }
    if ch_ua:
        headers["sec-ch-ua"] = ch_ua
        headers["sec-ch-ua-mobile"] = "?0"
        headers["sec-ch-ua-platform"] = '"Windows"'
    if device_id:
        headers["oai-device-id"] = device_id
    if account_id:
        headers["Chatgpt-Account-Id"] = account_id
    if target_path:
        headers["x-openai-target-path"] = target_path
        headers["x-openai-target-route"] = target_path
    return headers


def _team_coupon_headers(
    access_token: str,
    *,
    device_id: str = "",
    account_id: str = "",
) -> dict[str, str]:
    """Headers cho `check_coupon?coupon=team-1-month-free&is_coupon_from_query_param=true` (Codex Browser parity)."""
    ua = user_agent_for_impersonate(_IMPERSONATE)
    ch_ua = sec_ch_ua_for_impersonate(_IMPERSONATE)
    headers: dict[str, str] = {
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9,vi;q=0.8,zh-CN;q=0.7,zh;q=0.6",
        "Authorization": f"Bearer {access_token}",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Priority": "u=1, i",
        "Referer": "https://chatgpt.com/",
        "User-Agent": ua,
        "oai-language": "en-US",
        "originator": "Codex Browser",
        "x-openai-codex-window-type": "browser",
        "x-openai-rate-limit-join-workspace": "1",
        "x-openai-rejoin-pro-cta": "1",
        "x-openai-web-frontend": "codex_webview",
    }
    if ch_ua:
        headers["sec-ch-ua"] = ch_ua
        headers["sec-ch-ua-mobile"] = "?0"
        headers["sec-ch-ua-platform"] = '"Windows"'
    if device_id:
        headers["oai-device-id"] = device_id
        headers["oai-did"] = device_id
    if account_id:
        headers["chatgpt-account-id"] = account_id
    return headers


_PAGE_BACKEND_FETCH_JS = r"""
async ({method, path, headers, body, timeoutMs}) => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    const opt = {
        method: method,
        headers: headers || {},
        credentials: 'include',
        cache: 'no-cache',
        signal: ctrl.signal,
    };
    if (body !== null && body !== undefined) {
        opt.body = JSON.stringify(body);
    }
    try {
        const resp = await fetch(path, opt);
        const text = await resp.text();
        return {status: resp.status, text: text};
    } finally {
        clearTimeout(timer);
    }
}
"""

_FORBIDDEN_FETCH_HEADERS = frozenset({
    "user-agent",
    "origin",
    "referer",
    "sec-ch-ua",
    "sec-ch-ua-mobile",
    "sec-ch-ua-platform",
    "cookie",
    "priority",
})


async def _backend_request(
    session: AsyncSession,
    *,
    page: Any | None,
    method: str,
    path: str,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> tuple[int, str]:
    """Gọi `/backend-api/...`: ưu tiên chạy same-origin `fetch()` trong browser `page` nếu có (CF-clean, đúng IP)."""
    if page is not None and hasattr(page, "evaluate"):
        cur_url = getattr(page, "url", "") or ""
        if "chatgpt.com" in cur_url:
            js_headers = {
                k: v for k, v in headers.items()
                if k.lower() not in _FORBIDDEN_FETCH_HEADERS
            }
            try:
                res = await asyncio.wait_for(
                    page.evaluate(
                        _PAGE_BACKEND_FETCH_JS,
                        {
                            "method": method,
                            "path": path,
                            "headers": js_headers,
                            "body": json_body,
                            "timeoutMs": int(timeout * 1000),
                        },
                    ),
                    timeout=timeout + 5.0,
                )
                return int(res["status"]), str(res.get("text") or "")
            except Exception:
                pass  # fallback sang curl_cffi AsyncSession bên dưới

    url = f"{CHATGPT_BASE}{path}"
    if method.upper() == "POST":
        resp = await session.post(url, headers=headers, json=json_body, timeout=timeout)
    else:
        resp = await session.get(url, headers=headers, timeout=timeout)
    return int(resp.status_code), str(resp.text or "")


def _seed_session_cookies(
    session: AsyncSession,
    cookies: list[dict[str, Any]] | None,
) -> tuple[str, str]:
    """Nạp cookies từ SignupResult vào AsyncSession và trả về `(oai-did, _account)` nếu có."""
    device_id = ""
    cookie_account_id = ""
    if not cookies:
        return "", ""
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "").strip()
        domain = str(c.get("domain") or "chatgpt.com").strip()
        path = str(c.get("path") or "/").strip()
        if not name or not value:
            continue
        if name == "oai-did" and not device_id:
            device_id = value
        elif name == "_account" and not cookie_account_id and _UUID_RE.match(value):
            cookie_account_id = value
        try:
            session.cookies.set(name, value, domain=domain, path=path)
        except Exception:
            pass
    return device_id, cookie_account_id


def _extract_accounts_info(payload: Any) -> dict[str, Any]:
    """Trích xuất `personal_account_id`, `plan_type`, `plus_campaign_id` từ `/accounts/check`."""
    if not isinstance(payload, dict):
        return {}
    accounts = payload.get("accounts")
    if not isinstance(accounts, dict):
        data = payload.get("data")
        accounts = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(accounts, dict):
        return {}

    personal_id = ""
    for key, val in accounts.items():
        if not isinstance(val, dict):
            continue
        acc = val.get("account") if isinstance(val.get("account"), dict) else val
        if not isinstance(acc, dict):
            continue
        aid = str(acc.get("account_id") or acc.get("id") or (key if _UUID_RE.match(str(key)) else "")).strip()
        if not aid or aid == "default":
            continue
        if str(acc.get("structure") or "").strip().lower() == "personal":
            personal_id = aid
            break
        if not personal_id:
            personal_id = aid

    block = accounts.get("default") if isinstance(accounts.get("default"), dict) else None
    if block is None and personal_id and isinstance(accounts.get(personal_id), dict):
        block = accounts.get(personal_id)
    if block is None:
        block = next((v for k, v in accounts.items() if k != "default" and isinstance(v, dict)), {})
    if not isinstance(block, dict):
        block = {}

    account_obj = block.get("account") if isinstance(block.get("account"), dict) else {}
    entitlement = block.get("entitlement") if isinstance(block.get("entitlement"), dict) else {}
    promo = block.get("eligible_promo_campaigns") if isinstance(block.get("eligible_promo_campaigns"), dict) else {}
    plus_promo = promo.get("plus") if isinstance(promo.get("plus"), dict) else {}
    team_promo = promo.get("team") if isinstance(promo.get("team"), dict) else {}
    plus_meta = plus_promo.get("metadata") if isinstance(plus_promo.get("metadata"), dict) else {}
    discount_obj = plus_meta.get("discount") if isinstance(plus_meta.get("discount"), dict) else {}
    raw_pct = discount_obj.get("percentage")
    plus_discount_pct = (
        int(raw_pct)
        if isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool)
        else None
    )
    plus_promotion_type = str(plus_meta.get("promotion_type") or "").strip().lower()

    plan_type = str(account_obj.get("plan_type") or "free").strip().lower()
    has_active_sub = bool(entitlement.get("has_active_subscription"))
    plus_campaign_id = str(plus_promo.get("id") or plus_promo.get("campaign_id") or "").strip()
    team_campaign_id = str(team_promo.get("id") or team_promo.get("campaign_id") or "").strip()

    return {
        "personal_account_id": personal_id,
        "plan_type": plan_type,
        "has_active_subscription": has_active_sub,
        "plus_campaign_id": plus_campaign_id,
        "plus_discount_pct": plus_discount_pct,
        "plus_promotion_type": plus_promotion_type,
        "has_plus_promo_in_catalog": bool(plus_promo),
        "team_campaign_id": team_campaign_id,
        "has_team_promo_in_catalog": bool(team_promo),
    }


def _extract_stripe_init_details(init_data: Any) -> dict[str, Any]:
    """Bóc `amount_due`, `currency`, và danh sách `payment_methods` (kể cả wallets) từ Stripe init."""
    if not isinstance(init_data, dict):
        return {"amount_due": None, "currency": "", "methods": []}

    # 1. Amount due
    amount_due: int | None = None
    elements_opts = init_data.get("elements_options") if isinstance(init_data.get("elements_options"), dict) else {}
    invoice = init_data.get("invoice") if isinstance(init_data.get("invoice"), dict) else {}
    total_summary = init_data.get("total_summary") if isinstance(init_data.get("total_summary"), dict) else {}
    checkout_state = init_data.get("checkout_state") if isinstance(init_data.get("checkout_state"), dict) else {}

    for candidate in (
        total_summary.get("due"),
        invoice.get("amount_due"),
        elements_opts.get("amount"),
        init_data.get("amount_due"),
        ((checkout_state.get("total") or {}).get("total") or {}).get("minorUnitsAmount")
        if isinstance(checkout_state.get("total"), dict)
        else None,
    ):
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            amount_due = candidate
            break
        if isinstance(candidate, str) and candidate.strip().isdigit():
            amount_due = int(candidate.strip())
            break

    currency = str(
        init_data.get("currency")
        or invoice.get("currency")
        or elements_opts.get("currency")
        or ""
    ).strip().upper()

    # 2. Payment methods & wallets
    methods: list[str] = []

    def _add(m: str) -> None:
        norm = m.strip().lower().replace("-", "_")
        if norm and norm not in methods:
            methods.append(norm)

    for source in (init_data, elements_opts, checkout_state):
        if not isinstance(source, dict):
            continue
        for key in (
            "ordered_payment_method_types_and_wallets",
            "ordered_payment_method_types",
            "payment_method_types",
            "payment_method_specs",
            "custom_payment_methods",
        ):
            raw_list = source.get(key)
            if isinstance(raw_list, list):
                for item in raw_list:
                    if isinstance(item, str):
                        _add(item)
                    elif isinstance(item, dict):
                        t = item.get("type") or item.get("payment_method_type") or item.get("id")
                        if isinstance(t, str):
                            _add(t)

    # Wallets trên Stripe Checkout: khi "card" có trong payment_method_types, Stripe
    # hosted/custom checkout bật Apple Pay + Google Pay trừ khi bị disable tường minh.
    wallets_cfg = init_data.get("wallets") or elements_opts.get("wallets")
    pm_options = init_data.get("payment_method_options") or elements_opts.get("payment_method_options")
    has_card = "card" in methods

    if isinstance(wallets_cfg, dict):
        ap = wallets_cfg.get("apple_pay")
        gp = wallets_cfg.get("google_pay")
        if ap in ("auto", "always", True) or (isinstance(ap, dict) and ap.get("enabled") is not False):
            _add("apple_pay")
        if gp in ("auto", "always", True) or (isinstance(gp, dict) and gp.get("enabled") is not False):
            _add("google_pay")
    elif has_card and "momo" not in methods:
        # Trên Stripe Checkout quốc tế/VN khi có card (và không phải phiên MoMo-only),
        # Apple Pay & Google Pay luôn đi kèm thẻ trừ khi bị tắt trong payment_method_options.
        ap_disabled = isinstance(pm_options, dict) and pm_options.get("apple_pay") == "never"
        gp_disabled = isinstance(pm_options, dict) and pm_options.get("google_pay") == "never"
        if not ap_disabled:
            _add("apple_pay")
        if not gp_disabled:
            _add("google_pay")

    # Link settings
    if init_data.get("link_settings") or elements_opts.get("link"):
        _add("link")

    return {
        "amount_due": amount_due,
        "currency": currency,
        "methods": methods,
    }


_PCT_OFF_RE = re.compile(r"(?:^|[-_])(\d{1,3})[-_]pct[-_]off(?:$|[-_])", re.I)


def _infer_campaign_discount_pct(campaign_id: str = "", discount_pct: int | None = None) -> int | None:
    """Xác định % giảm giá của promo campaign (100 = free 0đ, 50 = giảm 50%, None = không rõ)."""
    if isinstance(discount_pct, int) and not isinstance(discount_pct, bool) and 0 < discount_pct <= 100:
        return discount_pct
    cid = (campaign_id or "").strip().lower()
    if not cid:
        return None
    m = _PCT_OFF_RE.search(cid)
    if m:
        pct = int(m.group(1))
        if 0 < pct <= 100:
            return pct
    if "free" in cid:
        return 100
    return None


def build_coupon_badges(
    *,
    plus_eligible: bool,
    team_eligible: bool = False,
    amount_due: int | None = None,
    methods: list[str] | None = None,
    campaign_id: str = "",
    discount_pct: int | None = None,
) -> list[str]:
    """Chuyển kết quả probe thành danh sách mã badge chuẩn hiển thị trên UI.

    Phân biệt rạch ròi giữa:
      - Trial 0đ thật sự (`amount_due == 0`, hoặc `amount_due is None` khi campaign là
        100% free / không phải mã giảm X%): sinh `momo_trial` hoặc `trial_0d`.
      - Mã giảm giá một phần (vd `plus-1-month-50-pct-off`, `discount_pct=50`):
        KHÔNG bao giờ gắn `trial_0d`, mà sinh `plus_50_off` (hoặc `plus_<pct>_off`).
    """
    mset = {str(m).strip().lower() for m in (methods or []) if str(m).strip()}
    inferred_pct = _infer_campaign_discount_pct(campaign_id, discount_pct)
    is_partial_discount = (
        (inferred_pct is not None and 0 < inferred_pct < 100)
        or (isinstance(amount_due, int) and not isinstance(amount_due, bool) and amount_due > 0)
    )
    is_zero_trial = (
        plus_eligible
        and not is_partial_discount
        and (amount_due is None or amount_due == 0)
    )
    badges: list[str] = []

    if is_zero_trial:
        if "momo" in mset:
            badges.append("momo_trial")
        else:
            badges.append("trial_0d")
    elif plus_eligible and inferred_pct is not None and 0 < inferred_pct < 100:
        badges.append(f"plus_{inferred_pct}_off")

    if "apple_pay" in mset and "momo_trial" not in badges:
        badges.append("apple_pay")
    if ("google_pay" in mset or "gpay" in mset) and "momo_trial" not in badges:
        badges.append("gpay")
    if "card" in mset and "momo_trial" not in badges:
        badges.append("card")
    if "link" in mset and "momo_trial" not in badges:
        badges.append("link")
    if "gopay" in mset:
        badges.append("gopay")
    if "paypal" in mset:
        badges.append("paypal")
    if "upi" in mset:
        badges.append("upi")
    if team_eligible:
        badges.append("team_trial")

    return badges


async def _detect_exit_country(session: AsyncSession, timeout: float = 10.0) -> str:
    """Đọc `loc=XX` từ `https://chatgpt.com/cdn-cgi/trace` qua cùng proxy session."""
    try:
        resp = await session.get(f"{CHATGPT_BASE}/cdn-cgi/trace", timeout=timeout)
        if resp.status_code == 200 and resp.text:
            for line in resp.text.splitlines():
                if line.startswith("loc="):
                    code = line.partition("=")[2].strip().upper()
                    if len(code) == 2 and code.isalpha():
                        return code
    except Exception:
        pass
    return ""


async def check_account_coupons(
    access_token: str,
    *,
    cookies: list[dict[str, Any]] | None = None,
    proxy: str | None = None,
    region: str = "VN",
    timeout: float = 20.0,
    page: Any | None = None,
    account_id: str | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Kiểm tra toàn diện coupon (`plus-1-month-free`, `team-1-month-free`) và phương thức thanh toán 0đ.

    Read-only: chỉ gọi `accounts/check`, `check_coupon`, và `checkout` + `stripe init`
    để đọc `payment_method_types` và `amount_due`. Không bao giờ tạo hay confirm payment method.
    """
    _log = log or (lambda _m: None)
    if not access_token:
        return {"ok": False, "eligible": False, "badges": [], "error": "missing_access_token"}

    normalized_proxy = proxy
    if normalized_proxy and normalized_proxy.startswith("socks5://"):
        normalized_proxy = "socks5h://" + normalized_proxy[len("socks5://"):]
    proxies = {"http": normalized_proxy, "https": normalized_proxy} if normalized_proxy else None

    async with AsyncSession(impersonate=_IMPERSONATE, proxies=proxies) as session:
        session.trust_env = False
        seeded_did, seeded_aid = _seed_session_cookies(session, cookies)
        device_id = seeded_did or str(uuid.uuid4())

        # 1. GET /backend-api/accounts/check/v4-2023-04-27
        acc_info: dict[str, Any] = {}
        try:
            check_status, check_text = await _backend_request(
                session,
                page=page,
                method="GET",
                path=f"{ACCOUNTS_CHECK_PATH}?timezone_offset_min=-420",
                headers=_chatgpt_api_headers(
                    access_token,
                    target_path=ACCOUNTS_CHECK_PATH,
                    device_id=device_id,
                ),
                timeout=timeout,
            )
            if check_status == 200 and check_text:
                acc_info = _extract_accounts_info(json.loads(check_text))
        except Exception as exc:
            _log(f"[coupon] accounts/check warning: {exc}")

        personal_id = str(acc_info.get("personal_account_id") or account_id or seeded_aid or "").strip()
        campaign_id = str(acc_info.get("plus_campaign_id") or "") or DEFAULT_PLUS_COUPON
        discount_pct = acc_info.get("plus_discount_pct")
        promotion_type = str(acc_info.get("plus_promotion_type") or "")
        team_campaign_id = str(acc_info.get("team_campaign_id") or "") or TEAM_TRIAL_COUPON

        # 2. GET /backend-api/promo_campaign/check_coupon (Plus Trial / Discount)
        plus_eligible = bool(acc_info.get("has_plus_promo_in_catalog"))
        coupon_state = ""
        try:
            c_status, c_text = await _backend_request(
                session,
                page=page,
                method="GET",
                path=f"{COUPON_CHECK_PATH}?coupon={campaign_id}&is_coupon_from_query_param=true",
                headers=_chatgpt_api_headers(
                    access_token,
                    referer=f"{CHATGPT_BASE}/?promo_campaign={campaign_id}",
                    target_path=COUPON_CHECK_PATH,
                    device_id=device_id,
                    account_id=personal_id,
                ),
                timeout=timeout,
            )
            if c_status == 200 and c_text:
                c_data = json.loads(c_text)
                if isinstance(c_data, dict):
                    coupon_state = str(c_data.get("state") or c_data.get("status") or "").strip().lower()
                    redemption = c_data.get("redemption") if isinstance(c_data.get("redemption"), dict) else {}
                    redeemed = (
                        bool(redemption.get("redeemed"))
                        or bool(redemption.get("redeemed_by_user"))
                    )
                    if coupon_state == "eligible" and not redeemed:
                        plus_eligible = True
                    elif redeemed or (coupon_state and coupon_state != "eligible"):
                        plus_eligible = False
        except Exception as exc:
            _log(f"[coupon] check_coupon ({campaign_id}) warning: {exc}")

        # 3. GET /backend-api/promo_campaign/check_coupon?coupon=team-1-month-free&is_coupon_from_query_param=true
        team_eligible = bool(acc_info.get("has_team_promo_in_catalog"))
        team_state = ""
        try:
            t_status, t_text = await _backend_request(
                session,
                page=page,
                method="GET",
                path=f"{COUPON_CHECK_PATH}?coupon={team_campaign_id}&is_coupon_from_query_param=true",
                headers=_team_coupon_headers(
                    access_token,
                    device_id=device_id,
                    account_id=personal_id,
                ),
                timeout=min(15.0, timeout),
            )
            if t_status == 200 and t_text:
                t_data = json.loads(t_text)
                if isinstance(t_data, dict):
                    team_state = str(t_data.get("state") or t_data.get("status") or "").strip().lower()
                    t_red = t_data.get("redemption") if isinstance(t_data.get("redemption"), dict) else {}
                    t_redeemed = (
                        bool(t_red.get("redeemed"))
                        or bool(t_red.get("redeemed_by_user"))
                        or bool(t_red.get("redeemed_by_workspace"))
                    )
                    if team_state == "eligible" and not t_redeemed:
                        team_eligible = True
                    elif t_redeemed or (team_state and team_state != "eligible"):
                        team_eligible = False
        except Exception as exc:
            _log(f"[coupon] check_coupon ({team_campaign_id}) warning: {exc}")

        # Nếu tài khoản không đủ điều kiện Plus coupon -> trả về ngay (vẫn giữ kết quả Team 1M Free!)
        if not plus_eligible:
            badges = build_coupon_badges(plus_eligible=False, team_eligible=team_eligible)
            _log(
                f"[coupon] plus={coupon_state or 'ineligible'} ({campaign_id}) | "
                f"team={team_state or ('eligible' if team_eligible else 'ineligible')} ({team_campaign_id}) | "
                f"badges={badges}"
            )
            return {
                "ok": True,
                "eligible": bool(badges),
                "plus_trial_eligible": False,
                "team_trial_eligible": team_eligible,
                "campaign_id": campaign_id,
                "coupon_state": coupon_state or "ineligible",
                "team_campaign_id": team_campaign_id,
                "team_coupon_state": team_state or ("eligible" if team_eligible else "ineligible"),
                "amount_due": None,
                "currency": "",
                "payment_methods": [],
                "badges": badges,
            }

        # 4. Khi Plus eligible -> Probe Checkout + Stripe Init để lấy payment methods & xác nhận 0đ
        exit_country = await _detect_exit_country(session)
        pref_country = str(region or "").strip().upper() or "VN"
        candidate_countries: list[str] = []
        for c in (exit_country, pref_country, "VN", "US"):
            if c and c in COUNTRY_CURRENCY_MAP and c not in candidate_countries:
                candidate_countries.append(c)

        amount_due: int | None = None
        currency = ""
        methods: list[str] = []
        checkout_country = ""

        for country_code in candidate_countries:
            curr_code = COUNTRY_CURRENCY_MAP[country_code]
            payload = {
                "entry_point": "all_plans_pricing_modal",
                "plan_name": "chatgptplusplan",
                "billing_details": {
                    "country": country_code,
                    "currency": curr_code,
                },
                "checkout_ui_mode": "hosted",
                "promo_campaign": {
                    "promo_campaign_id": campaign_id,
                    "is_coupon_from_query_param": False,
                },
            }
            try:
                co_status, co_text = await _backend_request(
                    session,
                    page=page,
                    method="POST",
                    path=CHECKOUT_PATH,
                    headers={
                        **_chatgpt_api_headers(
                            access_token,
                            referer=f"{CHATGPT_BASE}/?promo_campaign={campaign_id}",
                            target_path=CHECKOUT_PATH,
                            device_id=device_id,
                            account_id=personal_id,
                        ),
                        "Content-Type": "application/json",
                    },
                    json_body=payload,
                    timeout=timeout,
                )
            except Exception as exc:
                _log(f"[coupon] checkout probe ({country_code}) network warning: {exc}")
                continue

            if co_status == 400 and "billing country" in (co_text or "").lower():
                continue
            if co_status != 200:
                break

            try:
                co_data = json.loads(co_text)
            except Exception:
                break
            if not isinstance(co_data, dict):
                break

            cs_id = str(co_data.get("checkout_session_id") or co_data.get("session_id") or "").strip()
            pub_key = str(co_data.get("publishable_key") or "").strip()
            checkout_country = country_code

            if cs_id.startswith("cs_") and pub_key:
                try:
                    init_url = STRIPE_INIT_URL_TPL.format(session_id=cs_id)
                    form_data = {
                        "browser_locale": "en-US",
                        "browser_timezone": "Asia/Saigon",
                        "elements_session_client[client_betas][0]": "custom_checkout_server_updates_1",
                        "elements_session_client[client_betas][1]": "custom_checkout_manual_approval_1",
                        "elements_session_client[elements_init_source]": "custom_checkout",
                        "elements_session_client[referrer_host]": "chatgpt.com",
                        "elements_session_client[stripe_js_id]": str(uuid.uuid4()),
                        "elements_session_client[locale]": "en-US",
                        "elements_session_client[is_aggregation_expected]": "false",
                        "elements_options_client[saved_payment_method][enable_save]": "never",
                        "elements_options_client[saved_payment_method][enable_redisplay]": "never",
                        "key": pub_key,
                        "_stripe_version": "2025-03-31.basil; checkout_server_update_beta=v1; checkout_manual_approval_preview=v1",
                    }
                    init_resp = await session.post(
                        init_url,
                        headers={
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Accept": "application/json",
                            "Origin": "https://js.stripe.com",
                            "Referer": "https://js.stripe.com/",
                        },
                        data=form_data,
                        timeout=timeout,
                    )
                    if init_resp.status_code == 200:
                        details = _extract_stripe_init_details(init_resp.json())
                        amount_due = details["amount_due"]
                        currency = details["currency"] or curr_code
                        methods = details["methods"]
                except Exception as exc:
                    _log(f"[coupon] stripe init probe warning: {exc}")
            elif cs_id.startswith("oaics_"):
                details = _extract_stripe_init_details(co_data)
                amount_due = details["amount_due"]
                currency = details["currency"] or curr_code
                methods = details["methods"]
            break

        inferred_pct = _infer_campaign_discount_pct(campaign_id, discount_pct)
        is_partial_discount = (
            (inferred_pct is not None and 0 < inferred_pct < 100)
            or (isinstance(amount_due, int) and not isinstance(amount_due, bool) and amount_due > 0)
            or (promotion_type == "discount" and inferred_pct != 100 and amount_due != 0)
        )
        is_zero_trial = (
            plus_eligible
            and not is_partial_discount
            and (amount_due is None or amount_due == 0)
        )
        badges = build_coupon_badges(
            plus_eligible=plus_eligible,
            team_eligible=team_eligible,
            amount_due=amount_due,
            methods=methods,
            campaign_id=campaign_id,
            discount_pct=inferred_pct,
        )
        _log(
            f"[coupon] plus={coupon_state or 'eligible'} ({campaign_id}, zero_trial={is_zero_trial}, discount_pct={inferred_pct}) | "
            f"team={team_state or ('eligible' if team_eligible else 'ineligible')} ({team_campaign_id}) | "
            f"country={checkout_country or '?'} amount={amount_due} methods={methods} badges={badges}"
        )
        return {
            "ok": True,
            "eligible": bool(badges),
            "plus_trial_eligible": is_zero_trial,
            "plus_discount_pct": inferred_pct,
            "team_trial_eligible": team_eligible,
            "campaign_id": campaign_id,
            "coupon_state": coupon_state or "eligible",
            "team_campaign_id": team_campaign_id,
            "team_coupon_state": team_state or ("eligible" if team_eligible else "ineligible"),
            "checkout_country": checkout_country,
            "amount_due": amount_due,
            "currency": currency,
            "payment_methods": methods,
            "badges": badges,
        }


__all__ = [
    "DEFAULT_PLUS_COUPON",
    "TEAM_TRIAL_COUPON",
    "build_coupon_badges",
    "check_account_coupons",
]
# >>> rust-anything: coupon-check-rs is on. `rust-anything disable ./rust/coupon-check-rs` removes this block.
def _rust_anything_coupon_check_rs():
    import importlib, os, sys
    mode = os.environ.get("RUST_ANYTHING_MODE")
    if mode == "old" or os.environ.get("RUST_ANYTHING_UNIT_COUPON_CHECK") == "original":
        return
    at = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "./rust/coupon-check-rs/python"))
    sys.path.insert(0, at)
    try:
        native = importlib.import_module("coupon_check_rs")
    except ImportError:
        if mode == "new":
            raise
        return
    finally:
        sys.path.remove(at)
    globals().update({name: getattr(native, name) for name in ["build_coupon_badges"]})


_rust_anything_coupon_check_rs()
del _rust_anything_coupon_check_rs
# <<< rust-anything: coupon-check-rs
