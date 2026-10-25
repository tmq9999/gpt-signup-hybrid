"""fetch trong page (2FA inline) không được treo vô hạn: evaluate treo -> TimeoutError sau hạn."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mfa_phase  # noqa: E402


class _HangingPage:
    def __init__(self) -> None:
        self.args = None

    async def evaluate(self, _js, args):
        self.args = args
        await asyncio.sleep(3600)


class _OkPage:
    async def evaluate(self, _js, args):
        return {"status": 200, "text": "{}"}


class PageFetchTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def test_hanging_evaluate_times_out(self) -> None:
        page = _HangingPage()
        with patch.object(mfa_phase, "_PAGE_FETCH_TIMEOUT_SECONDS", 0.1):
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(
                    mfa_phase._page_request(page, method="GET", path="/x", body=None, token=None),
                    timeout=10,
                )
        self.assertEqual(page.args["timeoutMs"], 100)

    async def test_js_has_abort_controller(self) -> None:
        self.assertIn("AbortController", mfa_phase._PAGE_FETCH_JS)
        self.assertIn("signal", mfa_phase._PAGE_FETCH_JS)

    async def test_access_token_retried_after_timeout(self) -> None:
        calls = {"n": 0}

        class _FlakyPage:
            async def evaluate(self, _js, args):
                calls["n"] += 1
                if calls["n"] == 1:
                    await asyncio.sleep(3600)
                return {"status": 500, "text": "stop"}  # dừng sau khi lấy token lần 2

        logs: list[str] = []
        with patch.object(mfa_phase, "_PAGE_FETCH_TIMEOUT_SECONDS", 0.1):
            with self.assertRaises(mfa_phase.MfaError):
                await mfa_phase.enable_2fa_in_page(_FlakyPage(), log=logs.append)
        self.assertEqual(calls["n"], mfa_phase._PAGE_TOKEN_ATTEMPTS)
        self.assertTrue(any("(2/2)" in line for line in logs))

    async def test_ok_response(self) -> None:
        self.assertEqual(
            await mfa_phase._page_request(_OkPage(), method="GET", path="/x", body=None, token=None),
            (200, "{}"),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
