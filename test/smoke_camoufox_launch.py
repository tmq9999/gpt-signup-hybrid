"""Smoke-check Camoufox stealth launch shapes & Sentinel isolated-world probe."""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from _camoufox_compat import build_camoufox_stealth_kwargs, ensure_camoufox_compat
from browser_phase import _SENTINEL_READY_PROBE_JS

ensure_camoufox_compat()

from camoufox.async_api import AsyncCamoufox


PROFILE_DIR = Path(__file__).parent / ".camoufox_smoke_profile"


async def _check_persistent_fixed_screen() -> None:
    """Exact launch shape used by browser_phase.py / session_phase.py (random_screen=False)."""
    shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    stealth_kwargs = build_camoufox_stealth_kwargs(
        headless=True,
        random_screen=False,
        viewport_width=1440,
        viewport_height=800,
        has_proxy=False,
    )
    camoufox = AsyncCamoufox(
        headless=True,
        persistent_context=True,
        user_data_dir=str(PROFILE_DIR),
        os=["windows"],
        ignore_https_errors=False,
        geoip=False,
        **stealth_kwargs,
    )
    context = None
    try:
        context = await asyncio.wait_for(camoufox.__aenter__(), timeout=30)
        page1 = context.pages[0] if context.pages else await context.new_page()
        await asyncio.wait_for(page1.goto("about:blank"), timeout=15)
        page2 = await asyncio.wait_for(context.new_page(), timeout=15)
        await asyncio.wait_for(page2.goto("about:blank"), timeout=15)
        fp = await page2.evaluate(
            "() => ({innerW: window.innerWidth, innerH: window.innerHeight, "
            "screenW: screen.width, screenH: screen.height, availH: screen.availHeight, "
            "platform: navigator.platform})"
        )
        assert fp["screenH"] != 885, f"fake 885px screen height leaked: {fp}"
        assert fp["availH"] <= fp["screenH"], f"invalid availHeight: {fp}"

        # Verify Sentinel readiness probe + delayed SPA password hydration inside Camoufox
        await page2.set_content(
            "<html><body><div id='root'></div>"
            "<script>"
            "setTimeout(() => {"
            "  const inp = document.createElement('input');"
            "  inp.type = 'password'; inp.name = 'password';"
            "  document.getElementById('root').appendChild(inp);"
            "  const f = document.createElement('iframe');"
            "  f.src = 'about:blank#sentinel/frame.html';"
            "  document.body.appendChild(f);"
            "}, 1200);"
            "</script></body></html>"
        )
        from browser_phase import _PASSWORD_INPUT_SELECTORS, _wait_visible_locator

        pw_loc = await _wait_visible_locator(page2, _PASSWORD_INPUT_SELECTORS, timeout_seconds=5.0)
        assert pw_loc is not None, "_wait_visible_locator failed to wait for delayed SPA password input"
        ready = await page2.evaluate(_SENTINEL_READY_PROBE_JS)
        assert ready is True, "_SENTINEL_READY_PROBE_JS failed in Camoufox isolated world"
        print(f"[PASS] persistent_fixed_screen pages={len(context.pages)} fp={fp} delayed_pw=True probe={ready}")
    finally:
        if context is not None:
            await camoufox.__aexit__(None, None, None)
        shutil.rmtree(PROFILE_DIR, ignore_errors=True)


async def _check_persistent_random_screen() -> None:
    """Launch shape when browser_random_screen=True."""
    shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    stealth_kwargs = build_camoufox_stealth_kwargs(
        headless=True,
        random_screen=True,
        viewport_width=1440,
        viewport_height=800,
        has_proxy=False,
    )
    camoufox = AsyncCamoufox(
        headless=True,
        persistent_context=True,
        user_data_dir=str(PROFILE_DIR),
        os=["windows"],
        geoip=False,
        **stealth_kwargs,
    )
    context = None
    try:
        context = await asyncio.wait_for(camoufox.__aenter__(), timeout=30)
        page1 = context.pages[0] if context.pages else await context.new_page()
        await asyncio.wait_for(page1.goto("about:blank"), timeout=15)
        page2 = await asyncio.wait_for(context.new_page(), timeout=15)
        await asyncio.wait_for(page2.goto("about:blank"), timeout=15)
        dims = await page2.evaluate("() => [window.innerWidth, window.innerHeight, screen.width, screen.height]")
        print(f"[PASS] persistent_random_screen pages={len(context.pages)} dims={dims}")
    finally:
        if context is not None:
            await camoufox.__aexit__(None, None, None)
        shutil.rmtree(PROFILE_DIR, ignore_errors=True)


async def _check_non_persistent_browser() -> None:
    """Non-persistent launch shape used by codex_auth/runner.py."""
    camoufox = AsyncCamoufox(
        headless=True,
        locale="en-US",
        geoip=False,
    )
    browser = None
    try:
        browser = await asyncio.wait_for(camoufox.__aenter__(), timeout=30)
        page = await asyncio.wait_for(browser.new_page(), timeout=15)
        await asyncio.wait_for(page.goto("about:blank"), timeout=15)
        ua = await page.evaluate("() => navigator.userAgent")
        print(f"[PASS] non_persistent_browser ua={ua[:60]}...")
    finally:
        if browser is not None:
            await camoufox.__aexit__(None, None, None)


async def main() -> None:
    await _check_persistent_fixed_screen()
    await _check_persistent_random_screen()
    await _check_non_persistent_browser()
    print("CAMOUFOX_SMOKE_OK")


if __name__ == "__main__":
    asyncio.run(main())
