"""Retry cùng token khi Cloudflare 403 ở _prime_chatgpt_session / _step_csrf."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import request_phase as rp  # noqa: E402


class FakeSession:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = []
        self.cookies = SimpleNamespace(jar=[])

    def get(self, url, **kwargs):
        status = self.statuses[min(len(self.calls), len(self.statuses) - 1)]
        self.calls.append(url)
        return SimpleNamespace(status_code=status, json=lambda: {"csrfToken": "c" * 30})


@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(rp.time, "sleep", lambda s: calls.append(s))
    return calls


def test_prime_403_403_200_succeeds_same_session(sleeps):
    s = FakeSession([403, 403, 200])
    rp._prime_chatgpt_session(s, lambda *_: None)
    assert len(s.calls) == 3
    assert len(sleeps) == 2
    assert all(rp._CF_RETRY_DELAY_MIN_S <= w <= rp._CF_RETRY_DELAY_MAX_S for w in sleeps)


def test_prime_always_403_raises_marker_after_configured_attempts(sleeps):
    s = FakeSession([403])
    with pytest.raises(rp.RequestPhaseError, match="prime chatgpt session") as ei:
        rp._prime_chatgpt_session(s, lambda *_: None)
    assert len(s.calls) == rp._CF_RETRY_ATTEMPTS == 6
    assert len(sleeps) == rp._CF_RETRY_ATTEMPTS - 1
    assert rp._is_cloudflare_block_error(ei.value)


def test_csrf_403_403_200_succeeds(sleeps):
    s = FakeSession([200, 403, 403, 200])  # prime 200, csrf 403,403,200
    token = rp._step_csrf(s, lambda *_: None)
    assert token == "c" * 30
    assert len(s.calls) == 4
    assert len(sleeps) == 2


def test_csrf_always_403_raises_marker(sleeps):
    s = FakeSession([200] + [403] * 20)
    with pytest.raises(rp.RequestPhaseError, match="CSRF fetch") as ei:
        rp._step_csrf(s, lambda *_: None)
    assert len(s.calls) == 1 + rp._CF_RETRY_ATTEMPTS
    assert rp._is_cloudflare_block_error(ei.value)
