"""Pure-HTTP UPI payment flow (best-effort).

KHÔNG dùng browser. Dùng curl_cffi (impersonate Chrome desktop Windows TLS) cho
tất cả request. Login bằng `session_phase.get_session_pure_request`.

Phạm vi proxy:
    ✗ Login chatgpt → DIRECT (không proxy, dùng IP thật để giảm captcha)
    ✓ Step 2+ (checkout, Stripe init/elements, confirm, approve) → via proxy

Phạm vi pure-HTTP:
    ✓  Login chatgpt → access_token + cookies (DIRECT)
    ✓  POST chatgpt.com/backend-api/payments/checkout (custom UI mode)
    ✓  POST api.stripe.com/v1/payment_pages/{id}/init
    ✓  GET  api.stripe.com/v1/elements/sessions
    ✓  POST api.stripe.com/v1/consumers/sessions/lookup (skip OK)
    ⚠  POST api.stripe.com/v1/payment_pages/{id}/confirm
        — Stripe yêu cầu 3 token JS-runtime KHÔNG thể tái tạo ngoài
          browser: `js_checksum`, `rv_timestamp`, `passive_captcha_token`.
          Script vẫn submit best-effort; nếu Stripe reject sẽ log đầy đủ.
    ✓  POST chatgpt.com/backend-api/payments/checkout/approve

UA + TLS persona: import từ ``user_agent_profile`` (Windows Chrome, major theo CURL_IMPERSONATE_PRIMARY) để
đồng bộ với reg flow + sentinel — cùng device persona xuyên suốt 1 account.

Cách chạy:
    python -m gpt_signup_hybrid.pay_upi_http \\
        --combo 'EMAIL|PASS|SECRET' \\
        --vpa 'name@oksbi' \\
        --proxy 'http://user:pass@host:port'
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from random_profile import random_india_profile
from session_phase import get_session_pure_request
from user_agent_profile import (
    CURL_IMPERSONATE_PRIMARY as _UA_IMPERSONATE_PRIMARY,
    SEC_CH_UA as _SEC_CH_UA,
    SEC_CH_UA_MOBILE as _SEC_CH_UA_MOBILE,
    SEC_CH_UA_PLATFORM as _SEC_CH_UA_PLATFORM,
    WINDOWS_USER_AGENT as _WINDOWS_USER_AGENT,
)
from web.proxy_format import mask_proxy as _mask_proxy_url


def _proxy_log_label(proxies: dict | None) -> str:
    """Format proxy cho log step: ``DIRECT`` hoặc ``via ***@host:port``.

    Trước fix dùng chỉ ``yes/no`` → user không biết IP nào đang dùng và khi
    nào silent fallback qua DIRECT. Show masked URL để verify trực quan.
    """
    if not proxies:
        return "DIRECT"
    # _ProxyPolicy.dict_for trả {http, https} cùng URL — lấy 1.
    url = proxies.get("https") or proxies.get("http")
    return f"via {_mask_proxy_url(url)}" if url else "via ?"


# ─────────────────────────────────────────────────────────────────────
# Pretty log helpers — màu ANSI (auto-disable nếu không phải tty)
# ─────────────────────────────────────────────────────────────────────


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if not hasattr(sys.stdout, "isatty"):
        return False
    return bool(sys.stdout.isatty())


_USE_COLOR = _supports_color()


def _c(code: str, text: str) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if _USE_COLOR else text


def _bold(t: str) -> str:    return _c("1", t)
def _dim(t: str) -> str:     return _c("2", t)
def _green(t: str) -> str:   return _c("32", t)
def _red(t: str) -> str:     return _c("31", t)
def _yellow(t: str) -> str:  return _c("33", t)
def _blue(t: str) -> str:    return _c("34", t)
def _cyan(t: str) -> str:    return _c("36", t)
def _gray(t: str) -> str:    return _c("90", t)


def _short(s: str, head: int = 20, tail: int = 16) -> str:
    """Rút gọn chuỗi dài: <head>…<tail>"""
    if not s:
        return s
    if len(s) <= head + tail + 1:
        return s
    return f"{s[:head]}…{s[-tail:]}"


def _short_url(url: str, max_len: int = 90) -> str:
    """Rút gọn URL: domain + path + tail của query nếu quá dài."""
    if len(url) <= max_len:
        return url
    return url[:max_len - 12] + "…"


# ─────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────

_IMPERSONATE = _UA_IMPERSONATE_PRIMARY
_USER_AGENT = _WINDOWS_USER_AGENT
_STRIPE_VERSION = (
    "2025-03-31.basil; checkout_server_update_beta=v1; "
    "checkout_manual_approval_preview=v1"
)
_CHATGPT_CHECKOUT_URL = "https://chatgpt.com/backend-api/payments/checkout"
_CHATGPT_APPROVE_URL = "https://chatgpt.com/backend-api/payments/checkout/approve"
_STRIPE_INIT_URL = "https://api.stripe.com/v1/payment_pages/{id}/init"
_STRIPE_PAGE_URL = "https://api.stripe.com/v1/payment_pages/{id}"
_STRIPE_CONFIRM_URL = "https://api.stripe.com/v1/payment_pages/{id}/confirm"
_STRIPE_ELEMENTS_URL = "https://api.stripe.com/v1/elements/sessions"
_STRIPE_CONSUMER_LOOKUP_URL = "https://api.stripe.com/v1/consumers/sessions/lookup"


# ─────────────────────────────────────────────────────────────────────
# Errors
# ─────────────────────────────────────────────────────────────────────


class PayUpiError(Exception):
    """Pay flow failed."""


# ─────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────


def _uuid4() -> str:
    return str(uuid.uuid4())


def _stripe_guid() -> str:
    """Stripe `guid` cookie format: <uuid>-<10hex>. Sinh ngẫu nhiên."""
    return f"{_uuid4()}{uuid.uuid4().hex[:10]}"


def _flatten(prefix: str, value: Any, out: list[tuple[str, str]]) -> None:
    """Flatten dict/list về form-urlencoded keys (Stripe convention)."""
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}[{k}]", v, out)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            _flatten(f"{prefix}[{i}]", v, out)
    elif value is None:
        return
    elif isinstance(value, bool):
        out.append((prefix, "true" if value else "false"))
    else:
        out.append((prefix, str(value)))


def _to_form(data: dict) -> list[tuple[str, str]]:
    """dict (có thể nested) → list (key, value) cho form-urlencoded."""
    out: list[tuple[str, str]] = []
    for k, v in data.items():
        _flatten(k, v, out)
    return out


def _parse_proxy(proxy: str | None) -> dict | None:
    if not proxy:
        return None
    from web.proxy_format import normalize_curl_proxy

    eff = normalize_curl_proxy(proxy) or proxy
    return {"http": eff, "https": eff}


# ─────────────────────────────────────────────────────────────────────
# Proxy policy — chọn step nào áp proxy
# ─────────────────────────────────────────────────────────────────────


# Map step number → tên + mô tả (single source of truth cho CLI help + log).
_STEP_NAMES = {
    1: "login (HTTP login chatgpt → access_token)",
    2: "checkout (POST /backend-api/payments/checkout)",
    3: "stripe_init (POST /v1/payment_pages/{cs}/init)",
    4: "stripe_elements (GET /v1/elements/sessions)",
    5: "token+confirm (extract token + POST /v1/payment_pages/{cs}/confirm)",
    6: "approve (POST /backend-api/payments/checkout/approve)",
}


class _ProxyPolicy:
    """Quyết định mỗi step có đi qua proxy hay không.

    Cấu trúc:
        - `proxy_url`: chuỗi proxy gốc (None = không có proxy).
        - `from_step`: step bắt đầu áp proxy. Mọi step >= from_step đều dùng
          proxy; step nhỏ hơn đi DIRECT.

    Ví dụ:
        from_step=1 → toàn bộ via proxy
        from_step=2 → step 1 (login) DIRECT, step 2-6 via proxy
        from_step=5 → step 1-4 DIRECT, step 5-6 via proxy (token+confirm+approve)
        from_step=6 → step 1-5 DIRECT, step 6 (approve) via proxy

    Caller compute proxies kwarg cho từng request:
        sess.post(url, ..., proxies=policy.dict_for(step))
    """

    def __init__(self, proxy: str | None, from_step: int = 1) -> None:
        if from_step < 1:
            raise ValueError(f"from_step phải >= 1, nhận {from_step}")
        self.proxy_url = proxy
        self.from_step = from_step
        self._proxy_dict = _parse_proxy(proxy)

    def url_for(self, step: int) -> str | None:
        """Trả proxy URL (string) hoặc None — dùng cho function nhận proxy str."""
        return self.proxy_url if (self.proxy_url and step >= self.from_step) else None

    def dict_for(self, step: int) -> dict | None:
        """Trả proxies dict {http,https} hoặc None — dùng cho curl_cffi."""
        return self._proxy_dict if (self._proxy_dict and step >= self.from_step) else None

    def used_at(self, step: int) -> bool:
        return self.dict_for(step) is not None

    def summary(self) -> str:
        if not self.proxy_url:
            return "no proxy — toàn bộ flow DIRECT"
        direct = ", ".join(str(s) for s in range(1, self.from_step))
        proxied = ", ".join(str(s) for s in range(self.from_step, 7))
        return (
            f"proxy from step {self.from_step} → "
            f"DIRECT [{direct or '—'}], via proxy [{proxied}]"
        )


# ─────────────────────────────────────────────────────────────────────
# Retry helper — network/timeout aware
# ─────────────────────────────────────────────────────────────────────


async def _retry_call(
    coro_factory,
    *,
    max_attempts: int,
    backoff: float,
    label: str,
    log,
):
    """Retry async call khi network/timeout error.

    Quy ước:
        - `PayUpiError` (server reject hợp lệ — HTTP non-200 từ Stripe/ChatGPT)
          KHÔNG retry, propagate lên caller.
        - Mọi exception khác (curl_cffi.CurlError timeout, asyncio.TimeoutError,
          OSError, ConnectionError...) → retry với linear backoff (backoff*i).
        - Hết max_attempts → raise last exception (caller bắt + xử lý).

    Args:
        coro_factory: callable trả về coroutine (lambda: foo(...)). Phải tạo
            coroutine MỚI mỗi lần gọi (coroutine cũ đã consumed sau await).
    """
    last_exc: Exception | None = None
    for i in range(1, max_attempts + 1):
        try:
            return await coro_factory()
        except PayUpiError:
            raise  # server reject → không retry
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log(
                f"        {_yellow('⚠')} {label} attempt {i}/{max_attempts} failed: "
                f"{type(exc).__name__}: {str(exc)[:140]}"
            )
            if i < max_attempts:
                wait = backoff * i
                log(f"        {_dim('└─ retry sau ' + str(wait) + 's…')}")
                await asyncio.sleep(wait)
    assert last_exc is not None
    raise last_exc


# ─────────────────────────────────────────────────────────────────────
# Step 1: ChatGPT checkout (custom UI mode) → session_id + publishable_key
# ─────────────────────────────────────────────────────────────────────


async def _create_chatgpt_checkout(
    sess: Any,
    *,
    access_token: str,
    log,
    proxies: dict | None = None,
    identity: Any | None = None,
    proxy_url: str | None = None,
    promo: bool = True,
) -> dict:
    """POST /backend-api/payments/checkout (custom UI mode) cho India."""
    from upi_protocol import (
        DEFAULT_STRIPE_PK,
        FLOW_CHECKOUT,
        UpiAttemptIdentity,
        extract_custom_upi_cpmt_id,
        mint_upi_sentinel_headers,
    )

    body: dict[str, Any] = {
        "entry_point": "all_plans_pricing_modal",
        "plan_name": "chatgptplusplan",
        "billing_details": {"country": "IN", "currency": "INR"},
        "checkout_ui_mode": "custom",
    }
    if promo:
        referer = "https://chatgpt.com/?promo_campaign=plus-1-month-free"
        body["promo_campaign"] = {
            "promo_campaign_id": "plus-1-month-free",
            "is_coupon_from_query_param": False,
        }
    else:
        referer = "https://chatgpt.com/#pricing"
    if isinstance(identity, UpiAttemptIdentity):
        eff_proxy = proxy_url or ((proxies or {}).get("https") if proxies else None)
        sen_hdrs = await mint_upi_sentinel_headers(
            identity,
            flow=FLOW_CHECKOUT,
            proxy_url=eff_proxy,
            page_url=referer,
            impersonate=_IMPERSONATE,
        )
        headers = identity.chatgpt_headers(
            access_token,
            referer=referer,
            target_path="/backend-api/payments/checkout",
            sentinel_headers=sen_hdrs,
        )
    else:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "*/*",
            "Accept-Language": "en-IN,en;q=0.9",
            "Origin": "https://chatgpt.com",
            "Referer": referer,
            "User-Agent": _USER_AGENT,
            "sec-ch-ua": _SEC_CH_UA,
            "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
            "x-openai-target-path": "/backend-api/payments/checkout",
            "x-openai-target-route": "/backend-api/payments/checkout",
            "OAI-Language": "en-IN",
        }
    log(f"  {_blue('[2/6]')} POST /backend-api/payments/checkout  {_dim('proxy=' + _proxy_log_label(proxies))}")
    resp = await sess.post(
        _CHATGPT_CHECKOUT_URL, headers=headers, json=body, timeout=30, proxies=proxies,
    )
    if resp.status_code != 200:
        log(f"        {_red('✗')} HTTP {resp.status_code}")
        raise PayUpiError(f"checkout HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    if not data.get("checkout_session_id"):
        raise PayUpiError(f"checkout response missing ['checkout_session_id']: {data}")
    if not data.get("publishable_key"):
        if extract_custom_upi_cpmt_id(data):
            data["publishable_key"] = DEFAULT_STRIPE_PK
        else:
            raise PayUpiError(f"checkout response missing ['publishable_key']: {data}")
    log(
        f"        {_green('✓')} cs={_short(data['checkout_session_id'], 12, 6)}  "
        f"entity={data.get('processor_entity') or 'openai_ie'}  "
        f"ui_mode={data.get('checkout_ui_mode')}"
    )
    return data


# ─────────────────────────────────────────────────────────────────────
# Step 2: Stripe init → init_checksum, config_id, etc.
# ─────────────────────────────────────────────────────────────────────


async def _stripe_init(
    sess: Any,
    *,
    session_id: str,
    publishable_key: str,
    stripe_js_id: str,
    log,
    proxies: dict | None = None,
) -> dict:
    url = _STRIPE_INIT_URL.format(id=session_id)
    form = _to_form({
        "browser_locale": "en-IN",
        "browser_timezone": "Asia/Kolkata",
        "elements_session_client": {
            "client_betas": [
                "custom_checkout_server_updates_1",
                "custom_checkout_manual_approval_1",
            ],
            "elements_init_source": "custom_checkout",
            "referrer_host": "chatgpt.com",
            "stripe_js_id": stripe_js_id,
            "locale": "en",
            "is_aggregation_expected": "false",
        },
        "elements_options_client": {
            "saved_payment_method": {
                "enable_save": "auto",
                "enable_redisplay": "auto",
            },
        },
        "key": publishable_key,
        "_stripe_version": _STRIPE_VERSION,
    })
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "Origin": "https://js.stripe.com",
        "Referer": "https://js.stripe.com/",
        "User-Agent": _USER_AGENT,
        "sec-ch-ua": _SEC_CH_UA,
        "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
        "Accept-Language": "en-IN,en;q=0.9",
    }
    log(f"  {_blue('[3/6]')} POST /v1/payment_pages/{{cs}}/init  {_dim('proxy=' + _proxy_log_label(proxies))}")
    resp = await sess.post(url, headers=headers, data=form, timeout=30, proxies=proxies)
    if resp.status_code != 200:
        log(f"        {_red('✗')} HTTP {resp.status_code}")
        raise PayUpiError(f"stripe init HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    init_checksum = data.get("init_checksum")
    config_id = data.get("config_id")
    if not init_checksum or not config_id:
        raise PayUpiError(
            f"stripe init missing init_checksum/config_id: keys={list(data)[:20]}"
        )
    log(f"        {_green('✓')} init_checksum={_short(init_checksum, 12, 6)}  ppage={_short(data.get('id', ''), 12, 6)}")
    return data


# ─────────────────────────────────────────────────────────────────────
# Step 3: Stripe elements/sessions → elements_session_id
# ─────────────────────────────────────────────────────────────────────


async def _stripe_elements_session(
    sess: Any,
    *,
    session_id: str,
    publishable_key: str,
    stripe_js_id: str,
    log,
    proxies: dict | None = None,
) -> dict:
    params = {
        "client_betas[0]": "custom_checkout_server_updates_1",
        "client_betas[1]": "custom_checkout_manual_approval_1",
        "deferred_intent[mode]": "subscription",
        "deferred_intent[amount]": "0",
        "deferred_intent[currency]": "inr",
        "deferred_intent[setup_future_usage]": "off_session",
        "deferred_intent[payment_method_types][0]": "card",
        "deferred_intent[payment_method_types][1]": "link",
        "deferred_intent[payment_method_types][2]": "upi",
        "currency": "inr",
        "key": publishable_key,
        "_stripe_version": _STRIPE_VERSION,
        "elements_init_source": "custom_checkout",
        "referrer_host": "chatgpt.com",
        "stripe_js_id": stripe_js_id,
        "locale": "en",
        "type": "deferred_intent",
        "checkout_session_id": session_id,
    }
    headers = {
        "Accept": "application/json",
        "Origin": "https://js.stripe.com",
        "Referer": "https://js.stripe.com/",
        "User-Agent": _USER_AGENT,
        "sec-ch-ua": _SEC_CH_UA,
        "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
        "Accept-Language": "en-IN,en;q=0.9",
    }
    log(f"  {_blue('[4/6]')} GET  /v1/elements/sessions  {_dim('proxy=' + _proxy_log_label(proxies))}")
    resp = await sess.get(
        _STRIPE_ELEMENTS_URL, headers=headers, params=params, timeout=30, proxies=proxies,
    )
    if resp.status_code != 200:
        log(f"        {_red('✗')} HTTP {resp.status_code}")
        raise PayUpiError(f"elements/sessions HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    sid = data.get("session_id") or ""
    cfg = data.get("config_id") or ""
    if not sid:
        raise PayUpiError(f"elements/sessions missing session_id: keys={list(data)[:20]}")
    log(f"        {_green('✓')} elements_session={_short(sid, 14, 6)}")
    return data


# ─────────────────────────────────────────────────────────────────────
# Step 4: Stripe confirm UPI (best-effort — likely rejected)
# ─────────────────────────────────────────────────────────────────────


async def _stripe_confirm_upi(
    sess: Any,
    *,
    session_id: str,
    publishable_key: str,
    stripe_js_id: str,
    init_data: dict,
    elements_data: dict,
    profile: dict,
    vpa: str,
    email: str,
    log,
    token_config: Any | None = None,
    proxies: dict | None = None,
) -> dict:
    """POST /v1/payment_pages/{id}/confirm với UPI VPA + India billing.

    Khi `token_config` (StripeTokenConfig) cấp:
      - js_checksum + rv_timestamp được compute live qua reverse-engineered
        thuật toán (caesar+xor5+base64). Verified 10/10 PASS với HAR thật.
      - passive_captcha_token vẫn skip (optional trong builder x — Stripe
        accept với risk score cao hơn). Nếu Stripe enforce → log lý do.

    Khi `token_config=None`: fallback rỗng (sẽ bị Stripe reject — chỉ test).
    """
    url = _STRIPE_CONFIRM_URL.format(id=session_id)

    elements_session_id = elements_data.get("session_id")
    elements_session_config_id = elements_data.get("config_id") or ""
    init_config_id = init_data.get("config_id") or ""
    ppage_id = init_data.get("id") or ""
    init_checksum = init_data["init_checksum"]

    client_attribution_metadata = {
        "checkout_config_id": init_config_id,
        "checkout_session_id": session_id,
        "client_session_id": stripe_js_id,
        "elements_session_config_id": elements_session_config_id,
        "elements_session_id": elements_session_id,
        "merchant_integration_additional_elements": [
            "expressCheckout", "payment", "address",
        ],
        "merchant_integration_source": "checkout",
        "merchant_integration_subtype": "payment-element",
        "merchant_integration_version": "custom",
        "payment_intent_creation_flow": "deferred",
        "payment_method_selection_flow": "merchant_specified",
    }

    pmd_client_attribution = dict(client_attribution_metadata)
    pmd_client_attribution["merchant_integration_source"] = "elements"
    pmd_client_attribution["merchant_integration_version"] = "2021"

    # Compute js_checksum + rv_timestamp từ token_config (extract live).
    if token_config is not None:
        import stripe_token as _st
        tokens = _st.build_token_fields(ppage_id=ppage_id, config=token_config)
        js_checksum = tokens["js_checksum"]
        rv_timestamp = tokens["rv_timestamp"]
        log(f"        token: js_checksum={_short(js_checksum, 14, 6)}  rv_ts={_short(rv_timestamp, 14, 6)}")
    else:
        js_checksum = None
        rv_timestamp = None
        log(f"        {_yellow('⚠')} thiếu token_config — submit không có js_checksum")

    form = _to_form({
        "_stripe_version": _STRIPE_VERSION,
        "client_attribution_metadata": client_attribution_metadata,
        "elements_options_client": {
            "saved_payment_method": {
                "enable_redisplay": "auto",
                "enable_save": "auto",
            },
        },
        "elements_session_client": {
            "client_betas": [
                "custom_checkout_server_updates_1",
                "custom_checkout_manual_approval_1",
            ],
            "elements_init_source": "custom_checkout",
            "is_aggregation_expected": "false",
            "locale": "en",
            "referrer_host": "chatgpt.com",
            "session_id": elements_session_id,
            "stripe_js_id": stripe_js_id,
        },
        "expected_amount": 0,
        "expected_payment_method_type": "upi",
        "guid": _stripe_guid(),
        "init_checksum": init_checksum,
        "js_checksum": js_checksum,
        "rv_timestamp": rv_timestamp,
        # passive_captcha_token: optional trong builder — chưa implement,
        # để Stripe trả error rõ nếu enforce.
        "passive_captcha_ekey": None,
        "passive_captcha_token": None,
        "key": publishable_key,
        "muid": _stripe_guid(),
        "sid": _stripe_guid(),
        "payment_method_data": {
            "billing_details": {
                "address": {
                    "city": profile["city"],
                    "country": "IN",
                    "line1": profile["address_line1"],
                    "postal_code": profile["postal_code"],
                    "state": profile["state"],
                },
                "email": email,
                "name": profile["name"],
            },
            "client_attribution_metadata": pmd_client_attribution,
            "payment_user_agent": (
                "stripe.js/e5ebd5e1e6; stripe-js-v3/e5ebd5e1e6; "
                "payment-element; deferred-intent"
            ),
            "referrer": "https://chatgpt.com",
            "time_on_page": int(time.time() * 1000) % 100000,
            "type": "upi",
            "upi": {"vpa": vpa},
        },
        "return_url": (
            f"https://checkout.stripe.com/c/pay/{session_id}"
        ),
        "version": "e5ebd5e1e6",
    })

    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "Origin": "https://js.stripe.com",
        "Referer": "https://js.stripe.com/",
        "User-Agent": _USER_AGENT,
        "sec-ch-ua": _SEC_CH_UA,
        "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
        "Accept-Language": "en-IN,en;q=0.9",
    }
    log(f"  {_blue('[5/6]')} POST /v1/payment_pages/{{cs}}/confirm  {_dim('proxy=' + _proxy_log_label(proxies))}")
    resp = await sess.post(url, headers=headers, data=form, timeout=30, proxies=proxies)
    body_text = resp.text or ""
    try:
        data = resp.json()
    except Exception:
        data = {"_raw": body_text[:1000]}

    if resp.status_code != 200:
        err = data.get("error", {}) if isinstance(data, dict) else {}
        log(
            f"        {_red('✗')} HTTP {resp.status_code} "
            f"code={err.get('code')} param={err.get('param')}"
        )
        raise PayUpiError(
            f"stripe confirm rejected (HTTP {resp.status_code}): "
            f"{json.dumps(err)[:400]}"
        )
    log(f"        {_green('✓')} HTTP 200  confirm OK ({len(data) if isinstance(data, dict) else 0} keys)")
    return data


# ─────────────────────────────────────────────────────────────────────
# Step 5: ChatGPT approve
# ─────────────────────────────────────────────────────────────────────


async def _chatgpt_approve(
    sess: Any,
    *,
    access_token: str,
    session_id: str,
    log,
    proxies: dict | None = None,
    processor_entity: str = "openai_ie",
    identity: Any | None = None,
    proxy_url: str | None = None,
) -> dict:
    from upi_protocol import FLOW_APPROVAL, UpiAttemptIdentity, mint_upi_sentinel_headers

    eff_processor = (processor_entity or "openai_ie").strip()
    referer = f"https://chatgpt.com/checkout/{eff_processor}/{session_id}"
    body = {"checkout_session_id": session_id, "processor_entity": eff_processor}
    if isinstance(identity, UpiAttemptIdentity):
        eff_proxy = proxy_url or ((proxies or {}).get("https") if proxies else None)
        sen_hdrs = await mint_upi_sentinel_headers(
            identity,
            flow=FLOW_APPROVAL,
            proxy_url=eff_proxy,
            page_url=referer,
            impersonate=_IMPERSONATE,
        )
        headers = identity.chatgpt_headers(
            access_token,
            referer=referer,
            target_path="/backend-api/payments/checkout/approve",
            sentinel_headers=sen_hdrs,
        )
    else:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "*/*",
            "Accept-Language": "en-IN,en;q=0.9",
            "Origin": "https://chatgpt.com",
            "Referer": referer,
            "User-Agent": _USER_AGENT,
            "sec-ch-ua": _SEC_CH_UA,
            "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
            "x-openai-target-path": "/backend-api/payments/checkout/approve",
            "x-openai-target-route": "/backend-api/payments/checkout/approve",
            "OAI-Language": "en-IN",
        }
    log(f"  {_blue('[6/6]')} POST /backend-api/payments/checkout/approve  {_dim('proxy=' + _proxy_log_label(proxies))}")
    resp = await sess.post(_CHATGPT_APPROVE_URL, headers=headers, json=body, timeout=30, proxies=proxies)
    body_short = (resp.text or "").strip()[:120]
    if resp.status_code != 200:
        log(f"        {_red('✗')} HTTP {resp.status_code} body={body_short}")
    else:
        try:
            d = resp.json()
            r = d.get("result")
            if r == "approved":
                log(f"        {_green('✓ APPROVED')}")
            elif r == "blocked":
                log(f"        {_red('✗ blocked')}")
            else:
                log(f"        {_yellow('?')} result={r}")
        except Exception:
            log(f"        body={body_short}")
    try:
        return resp.json()
    except Exception:
        return {"_raw": resp.text[:500], "_status": resp.status_code}


# ─────────────────────────────────────────────────────────────────────
# Orchestrator
# ─────────────────────────────────────────────────────────────────────


async def _attempt_subscribe(
    sess: Any,
    *,
    access_token: str,
    session_id: str,
    publishable_key: str,
    stripe_js_id: str,
    init_data: dict,
    elements_data: dict,
    profile: dict,
    vpa: str,
    email: str,
    token_config: Any | None,
    log,
    policy: _ProxyPolicy,
    retry_attempts: int = 3,
    retry_backoff: float = 2.0,
) -> dict:
    """Một lượt confirm + approve. LUÔN trả dict (không raise).

    Mỗi step (confirm, approve) được wrap bằng `_retry_call`:
        - Network/timeout error → retry tối đa `retry_attempts` lần.
        - Hết retry → trả failure dict với stage='*_network'.
        - PayUpiError (server reject) → trả failure dict với stage='stripe_confirm'.

    Caller (spam loop) đọc `attempt['ok']` + `attempt['stage']` để tiếp tục
    iteration tiếp theo, KHÔNG bao giờ crash do exception.
    """
    # ─── CONFIRM ───
    try:
        confirm_data = await _retry_call(
            lambda: _stripe_confirm_upi(
                sess,
                session_id=session_id,
                publishable_key=publishable_key,
                stripe_js_id=stripe_js_id,
                init_data=init_data,
                elements_data=elements_data,
                profile=profile,
                vpa=vpa,
                email=email,
                log=log,
                token_config=token_config,
                proxies=policy.dict_for(5),
            ),
            max_attempts=retry_attempts,
            backoff=retry_backoff,
            label="stripe_confirm",
            log=log,
        )
    except PayUpiError as exc:
        return {
            "ok": False,
            "stage": "stripe_confirm",
            "error": str(exc),
            "result": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "stage": "stripe_confirm_network",
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            "result": None,
        }

    # ─── APPROVE ───
    try:
        approve_data = await _retry_call(
            lambda: _chatgpt_approve(
                sess, access_token=access_token, session_id=session_id, log=log,
                proxies=policy.dict_for(6),
            ),
            max_attempts=retry_attempts,
            backoff=retry_backoff,
            label="approve",
            log=log,
        )
    except Exception as exc:  # noqa: BLE001
        # Approve fail (network) — confirm đã thành công nhưng không xác nhận
        # được result. Coi như attempt fail, để spam loop chạy tiếp.
        return {
            "ok": False,
            "stage": "approve_network",
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            "result": None,
            "confirm_keys": list(confirm_data)[:20] if isinstance(confirm_data, dict) else [],
        }
    result = approve_data.get("result") if isinstance(approve_data, dict) else None
    return {
        "ok": result == "approved",
        "stage": "approve",
        "result": result,
        "approve": approve_data,
        "confirm_keys": list(confirm_data)[:20],
    }


async def run_pay_upi(
    *,
    email: str,
    password: str,
    secret: str | None,
    vpa: str = "",
    proxy: str | None = None,
    log,
    sub_count: int = 1,
    sub_delay_min: float = 1.0,
    sub_delay_max: float = 3.0,
    sub_stop_on_approve: bool = True,
    sub_rotate_billing: bool = False,
    sub_rotate_stripe_session: int = 0,
    proxy_from_step: int = 3,
    retry_attempts: int = 3,
    retry_backoff: float = 2.0,
    confirm_mode: str = "pm_id",
    passive_captcha_enabled: bool = True,
    browser_approve_fallback: bool = True,
    verify_instructions: bool = True,
    local_mandate_enabled: bool = True,
    qr_out: str | Path | None = None,
) -> dict:
    """UPI payment & QR protocol flow (supports QR mode vpa='' and VPA collect)."""
    import random as _random
    from curl_cffi.requests import AsyncSession
    import stripe_token as _st
    from upi_browser_assist import (
        browser_approve_checkout_fallback,
        resolve_stripe_passive_verification,
    )
    from upi_protocol import (
        UpiAttemptIdentity,
        bootstrap_checkout_attestation,
        build_return_url,
        confirm_stripe_payment_page,
        create_stripe_upi_payment_method,
        extract_custom_upi_cpmt_id,
        extract_due_amount,
        extract_intent_secrets,
        poll_stripe_upi_artifacts,
        register_stripe_telemetry,
        resolve_and_verify_instructions,
        run_cpmt_rail,
        run_oaics_rail,
        submit_checkout_billing_snapshot,
        update_stripe_tax_region,
    )

    policy = _ProxyPolicy(proxy, from_step=proxy_from_step)
    log(f"\n{_bold(_cyan('▸ PROXY POLICY'))}  {policy.summary()}")

    # Section 1: Login
    proxy_tag1 = "via proxy" if policy.url_for(1) else "DIRECT"
    log(f"\n{_bold(_cyan('▸ STEP 1'))}  Login pure-HTTP {_dim('(' + proxy_tag1 + ')')}")
    session_data = await get_session_pure_request(
        email=email, password=password, secret=secret, proxy=policy.url_for(1), log=log,
    )
    access_token = session_data.get("accessToken")
    if not isinstance(access_token, str) or not access_token:
        raise PayUpiError("login response missing accessToken")
    user_email = (session_data.get("user") or {}).get("email") or email
    log(f"        {_green('✓')} user={user_email}  access_token={_short(access_token, 16, 8)}")

    identity = UpiAttemptIdentity.from_login_session(session_data)
    profile = random_india_profile()
    log(
        f"        {_dim('billing IN auto-gen:')} "
        f"{_bold(profile['name'])} | {profile['city']}, {profile['state']} ({profile['postal_code']}) | {profile['phone']}"
    )

    def _maybe_save_qr(upi_uri_val: str | None, qr_img_url: str | None, sess_ref: Any) -> str | None:
        if not qr_out or not upi_uri_val:
            return None
        try:
            import qrcode  # type: ignore[import-untyped]

            out_p = Path(qr_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            qrcode.make(upi_uri_val).save(out_p)
            return str(out_p)
        except Exception:
            return None

    async with AsyncSession(impersonate=_IMPERSONATE) as sess:
        try:
            sess.cookies.set("oai-did", identity.device_id, domain=".chatgpt.com", path="/")
            sess.cookies.set("oai-did", identity.device_id, domain=".openai.com", path="/")
            for ck in identity.session_cookies:
                ck_n = str(ck.get("name") or "").strip()
                ck_v = str(ck.get("value") or "").strip()
                if ck_n and ck_v:
                    sess.cookies.set(ck_n, ck_v, domain=".chatgpt.com", path="/")
        except Exception:
            pass

        log(f"\n{_bold(_cyan('▸ STEP 2-4'))}  Setup checkout session")
        step2_url = policy.url_for(2)
        step2_dict = policy.dict_for(2)
        try:
            chatgpt = await _create_chatgpt_checkout(
                sess,
                access_token=access_token,
                log=log,
                proxies=step2_dict,
                identity=identity,
                proxy_url=step2_url,
            )
        except PayUpiError as exc:
            exc_l = str(exc).lower()
            if "billing country must match" in exc_l and proxy and not step2_url:
                log(f"        {_yellow('↻')} HTTP 400 Billing country must match request country (DIRECT) → chuyển Step 2 qua proxy IN...")
                step2_url = proxy
                step2_dict = {"http": proxy, "https": proxy}
                chatgpt = await _create_chatgpt_checkout(
                    sess,
                    access_token=access_token,
                    log=log,
                    proxies=step2_dict,
                    identity=identity,
                    proxy_url=step2_url,
                )
            elif any(m in exc_l for m in ("http 401", "token_revoked", "token_expired", "invalidated oauth token")):
                log(f"        {_yellow('↻')} HTTP 401 token_revoked → xoá session_cache & login mới...")
                try:
                    from session_provider import get_session_store
                    get_session_store().delete(email)
                except Exception:
                    pass
                session_data = await get_session_pure_request(
                    email=email, password=password, secret=secret, proxy=policy.url_for(1), log=log,
                )
                access_token = session_data.get("accessToken") or ""
                identity = UpiAttemptIdentity.from_login_session(session_data)
                chatgpt = await _create_chatgpt_checkout(
                    sess,
                    access_token=access_token,
                    log=log,
                    proxies=step2_dict,
                    identity=identity,
                    proxy_url=step2_url,
                )
            else:
                raise
        session_id = str(chatgpt["checkout_session_id"])
        processor_entity = str(chatgpt.get("processor_entity") or "openai_ie").strip() or "openai_ie"
        publishable_key = str(chatgpt["publishable_key"])
        cs_sec_raw = str(chatgpt.get("client_secret") or "")
        if "_secret_" in cs_sec_raw:
            identity.checkout_client_secret_fragment = cs_sec_raw.split("_secret_", 1)[1].strip()
        stripe_js_id = identity.stripe_js_id
        intent_secrets: dict[str, str] = {}
        extract_intent_secrets(chatgpt, intent_secrets)

        # Rail A: Custom Payment Method (cpmt_*)
        cpmt_id = extract_custom_upi_cpmt_id(chatgpt)
        if cpmt_id:
            log(f"        {_cyan('●')} CPMT rail detected: {cpmt_id}")
            cpmt_res = await run_cpmt_rail(
                sess,
                access_token=access_token,
                identity=identity,
                cs_id=session_id,
                cpm_id=cpmt_id,
                processor_entity=processor_entity,
                proxy_url=policy.url_for(5),
                proxies=policy.dict_for(5),
            )
            if not cpmt_res.get("ok"):
                raise PayUpiError(str(cpmt_res.get("error") or "cpmt rail failed"))
            verified = await resolve_and_verify_instructions(
                sess,
                artifacts=cpmt_res.get("artifacts") or {},
                proxies=policy.dict_for(5),
                verify_enabled=verify_instructions,
            )
            qr_saved = _maybe_save_qr(verified.get("upi_uri"), verified.get("qr_image_url"), sess)
            return {
                "ok": bool(verified.get("verdict_ok", True)),
                "rail": "cpmt",
                "result": "approved",
                "checkout_session_id": session_id,
                "processor_entity": processor_entity,
                "payment_link": verified.get("hosted_instructions_url") or verified.get("redirect_url"),
                "upi_uri": verified.get("upi_uri"),
                "qr_image_url": verified.get("qr_image_url"),
                "qr_expires_at": verified.get("expires_at"),
                "qr_path": qr_saved,
                "verdict_code": verified.get("verdict_code"),
                "verdict_label": verified.get("verdict_label"),
                "profile": profile,
                "sub_count": 1,
                "counts": {"approved": 1, "blocked": 0, "error": 0, "other": 0},
                "approved_at": 1,
                "history": [],
            }

        # Rail B: OAICS deferred-intent (oaics_*)
        if session_id.startswith("oaics_") or str(chatgpt.get("checkout_ui_mode") or "").lower() == "oaics":
            log(f"        {_cyan('●')} OAICS rail detected: {session_id}")
            oaics_res = await run_oaics_rail(
                sess,
                access_token=access_token,
                identity=identity,
                oaics_id=session_id,
                publishable_key=publishable_key,
                processor_entity=processor_entity,
                checkout_data=chatgpt,
                profile=profile,
                email=email,
                proxy_url=policy.url_for(5),
                proxies=policy.dict_for(5),
            )
            if not oaics_res.get("ok"):
                raise PayUpiError(str(oaics_res.get("error") or "oaics rail failed"))
            verified = await resolve_and_verify_instructions(
                sess,
                artifacts=oaics_res.get("artifacts") or {},
                proxies=policy.dict_for(5),
                verify_enabled=verify_instructions,
            )
            qr_saved = _maybe_save_qr(verified.get("upi_uri"), verified.get("qr_image_url"), sess)
            return {
                "ok": bool(verified.get("verdict_ok", True)),
                "rail": "oaics",
                "result": "approved",
                "checkout_session_id": session_id,
                "processor_entity": processor_entity,
                "payment_link": verified.get("hosted_instructions_url") or verified.get("redirect_url"),
                "upi_uri": verified.get("upi_uri"),
                "qr_image_url": verified.get("qr_image_url"),
                "qr_expires_at": verified.get("expires_at"),
                "qr_path": qr_saved,
                "verdict_code": verified.get("verdict_code"),
                "verdict_label": verified.get("verdict_label"),
                "profile": profile,
                "sub_count": 1,
                "counts": {"approved": 1, "blocked": 0, "error": 0, "other": 0},
                "approved_at": 1,
                "history": [],
            }

        # Rail C: Standard Stripe Payment Pages (cs_*)
        await asyncio.gather(
            bootstrap_checkout_attestation(
                sess,
                access_token=access_token,
                identity=identity,
                processor_entity=processor_entity,
                cs_id=session_id,
                proxies=policy.dict_for(2),
            ),
            register_stripe_telemetry(sess, identity, proxies=policy.dict_for(3)),
            return_exceptions=True,
        )

        init_data = await _stripe_init(
            sess, session_id=session_id, publishable_key=publishable_key,
            stripe_js_id=stripe_js_id, log=log, proxies=policy.dict_for(3),
        )
        extract_intent_secrets(init_data, intent_secrets)
        identity.initial_checkout_config_id = str(init_data.get("config_id") or "")
        amount = extract_due_amount(init_data)
        return_url = build_return_url(session_id, processor_entity, init_data, identity)

        passive_tokens: dict[str, str] = {}
        if passive_captcha_enabled:
            passive_tokens = await resolve_stripe_passive_verification(
                init_data, proxy=policy.url_for(5), log=log,
            )

        elements_data = await _stripe_elements_session(
            sess, session_id=session_id, publishable_key=publishable_key,
            stripe_js_id=stripe_js_id, log=log, proxies=policy.dict_for(4),
        )
        extract_intent_secrets(elements_data, intent_secrets)

        tax_data = await update_stripe_tax_region(
            sess,
            cs_id=session_id,
            publishable_key=publishable_key,
            identity=identity,
            elements_session_id=str(elements_data.get("session_id") or ""),
            elements_config_id=str(elements_data.get("config_id") or ""),
            checkout_config_id=str(init_data.get("config_id") or ""),
            profile=profile,
            proxies=policy.dict_for(4),
        )
        if isinstance(tax_data, dict):
            extract_intent_secrets(tax_data, intent_secrets)
            if tax_data.get("init_checksum"):
                init_data["init_checksum"] = tax_data["init_checksum"]
            if tax_data.get("config_id"):
                init_data["config_id"] = tax_data["config_id"]
        await submit_checkout_billing_snapshot(
            sess,
            access_token=access_token,
            identity=identity,
            processor_entity=processor_entity,
            cs_id=session_id,
            profile=profile,
            proxies=policy.dict_for(2),
        )

        # Section 5a: Token config
        proxy_tag5 = "via proxy" if policy.dict_for(5) else "DIRECT"
        log(f"\n{_bold(_cyan('▸ STEP 5a'))}  Stripe token config (auto-fetch + extract) {_dim('(' + proxy_tag5 + ')')}")
        from pathlib import Path as _Path
        fallback_dirs = [
            _Path("runtime/cache/stripe_bundles_default"),
            _Path("/tmp/stripe_har_dump"),
        ]
        fallback_dir = next(
            (
                d for d in fallback_dirs
                if d.is_dir() and any(d.glob("*custom*checkout*.js"))
            ),
            None,
        )
        try:
            token_config = await _st.extract_config_live(
                sess, log=log, use_cache=True, fallback_dir=fallback_dir,
                proxies=None,
            )
            log(
                f"        {_green('✓')} shift={token_config.shift}  "
                f"rv={_short(token_config.rv, 8, 4)}  sv={_short(token_config.sv, 8, 4)}"
            )
        except _st.StripeTokenExtractError as exc:
            log(f"        {_red('✗')} extract config FAIL: {exc}")
            token_config = None

        # Section 5b: Create explicit PM + Confirm Payment Page
        active_pm_id = ""
        clean_vpa = (vpa or "").strip() or None
        if confirm_mode == "pm_id":
            try:
                active_pm_id = await create_stripe_upi_payment_method(
                    sess,
                    cs_id=session_id,
                    publishable_key=publishable_key,
                    identity=identity,
                    profile=profile,
                    email=email,
                    vpa=clean_vpa,
                    proxies=policy.dict_for(5),
                )
                log(f"  {_blue('[5b/6]')} POST /v1/payment_methods  {_green('✓')} pm={_short(active_pm_id, 14, 6)}")
            except Exception as exc:
                log(f"  {_yellow('⚠')} payment_methods fallback inline: {exc}")
                active_pm_id = ""

        confirm_res = await confirm_stripe_payment_page(
            sess,
            cs_id=session_id,
            publishable_key=publishable_key,
            processor_entity=processor_entity,
            identity=identity,
            init_data=init_data,
            elements_data=elements_data,
            profile=profile,
            email=email,
            amount=amount,
            pm_id=active_pm_id,
            vpa=clean_vpa,
            token_config=token_config,
            passive_verification=passive_tokens or None,
            proxies=policy.dict_for(5),
        )
        if not confirm_res.get("ok") and active_pm_id:
            confirm_res = await confirm_stripe_payment_page(
                sess,
                cs_id=session_id,
                publishable_key=publishable_key,
                processor_entity=processor_entity,
                identity=identity,
                init_data=init_data,
                elements_data=elements_data,
                profile=profile,
                email=email,
                amount=amount,
                pm_id="",
                vpa=clean_vpa,
                token_config=token_config,
                passive_verification=passive_tokens or None,
                proxies=policy.dict_for(5),
            )
        if not confirm_res.get("ok"):
            return {
                "ok": False,
                "rail": "cs",
                "stage": "stripe_confirm",
                "error": json.dumps(confirm_res.get("error"))[:300],
                "result": None,
                "checkout_session_id": session_id,
                "processor_entity": processor_entity,
                "profile": profile,
                "sub_count": sub_count,
                "counts": {"approved": 0, "blocked": 0, "error": 1, "other": 0},
                "approved_at": None,
                "history": [confirm_res],
            }
        if isinstance(confirm_res.get("data"), dict):
            extract_intent_secrets(confirm_res["data"], intent_secrets)
        return_url = str(confirm_res.get("return_url") or return_url)
        log(f"  {_blue('[5/6]')} POST /v1/payment_pages/{{cs}}/confirm  {_green('✓')} variant={confirm_res.get('variant')}")

        # Section 6: Approve loop (confirm ran once; only approve retries!)
        history: list[dict] = []
        approved_at: int | None = None
        counts = {"approved": 0, "blocked": 0, "error": 0, "other": 0}
        browser_fb_tried = False

        for i in range(1, sub_count + 1):
            if sub_rotate_billing and i > 1:
                profile = random_india_profile()
            if sub_rotate_stripe_session and i > 1 and (i - 1) % sub_rotate_stripe_session == 0:
                log(f"\n  {_yellow('↻')} re-init Stripe (every {sub_rotate_stripe_session})")
                stripe_js_id = _uuid4()
                identity.stripe_js_id = stripe_js_id
                init_data = await _stripe_init(
                    sess, session_id=session_id, publishable_key=publishable_key,
                    stripe_js_id=stripe_js_id, log=log, proxies=policy.dict_for(3),
                )
                elements_data = await _stripe_elements_session(
                    sess, session_id=session_id, publishable_key=publishable_key,
                    stripe_js_id=stripe_js_id, log=log, proxies=policy.dict_for(4),
                )

            t0 = time.monotonic()
            try:
                approve_data = await _retry_call(
                    lambda: _chatgpt_approve(
                        sess,
                        access_token=access_token,
                        session_id=session_id,
                        log=log,
                        proxies=policy.dict_for(6),
                        processor_entity=processor_entity,
                        identity=identity,
                        proxy_url=policy.url_for(6),
                    ),
                    max_attempts=retry_attempts,
                    backoff=retry_backoff,
                    label="approve",
                    log=log,
                )
                result = approve_data.get("result") if isinstance(approve_data, dict) else None
                status_code = approve_data.get("_status", 200) if isinstance(approve_data, dict) else 200
                if isinstance(approve_data, dict):
                    extract_intent_secrets(approve_data, intent_secrets)
                attempt: dict[str, Any] = {
                    "ok": result == "approved",
                    "stage": "approve",
                    "result": result,
                    "http_status": status_code,
                    "approve": approve_data,
                }
            except Exception as exc:  # noqa: BLE001
                result = None
                attempt = {
                    "ok": False,
                    "stage": "approve_network",
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    "result": None,
                }

            if (
                not attempt.get("ok")
                and browser_approve_fallback
                and not browser_fb_tried
                and (result == "blocked" or attempt.get("http_status") in (403, 429))
            ):
                browser_fb_tried = True
                log(f"        {_cyan('↻')} browser fallback on /checkout/{processor_entity}/{_short(session_id, 12, 4)}…")
                bf_res = await browser_approve_checkout_fallback(
                    access_token=access_token,
                    session_cookies=identity.session_cookies,
                    device_id=identity.device_id,
                    proxy=policy.url_for(6),
                    processor_entity=processor_entity,
                    cs_id=session_id,
                )
                if bf_res.get("attestation") and not identity.attestation:
                    identity.attestation = str(bf_res["attestation"])
                if bf_res.get("ok"):
                    result = "approved"
                    attempt = {
                        "ok": True,
                        "stage": "approve_browser_fallback",
                        "result": "approved",
                        "approve": bf_res.get("data"),
                    }

            elapsed = time.monotonic() - t0
            attempt["sub_index"] = i
            attempt["elapsed_seconds"] = round(elapsed, 2)
            attempt["billing_name"] = profile["name"]
            history.append(attempt)

            if attempt.get("stage") == "approve_network":
                counts["error"] += 1
            elif result == "approved":
                counts["approved"] += 1
                if approved_at is None:
                    approved_at = i
            elif result == "blocked":
                counts["blocked"] += 1
            else:
                counts["other"] += 1

            if result == "approved" and sub_stop_on_approve:
                break
            if i < sub_count:
                await asyncio.sleep(_random.uniform(sub_delay_min, sub_delay_max))

        ok = counts["approved"] > 0
        verified_out: dict[str, Any] = {}
        qr_saved_path: str | None = None
        if ok:
            log(f"\n{_bold(_cyan('▸ STEP 7-8'))}  Poll Stripe UPI artifacts & Mandate Verification")

            async def _swap_cli_pm() -> str:
                new_pm = await create_stripe_upi_payment_method(
                    sess,
                    cs_id=session_id,
                    publishable_key=publishable_key,
                    identity=identity,
                    profile=profile,
                    email=email,
                    vpa=clean_vpa,
                    proxies=policy.dict_for(5),
                )
                await confirm_stripe_payment_page(
                    sess,
                    cs_id=session_id,
                    publishable_key=publishable_key,
                    processor_entity=processor_entity,
                    identity=identity,
                    init_data=init_data,
                    elements_data=elements_data,
                    profile=profile,
                    email=email,
                    amount=amount,
                    pm_id=new_pm,
                    vpa=clean_vpa,
                    token_config=token_config,
                    passive_verification=passive_tokens or None,
                    proxies=policy.dict_for(5),
                )
                return new_pm

            poll_res = await poll_stripe_upi_artifacts(
                sess,
                cs_id=session_id,
                publishable_key=publishable_key,
                identity=identity,
                elements_session_id=str(elements_data.get("session_id") or ""),
                intent_secrets=intent_secrets,
                current_pm_id=active_pm_id,
                return_url=return_url,
                amount=amount,
                enable_local_mandate=local_mandate_enabled,
                on_generic_decline_swap_pm=_swap_cli_pm if active_pm_id else None,
                timeout_seconds=45.0,
                poll_interval=1.5,
                proxies=policy.dict_for(5),
                log=log,
            )
            if poll_res.get("ok"):
                verified_out = await resolve_and_verify_instructions(
                    sess,
                    artifacts=poll_res.get("artifacts") or {},
                    proxies=policy.dict_for(5),
                    verify_enabled=verify_instructions,
                )
                qr_saved_path = _maybe_save_qr(
                    verified_out.get("upi_uri"), verified_out.get("qr_image_url"), sess
                )
                if verify_instructions and not verified_out.get("verdict_ok", True):
                    ok = False
                log(
                    f"        {_green('✓') if ok else _red('✗')} "
                    f"verdict={verified_out.get('verdict_code')} ({verified_out.get('verdict_label')})  "
                    f"link={_short_url(str(verified_out.get('hosted_instructions_url') or '-'))}"
                )
            elif not clean_vpa:
                # In QR mode, missing QR/instructions after approve means incomplete
                ok = False
                log(f"        {_red('✗')} {poll_res.get('error')}")

        return {
            "ok": ok,
            "rail": "cs",
            "stage": "spam_summary" if sub_count > 1 else "approve",
            "result": "approved" if counts["approved"] > 0 else (history[-1].get("result") if history else None),
            "checkout_session_id": session_id,
            "processor_entity": processor_entity,
            "pm_id": active_pm_id or None,
            "payment_link": verified_out.get("hosted_instructions_url") or verified_out.get("redirect_url"),
            "upi_uri": verified_out.get("upi_uri"),
            "qr_image_url": verified_out.get("qr_image_url"),
            "qr_expires_at": verified_out.get("expires_at"),
            "qr_path": qr_saved_path,
            "verdict_code": verified_out.get("verdict_code"),
            "verdict_label": verified_out.get("verdict_label"),
            "profile": profile,
            "sub_count": sub_count,
            "counts": counts,
            "approved_at": approved_at,
            "history": history,
            "token_config": (
                {
                    "shift": token_config.shift,
                    "rv_ts": token_config.rv_ts,
                    "rv": token_config.rv[:24] + "…",
                    "sv": token_config.sv[:24] + "…",
                    "bundle_hash": token_config.bundle_hash[:16] + "…",
                }
                if token_config else None
            ),
        }


# ─────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────


def _parse_combo(raw: str) -> tuple[str, str, str | None]:
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise SystemExit("combo phải là email|password[|totp_secret]")
    secret = parts[2] if len(parts) >= 3 and parts[2] else None
    return parts[0], parts[1], secret


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="pay_upi_http",
        description="Unified UPI payment & QR flow (INR AutoPay Mandate).",
    )
    p.add_argument("--combo", required=True, help="email|password[|totp_secret]")
    p.add_argument(
        "--vpa", default="",
        help="UPI VPA collect (vd 'name@oksbi'). Để trống (mặc định) = tạo UPI QR / payment link.",
    )
    p.add_argument("--qr-out", default=None, help="đường dẫn file PNG lưu mã QR (khi có upi:// URI)")
    p.add_argument("--proxy", default=None, help="proxy URL (khuyến nghị IN residential sticky)")
    p.add_argument(
        "--proxy-from-step", type=int, default=3, choices=tuple(range(1, 7)),
        metavar="N",
        help="Step bắt đầu áp proxy (1-6, default 3).",
    )
    p.add_argument(
        "--confirm-mode", choices=("pm_id", "inline"), default="pm_id",
        help="Chế độ confirm Stripe: pm_id (tạo /v1/payment_methods trước, mặc định) hoặc inline.",
    )
    p.add_argument("--no-verify", dest="verify_instructions", action="store_false", help="Tắt verify <meta id=payload>")
    p.add_argument("--no-mandate-rescue", dest="local_mandate_enabled", action="store_false", help="Tắt SetupIntent AutoPay mandate rescue")
    p.add_argument("--no-passive-captcha", dest="passive_captcha_enabled", action="store_false", help="Tắt solver passive hCaptcha")
    p.add_argument("--no-browser-fallback", dest="browser_approve_fallback", action="store_false", help="Tắt Playwright same-session approve fallback")
    p.set_defaults(
        verify_instructions=True,
        local_mandate_enabled=True,
        passive_captcha_enabled=True,
        browser_approve_fallback=True,
    )
    p.add_argument("--retry-attempts", type=int, default=3, metavar="N")
    p.add_argument("--retry-backoff", type=float, default=2.0, metavar="SEC")
    p.add_argument("--output", default=None, help="ghi result JSON ra file")
    p.add_argument("--sub", type=int, default=1, metavar="N", help="số lần retry approve (default 1)")
    p.add_argument("--sub-delay-min", type=float, default=2.0)
    p.add_argument("--sub-delay-max", type=float, default=4.0)
    p.add_argument("--sub-no-stop-on-approve", dest="sub_stop_on_approve", action="store_false")
    p.set_defaults(sub_stop_on_approve=True)
    p.add_argument("--sub-rotate-billing", action="store_true")
    p.add_argument("--sub-rotate-stripe", type=int, default=0, metavar="N")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    email, password, secret = _parse_combo(args.combo)

    def log(msg: str) -> None:
        print(msg, flush=True)

    if args.sub < 1:
        print("--sub phải >= 1", file=sys.stderr, flush=True)
        return 2
    if args.sub_delay_min < 0 or args.sub_delay_max < args.sub_delay_min:
        print("--sub-delay-min/max không hợp lệ", file=sys.stderr, flush=True)
        return 2

    print("", flush=True)
    print(_bold(_cyan("═" * 70)), flush=True)
    print(_bold(_cyan("  pay_upi_http — Unified UPI Payment & QR")), flush=True)
    print(_bold(_cyan("═" * 70)), flush=True)
    print(f"  email     : {_bold(email)}", flush=True)
    print(f"  mode      : {('VPA ' + args.vpa) if args.vpa else 'QR / AutoPay Mandate'} ({args.confirm_mode})", flush=True)
    if args.proxy:
        print(
            f"  proxy     : {_green('yes')}  "
            f"{_dim('from step ' + str(args.proxy_from_step) + ' (' + _STEP_NAMES.get(args.proxy_from_step, '') + ')')}",
            flush=True,
        )
    else:
        print(f"  proxy     : {_red('no')}", flush=True)
    print(_bold(_cyan("═" * 70)), flush=True)

    try:
        result = asyncio.run(run_pay_upi(
            email=email, password=password, secret=secret,
            vpa=args.vpa, proxy=args.proxy, log=log,
            sub_count=args.sub,
            sub_delay_min=args.sub_delay_min,
            sub_delay_max=args.sub_delay_max,
            sub_stop_on_approve=args.sub_stop_on_approve,
            sub_rotate_billing=args.sub_rotate_billing,
            sub_rotate_stripe_session=args.sub_rotate_stripe,
            proxy_from_step=args.proxy_from_step,
            retry_attempts=args.retry_attempts,
            retry_backoff=args.retry_backoff,
            confirm_mode=args.confirm_mode,
            passive_captcha_enabled=args.passive_captcha_enabled,
            browser_approve_fallback=args.browser_approve_fallback,
            verify_instructions=args.verify_instructions,
            local_mandate_enabled=args.local_mandate_enabled,
            qr_out=args.qr_out,
        ))
    except Exception as exc:
        print(f"\n{_red(_bold('✗ FATAL'))}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1

    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n  {_green('●')} result → {args.output}", flush=True)

    # Summary
    print("", flush=True)
    print(_bold(_cyan("═" * 70)), flush=True)
    if result.get("sub_count", 1) > 1:
        c = result["counts"]
        ok_count = c["approved"]
        bad_count = c["blocked"] + c["error"] + c["other"]
        bar_w = 50
        ok_w = int(bar_w * ok_count / max(1, ok_count + bad_count))
        bar = _green("█" * ok_w) + _red("█" * (bar_w - ok_w))
        print(f"  {_bold('SPAM SUMMARY')}  total={result['sub_count']}", flush=True)
        print(f"  {bar}", flush=True)
        print(
            f"    {_green('✓ approved')} = {c['approved']:>3}    "
            f"{_red('✗ blocked')} = {c['blocked']:>3}    "
            f"{_red('⚠ error')} = {c['error']:>3}    "
            f"{_yellow('? other')} = {c['other']:>3}",
            flush=True,
        )
        if result.get("approved_at"):
            print(f"  {_green('●')} approved at attempt #{result['approved_at']}", flush=True)
    else:
        r = result.get("result")
        ok = result.get("ok")
        if ok:
            print(f"  {_green(_bold('✓ APPROVED'))}", flush=True)
        else:
            print(f"  {_red(_bold('✗ NOT APPROVED'))}  result={r}", flush=True)
        if result.get("stage") == "stripe_confirm" and result.get("error"):
            print(f"  {_dim('error:')} {result['error'][:200]}", flush=True)
    print(_bold(_cyan("═" * 70)), flush=True)

    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
