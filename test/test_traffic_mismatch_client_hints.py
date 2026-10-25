"""High-entropy Client Hints trên chatgpt.com backend-api (task 3.5).

**Validates: Requirements 2.8**
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import curl_cffi.requests as curl_requests  # noqa: E402

import http_phase  # noqa: E402
import mfa_phase  # noqa: E402
import request_phase  # noqa: E402
import session_phase  # noqa: E402
import user_agent_profile as uap  # noqa: E402

_EXPECTED = {
    "sec-ch-ua-platform-version": uap.SEC_CH_UA_PLATFORM_VERSION,
    "sec-ch-ua-arch": uap.SEC_CH_UA_ARCH,
    "sec-ch-ua-bitness": uap.SEC_CH_UA_BITNESS,
}


def _lower(headers: dict) -> dict:
    return {k.lower(): v for k, v in headers.items()}


def _assert_hints(headers: dict) -> None:
    h = _lower(headers)
    for key, value in _EXPECTED.items():
        assert h.get(key) == value, key


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_constants_match_captured_traffic():
    assert uap.SEC_CH_UA_PLATFORM_VERSION == '"19.0.0"'
    assert uap.SEC_CH_UA_ARCH == '"x86"'
    assert uap.SEC_CH_UA_BITNESS == '"64"'
    assert uap.high_entropy_client_hints() == _EXPECTED


def test_navigator_payload_derives_platform_version_from_constant():
    payload = uap.sentinel_navigator_payload()
    assert payload["sec_ch_ua_platform_version"] == "19.0.0"


def test_common_headers_auth_openai_has_no_high_entropy_hints():
    h = _lower(request_phase._common_headers("https://auth.openai.com/log-in"))
    assert not [k for k in _EXPECTED if k in h]


def test_common_headers_chatgpt_values_match_constants():
    _assert_hints(request_phase._common_headers("https://chatgpt.com/"))


def test_mfa_backend_headers_values_match_constants():
    _assert_hints(mfa_phase._backend_headers_sync("tok", uap.WINDOWS_USER_AGENT))


def test_http_phase_fetch_access_token_sends_hints():
    captured = {}

    class _Session:
        def get(self, url, **kwargs):
            captured.update(kwargs)
            return _Resp({"accessToken": "tok", "user": {"id": "u1"}})

    req = SimpleNamespace(user_agent=uap.WINDOWS_USER_AGENT)
    token, user_id = http_phase._fetch_access_token(
        session=_Session(), request=req, log=lambda *_: None,
    )
    assert (token, user_id) == ("tok", "u1")
    _assert_hints(captured["headers"])


def _patch_async_session(monkeypatch, captured, payload):
    class _Async:
        def __init__(self, **kwargs):
            captured["init"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kwargs):
            captured["headers"] = kwargs["headers"]
            return _Resp(payload)

    monkeypatch.setattr(curl_requests, "AsyncSession", _Async)


def test_fetch_account_entitlement_sends_hints(monkeypatch):
    captured: dict = {}
    _patch_async_session(monkeypatch, captured, {"accounts": {}})
    try:
        asyncio.run(session_phase.fetch_account_entitlement(access_token="tok"))
    except session_phase.SessionError:
        pass  # parse của payload giả không quan tâm; chỉ cần headers đã gửi
    _assert_hints(captured["headers"])


def test_fetch_session_via_http_sends_hints(monkeypatch):
    captured: dict = {}
    _patch_async_session(monkeypatch, captured, {"accessToken": "tok"})
    try:
        asyncio.run(
            session_phase.fetch_session_via_http(cookies=[{"name": "a", "value": "b"}])
        )
    except session_phase.SessionError:
        pass
    _assert_hints(captured["headers"])
