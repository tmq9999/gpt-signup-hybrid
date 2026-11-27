"""OpenAI Sentinel Token — Python 25-tuple PoW fallback.

Implements the 20260810913b 25-tuple config format and FNV-1a 32-bit PoW with `~S`
suffix. Only used if both `sentinel_vm.dll` (Rust FFI) and Node QuickJS are
explicitly disabled or unavailable.

Public API (matches sentinel_quickjs signature for drop-in):
    get_sentinel_token(session, device_id, flow) -> str
"""
from __future__ import annotations

import base64
import json
import logging
import random
import time
import uuid
from datetime import datetime, timezone

from user_agent_profile import (
    SEC_CH_UA as _SEC_CH_UA,
    SENTINEL_SDK_VERSION,
    WINDOWS_USER_AGENT as _WINDOWS_USER_AGENT,
    sec_ch_ua_for_impersonate,
    sentinel_navigator_payload,
    user_agent_for_impersonate,
)

logger = logging.getLogger(__name__)

SENTINEL_REQ_URL = "https://sentinel.openai.com/backend-api/sentinel/req"
SENTINEL_REFERER = f"https://sentinel.openai.com/backend-api/sentinel/frame.html?sv={SENTINEL_SDK_VERSION}"
SENTINEL_SDK_URL = f"https://sentinel.openai.com/sentinel/{SENTINEL_SDK_VERSION}/sdk.js"

DEFAULT_UA = _WINDOWS_USER_AGENT
DEFAULT_SEC_CH_UA = _SEC_CH_UA

MAX_ATTEMPTS = 500_000
ERROR_PREFIX = "wQ8Lk5FbGpA2NcR9dShT6gYjU7VxZ4D"
_TLS_RETRY_MAX = 2

_NAV_PROBES: tuple[str, ...] = (
    "doNotTrack−null",
    "language−en-US",
    "platform−Win32",
    "vendor−Google Inc.",
    "webdriver−false",
    "hardwareConcurrency−12",
)
_DOC_KEYS: tuple[str, ...] = (
    "head", "body", "scripts", "URL", "documentURI", "referrer",
    "title", "cookie", "readyState", "characterSet", "contentType", "location", "hidden",
)
_WIN_KEYS: tuple[str, ...] = (
    "setTimeout", "clearTimeout", "fetch", "location", "history",
    "navigator", "document", "screen", "localStorage", "sessionStorage",
    "performance", "cancelIdleCallback", "requestIdleCallback", "matchMedia", "indexedDB",
)


def _is_tls_library_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    markers = (
        "invalid library", "openssl_internal", "tls connect error",
        "curl: (35)", "curl: (56)", "curl: (7)", "sslerror", "handshake",
    )
    return any(m in msg for m in markers)


def _make_fresh_session(template_session):
    from curl_cffi import requests as _curl_requests
    from user_agent_profile import CURL_IMPERSONATE_PRIMARY as _IMPERSONATE

    imp = getattr(template_session, "_impersonate_token", None) or _IMPERSONATE
    fresh = _curl_requests.Session(impersonate=imp)
    fresh.trust_env = False
    try:
        proxies = getattr(template_session, "proxies", None)
        if proxies:
            from web.proxy_format import normalize_curl_proxy

            norm_proxies = {}
            for pk, pv in dict(proxies).items():
                if isinstance(pv, str) and pv:
                    pv = normalize_curl_proxy(pv) or pv
                norm_proxies[pk] = pv
            fresh.proxies = norm_proxies
        if hasattr(template_session, "cookies"):
            fresh.cookies.update(template_session.cookies)
    except Exception:  # noqa: BLE001
        pass
    return fresh


def fnv1a_32(text: str) -> str:
    h = 2166136261
    for ch in text:
        h ^= ord(ch)
        h = (h * 16777619) & 0xFFFFFFFF
    h ^= h >> 16
    h = (h * 2246822507) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 3266489909) & 0xFFFFFFFF
    h ^= h >> 16
    return format(h & 0xFFFFFFFF, "08x")


_fnv1a_32 = fnv1a_32


def _b64_encode(data) -> str:
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _get_config(device_id: str, user_agent: str, impersonate: str | None = None) -> list:
    """Build 25-tuple Sentinel proof array aligned with sdk.js 20260810913b."""
    prof = sentinel_navigator_payload(device_id=device_id, impersonate=impersonate)
    now = datetime.now(timezone.utc)
    date_str = now.strftime("%a %b %d %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)")
    time_origin = float(prof.get("time_origin") or (time.time() * 1000.0 - 45000.0))
    perf_now = max(1000.0, round(time.time() * 1000.0 - time_origin, 3))
    screen_sum = int(prof.get("screen_width") or 1920) + int(prof.get("screen_height") or 1080)
    is_firefox = str(prof.get("browser_family") or "") == "firefox"
    heap_limit = None if is_firefox else int(prof.get("js_heap_size_limit") or 4_294_705_152)
    cores = int(prof.get("hardware_concurrency") or 12)
    sid = str(prof.get("session_id") or uuid.uuid4())

    return [
        screen_sum,
        date_str,
        heap_limit,
        1,
        user_agent,
        SENTINEL_SDK_URL,
        None,
        "en-US",
        "en-US,en",
        1,
        random.choice(_NAV_PROBES),
        random.choice(_DOC_KEYS),
        random.choice(_WIN_KEYS),
        perf_now,
        sid,
        "",
        cores,
        time_origin,
        0,
        0,
        0,
        0,
        0,
        0,
        1 if is_firefox else 0,
    ]


def solve_pow(seed: str, difficulty: str, device_id: str, user_agent: str, impersonate: str | None = None) -> str:
    """Run FNV-1a PoW until digest prefix <= difficulty."""
    config = _get_config(device_id, user_agent, impersonate=impersonate)
    min_hex = "0" * min(8, len(difficulty))
    if min_hex > difficulty:
        return "gAAAAAB" + ERROR_PREFIX + _b64_encode(str(None))
    start_time = time.time()
    for nonce in range(MAX_ATTEMPTS):
        config[3] = nonce
        config[9] = round((time.time() - start_time) * 1000)
        encoded = _b64_encode(config)
        digest = fnv1a_32(seed + encoded)
        if digest[: len(difficulty)] <= difficulty:
            return "gAAAAAB" + encoded + "~S"
    return "gAAAAAB" + ERROR_PREFIX + _b64_encode(str(None))


_solve_pow = solve_pow


def generate_requirements_token(device_id: str, user_agent: str, impersonate: str | None = None) -> str:
    config = _get_config(device_id, user_agent, impersonate=impersonate)
    config[3] = 1
    config[9] = round(random.uniform(5, 50))
    return "gAAAAAC" + _b64_encode(config) + "~S"


_generate_requirements_token = generate_requirements_token


def _fetch_challenge(session, device_id: str, flow: str, request_p: str) -> dict | None:
    """POST /sentinel/req → challenge JSON."""
    imp = getattr(session, "_impersonate_token", None)
    ua = user_agent_for_impersonate(imp) if imp else DEFAULT_UA
    ch_ua = sec_ch_ua_for_impersonate(imp) if imp else DEFAULT_SEC_CH_UA

    body = {"p": request_p, "id": device_id, "flow": flow}
    headers = {
        "Content-Type": "text/plain;charset=UTF-8",
        "Accept": "*/*",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Referer": SENTINEL_REFERER,
        "Origin": "https://sentinel.openai.com",
        "User-Agent": ua,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    }
    if ch_ua:
        headers["sec-ch-ua"] = ch_ua
        headers["sec-ch-ua-mobile"] = "?0"
        headers["sec-ch-ua-platform"] = '"Windows"'

    try:
        resp = session.post(
            SENTINEL_REQ_URL,
            data=json.dumps(body, separators=(",", ":")),
            headers=headers,
            timeout=20,
        )
        if resp.status_code == 200:
            return resp.json()
        logger.warning("Sentinel /req HTTP %s", resp.status_code)
        return None
    except Exception as e:
        if not _is_tls_library_error(e):
            logger.warning("Sentinel /req error: %s", e)
            return None
        logger.warning(
            "Sentinel /req TLS-library error → retry trên fresh session: %s", e
        )

    payload = json.dumps(body, separators=(",", ":"))
    for attempt in range(1, _TLS_RETRY_MAX + 1):
        fresh = _make_fresh_session(session)
        try:
            resp = fresh.post(
                SENTINEL_REQ_URL,
                data=payload,
                headers=headers,
                timeout=20,
            )
            if resp.status_code == 200:
                return resp.json()
            return None
        except Exception as e:  # noqa: BLE001
            if not _is_tls_library_error(e) or attempt >= _TLS_RETRY_MAX:
                return None
        finally:
            try:
                fresh.close()
            except Exception:  # noqa: BLE001
                pass
    return None


def get_sentinel_token(
    session,
    device_id: str,
    flow: str = "authorize_continue",
    user_agent: str = DEFAULT_UA,
) -> str:
    """Build sentinel token via 25-tuple Python PoW. Always returns a string (never raises)."""
    did = device_id or str(uuid.uuid4())
    imp = getattr(session, "_impersonate_token", None)
    ua = user_agent_for_impersonate(imp) if imp else user_agent
    req_p = generate_requirements_token(did, ua, impersonate=imp)

    challenge = _fetch_challenge(session, did, flow, req_p)
    if not challenge:
        logger.warning("Sentinel challenge fetch failed, returning fallback token")
        return json.dumps(
            {"p": req_p, "t": "", "c": "", "id": did, "flow": flow},
            separators=(",", ":"),
        )

    c_value = str(challenge.get("token") or "").strip()
    pow_data = challenge.get("proofofwork") or {}

    if pow_data.get("required") and pow_data.get("seed"):
        p_value = solve_pow(
            seed=pow_data["seed"],
            difficulty=pow_data.get("difficulty", "0"),
            device_id=did,
            user_agent=ua,
            impersonate=imp,
        )
    else:
        p_value = req_p

    token = json.dumps(
        {"p": p_value, "t": "", "c": c_value, "id": did, "flow": flow},
        separators=(",", ":"),
    )
    logger.info("Sentinel token built (Python PoW 25-tuple, len=%d)", len(token))
    return token
# >>> rust-anything: sentinel-pow-rs is on. `rust-anything disable ./rust/sentinel-pow-rs` removes this block.
def _rust_anything_sentinel_pow_rs():
    import importlib, os, sys
    mode = os.environ.get("RUST_ANYTHING_MODE")
    if mode == "old" or os.environ.get("RUST_ANYTHING_UNIT_SENTINEL_POW") == "original":
        return
    at = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "./rust/sentinel-pow-rs/python"))
    sys.path.insert(0, at)
    try:
        native = importlib.import_module("sentinel_pow_rs")
    except ImportError:
        if mode == "new":
            raise
        return
    finally:
        sys.path.remove(at)
    globals().update({name: getattr(native, name) for name in ["fnv1a_32", "solve_pow", "generate_requirements_token"]})


_rust_anything_sentinel_pow_rs()
del _rust_anything_sentinel_pow_rs
# <<< rust-anything: sentinel-pow-rs
