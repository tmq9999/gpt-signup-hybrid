"""Smoke-check the same persistent Camoufox launch shape used by signup."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from camoufox.async_api import AsyncCamoufox


PROFILE_DIR = Path(__file__).parent / ".camoufox_smoke_profile"


async def main() -> None:
    shutil.rmtree(PROFILE_DIR, ignore_errors=True)
    camoufox = AsyncCamoufox(
        headless=True,
        persistent_context=True,
        user_data_dir=str(PROFILE_DIR),
        os=["windows"],
        locale="en-US",
    )
    context = None
    try:
        context = await asyncio.wait_for(camoufox.__aenter__(), timeout=30)
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("about:blank")
        print(f"CAMOUFOX_SMOKE_OK url={page.url} pages={len(context.pages)}")
    finally:
        if context is not None:
            await camoufox.__aexit__(None, None, None)
        shutil.rmtree(PROFILE_DIR, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
