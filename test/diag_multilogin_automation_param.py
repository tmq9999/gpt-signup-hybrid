"""Diag: tham số automation (playwright|puppeteer|selenium) của Quick Profile có ảnh hưởng 407 của HTTP proxy khi attach CDP không?"""
from __future__ import annotations
import asyncio, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from playwright.async_api import async_playwright  # noqa: E402
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import _build_client, build_profile_parameters, load_multilogin_config, parse_custom_proxy  # noqa: E402
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


async def one(client, proxy, automation: str, headless: bool) -> None:
    req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation=automation,
                                is_headless=headless, parameters=build_profile_parameters(proxy))
    tag = f"automation={automation} headless={headless}"
    try:
        conn = (await client.launcher.quick(req)).data
    except Exception as exc:
        print(f"{tag}: START FAIL {type(exc).__name__}", flush=True)
        return
    try:
        async with async_playwright() as pw:
            br = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{conn.port}")
            ctx = br.contexts[0]
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            try:
                await page.goto("https://api.ipify.org/?format=json", wait_until="domcontentloaded", timeout=25000)
                print(f"{tag}: OK {(await page.inner_text('body'))[:40]}", flush=True)
            except Exception as exc:
                print(f"{tag}: GOTO FAIL {str(exc).splitlines()[0][:70]}", flush=True)
    except Exception as exc:
        print(f"{tag}: ATTACH FAIL {type(exc).__name__} {str(exc).splitlines()[0][:70]}", flush=True)
    finally:
        await client.launcher.stop(str(conn.id))


async def main() -> int:
    p = parse_custom_proxy(materialize_proxy(os.environ["DIAG_PROXY"]))
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    async with _build_client(config) as client:
        for automation in ("playwright", "puppeteer", "selenium"):
            for headless in (True, False):
                await one(client, p, automation, headless)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
