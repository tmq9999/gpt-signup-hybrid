"""Test đọc/xuất cookie phiên của request_phase với curl_cffi jar THẬT (offline)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from curl_cffi import requests

from request_phase import _export_chatgpt_cookies, _read_session_token_cookie

TOK = "__Secure-next-auth.session-token"


def _sess():
    return requests.Session(impersonate="chrome146")


def test_chunks_joined_in_order_and_exported():
    s = _sess()
    s.cookies.set(TOK + ".1", "BBB", domain=".chatgpt.com", secure=True)
    s.cookies.set(TOK + ".0", "AAA", domain=".chatgpt.com", secure=True)
    s.cookies.set("plain", "1", domain="chatgpt.com")
    assert _read_session_token_cookie(s) == "AAABBB"
    out = {c["name"]: c for c in _export_chatgpt_cookies(s)}
    assert set(out) == {TOK + ".0", TOK + ".1", "plain"}
    assert out[TOK + ".0"]["secure"] is True
    assert out["plain"]["secure"] is False
    assert set(out["plain"]) == {"name", "value", "domain", "path", "secure"}


def test_base_cookie_preferred():
    s = _sess()
    s.cookies.set(TOK, "FULL", domain=".chatgpt.com")
    s.cookies.set(TOK + ".0", "X", domain=".chatgpt.com")
    assert _read_session_token_cookie(s) == "FULL"


def test_other_domains_filtered_and_no_conflict():
    s = _sess()
    s.cookies.set("oai-did", "a", domain=".openai.com")
    s.cookies.set("oai-did", "b", domain=".chatgpt.com")
    s.cookies.set(TOK, "OTHER", domain=".evil.com")
    assert _read_session_token_cookie(s) == ""
    names = [(c["name"], c["domain"]) for c in _export_chatgpt_cookies(s)]
    assert names == [("oai-did", ".chatgpt.com")]


def test_empty_jar_gives_empty_token_and_cookies():
    s = _sess()
    assert _read_session_token_cookie(s) == ""
    assert _export_chatgpt_cookies(s) == []


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
