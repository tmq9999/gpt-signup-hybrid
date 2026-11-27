"""Unified UPI checkout protocol engine (INR / AutoPay Mandate / QR & Deep Link).

Provides single-source-of-truth protocol primitives shared by both:
  - ``web/upi_runner.py`` (Web UI batch/single UPI QR jobs)
  - ``pay_upi_http.py``   (CLI UPI payment & QR utility)

Key protocol guarantees:
  1. Sticky session identity per checkout attempt (oai-did, cookies, 42-char Stripe IDs,
     dynamic ``processor_entity`` defaulting to ``openai_ie`` for IN).
  2. In-process Sentinel token issuance via ``sentinel_quickjs.get_sentinel_tokens``
     (backed by ``sentinel_vm.dll``) for ``chatgpt_checkout`` and
     ``checkout_session_approval`` (preserving checkout SO token on approve).
  3. Support for all three OpenAI/Stripe rails: ``cpmt_*``, ``oaics_*``, and ``cs_*``.
  4. Explicit ``POST /v1/payment_methods`` (``type=upi`` without ``vpa`` for QR mode)
     + Indian ``tax_region`` sync + ``js_checksum``/``rv_timestamp`` + optional passive verification.
  5. Direct ``SetupIntent`` AutoPay mandate confirmation (``/v1/setup_intents/{id}/confirm``)
     when ``payment_pages/confirm`` drops ``payment_method_options``, plus fresh-PM swap on
     ``generic_decline``.
  6. Cached ``client_secret`` polling on ``setup_intents``/``payment_intents``, external redirect
     resolution, HTML hydration, and ``<meta id="payload">`` mandate verification.
"""
from __future__ import annotations

import asyncio
import base64
import html as html_lib
import json
import random
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

from upi_verify import (
    INCONCLUSIVE_VERDICTS,
    classify_instructions_payload,
    decode_instructions_html,
    is_instructions_url,
)
from user_agent_profile import (
    CURL_IMPERSONATE_PRIMARY,
    SEC_CH_UA,
    SEC_CH_UA_MOBILE,
    SEC_CH_UA_PLATFORM,
    WINDOWS_USER_AGENT,
)

STRIPE_VERSION = (
    "2025-03-31.basil; checkout_server_update_beta=v1; "
    "checkout_manual_approval_preview=v1"
)
STRIPE_VERSION_BASE = "2025-03-31.basil"
STRIPE_LOCAL_MANDATE_VERSIONS: tuple[str, ...] = (
    "2020-08-27",
    "2020-08-27; checkout_server_update_beta=v1; checkout_manual_approval_preview=v1",
    STRIPE_VERSION,
)
STRIPE_RUNTIME_VERSION = "e5ebd5e1e6"
DEFAULT_STRIPE_PK = (
    "pk_live_51HOrSwC6h1nxGoI3lTAgRjYVrz4dU3fVOabyCcKR3pbEJguCVAlqCxdxCUvoRh1XWwRac"
    "ViovU3kLKvpkjh7IqkW00iXQsjo3n"
)

CHATGPT_CHECKOUT_URL = "https://chatgpt.com/backend-api/payments/checkout"
CHATGPT_CHECKOUT_SNAPSHOT_URL = "https://chatgpt.com/backend-api/payments/checkout/snapshot"
CHATGPT_CHECKOUT_CONFIRM_URL = "https://chatgpt.com/backend-api/payments/checkout/confirm"
CHATGPT_CHECKOUT_APPROVE_URL = "https://chatgpt.com/backend-api/payments/checkout/approve"
CHATGPT_CPMT_START_URL = "https://chatgpt.com/backend-api/payments/checkout/custom_payment_method/start"
CHATGPT_SENTINEL_PING_URL = "https://chatgpt.com/backend-api/sentinel/ping"

STRIPE_FINGERPRINT_URL = "https://m.stripe.com/6"
STRIPE_INIT_URL_TPL = "https://api.stripe.com/v1/payment_pages/{cs_id}/init"
STRIPE_PAGE_URL_TPL = "https://api.stripe.com/v1/payment_pages/{cs_id}"
STRIPE_CONFIRM_URL_TPL = "https://api.stripe.com/v1/payment_pages/{cs_id}/confirm"
STRIPE_ELEMENTS_URL = "https://api.stripe.com/v1/elements/sessions"
STRIPE_PAYMENT_METHODS_URL = "https://api.stripe.com/v1/payment_methods"
STRIPE_CONFIRMATION_TOKENS_URL = "https://api.stripe.com/v1/confirmation_tokens"
STRIPE_INTENT_URL_TPL = "https://api.stripe.com/v1/{intent_path}/{intent_id}"

FLOW_CHECKOUT = "chatgpt_checkout"
FLOW_APPROVAL = "checkout_session_approval"

UPI_MANDATE_DEFAULT_AMOUNT_PAISE = 199900  # ₹1,999.00 ceiling in paise
UPI_MANDATE_DESCRIPTION = "OpenAI ChatGPT Plus Subscription"
UPI_MANDATE_END_DAYS = 365

_ATTESTATION_JSON_RE = re.compile(r'"webDeploymentAttestation"\s*:\s*"([^"]+)"')
_BUILD_HTML_RE = re.compile(r'<html[^>]*\bdata-build=["\']([^"\']+)["\']', re.IGNORECASE)
_SEQ_HTML_RE = re.compile(r'<html[^>]*\bdata-seq=["\'](\d+)["\']', re.IGNORECASE)


def stripe_browser_id() -> str:
    """42-char Stripe browser identifier (UUIDv4 + 6 hex chars)."""
    return f"{uuid.uuid4()}{secrets.token_hex(3)}"


def flatten_stripe_form(data: dict[str, Any]) -> list[tuple[str, str]]:
    """Flatten nested dict/list into Stripe application/x-www-form-urlencoded pairs."""
    out: list[tuple[str, str]] = []

    def _walk(prefix: str, value: Any) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                _walk(f"{prefix}[{k}]" if prefix else str(k), v)
        elif isinstance(value, (list, tuple)):
            for idx, v in enumerate(value):
                _walk(f"{prefix}[{idx}]", v)
        elif value is None:
            return
        elif isinstance(value, bool):
            out.append((prefix, "true" if value else "false"))
        else:
            out.append((prefix, str(value)))

    _walk("", data)
    return out


def _extract_jwt_account_id(access_token: str) -> str:
    """Extract chatgpt_account_id from OAuth JWT payload without external dependencies."""
    try:
        parts = (access_token or "").split(".")
        if len(parts) < 2:
            return ""
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload_b64))
        auth = data.get("https://api.openai.com/auth") if isinstance(data, dict) else None
        if isinstance(auth, dict):
            return str(auth.get("chatgpt_account_id") or "").strip()
    except Exception:
        pass
    return ""


@dataclass
class UpiAttemptIdentity:
    """Consistent account, browser, and Stripe identifiers for one checkout session."""

    device_id: str
    session_id: str
    cookie_header: str
    session_cookies: list[dict[str, Any]] = field(default_factory=list)
    stripe_js_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    guid: str = field(default_factory=stripe_browser_id)
    muid: str = field(default_factory=stripe_browser_id)
    sid: str = field(default_factory=stripe_browser_id)
    return_lid: str = field(default_factory=lambda: str(uuid.uuid4()))
    client_version: str = "prod-db390ebea64862bf1899c420a4c736e0cf639747"
    client_build: str = "7904904"
    attestation: str = ""
    checkout_sentinel_token: str = ""
    checkout_so_token: str = ""
    initial_checkout_config_id: str = ""
    checkout_client_secret_fragment: str = ""
    telemetry_started_at: float = field(default_factory=time.monotonic)
    telemetry_seq: int = 0
    telemetry_counter_b: int = field(default_factory=lambda: random.randint(30, 240))
    telemetry_counter_c: int = field(default_factory=lambda: random.randint(10, 90))

    def next_telemetry(self) -> str:
        """Build dynamic oai-telemetry header `[1,<elapsed>,<seq>,<b>,<c>,2,0,<total>]`."""
        self.telemetry_seq += 1
        elapsed = round(
            max(120.0, (time.monotonic() - self.telemetry_started_at) * 1000.0)
            + random.uniform(0.0, 40.0),
            4,
        )
        total = round(elapsed + random.uniform(0.0, 8.0), 1)
        return (
            f"[1,{elapsed},{min(self.telemetry_seq, 60)},"
            f"{self.telemetry_counter_b},{self.telemetry_counter_c},2,0,{total}]"
        )

    @classmethod
    def from_login_session(cls, session_data: dict[str, Any] | None) -> "UpiAttemptIdentity":
        raw_cookies: list[Any] = []
        if isinstance(session_data, dict):
            if isinstance(session_data.get("__cookies"), list):
                raw_cookies = session_data["__cookies"]
            elif isinstance(session_data.get("cookies"), list):
                raw_cookies = session_data["cookies"]
        pairs: dict[str, str] = {}
        did = ""
        clean_cookies: list[dict[str, Any]] = []
        for ck in raw_cookies:
            if not isinstance(ck, dict):
                continue
            name = str(ck.get("name") or "").strip()
            val = str(ck.get("value") or "").strip()
            if not name or not val:
                continue
            pairs[name] = val
            clean_cookies.append(dict(ck))
            if name.lower() == "oai-did":
                did = val
        if not did:
            did = str((session_data or {}).get("oai_did") or uuid.uuid4())
            pairs["oai-did"] = did
        cookie_str = "; ".join(f"{k}={v}" for k, v in pairs.items())
        return cls(
            device_id=did,
            session_id=str(uuid.uuid4()),
            cookie_header=cookie_str,
            session_cookies=clean_cookies,
        )

    def chatgpt_headers(
        self,
        access_token: str,
        *,
        referer: str = "https://chatgpt.com/",
        target_path: str = "",
        sentinel_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        hdrs: dict[str, str] = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "*/*",
            "Accept-Language": "en-IN,en;q=0.9",
            "Origin": "https://chatgpt.com",
            "Referer": referer,
            "User-Agent": WINDOWS_USER_AGENT,
            "sec-ch-ua": SEC_CH_UA,
            "sec-ch-ua-mobile": SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform": SEC_CH_UA_PLATFORM,
            "OAI-Language": "en-IN",
            "oai-device-id": self.device_id,
            "oai-session-id": self.session_id,
            "oai-client-version": self.client_version,
            "oai-client-build-number": self.client_build,
            "oai-telemetry": self.next_telemetry(),
            "x-openai-web-frontend": "core_web",
            "x-openai-codex-window-type": "not_applicable",
            "x-oai-is-pending-updates": '{"v":3,"updates":[]}',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        }
        account_id = _extract_jwt_account_id(access_token)
        if account_id:
            hdrs["Chatgpt-Account-Id"] = account_id
        if self.cookie_header:
            hdrs["Cookie"] = self.cookie_header
        if self.attestation:
            hdrs["oai-web-deployment-attestation"] = self.attestation
        if target_path:
            hdrs["x-openai-target-path"] = target_path
            hdrs["x-openai-target-route"] = target_path
        if sentinel_headers:
            hdrs.update(sentinel_headers)
        return hdrs

    def stripe_headers(self, *, form_post: bool = True) -> dict[str, str]:
        hdrs: dict[str, str] = {
            "Accept": "application/json",
            "Origin": "https://js.stripe.com",
            "Referer": "https://js.stripe.com/",
            "User-Agent": WINDOWS_USER_AGENT,
            "sec-ch-ua": SEC_CH_UA,
            "sec-ch-ua-mobile": SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform": SEC_CH_UA_PLATFORM,
            "Accept-Language": "en-IN,en;q=0.9",
        }
        if form_post:
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        return hdrs


def _mint_sentinel_sync(
    *,
    flow: str,
    device_id: str,
    proxy_url: str | None,
    cookie_header: str,
    page_url: str,
    impersonate: str,
) -> tuple[str | None, str | None]:
    """Mint (token, so_token) synchronously in a worker thread via sentinel_quickjs / sentinel_vm.dll."""
    from curl_cffi import requests as curl_requests
    from sentinel_quickjs import get_sentinel_tokens

    kwargs: dict[str, Any] = {"impersonate": impersonate or CURL_IMPERSONATE_PRIMARY}
    if proxy_url:
        from web.proxy_format import normalize_curl_proxy

        eff_proxy = normalize_curl_proxy(proxy_url) or proxy_url
        kwargs["proxies"] = {"http": eff_proxy, "https": eff_proxy}
    sess = curl_requests.Session(**kwargs)
    sess.trust_env = False
    try:
        sess.cookies.set("oai-did", device_id, domain=".openai.com", path="/")
        if cookie_header:
            for item in cookie_header.split(";"):
                k, sep, v = item.strip().partition("=")
                if sep and k and v:
                    sess.cookies.set(k.strip(), v.strip(), domain=".chatgpt.com", path="/")
        # Retry primary flow once if empty (never fall back to authorize_continue on checkout)
        for _ in range(2):
            tok, so_tok = get_sentinel_tokens(
                sess,
                device_id,
                flow=flow,
                include_so=True,
                page_url=page_url,
                impersonate=impersonate or CURL_IMPERSONATE_PRIMARY,
                timeout_ms=35000,
                log=lambda _m: None,
            )
            if tok:
                return tok, so_tok
        return None, None
    except Exception:
        return None, None
    finally:
        try:
            sess.close()
        except Exception:
            pass


async def mint_upi_sentinel_headers(
    identity: UpiAttemptIdentity,
    *,
    flow: str,
    proxy_url: str | None,
    page_url: str = "https://chatgpt.com/",
    impersonate: str = CURL_IMPERSONATE_PRIMARY,
    reuse_checkout_token: bool = True,
) -> dict[str, str]:
    """Mint OpenAI-Sentinel-Token (+ SO token) asynchronously without blocking the event loop."""
    if flow == FLOW_APPROVAL and reuse_checkout_token and identity.checkout_sentinel_token:
        headers: dict[str, str] = {"OpenAI-Sentinel-Token": identity.checkout_sentinel_token}
        if identity.checkout_so_token:
            headers["OpenAI-Sentinel-SO-Token"] = identity.checkout_so_token
        # Consume once so any subsequent retry mints a fresh approval token
        identity.checkout_sentinel_token = ""
        return headers

    tok, so_tok = await asyncio.to_thread(
        _mint_sentinel_sync,
        flow=flow,
        device_id=identity.device_id,
        proxy_url=proxy_url,
        cookie_header=identity.cookie_header,
        page_url=page_url,
        impersonate=impersonate,
    )
    headers = {}
    if tok:
        headers["OpenAI-Sentinel-Token"] = tok
        if flow == FLOW_CHECKOUT:
            identity.checkout_sentinel_token = tok
            if so_tok:
                identity.checkout_so_token = so_tok
    # Approval gate reads the checkout-phase SO token when present (HAR #228)
    effective_so = identity.checkout_so_token if (flow == FLOW_APPROVAL and identity.checkout_so_token) else so_tok
    if effective_so:
        headers["OpenAI-Sentinel-SO-Token"] = effective_so
    return headers


async def bootstrap_checkout_attestation(
    sess: Any,
    *,
    access_token: str,
    identity: UpiAttemptIdentity,
    processor_entity: str,
    cs_id: str,
    proxies: dict[str, str] | None,
) -> None:
    """Best-effort fetch of checkout HTML to capture live deployment attestation & build IDs."""
    url = f"https://chatgpt.com/checkout/{processor_entity}/{cs_id}"
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Authorization": f"Bearer {access_token}",
        "Accept-Language": "en-IN,en;q=0.9",
        "Referer": "https://chatgpt.com/",
        "User-Agent": WINDOWS_USER_AGENT,
        "sec-ch-ua": SEC_CH_UA,
        "sec-ch-ua-mobile": SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": SEC_CH_UA_PLATFORM,
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "same-origin",
        "sec-fetch-user": "?1",
        "Upgrade-Insecure-Requests": "1",
    }
    if identity.cookie_header:
        headers["Cookie"] = identity.cookie_header
    try:
        resp = await sess.get(url, headers=headers, timeout=20, proxies=proxies)
        if getattr(resp, "status_code", 0) != 200:
            return
        text = html_lib.unescape(str(getattr(resp, "text", "") or ""))
        m_att = _ATTESTATION_JSON_RE.search(text)
        if m_att and m_att.group(1).strip():
            identity.attestation = m_att.group(1).strip()
        m_build = _BUILD_HTML_RE.search(text)
        if m_build and m_build.group(1).strip():
            b_val = m_build.group(1).strip()
            identity.client_version = b_val if b_val.startswith("prod-") else f"prod-{b_val}"
        m_seq = _SEQ_HTML_RE.search(text)
        if m_seq and m_seq.group(1).strip():
            identity.client_build = m_seq.group(1).strip()
    except Exception:
        return


async def register_stripe_telemetry(
    sess: Any,
    identity: UpiAttemptIdentity,
    *,
    proxies: dict[str, str] | None,
) -> None:
    """Best-effort Stripe.js lifecycle registration to m.stripe.com/6."""
    analytics = json.dumps(
        {
            "ua": WINDOWS_USER_AGENT,
            "locale": "en-IN",
            "timezone": "Asia/Kolkata",
            "platform": SEC_CH_UA_PLATFORM,
            "accept_language": "en-IN,en;q=0.9",
        },
        separators=(",", ":"),
    )
    for tag in ("stripejs-init-started", "stripejs-init-complete"):
        try:
            await sess.post(
                STRIPE_FINGERPRINT_URL,
                headers=identity.stripe_headers(form_post=True),
                data=[
                    ("v2", "1"),
                    ("id", identity.stripe_js_id),
                    ("tag", tag),
                    ("src", "js"),
                    ("a", analytics),
                ],
                timeout=12,
                proxies=proxies,
            )
        except Exception:
            break


def extract_payment_method_types(payload: Any) -> list[str]:
    """Collect offered payment method types across Stripe/OpenAI checkout payloads."""
    methods: list[str] = []
    target_keys = {
        "payment_method_types",
        "ordered_payment_method_types",
        "payment_method_specs",
        "custom_payment_methods",
    }

    def _push(val: Any) -> None:
        if isinstance(val, str):
            m = val.strip().lower()
            if m and m not in methods:
                methods.append(m)
        elif isinstance(val, list):
            for item in val:
                _push(item)
        elif isinstance(val, dict):
            _push(val.get("type") or val.get("id"))

    def _visit(val: Any, depth: int = 0) -> None:
        if depth > 7:
            return
        if isinstance(val, dict):
            for k, item in val.items():
                if str(k) in target_keys:
                    _push(item)
                _visit(item, depth + 1)
        elif isinstance(val, list):
            for item in val[:150]:
                _visit(item, depth + 1)

    _visit(payload)
    return methods


def extract_custom_upi_cpmt_id(checkout_payload: Any) -> str:
    """Return ``cpmt_*`` custom payment method ID if Checkout advertises a UPI custom rail."""
    if not isinstance(checkout_payload, dict):
        return ""
    cpms = checkout_payload.get("custom_payment_methods")
    if not isinstance(cpms, list):
        return ""
    for item in cpms:
        if isinstance(item, str) and item.startswith("cpmt_"):
            return item
        if isinstance(item, dict):
            cid = str(item.get("id") or item.get("type") or "").strip()
            label = json.dumps(item, ensure_ascii=False).lower()
            if cid.startswith("cpmt_") and ("upi" in label or len(cpms) == 1):
                return cid
    return ""


def extract_due_amount(payload: Any) -> int:
    """Extract minor-unit amount due from Stripe init / elements / page payload."""
    if not isinstance(payload, dict):
        return 0
    total_summary = payload.get("total_summary")
    if isinstance(total_summary, dict):
        for k in ("due", "total"):
            val = total_summary.get(k)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
    invoice = payload.get("invoice")
    if isinstance(invoice, dict):
        for k in ("amount_due", "total"):
            val = invoice.get(k)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
    eo = payload.get("elements_options")
    if isinstance(eo, dict) and isinstance(eo.get("amount"), int):
        return eo["amount"]
    line_items = payload.get("line_items")
    if isinstance(line_items, list):
        acc = 0
        seen = False
        for item in line_items:
            if isinstance(item, dict) and isinstance(item.get("amount"), int):
                acc += item["amount"]
                seen = True
        if seen:
            return acc
    val = payload.get("amount_total")
    return val if isinstance(val, int) and not isinstance(val, bool) else 0


def build_return_url(
    cs_id: str,
    processor_entity: str,
    init_data: dict[str, Any],
    identity: UpiAttemptIdentity,
) -> str:
    verify_url = (
        f"https://chatgpt.com/checkout/verify?"
        f"stripe_session_id={cs_id}&processor_entity={processor_entity}&plan_type=plus"
    )
    fallback = (
        f"https://checkout.stripe.com/c/pay/{cs_id}"
        f"?returned_from_redirect=true&ui_mode=custom&return_url={quote(verify_url, safe='')}"
    )
    hosted = str(
        init_data.get("stripe_hosted_url")
        or init_data.get("hosted_checkout_url")
        or fallback
    )
    if hosted.startswith("https://checkout.stripe.com"):
        hosted = "https://pay.openai.com" + hosted[len("https://checkout.stripe.com"):]
    parsed = urlsplit(hosted)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update(
        {
            "redirect_pm_type": "upi",
            "lid": identity.return_lid,
            "ui_mode": "custom",
        }
    )
    fragment = parsed.fragment or identity.checkout_client_secret_fragment
    return urlunsplit(
        (
            parsed.scheme or "https",
            parsed.netloc or "pay.openai.com",
            parsed.path,
            urlencode(query),
            fragment,
        )
    )


async def submit_checkout_billing_snapshot(
    sess: Any,
    *,
    access_token: str,
    identity: UpiAttemptIdentity,
    processor_entity: str,
    cs_id: str,
    profile: dict[str, Any],
    proxies: dict[str, str] | None,
) -> bool:
    """Best-effort POST /backend-api/payments/checkout/snapshot with Indian billing address."""
    referer = f"https://chatgpt.com/checkout/{processor_entity}/{cs_id}"
    body = {
        "snapshot": {
            "billing_address": {
                "name": profile["name"],
                "address": {
                    "country": "IN",
                    "line1": profile["address_line1"],
                    "city": profile["city"],
                    "postal_code": profile["postal_code"],
                    "state": profile["state"],
                },
            }
        }
    }
    try:
        resp = await sess.post(
            CHATGPT_CHECKOUT_SNAPSHOT_URL,
            headers=identity.chatgpt_headers(
                access_token,
                referer=referer,
                target_path="/backend-api/payments/checkout/snapshot",
            ),
            json=body,
            timeout=20,
            proxies=proxies,
        )
        return int(getattr(resp, "status_code", 0) or 0) in (200, 204)
    except Exception:
        return False


async def update_stripe_tax_region(
    sess: Any,
    *,
    cs_id: str,
    publishable_key: str,
    identity: UpiAttemptIdentity,
    elements_session_id: str,
    elements_config_id: str,
    checkout_config_id: str,
    profile: dict[str, Any],
    proxies: dict[str, str] | None,
) -> dict[str, Any] | None:
    """Submit Indian billing address to POST /v1/payment_pages/{cs_id} so Stripe locks INR tax."""
    payload: dict[str, Any] = {
        "key": publishable_key,
        "_stripe_version": STRIPE_VERSION,
        "tax_region": {
            "country": "IN",
            "line1": profile["address_line1"],
            "city": profile["city"],
            "postal_code": profile["postal_code"],
            "state": profile["state"],
        },
    }
    if elements_session_id and elements_config_id:
        payload["elements_session_client"] = {
            "client_betas": [
                "custom_checkout_server_updates_1",
                "custom_checkout_manual_approval_1",
            ],
            "elements_init_source": "custom_checkout",
            "referrer_host": "chatgpt.com",
            "session_id": elements_session_id,
            "stripe_js_id": identity.stripe_js_id,
            "locale": "en",
            "is_aggregation_expected": "false",
        }
        payload["elements_options_client"] = {
            "saved_payment_method": {"enable_save": "auto", "enable_redisplay": "auto"},
        }
        payload["client_attribution_metadata"] = {
            "client_session_id": identity.stripe_js_id,
            "checkout_session_id": cs_id,
            "checkout_config_id": checkout_config_id,
            "elements_session_id": elements_session_id,
            "elements_session_config_id": elements_config_id,
            "merchant_integration_source": "elements",
            "merchant_integration_subtype": "payment-element",
            "merchant_integration_version": "2021",
            "payment_intent_creation_flow": "deferred",
            "payment_method_selection_flow": "merchant_specified",
            "merchant_integration_additional_elements": [
                "expressCheckout",
                "payment",
                "address",
            ],
        }
    try:
        resp = await sess.post(
            STRIPE_PAGE_URL_TPL.format(cs_id=cs_id),
            headers=identity.stripe_headers(form_post=True),
            data=flatten_stripe_form(payload),
            timeout=30,
            proxies=proxies,
        )
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, dict) else None
    except Exception:
        pass
    return None


async def create_stripe_upi_payment_method(
    sess: Any,
    *,
    cs_id: str,
    publishable_key: str,
    identity: UpiAttemptIdentity,
    profile: dict[str, Any],
    email: str,
    vpa: str | None = None,
    proxies: dict[str, str] | None = None,
) -> str:
    """Create explicit ``pm_*`` via POST /v1/payment_methods (omits ``vpa`` for QR/intent flow)."""
    payload: dict[str, Any] = {
        "type": "upi",
        "billing_details": {
            "name": profile["name"],
            "email": email,
            "address": {
                "country": "IN",
                "line1": profile["address_line1"],
                "city": profile["city"],
                "state": profile["state"],
                "postal_code": profile["postal_code"],
            },
        },
        "client_attribution_metadata": {
            "checkout_session_id": cs_id,
        },
        "key": publishable_key,
    }
    if vpa and vpa.strip():
        payload["upi"] = {"vpa": vpa.strip()}
    resp = await sess.post(
        STRIPE_PAYMENT_METHODS_URL,
        headers=identity.stripe_headers(form_post=True),
        data=flatten_stripe_form(payload),
        timeout=30,
        proxies=proxies,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"payment_methods HTTP {resp.status_code}: {(resp.text or '')[:300]}")
    data = resp.json()
    pm_id = str((data or {}).get("id") or "").strip()
    if not pm_id.startswith("pm_"):
        raise RuntimeError(f"payment_methods missing pm_id: {str(data)[:200]}")
    return pm_id


async def confirm_stripe_payment_page(
    sess: Any,
    *,
    cs_id: str,
    publishable_key: str,
    processor_entity: str,
    identity: UpiAttemptIdentity,
    init_data: dict[str, Any],
    elements_data: dict[str, Any],
    profile: dict[str, Any],
    email: str,
    amount: int,
    pm_id: str = "",
    vpa: str | None = None,
    token_config: Any | None = None,
    passive_verification: dict[str, str] | None = None,
    proxies: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Confirm Payment Page using explicit ``pm_id`` (preferred) or inline fallback."""
    elements_session_id = str(elements_data.get("session_id") or "")
    elements_config_id = str(elements_data.get("config_id") or "")
    checkout_config_id = str(init_data.get("config_id") or "")
    ppage_id = str(init_data.get("id") or "")
    init_checksum = str(init_data.get("init_checksum") or "")

    js_checksum = None
    rv_timestamp = None
    runtime_ver = STRIPE_RUNTIME_VERSION
    if token_config is not None and ppage_id:
        import stripe_token as _st

        tokens = _st.build_token_fields(ppage_id=ppage_id, config=token_config)
        js_checksum = tokens.get("js_checksum")
        rv_timestamp = tokens.get("rv_timestamp")
        if getattr(token_config, "rv", ""):
            runtime_ver = str(token_config.rv)[:10]

    return_url = build_return_url(cs_id, processor_entity, init_data, identity)
    cam = {
        "client_session_id": identity.stripe_js_id,
        "checkout_session_id": cs_id,
        "checkout_config_id": checkout_config_id,
        "elements_session_id": elements_session_id,
        "elements_session_config_id": elements_config_id,
        "merchant_integration_source": "checkout",
        "merchant_integration_subtype": "payment-element",
        "merchant_integration_version": "custom_checkout",
        "payment_intent_creation_flow": "deferred",
        "payment_method_selection_flow": "automatic",
        "merchant_integration_additional_elements": ["payment", "address"],
    }

    payload: dict[str, Any] = {
        "eid": "NA",
        "expected_amount": amount,
        "expected_payment_method_type": "upi",
        "return_url": return_url,
        "_stripe_version": STRIPE_VERSION,
        "guid": identity.guid,
        "muid": identity.muid,
        "sid": identity.sid,
        "key": publishable_key,
        "version": runtime_ver,
        "init_checksum": init_checksum,
        "js_checksum": js_checksum,
        "rv_timestamp": rv_timestamp,
        "link_brand": "link",
        "consent": {"terms_of_service": "accepted"},
        "client_attribution_metadata": cam,
        "elements_session_client": {
            "session_id": elements_session_id,
            "locale": "en",
            "referrer_host": "chatgpt.com",
            "is_aggregation_expected": "false",
            "elements_init_source": "custom_checkout",
            "stripe_js_id": identity.stripe_js_id,
            "client_betas": [
                "custom_checkout_server_updates_1",
                "custom_checkout_manual_approval_1",
            ],
        },
        "elements_options_client": {
            "saved_payment_method": {"enable_save": "auto", "enable_redisplay": "auto"},
        },
    }

    consent_cfg = init_data.get("consent_collection")
    if isinstance(consent_cfg, dict) and consent_cfg.get("terms_of_service") in (None, "", "none"):
        payload.pop("consent", None)

    if passive_verification:
        if passive_verification.get("passive_captcha_token"):
            payload["passive_captcha_token"] = passive_verification["passive_captcha_token"]
            payload["passive_captcha_ekey"] = passive_verification.get("passive_captcha_ekey", "")
    payload.setdefault("passive_captcha_ekey", "")

    if pm_id:
        payload["payment_method"] = pm_id
    else:
        pmd_cam = {
            **cam,
            "checkout_config_id": identity.initial_checkout_config_id or checkout_config_id,
            "merchant_integration_source": "elements",
            "merchant_integration_version": "2021",
        }
        pmd: dict[str, Any] = {
            "type": "upi",
            "allow_redisplay": "limited",
            "billing_details": {
                "name": profile["name"],
                "email": email,
                "address": {
                    "country": "IN",
                    "line1": profile["address_line1"],
                    "city": profile["city"],
                    "state": profile["state"],
                    "postal_code": profile["postal_code"],
                },
            },
            "client_attribution_metadata": pmd_cam,
            "guid": identity.guid,
            "muid": identity.muid,
            "sid": identity.sid,
            "payment_user_agent": (
                f"stripe.js/{runtime_ver}; stripe-js-v3/{runtime_ver}; "
                "payment-element; custom-checkout; deferred-intent"
            ),
            "referrer": "https://chatgpt.com",
            "time_on_page": str(secrets.randbelow(37000) + 18000),
        }
        if vpa and vpa.strip():
            pmd["upi"] = {"vpa": vpa.strip()}
        payload["payment_method_data"] = pmd

    resp = await sess.post(
        STRIPE_CONFIRM_URL_TPL.format(cs_id=cs_id),
        headers=identity.stripe_headers(form_post=True),
        data=flatten_stripe_form(payload),
        timeout=30,
        proxies=proxies,
    )
    try:
        data = resp.json()
    except Exception:
        data = {"_raw": (resp.text or "")[:1000]}
    return {
        "variant": "pm_id" if pm_id else "inline",
        "pm_id": pm_id,
        "return_url": return_url,
        "http_status": resp.status_code,
        "ok": resp.status_code == 200,
        "keys": list(data)[:30] if isinstance(data, dict) else [],
        "error": data.get("error") if isinstance(data, dict) and data.get("error") else None,
        "data": data if resp.status_code == 200 and isinstance(data, dict) else None,
    }


def extract_intent_secrets(payload: Any, cache: dict[str, str] | None = None) -> dict[str, str]:
    """Extract and cache ``{intent_id: client_secret}`` for setup_intent / payment_intent."""
    store = cache if cache is not None else {}

    def _visit(val: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(val, dict):
            iid = str(val.get("id") or "").strip()
            csec = str(val.get("client_secret") or "").strip()
            if iid.startswith(("seti_", "pi_")) and csec:
                store[iid] = csec
            elif csec and "_secret_" in csec:
                prefix = csec.split("_secret_", 1)[0]
                if prefix.startswith(("seti_", "pi_")):
                    store[prefix] = csec
            for item in val.values():
                _visit(item, depth + 1)
        elif isinstance(val, list):
            for item in val[:100]:
                _visit(item, depth + 1)

    _visit(payload)
    return store


def extract_submission_state(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    sub = payload.get("submission_attempt")
    if isinstance(sub, dict):
        return str(sub.get("state") or "").strip().lower()
    return ""


def extract_upi_artifacts(payload: Any) -> dict[str, Any]:
    """Extract redirect_url, hosted_instructions_url, upi_uri, qr_image_url, expires_at from JSON."""
    out: dict[str, Any] = {
        "redirect_url": None,
        "hosted_instructions_url": None,
        "upi_uri": None,
        "qr_image_url": None,
        "expires_at": None,
    }

    def _visit(val: Any, depth: int = 0) -> None:
        if depth > 9:
            return
        if isinstance(val, dict):
            action = val.get("next_action")
            if isinstance(action, dict):
                redir = action.get("redirect_to_url")
                if isinstance(redir, dict) and isinstance(redir.get("url"), str):
                    out["redirect_url"] = out["redirect_url"] or redir["url"].strip()
                upi = action.get("upi_handle_redirect_or_display_qr_code")
                if isinstance(upi, dict):
                    h_url = str(upi.get("hosted_instructions_url") or "").strip()
                    if h_url.startswith("https://"):
                        out["hosted_instructions_url"] = h_url
                        out["redirect_url"] = out["redirect_url"] or h_url
                    qr_block = upi.get("qr_code")
                    if isinstance(qr_block, dict):
                        q_data = str(qr_block.get("data") or "").strip()
                        if q_data.lower().startswith("upi://"):
                            out["upi_uri"] = q_data
                        img = str(qr_block.get("image_url_png") or qr_block.get("image_url_svg") or "").strip()
                        if img.startswith("https://"):
                            out["qr_image_url"] = img
                        exp = qr_block.get("expires_at")
                        if isinstance(exp, int) and not isinstance(exp, bool) and exp > 0:
                            out["expires_at"] = exp
                    if isinstance(upi.get("expires_at"), int) and not out["expires_at"]:
                        out["expires_at"] = upi["expires_at"]

            for k, item in val.items():
                if isinstance(item, str):
                    s = item.strip()
                    if s.lower().startswith("upi://") and not out["upi_uri"]:
                        out["upi_uri"] = s
                    elif is_instructions_url(s) and not out["hosted_instructions_url"]:
                        out["hosted_instructions_url"] = s
                        out["redirect_url"] = out["redirect_url"] or s
                    elif (
                        s.startswith("https://")
                        and "qr" in k.lower()
                        and (s.endswith(".png") or s.endswith(".svg") or "qr.stripe.com" in s.lower())
                        and not out["qr_image_url"]
                    ):
                        out["qr_image_url"] = s
                else:
                    _visit(item, depth + 1)
        elif isinstance(val, list):
            for item in val[:100]:
                _visit(item, depth + 1)

    _visit(payload)
    return out


def extract_intent_error(payload: Any, *, current_pm_id: str = "") -> dict[str, str]:
    """Return ``{intent_id, status, code, decline_code, message}`` if SetupIntent/PaymentIntent failed."""
    found: dict[str, str] = {}

    def _visit(val: Any, depth: int = 0) -> None:
        nonlocal found
        if found or depth > 8:
            return
        if isinstance(val, dict):
            iid = str(val.get("id") or "")
            status = str(val.get("status") or "").lower()
            err = val.get("last_setup_error") or val.get("last_payment_error")
            if iid.startswith(("seti_", "pi_")) and isinstance(err, dict):
                err_pm = err.get("payment_method")
                err_pm_id = str(err_pm.get("id") if isinstance(err_pm, dict) else (err_pm or ""))
                if not current_pm_id or not err_pm_id or err_pm_id == current_pm_id:
                    if status in {"requires_payment_method", "canceled", ""}:
                        found = {
                            "intent_id": iid,
                            "status": status,
                            "code": str(err.get("code") or ""),
                            "decline_code": str(err.get("decline_code") or ""),
                            "message": str(err.get("message") or "")[:240],
                        }
                        return
            for item in val.values():
                _visit(item, depth + 1)
        elif isinstance(val, list):
            for item in val[:100]:
                _visit(item, depth + 1)

    _visit(payload)
    return found


async def confirm_local_setup_intent_mandate(
    sess: Any,
    *,
    setup_intent_id: str,
    client_secret: str,
    pm_id: str,
    return_url: str,
    publishable_key: str,
    identity: UpiAttemptIdentity,
    amount: int = 0,
    proxies: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Directly confirm SetupIntent with UPI AutoPay mandate_options when stuck post-approval."""
    if not setup_intent_id.startswith("seti_") or not client_secret or not pm_id.startswith("pm_"):
        return {"ok": False, "skipped": True}

    mandate_amt = amount if amount > 1 else UPI_MANDATE_DEFAULT_AMOUNT_PAISE
    end_ts = int(time.time()) + UPI_MANDATE_END_DAYS * 86400
    base_mandate = {
        "amount": mandate_amt,
        "amount_type": "maximum",
        "description": UPI_MANDATE_DESCRIPTION,
        "end_date": end_ts,
    }
    variants: list[tuple[str, dict[str, Any]]] = [
        ("upi_max_1y", {"mandate_options": dict(base_mandate)}),
        ("upi_fixed_1y", {"mandate_options": {**base_mandate, "amount_type": "fixed"}}),
        ("upi_max_no_end", {"mandate_options": {k: v for k, v in base_mandate.items() if k != "end_date"}}),
        ("upi_pm_only", {}),
    ]
    fatal_markers = ("cannot confirm this setupintent", "client_secret provided does not match", "no such setup_intent")
    url = STRIPE_INTENT_URL_TPL.format(intent_path="setup_intents", intent_id=setup_intent_id) + "/confirm"

    last_payload: dict[str, Any] = {}
    last_err = ""
    for v_name, upi_opts in variants:
        body: dict[str, Any] = {
            "client_secret": client_secret,
            "payment_method": pm_id,
            "return_url": return_url or "https://chatgpt.com",
            "use_stripe_sdk": "true",
            "mandate_data": {
                "customer_acceptance": {
                    "type": "online",
                    "online": {"infer_from_client": "true"},
                }
            },
            "key": publishable_key,
        }
        if upi_opts:
            body["payment_method_options"] = {"upi": upi_opts}
        form_data = flatten_stripe_form(body)
        for api_ver in STRIPE_LOCAL_MANDATE_VERSIONS:
            hdrs = identity.stripe_headers(form_post=True)
            hdrs["Stripe-Version"] = api_ver
            try:
                resp = await sess.post(url, headers=hdrs, data=form_data, timeout=25, proxies=proxies)
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {str(exc)[:120]}"
                continue
            if resp.status_code != 200:
                txt = (resp.text or "")[:300]
                last_err = f"HTTP {resp.status_code}: {txt}"
                if any(m in txt.lower() for m in fatal_markers):
                    return {"ok": False, "fatal": True, "variant": v_name, "error": last_err}
                continue
            try:
                payload = resp.json()
            except Exception:
                payload = {}
            if isinstance(payload, dict):
                last_payload = payload
                arts = extract_upi_artifacts(payload)
                if arts.get("upi_uri") or arts.get("hosted_instructions_url") or arts.get("redirect_url"):
                    return {"ok": True, "variant": v_name, "payload": payload, "artifacts": arts}
    return {"ok": False, "payload": last_payload, "error": last_err}


async def poll_stripe_upi_artifacts(
    sess: Any,
    *,
    cs_id: str,
    publishable_key: str,
    identity: UpiAttemptIdentity,
    elements_session_id: str,
    intent_secrets: dict[str, str],
    current_pm_id: str,
    return_url: str,
    amount: int = 0,
    enable_local_mandate: bool = True,
    on_generic_decline_swap_pm: Callable[[], Any] | None = None,
    timeout_seconds: float = 45.0,
    poll_interval: float = 1.5,
    proxies: dict[str, str] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Poll payment_pages + cached setup_intents/payment_intents until UPI QR/redirect or decline."""
    deadline = time.monotonic() + max(5.0, timeout_seconds)
    mandate_attempted = False
    pm_swaps = 0
    active_pm = current_pm_id
    page_attempts: list[dict[str, Any]] = []

    params: dict[str, Any] = {
        "key": publishable_key,
        "_stripe_version": STRIPE_VERSION,
    }
    if elements_session_id:
        params["elements_session_client"] = {
            "client_betas": [
                "custom_checkout_server_updates_1",
                "custom_checkout_manual_approval_1",
            ],
            "elements_init_source": "custom_checkout",
            "referrer_host": "chatgpt.com",
            "stripe_js_id": identity.stripe_js_id,
            "locale": "en",
            "is_aggregation_expected": "false",
            "session_id": elements_session_id,
        }
        params["elements_options_client"] = {
            "saved_payment_method": {"enable_save": "auto", "enable_redisplay": "auto"},
        }
    query_pairs = flatten_stripe_form(params)

    while time.monotonic() < deadline:
        try:
            resp = await sess.get(
                STRIPE_PAGE_URL_TPL.format(cs_id=cs_id),
                headers=identity.stripe_headers(form_post=False),
                params=query_pairs,
                timeout=20,
                proxies=proxies,
            )
        except Exception as exc:
            page_attempts.append({"http_status": None, "ok": False, "error": str(exc)[:180]})
            await asyncio.sleep(poll_interval)
            continue

        try:
            page_data = resp.json() if resp.status_code == 200 else {}
        except Exception:
            page_data = {}

        page_attempts.append(
            {
                "http_status": resp.status_code,
                "ok": resp.status_code == 200,
                "keys": list(page_data)[:25] if isinstance(page_data, dict) else [],
                "data": page_data if isinstance(page_data, dict) else None,
            }
        )

        if isinstance(page_data, dict) and page_data:
            extract_intent_secrets(page_data, intent_secrets)
            arts = extract_upi_artifacts(page_data)
            if arts.get("upi_uri") or arts.get("hosted_instructions_url") or arts.get("qr_image_url"):
                return {"ok": True, "artifacts": arts, "page_attempts": page_attempts, "pm_id": active_pm}

        # Poll known intents directly using cached client_secret (fixes payment_pages omitting client_secret!)
        for iid, csec in list(intent_secrets.items()):
            intent_path = "setup_intents" if iid.startswith("seti_") else "payment_intents"
            try:
                i_resp = await sess.get(
                    STRIPE_INTENT_URL_TPL.format(intent_path=intent_path, intent_id=iid),
                    headers=identity.stripe_headers(form_post=False),
                    params=[("key", publishable_key), ("client_secret", csec)],
                    timeout=20,
                    proxies=proxies,
                )
                i_data = i_resp.json() if i_resp.status_code == 200 else {}
            except Exception:
                i_data = {}

            if not isinstance(i_data, dict) or not i_data:
                continue

            arts = extract_upi_artifacts(i_data)
            if arts.get("upi_uri") or arts.get("hosted_instructions_url") or arts.get("qr_image_url"):
                return {"ok": True, "artifacts": arts, "page_attempts": page_attempts, "pm_id": active_pm}

            i_status = str(i_data.get("status") or "").lower()
            i_err = extract_intent_error(i_data, current_pm_id=active_pm)

            # Stage 6b: Direct SetupIntent AutoPay mandate rescue
            if (
                enable_local_mandate
                and not mandate_attempted
                and iid.startswith("seti_")
                and active_pm.startswith("pm_")
                and i_status in {"requires_payment_method", "requires_confirmation"}
                and not i_err
            ):
                mandate_attempted = True
                if log:
                    log(f"[upi] rescuing SetupIntent mandate ({iid[:14]}...)")
                m_res = await confirm_local_setup_intent_mandate(
                    sess,
                    setup_intent_id=iid,
                    client_secret=csec,
                    pm_id=active_pm,
                    return_url=return_url,
                    publishable_key=publishable_key,
                    identity=identity,
                    amount=amount,
                    proxies=proxies,
                )
                if m_res.get("ok") and m_res.get("artifacts"):
                    return {
                        "ok": True,
                        "artifacts": m_res["artifacts"],
                        "page_attempts": page_attempts,
                        "pm_id": active_pm,
                    }
                # rescue exhausted: mandate_attempted and pm_swaps are both spent, so
                # spinning to the deadline can never succeed. Return now and let the
                # caller's decline fallback take over.
                if log:
                    log(f"[upi] mandate rescue failed on {iid[:14]}... ({str(m_res.get('error') or 'no artifacts')[:120]})")
                return {
                    "ok": False,
                    "declined": True,
                    "intent_error": {
                        "intent_id": iid,
                        "status": i_status,
                        "code": "mandate_rescue_failed",
                        "decline_code": "",
                        "message": str(m_res.get("error") or "all mandate variants produced no artifacts")[:240],
                    },
                    "error": (
                        f"stripe_setup_mandate_failed: intent={iid} "
                        f"variants_exhausted={m_res.get('variant') or '-'}"
                    ),
                    "page_attempts": page_attempts,
                    "pm_id": active_pm,
                }

            if (
                not enable_local_mandate
                and pm_swaps >= 1
                and iid.startswith("seti_")
                and i_status == "requires_payment_method"
                and not i_err
            ):
                raw_err = extract_intent_error(i_data, current_pm_id="")
                if raw_err:
                    return {
                        "ok": False,
                        "declined": True,
                        "intent_error": raw_err,
                        "error": (
                            f"stripe_setup_declined: intent={raw_err['intent_id']} "
                            f"code={raw_err['code']} decline_code={raw_err['decline_code'] or '-'} "
                            f"msg={raw_err['message']}"
                        ),
                        "page_attempts": page_attempts,
                        "pm_id": active_pm,
                    }

            if i_err:
                is_generic = "generic_decline" in (
                    f"{i_err.get('code')} {i_err.get('decline_code')} {i_err.get('message')}".lower()
                )
                if is_generic and pm_swaps < 1 and on_generic_decline_swap_pm is not None:
                    pm_swaps += 1
                    if log:
                        log(f"[upi] SetupIntent generic_decline on {active_pm[:12]}... -> swapping fresh PM")
                    new_pm = await on_generic_decline_swap_pm()
                    if isinstance(new_pm, str) and new_pm.startswith("pm_"):
                        active_pm = new_pm
                        mandate_attempted = False
                        await asyncio.sleep(poll_interval)
                        continue
                return {
                    "ok": False,
                    "declined": True,
                    "intent_error": i_err,
                    "error": (
                        f"stripe_setup_declined: intent={i_err['intent_id']} "
                        f"code={i_err['code']} decline_code={i_err['decline_code'] or '-'} "
                        f"msg={i_err['message']}"
                    ),
                    "page_attempts": page_attempts,
                    "pm_id": active_pm,
                }

        await asyncio.sleep(poll_interval)

    return {
        "ok": False,
        "timeout": True,
        "error": f"poll redirect/QR timeout after {timeout_seconds:.0f}s",
        "page_attempts": page_attempts,
        "pm_id": active_pm,
    }


async def resolve_and_verify_instructions(
    sess: Any,
    *,
    artifacts: dict[str, Any],
    proxies: dict[str, str] | None,
    verify_enabled: bool = True,
) -> dict[str, Any]:
    """Follow intermediate redirects, hydrate hosted instructions HTML, and verify ₹0 mandate state."""
    result = dict(artifacts)
    current_url = str(result.get("hosted_instructions_url") or result.get("redirect_url") or "").strip()

    # 1. Follow up to 5 redirect hops if needed (e.g. hooks.stripe.com -> payments.stripe.com)
    if current_url and not is_instructions_url(current_url) and current_url.startswith("https://"):
        for _ in range(5):
            if is_instructions_url(current_url):
                break
            try:
                r = await sess.get(
                    current_url,
                    headers={"User-Agent": WINDOWS_USER_AGENT, "Accept": "text/html,*/*;q=0.8"},
                    allow_redirects=False,
                    timeout=15,
                    proxies=proxies,
                )
                loc = str(r.headers.get("location") or r.headers.get("Location") or "").strip()
                if not loc:
                    break
                current_url = urljoin(current_url, loc)
            except Exception:
                break
        if is_instructions_url(current_url):
            result["hosted_instructions_url"] = current_url

    hosted_url = str(result.get("hosted_instructions_url") or "").strip()
    result["verdict_ok"] = True
    result["verdict_code"] = "not_checked"
    result["verdict_label"] = ""

    if not hosted_url:
        return result

    # 2. Fetch instructions HTML (try via proxy first, then direct fallback since page is public)
    html_text = ""
    last_status = 0
    for route_proxies in (proxies, None) if proxies else (None,):
        try:
            resp = await sess.get(
                hosted_url,
                headers={
                    "User-Agent": WINDOWS_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                    "Referer": "https://js.stripe.com/",
                },
                timeout=20,
                proxies=route_proxies,
            )
            last_status = int(getattr(resp, "status_code", 0) or 0)
            if 200 <= last_status < 400:
                html_text = str(getattr(resp, "text", "") or "")
                break
        except Exception:
            continue

    if not html_text:
        code = "http_5xx" if last_status >= 500 or last_status == 0 else f"http_{last_status}"
        inconclusive = code in INCONCLUSIVE_VERDICTS
        result["verdict_ok"] = inconclusive or (not verify_enabled)
        result["verdict_code"] = code
        result["verdict_label"] = f"inconclusive:{code}" if inconclusive else code
        return result

    hydrated = decode_instructions_html(html_text)
    if hydrated.get("upi_uri") and not result.get("upi_uri"):
        result["upi_uri"] = hydrated["upi_uri"]
    if hydrated.get("expires_at") and not result.get("expires_at"):
        result["expires_at"] = hydrated["expires_at"]
    if not result.get("qr_image_url"):
        result["qr_image_url"] = hydrated.get("qr_image_url_png") or hydrated.get("qr_image_url_svg")

    ok, label, v_code = classify_instructions_payload(hydrated.get("payload"))
    if v_code in INCONCLUSIVE_VERDICTS:
        result["verdict_ok"] = True
        result["verdict_code"] = v_code
        result["verdict_label"] = f"inconclusive:{label}"
    else:
        result["verdict_ok"] = ok if verify_enabled else True
        result["verdict_code"] = v_code
        result["verdict_label"] = label
    return result


async def run_cpmt_rail(
    sess: Any,
    *,
    access_token: str,
    identity: UpiAttemptIdentity,
    cs_id: str,
    cpm_id: str,
    processor_entity: str,
    proxy_url: str | None,
    proxies: dict[str, str] | None,
) -> dict[str, Any]:
    """Execute ChatGPT custom_payment_method (cpmt_*) UPI rail (bypasses Stripe SetupIntent)."""
    referer = f"https://chatgpt.com/checkout/{processor_entity}/{cs_id}"
    sen_hdrs = await mint_upi_sentinel_headers(
        identity, flow=FLOW_APPROVAL, proxy_url=proxy_url, page_url=referer
    )
    c_resp = await sess.post(
        CHATGPT_CHECKOUT_CONFIRM_URL,
        headers=identity.chatgpt_headers(
            access_token,
            referer=referer,
            target_path="/backend-api/payments/checkout/confirm",
            sentinel_headers=sen_hdrs,
        ),
        json={"checkout_session_id": cs_id, "selected_payment_method_type": cpm_id},
        timeout=30,
        proxies=proxies,
    )
    if c_resp.status_code != 200:
        return {"ok": False, "error": f"cpmt confirm HTTP {c_resp.status_code}: {(c_resp.text or '')[:240]}"}
    c_json = c_resp.json() or {}
    if str(c_json.get("status") or "").lower() == "blocked":
        return {"ok": False, "blocked": True, "error": "cpmt confirm blocked"}

    s_resp = await sess.post(
        CHATGPT_CPMT_START_URL,
        headers=identity.chatgpt_headers(
            access_token,
            referer=referer,
            target_path="/backend-api/payments/checkout/custom_payment_method/start",
            sentinel_headers=sen_hdrs,
        ),
        json={"checkout_session_id": cs_id, "custom_payment_method_type_id": cpm_id},
        timeout=30,
        proxies=proxies,
    )
    if s_resp.status_code != 200:
        return {"ok": False, "error": f"cpmt start HTTP {s_resp.status_code}: {(s_resp.text or '')[:240]}"}
    s_json = s_resp.json() or {}
    if str(s_json.get("status") or "").lower() == "blocked":
        return {"ok": False, "blocked": True, "error": "cpmt start blocked"}
    arts = extract_upi_artifacts(s_json)
    for key in ("url", "redirect_url", "hosted_instructions_url", "upi_uri"):
        val = str(s_json.get(key) or "").strip()
        if val.lower().startswith("upi://") and not arts.get("upi_uri"):
            arts["upi_uri"] = val
        elif val.startswith("https://") and not arts.get("redirect_url"):
            arts["redirect_url"] = val
            if is_instructions_url(val):
                arts["hosted_instructions_url"] = val
    if not (arts.get("upi_uri") or arts.get("hosted_instructions_url") or arts.get("redirect_url")):
        return {"ok": False, "error": f"cpmt start returned no UPI link: keys={list(s_json)[:15]}"}
    return {"ok": True, "artifacts": arts, "raw": s_json}


async def run_oaics_rail(
    sess: Any,
    *,
    access_token: str,
    identity: UpiAttemptIdentity,
    oaics_id: str,
    publishable_key: str,
    processor_entity: str,
    checkout_data: dict[str, Any],
    profile: dict[str, Any],
    email: str,
    proxy_url: str | None,
    proxies: dict[str, str] | None,
) -> dict[str, Any]:
    """Execute OAICS deferred-intent rail: elements -> confirmation_tokens -> confirm -> payment_intents."""
    referer = f"https://chatgpt.com/checkout/{processor_entity}/{oaics_id}"
    state_path = f"/backend-api/payments/checkout/{processor_entity}/{oaics_id}"
    oaics_state: dict[str, Any] = {}
    try:
        st_resp = await sess.get(
            f"https://chatgpt.com{state_path}",
            headers=identity.chatgpt_headers(access_token, referer=referer, target_path=state_path),
            timeout=25,
            proxies=proxies,
        )
        if st_resp.status_code == 200:
            oaics_state = st_resp.json() or {}
    except Exception:
        oaics_state = {}

    cust_secret = str(
        checkout_data.get("customer_session_client_secret")
        or oaics_state.get("customer_session_client_secret")
        or ""
    ).strip()
    amount = extract_due_amount(oaics_state) or extract_due_amount(checkout_data)
    if amount > 0:
        return {"ok": False, "amount": amount, "error": f"no free offer on oaics session (amount={amount})"}

    el_params: dict[str, str] = {
        "type": "deferred_intent",
        "key": publishable_key,
        "_stripe_version": STRIPE_VERSION_BASE,
        "locale": "en-IN",
        "elements_init_source": "stripe.elements",
        "referrer_host": "chatgpt.com",
        "stripe_js_id": identity.stripe_js_id,
        "deferred_intent[mode]": "subscription",
        "deferred_intent[amount]": str(amount),
        "deferred_intent[currency]": "inr",
        "deferred_intent[setup_future_usage]": "off_session",
        "client_betas[0]": "custom_checkout_server_updates_1",
        "client_betas[1]": "custom_checkout_manual_approval_1",
    }
    if cust_secret:
        el_params["customer_session_client_secret"] = cust_secret
    el_resp = await sess.get(
        STRIPE_ELEMENTS_URL,
        headers=identity.stripe_headers(form_post=False),
        params=el_params,
        timeout=30,
        proxies=proxies,
    )
    if el_resp.status_code != 200:
        return {"ok": False, "error": f"oaics elements HTTP {el_resp.status_code}: {(el_resp.text or '')[:240]}"}
    el_data = el_resp.json() or {}
    el_sid = str(el_data.get("session_id") or "")
    el_cid = str(el_data.get("config_id") or "")
    methods = extract_payment_method_types(el_data) or ["card", "link", "upi"]
    cust_obj = el_data.get("customer") if isinstance(el_data.get("customer"), dict) else {}
    cust_id = str((cust_obj or {}).get("id") or "")

    attribution = {
        "client_session_id": identity.stripe_js_id,
        "merchant_integration_source": "elements",
        "merchant_integration_subtype": "payment-element",
        "merchant_integration_version": "2021",
        "payment_intent_creation_flow": "deferred",
        "payment_method_selection_flow": "merchant_specified",
        "elements_session_id": el_sid,
        "elements_session_config_id": el_cid,
        "merchant_integration_additional_elements": ["expressCheckout", "payment", "address"],
    }
    ct_payload: dict[str, Any] = {
        "payment_method_data": {
            "type": "upi",
            "allow_redisplay": "limited",
            "billing_details": {
                "name": profile["name"],
                "email": email,
                "address": {
                    "country": "IN",
                    "line1": profile["address_line1"],
                    "city": profile["city"],
                    "state": profile["state"],
                    "postal_code": profile["postal_code"],
                },
            },
            "payment_user_agent": (
                f"stripe.js/{STRIPE_RUNTIME_VERSION}; stripe-js-v3/{STRIPE_RUNTIME_VERSION}; "
                "payment-element; deferred-intent"
            ),
            "referrer": "https://chatgpt.com",
            "time_on_page": str(secrets.randbelow(37000) + 18000),
            "guid": identity.guid,
            "muid": identity.muid,
            "sid": identity.sid,
            "client_attribution_metadata": {**attribution, "checkout_session_id": oaics_id},
        },
        "setup_future_usage": "off_session",
        "mandate_data": {
            "customer_acceptance": {
                "type": "online",
                "online": {"infer_from_client": "true"},
            }
        },
        "client_context": {
            "currency": "inr",
            "mode": "subscription",
            "payment_method_types": methods,
            **({"customer": cust_id} if cust_id else {}),
        },
        "client_attribution_metadata": attribution,
        "set_as_default_payment_method": "false",
        "key": publishable_key,
        "_stripe_version": STRIPE_VERSION_BASE,
    }
    ct_resp = await sess.post(
        STRIPE_CONFIRMATION_TOKENS_URL,
        headers=identity.stripe_headers(form_post=True),
        data=flatten_stripe_form(ct_payload),
        timeout=30,
        proxies=proxies,
    )
    if ct_resp.status_code != 200:
        return {"ok": False, "error": f"oaics confirmation_tokens HTTP {ct_resp.status_code}: {(ct_resp.text or '')[:240]}"}
    ct_id = str((ct_resp.json() or {}).get("id") or "")
    if not ct_id.startswith("ctoken_"):
        return {"ok": False, "error": "oaics confirmation_tokens missing ctoken_"}

    await bootstrap_checkout_attestation(
        sess,
        access_token=access_token,
        identity=identity,
        processor_entity=processor_entity,
        cs_id=oaics_id,
        proxies=proxies,
    )
    sen_hdrs = await mint_upi_sentinel_headers(
        identity, flow=FLOW_APPROVAL, proxy_url=proxy_url, page_url=referer
    )
    chat_resp = await sess.post(
        CHATGPT_CHECKOUT_CONFIRM_URL,
        headers=identity.chatgpt_headers(
            access_token,
            referer=referer,
            target_path="/backend-api/payments/checkout/confirm",
            sentinel_headers=sen_hdrs,
        ),
        json={
            "checkout_session_id": oaics_id,
            "confirm_token": ct_id,
            "selected_payment_method_type": "upi",
        },
        timeout=30,
        proxies=proxies,
    )
    if chat_resp.status_code != 200:
        return {"ok": False, "error": f"oaics chatgpt confirm HTTP {chat_resp.status_code}: {(chat_resp.text or '')[:240]}"}
    chat_json = chat_resp.json() or {}
    if str(chat_json.get("status") or "").lower() == "blocked":
        return {"ok": False, "blocked": True, "error": "oaics chatgpt confirm blocked"}

    secrets_map = extract_intent_secrets(chat_json)
    if not secrets_map:
        return {"ok": False, "error": f"oaics confirm returned no intent secret: keys={list(chat_json)[:15]}"}
    intent_id, client_secret = next(iter(secrets_map.items()))
    intent_path = "setup_intents" if intent_id.startswith("seti_") else "payment_intents"
    pi_resp = await sess.post(
        STRIPE_INTENT_URL_TPL.format(intent_path=intent_path, intent_id=intent_id) + "/confirm",
        headers=identity.stripe_headers(form_post=True),
        data=flatten_stripe_form(
            {
                "return_url": referer,
                "confirmation_token": ct_id,
                "key": publishable_key,
                "_stripe_version": STRIPE_VERSION,
                "client_secret": client_secret,
                "client_attribution_metadata": {
                    "client_session_id": identity.stripe_js_id,
                    "merchant_integration_source": "l1",
                },
            }
        ),
        timeout=30,
        proxies=proxies,
    )
    if pi_resp.status_code != 200:
        return {"ok": False, "error": f"oaics intent confirm HTTP {pi_resp.status_code}: {(pi_resp.text or '')[:240]}"}
    pi_json = pi_resp.json() or {}
    arts = extract_upi_artifacts(pi_json)
    return {"ok": True, "artifacts": arts, "intent_secrets": secrets_map, "raw": pi_json}
