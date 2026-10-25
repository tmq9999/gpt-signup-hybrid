"""Offline: activate 2FA trong page thử lại khi Cloudflare chặn (403 HTML), dừng ngay khi lỗi JSON."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mfa_phase  # noqa: E402

ENROLL = {"secret": "JBSWY3DPEHPK3PXP", "factor": {"id": "f-1"}, "session_id": "s-1"}


def fake_requests(activate_responses):
    calls = {"activate": 0}

    async def _req(page, *, method, path, body, token):
        if path == "/api/auth/session":
            return 200, json.dumps({"accessToken": "tok"})
        if path.endswith("/mfa/enroll"):
            return 200, json.dumps(ENROLL)
        calls["activate"] += 1
        return activate_responses[calls["activate"] - 1]

    return _req, calls


async def no_sleep(_s):
    return None


class ActivateRetryTest(unittest.TestCase):
    def run_enable(self, responses):
        req, calls = fake_requests(responses)
        with patch.object(mfa_phase, "_page_request", req), patch.object(mfa_phase.asyncio, "sleep", no_sleep):
            try:
                return asyncio.run(mfa_phase.enable_2fa_in_page(object(), log=lambda _m: None)), calls
            except mfa_phase.MfaError as exc:
                return exc, calls

    def test_cf_403_then_ok(self) -> None:
        result, calls = self.run_enable([(403, "<html>cf</html>"), (200, "{}")])
        self.assertIsInstance(result, dict)
        self.assertTrue(result["activated"])
        self.assertEqual(calls["activate"], 2)

    def test_cf_403_all_attempts_keeps_partial(self) -> None:
        result, calls = self.run_enable([(403, "<html>cf</html>")] * 3)
        self.assertIsInstance(result, mfa_phase.MfaError)
        self.assertEqual(result.partial_state["secret"], "JBSWY3DPEHPK3PXP")
        self.assertEqual(calls["activate"], 3)

    def test_json_error_not_retried(self) -> None:
        result, calls = self.run_enable([(400, '{"error":"invalid_code"}')])
        self.assertIsInstance(result, mfa_phase.MfaError)
        self.assertEqual(calls["activate"], 1)


if __name__ == "__main__":
    unittest.main()