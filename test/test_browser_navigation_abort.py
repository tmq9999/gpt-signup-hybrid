"""Regression checks for transient Playwright navigation-abort errors."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from _browser_retry import is_navigation_abort_error
import browser_phase
from browser_phase import _navigate_authorize


class _FakePage:
    def __init__(self) -> None:
        self.goto_calls: list[tuple[str, dict[str, object]]] = []

    async def goto(self, url: str, **kwargs: object) -> None:
        self.goto_calls.append((url, kwargs))


class _FakeContext:
    def __init__(self) -> None:
        self.page = _FakePage()

    async def new_page(self) -> _FakePage:
        return self.page


def main() -> int:
    aborted = RuntimeError(
        "Error: Page.goto: NS_BINDING_ABORTED; maybe frame was detached?"
    )
    assert is_navigation_abort_error(aborted), (
        "Camoufox NS_BINDING_ABORTED must be classified as a retryable navigation abort"
    )

    unrelated = RuntimeError("Page.goto: HTTP 403")
    assert not is_navigation_abort_error(unrelated)

    browser_phase_source = (ROOT / "browser_phase.py").read_text(encoding="utf-8")
    assert "_is_navigation_abort_error(exc)" in browser_phase_source
    assert hasattr(browser_phase, "_is_navigation_abort_error")
    assert 'page.goto(authorize_url, wait_until="commit", timeout=60000)' in browser_phase_source

    async def check_fresh_auth_page() -> None:
        ctx = _FakeContext()
        page = await _navigate_authorize(
            ctx,
            "https://auth.openai.com/api/accounts/authorize?state=test",
            log=lambda _message: None,
        )
        assert page is ctx.page
        assert page.goto_calls == [
            (
                "https://auth.openai.com/api/accounts/authorize?state=test",
                {"wait_until": "commit", "timeout": 60000},
            )
        ]

    asyncio.run(check_fresh_auth_page())

    print("[PASS] navigation-abort handling", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
