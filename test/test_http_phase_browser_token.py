"""Phase 2 dùng access_token từ browser, không gọi curl_cffi; thiếu token thì fallback curl_cffi."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import http_phase  # noqa: E402
from models import BrowserHandoff, SignupRequest  # noqa: E402

TOK = "__Secure-next-auth.session-token"


def _handoff(**kw) -> BrowserHandoff:
    return BrowserHandoff(
        cookies=[{"name": TOK, "value": "SESSION", "domain": ".chatgpt.com", "path": "/", "secure": True}],
        state_param="s", device_id="d", auth_session_logging_id="l",
        callback_url="https://chatgpt.com/api/auth/callback/openai?code=x&state=s",
        **kw,
    )


def _request() -> SignupRequest:
    return SignupRequest(email="a@example.com", password="ValidPassword123!", name="A B", birthdate="1995-06-15")


class HttpPhaseBrowserTokenTest(unittest.TestCase):
    def test_browser_token_skips_curl(self) -> None:
        def boom(**_kw):
            raise AssertionError("không được tạo curl_cffi session")
        with patch.object(http_phase, "_build_session", boom):
            out = asyncio.run(http_phase.run_http_phase(
                request=_request(), handoff=_handoff(access_token="AT", user_id="user-1"), log=lambda _m: None,
            ))
        self.assertEqual(out["access_token"], "AT")
        self.assertEqual(out["user_id"], "user-1")
        self.assertEqual(out["session_token"], "SESSION")

    def test_missing_token_falls_back_to_curl(self) -> None:
        calls: list[str] = []

        def fake_fetch(**_kw):
            calls.append("fetch")
            return "AT2", "user-2"
        with patch.object(http_phase, "_fetch_access_token", fake_fetch):
            out = asyncio.run(http_phase.run_http_phase(
                request=_request(), handoff=_handoff(), log=lambda _m: None,
            ))
        self.assertEqual(calls, ["fetch"])
        self.assertEqual(out["access_token"], "AT2")


if __name__ == "__main__":
    unittest.main()