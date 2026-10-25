"""Test _step_oauth_init: retry Cloudflare 403 + yêu cầu cookie auth-session-minimized."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import request_phase as rp  # noqa: E402

AUTH_URL = "https://auth.openai.com/oauth/authorize?x=1"


def _cookie(name, value, domain):
    return SimpleNamespace(name=name, value=value, domain=domain)


class _Jar(list):
    pass


class FakeSession:
    """get() trả response theo kịch bản; mỗi response có thể thêm cookie vào jar."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.jar = _Jar()
        self.cookies = SimpleNamespace(jar=self.jar)

    def get(self, url, **kwargs):
        status, new_cookies = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        self.jar.extend(new_cookies)
        return SimpleNamespace(status_code=status)


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(rp.time, "sleep", lambda s: calls.append(s))
    return calls


AUTH_COOKIES = [
    _cookie("auth-session-minimized", "tok", "auth.openai.com"),
    _cookie("oai-did", "did-openai", ".openai.com"),
]


def test_retry_after_403_then_success(sleeps):
    s = FakeSession([(403, []), (403, []), (200, AUTH_COOKIES)])
    did = rp._step_oauth_init(s, AUTH_URL, lambda *_: None)
    assert s.calls == 3
    assert sleeps == [rp._AUTHORIZE_RETRY_DELAY] * 2
    assert did == "did-openai"


def test_all_403_raises(sleeps):
    s = FakeSession([(403, [])])
    with pytest.raises(rp.RequestPhaseError, match="authorize failed"):
        rp._step_oauth_init(s, AUTH_URL, lambda *_: None)
    assert s.calls == rp._AUTHORIZE_MAX_ATTEMPTS == 6
    assert len(sleeps) == rp._AUTHORIZE_MAX_ATTEMPTS - 1


def test_200_without_auth_cookie_raises(sleeps):
    s = FakeSession([(200, [_cookie("oai-did", "d", ".openai.com")])])
    with pytest.raises(rp.RequestPhaseError, match="auth-session-minimized"):
        rp._step_oauth_init(s, AUTH_URL, lambda *_: None)
    assert s.calls == 1 and sleeps == []


def test_cloudflare_marker_recognized_and_unrelated_403_ignored():
    assert rp._is_cloudflare_block_error(rp.RequestPhaseError("authorize failed: HTTP 403 (no auth-session-minimized cookie)"))
    assert rp._is_rotatable_error(rp.RequestPhaseError("authorize failed: HTTP 200 (no auth-session-minimized cookie)"))
    assert rp._is_cloudflare_block_error(rp.RequestPhaseError("prime chatgpt session: HTTP 403"))
    assert not rp._is_cloudflare_block_error(rp.RequestPhaseError("stripe HTTP 403 forbidden"))


def test_device_id_from_openai_domain_when_conflict(sleeps):
    s = FakeSession([(200, [
        _cookie("oai-did", "did-chatgpt", "chatgpt.com"),
        _cookie("oai-did", "did-openai", ".openai.com"),
        _cookie("auth-session-minimized", "tok", "auth.openai.com"),
    ])])
    assert rp._step_oauth_init(s, AUTH_URL, lambda *_: None) == "did-openai"


def test_uuid_fallback_when_oai_did_absent(sleeps):
    s = FakeSession([(200, [_cookie("auth-session-minimized", "tok", "auth.openai.com")])])
    did = rp._step_oauth_init(s, AUTH_URL, lambda *_: None)
    assert len(did) == 36
