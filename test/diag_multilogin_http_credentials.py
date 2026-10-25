"""Diag: quick profile + http proxy, so sánh is_headless True/False (env DIAG_PROXY). Không in credential."""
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


async def run(client, proxy, headless: bool) -> None:
    req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation="playwright",
                                is_headless=headless, parameters=build_profile_parameters(proxy))
    conn = (await client.launcher.quick(req)).data
    pid = getattr(conn, "profile_id", None) or getattr(conn, "id", None)
    try:
        async with async_playwright() as pw:
            br = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{conn.port}")
            ctx = await br.new_context(http_credentials={"username": proxy.username, "password": proxy.password})
            page = await ctx.new_page()
            try:
                await page.goto("https://api.ipify.org?format=json", wait_until="domcontentloaded", timeout=30000)
                print(f"{proxy.type} headless={headless}: OK", (await page.inner_text("body"))[:40])
            except Exception as exc:
                print(f"{proxy.type} headless={headless}: FAIL", str(exc).splitlines()[0][:100])
    finally:
        if pid:
            await client.launcher.stop(str(pid))


async def main() -> int:
    p = parse_custom_proxy(materialize_proxy(os.environ["DIAG_PROXY"]))
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    async with _build_client(config) as client:
        for headless in (True,):
            await run(client, p, headless)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

