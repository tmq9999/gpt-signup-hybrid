"""Bug condition exploration tests: traffic-mismatch-sync (Property 1).

Encodes EXPECTED (fixed) behavior. On UNFIXED code these tests FAIL; the
failures are the counterexamples that confirm the bugs.

**Validates: Requirements 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8**
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import json
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mfa_phase  # noqa: E402
import request_phase  # noqa: E402
import user_agent_profile as uap  # noqa: E402


def _lower(headers: dict) -> dict:
    return {k.lower(): v for k, v in headers.items()}


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = json.dumps(self._payload)
        self.headers = {}

    def json(self):
        return self._payload


class _RecordingSession:
    def __init__(self, payload=None):
        self.calls = []
        self._payload = payload

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _Resp(200, self._payload)


# 1. Chrome version / fingerprint -------------------------------------------

def test_chrome_major_matches_tls_primary_token():
    from curl_cffi.requests import BrowserType

    assert uap.CURL_IMPERSONATE_PRIMARY in {b.value for b in BrowserType}
    assert uap.CHROME_MAJOR == uap.CURL_IMPERSONATE_PRIMARY.removeprefix("chrome")


def test_user_agent_major_matches_tls_primary_token():
    major = uap.CURL_IMPERSONATE_PRIMARY.removeprefix("chrome")
    assert f"Chrome/{major}.0.0.0" in uap.WINDOWS_USER_AGENT
    assert f'"Google Chrome";v="{major}"' in uap.SEC_CH_UA


def test_chrome_major_rejects_non_chrome_token():
    with pytest.raises(ValueError):
        uap._chrome_major_from_token("firefox135")


def test_sec_ch_ua_greasing_brand():
    assert "Not(A:Brand" in uap.SEC_CH_UA


# 2. Sentinel flow + So-Token on create_account ------------------------------

@settings(max_examples=5, deadline=None)
@given(device_id=st.uuids().map(str))
def test_create_account_flow_and_so_token(device_id):
    flows = []
    orig = request_phase._get_sentinel_token

    def fake(session, did, flow, log, worker=None):
        flows.append(flow)
        return "tok"

    so_flows = []
    orig_so = request_phase._get_sentinel_so_token

    def fake_so(session, did, flow, log, worker=None):
        so_flows.append(flow)
        return "so-tok"

    request_phase._get_sentinel_token = fake
    request_phase._get_sentinel_so_token = fake_so
    try:
        s = _RecordingSession({"continue_url": "https://x/y"})
        request_phase._step_create_account(
            s, "Jane Doe", "1990-01-01", device_id, lambda *_: None
        )
    finally:
        request_phase._get_sentinel_token = orig
        request_phase._get_sentinel_so_token = orig_so

    assert so_flows == ["oauth_create_account"], f"so flows: {so_flows}"

    assert "oauth_create_account" in flows, f"sentinel flows used: {flows}"
    hdrs = _lower(s.calls[0][1]["headers"])
    assert "openai-sentinel-so-token" in hdrs, f"headers: {sorted(hdrs)}"


# 3. OTP validate sentinel headers -------------------------------------------

def _run_verify_otp(so_value):
    flows, so_flows = [], []
    orig = request_phase._get_sentinel_token
    orig_so = request_phase._get_sentinel_so_token

    def fake(session, did, flow, log, worker=None):
        flows.append(flow)
        return "tok"

    def fake_so(session, did, flow, log, worker=None):
        so_flows.append(flow)
        return so_value

    request_phase._get_sentinel_token = fake
    request_phase._get_sentinel_so_token = fake_so
    try:
        s = _RecordingSession({})
        request_phase._step_verify_otp(s, "123456", "dev-id", lambda *_: None)
    finally:
        request_phase._get_sentinel_token = orig
        request_phase._get_sentinel_so_token = orig_so
    return s, flows, so_flows


def test_verify_otp_sends_both_sentinel_headers():
    s, flows, so_flows = _run_verify_otp("so-tok")
    assert flows == ["email_otp_validate"], f"sentinel flows: {flows}"
    assert so_flows == ["email_otp_validate"], f"so flows: {so_flows}"
    hdrs = _lower(s.calls[0][1]["headers"])
    assert "openai-sentinel-token" in hdrs, f"headers: {sorted(hdrs)}"
    assert "openai-sentinel-so-token" in hdrs, f"headers: {sorted(hdrs)}"


def test_verify_otp_omits_so_header_when_none():
    s, _flows, _so_flows = _run_verify_otp(None)
    hdrs = _lower(s.calls[0][1]["headers"])
    assert "openai-sentinel-token" in hdrs, f"headers: {sorted(hdrs)}"
    assert "openai-sentinel-so-token" not in hdrs, f"headers: {sorted(hdrs)}"


# 4/5. MFA bodies -------------------------------------------------------------

def _capture_post_with_retry(monkeypatch_target):
    captured = []

    async def fake(session, *, url, headers, body, log, label):
        captured.append(body)
        return _Resp(200, {"secret": "ABC", "factor": {"id": "f1"}, "session_id": "s1"})

    orig = monkeypatch_target._post_with_retry
    monkeypatch_target._post_with_retry = fake
    return captured, orig


def test_enroll_body_has_source_settings():
    captured, orig = _capture_post_with_retry(mfa_phase)
    try:
        asyncio.run(
            mfa_phase._enroll_totp(None, access_token="t", cookies=None, log=lambda *_: None)
        )
    finally:
        mfa_phase._post_with_retry = orig
    assert captured[0].get("source") == "settings", f"enroll body: {captured[0]}"


@settings(max_examples=5, deadline=None)
@given(code=st.from_regex(r"\d{6}", fullmatch=True))
def test_activate_body_has_no_factor_id(code):
    captured, orig = _capture_post_with_retry(mfa_phase)
    try:
        asyncio.run(
            mfa_phase._activate_enrollment(
                None, access_token="t", factor_id="fid-123", session_id="sid",
                code=code, log=lambda *_: None,
            )
        )
    finally:
        mfa_phase._post_with_retry = orig
    assert "factor_id" not in captured[0], f"activate body: {captured[0]}"


# 6. High-entropy client hints on backend-api --------------------------------

_HE = ("sec-ch-ua-platform-version", "sec-ch-ua-arch", "sec-ch-ua-bitness")


def test_common_headers_chatgpt_has_high_entropy_hints():
    h = _lower(request_phase._common_headers("https://chatgpt.com/"))
    missing = [k for k in _HE if k not in h]
    assert not missing, f"missing: {missing}"


def test_mfa_backend_headers_have_high_entropy_hints():
    h = _lower(mfa_phase._backend_headers_sync("tok", uap.WINDOWS_USER_AGENT))
    missing = [k for k in _HE if k not in h]
    assert not missing, f"missing: {missing}"


# 7. Registration path must not call authorize/continue ----------------------

def test_registration_path_skips_authorize_continue():
    src = inspect.getsource(request_phase._run_request_phase_sync)
    called = {
        n.func.id
        for n in ast.walk(ast.parse(_dedent(src)))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert not ({"_step_signup", "_step_authorize_continue"} & called), called


def _dedent(src: str) -> str:
    import textwrap
    return textwrap.dedent(src)
