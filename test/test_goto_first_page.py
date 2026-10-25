"""_goto_first_page: chỉ thử lại đúng lỗi ERR_INVALID_AUTH_CREDENTIALS của lần mở đầu."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_phase  # noqa: E402

AUTH_ERR = "Page.goto: net::ERR_INVALID_AUTH_CREDENTIALS at https://chatgpt.com/"


class _Page:
    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        self.calls = 0

    async def goto(self, url, **_kwargs):
        self.calls += 1
        if self.errors:
            raise RuntimeError(self.errors.pop(0))


class GotoFirstPageTest(unittest.IsolatedAsyncioTestCase):
    async def run_goto(self, errors: list[str]):
        page = _Page(errors)
        logs: list[str] = []

        async def no_sleep(_s):
            return None

        with patch.object(browser_phase.asyncio, "sleep", no_sleep):
            try:
                await browser_phase._goto_first_page(page, "https://chatgpt.com/", log=logs.append)
                outcome = None
            except RuntimeError as exc:
                outcome = str(exc)
        return page, logs, outcome

    async def test_retries_once_then_succeeds(self) -> None:
        page, logs, outcome = await self.run_goto([AUTH_ERR])
        self.assertIsNone(outcome)
        self.assertEqual(page.calls, 2)
        self.assertEqual(len(logs), 1)

    async def test_gives_up_after_max_attempts(self) -> None:
        page, _, outcome = await self.run_goto([AUTH_ERR] * 5)
        self.assertEqual(outcome, AUTH_ERR)
        self.assertEqual(page.calls, browser_phase._PROXY_AUTH_RETRY_ATTEMPTS)

    async def test_connection_closed_is_retried(self) -> None:
        page, _, outcome = await self.run_goto([AUTH_ERR, "Page.goto: net::ERR_CONNECTION_CLOSED at x"])
        self.assertIsNone(outcome)
        self.assertEqual(page.calls, 3)

    async def test_other_errors_are_not_retried(self) -> None:
        page, _, outcome = await self.run_goto(["Page.goto: net::ERR_NAME_NOT_RESOLVED"])
        self.assertEqual(outcome, "Page.goto: net::ERR_NAME_NOT_RESOLVED")
        self.assertEqual(page.calls, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
