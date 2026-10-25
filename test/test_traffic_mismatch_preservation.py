"""Preservation tests: traffic-mismatch-sync (Property 2).

Baseline behavior captured on UNFIXED code; must keep passing after the fix.
Deliberately does NOT pin: Chrome major, flow name ``create_account``, MFA bodies.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8**
"""
from __future__ import annotations

import base64
import inspect
import json
import re
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mail_providers  # noqa: E402
import mfa_phase  # noqa: E402
import request_phase  # noqa: E402
import sentinel_pow  # noqa: E402
import user_agent_profile as uap  # noqa: E402


# ── _step_authorize_continue stays available ─────────────────────────

def test_step_authorize_continue_available_in_request_phase():
    fn = request_phase._step_authorize_continue
    assert callable(fn)
    params = inspect.signature(fn).parameters
    assert "screen_hint" in params


def test_session_phase_still_references_step_authorize_continue():
    src = (ROOT / "session_phase.py").read_text(encoding="utf-8")
    assert "_step_authorize_continue" in src
    assert re.search(r"from\s+(\.)?request_phase\s+import", src)


# ── sentinel_pow FNV-1a ──────────────────────────────────────────────

_FNV_PINNED = {
    "": "ab3e7c0b",
    "a": "1a80b1b3",
    "hello": "888d766e",
    "seed123abc": "02fea6bd",
    "gAAAAAB": "4a280c64",
}


@pytest.mark.parametrize("text,expected", list(_FNV_PINNED.items()))
def test_fnv1a_32_pinned_values(text, expected):
    assert sentinel_pow._fnv1a_32(text) == expected


@settings(max_examples=100, deadline=None)
@given(st.text(max_size=64))
def test_fnv1a_32_deterministic_8_hex(text):
    a = sentinel_pow._fnv1a_32(text)
    assert a == sentinel_pow._fnv1a_32(text)
    assert re.fullmatch(r"[0-9a-f]{8}", a)


def test_solve_pow_format_and_validity():
    seed, diff, ua = "seedX", "f", "UA-test"
    out = sentinel_pow._solve_pow(seed, diff, "dev", ua)
    assert out.startswith("gAAAAAB") and out.endswith("~S")
    encoded = out[len("gAAAAAB"):-len("~S")]
    cfg = json.loads(base64.b64decode(encoded))
    assert isinstance(cfg, list) and len(cfg) == 19
    assert cfg[4] == ua
    # digest satisfies difficulty prefix rule
    digest = sentinel_pow._fnv1a_32(seed + encoded)
    assert digest[: len(diff)] <= diff


def test_sentinel_pow_constants_unchanged():
    assert sentinel_pow.MAX_ATTEMPTS == 500_000
    assert sentinel_pow.ERROR_PREFIX == "wQ8Lk5FbGpA2NcR9dShT6gYjU7VxZ4D"
    assert sentinel_pow._TLS_RETRY_MAX == 2


# ── mfa_phase retry / markers / CF / cookies ─────────────────────────

def test_mfa_retry_constants_unchanged():
    assert mfa_phase._MAX_ATTEMPTS == 4
    assert mfa_phase._BACKOFF_SECONDS == (3.0, 6.0, 10.0)
    assert mfa_phase._BACKOFF_CF_SECONDS == (15.0, 30.0, 60.0)
    assert mfa_phase._HTTP_TIMEOUT == 60.0


def test_mfa_marker_tuples_unchanged():
    assert mfa_phase._ACTIVATE_IDEMPOTENT_MARKERS == (
        "already", "active", "enabled", "duplicate", "exists",
    )
    assert mfa_phase._ENROLL_CONFLICT_MARKERS == (
        "already", "exists", "active", "enrolled", "duplicate",
    )
    assert "cloudflare" in mfa_phase._CF_CHALLENGE_MARKERS
    assert "just a moment" in mfa_phase._CF_CHALLENGE_MARKERS


@pytest.mark.parametrize("status,body,expected", [
    (200, '{"msg":"already enabled"}', True),
    (409, "factor exists", True),
    (400, "Duplicate", True),
    (500, "already active", False),
    (200, "ok", False),
    (400, "bad code", False),
])
def test_activate_idempotent(status, body, expected):
    assert mfa_phase._is_activate_idempotent_response(status, body) is expected


class _H(dict):
    def get(self, k, d=None):
        return super().get(k, d)


@pytest.mark.parametrize("status,body,headers,expected", [
    (403, "<html>Just a moment...</html>", {}, True),
    (503, "cloudflare", {}, True),
    (429, "", {"cf-mitigated": "challenge"}, True),
    (403, "plain forbidden", {}, False),
    (200, "<html>cloudflare</html>", {}, False),
])
def test_cf_challenge_detection(status, body, headers, expected):
    assert mfa_phase._is_cf_challenge(status, body, _H(headers)) is expected


class _Cookies:
    def __init__(self):
        self.items = []

    def set(self, name, value, domain=None, path="/"):
        self.items.append((name, value, domain, path))


class _Sess:
    def __init__(self):
        self.cookies = _Cookies()


def test_inject_session_cookies_filters_domains():
    s = _Sess()
    cookies = [
        {"name": "cf_clearance", "value": "a", "domain": ".chatgpt.com", "path": "/"},
        {"name": "__cf_bm", "value": "b", "domain": "openai.com"},
        {"name": "other", "value": "c", "domain": "example.com"},
        {"name": "nodomain", "value": "d"},
    ]
    n = mfa_phase._inject_session_cookies(s, cookies, log=lambda *_: None)
    assert n == 2
    assert [i[0] for i in s.cookies.items] == ["cf_clearance", "__cf_bm"]
    assert s.cookies.items[0][2] == ".chatgpt.com"
    assert s.cookies.items[1][3] == "/"
    assert mfa_phase._inject_session_cookies(s, None, log=lambda *_: None) == 0


# ── _datadog_trace_headers format ────────────────────────────────────

@settings(max_examples=50, deadline=None)
@given(st.integers(min_value=0, max_value=5))
def test_datadog_trace_headers_format(_):
    h = request_phase._datadog_trace_headers()
    assert set(h) == {
        "traceparent", "tracestate", "x-datadog-origin", "x-datadog-parent-id",
        "x-datadog-sampling-priority", "x-datadog-trace-id",
    }
    assert h["tracestate"] == "dd=s:1;o:rum"
    assert h["x-datadog-origin"] == "rum"
    assert h["x-datadog-sampling-priority"] == "1"
    assert h["x-datadog-trace-id"].isdigit() and h["x-datadog-parent-id"].isdigit()
    m = re.fullmatch(r"00-0000000000000000([0-9a-f]{16})-([0-9a-f]{16})-01", h["traceparent"])
    assert m
    assert int(m.group(1), 16) == int(h["x-datadog-trace-id"])
    assert int(m.group(2), 16) == int(h["x-datadog-parent-id"])


# ── mail provider polling interface ──────────────────────────────────

def test_mail_provider_poll_otp_signature():
    params = inspect.signature(mail_providers.MailProvider.poll_otp).parameters
    assert list(params) == [
        "self", "recipient", "started_at", "timeout_seconds",
        "poll_interval_seconds", "log",
    ]
    assert all(
        params[n].kind is inspect.Parameter.KEYWORD_ONLY
        for n in list(params)[1:]
    )


@pytest.mark.parametrize("cls_name", [
    "WorkerMailProvider", "OutlookMailProvider", "DongVanFBOutlookProvider",
    "GmailAdvancedProvider",
])
def test_providers_expose_async_poll_otp(cls_name):
    cls = getattr(mail_providers, cls_name)
    assert inspect.iscoroutinefunction(cls.poll_otp)
    params = inspect.signature(cls.poll_otp).parameters
    for n in ("recipient", "started_at", "timeout_seconds", "poll_interval_seconds", "log"):
        assert n in params


def test_extract_otp_unchanged():
    assert mail_providers._extract_otp("Your code is 123456", "") == "123456"
    assert mail_providers._extract_otp("none", "no digits") is None


# ── user_agent_profile derives from CHROME_MAJOR ─────────────────────

def test_ua_profile_derives_from_chrome_major():
    major = uap.CHROME_MAJOR
    assert major.isdigit()
    assert uap.CHROME_FULL == f"{major}.0.0.0"
    assert f"Chrome/{uap.CHROME_FULL} Safari/537.36" in uap.WINDOWS_USER_AGENT
    assert uap.WINDOWS_USER_AGENT.startswith("Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
    assert f'"Chromium";v="{major}"' in uap.SEC_CH_UA
    assert f'"Google Chrome";v="{major}"' in uap.SEC_CH_UA
    assert uap.SEC_CH_UA_MOBILE == "?0"
    assert uap.SEC_CH_UA_PLATFORM == '"Windows"'


def test_ua_profile_source_not_hardcoding_major_in_ua():
    src = (ROOT / "user_agent_profile.py").read_text(encoding="utf-8")
    assert 'f"Chrome/{CHROME_FULL}' in src
    assert "{CHROME_MAJOR}" in src


def test_common_headers_and_navigator_payload_consistent():
    h = uap.common_chrome_headers(referer="https://chatgpt.com/")
    assert h["User-Agent"] == uap.WINDOWS_USER_AGENT
    assert h["sec-ch-ua"] == uap.SEC_CH_UA
    payload = uap.sentinel_navigator_payload()
    assert payload["user_agent"] == uap.WINDOWS_USER_AGENT
    versions = {b["version"] for b in payload["sec_ch_ua_brands"] if b["brand"] in ("Chromium", "Google Chrome")}
    assert versions == {uap.CHROME_MAJOR}
