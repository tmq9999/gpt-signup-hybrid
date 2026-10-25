"""Diag: sau khi Playwright attach (connect_over_cdp), cách điều hướng nào còn qua được 407 của HTTP proxy?
V1 /json/new sau attach | V2 ctx.new_page().goto | V3 page JS location.href | V4 CDP Page.navigate thủ công."""
from __future__ import annotations
import asyncio, os, sys
from pathlib import Path
import httpx
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from playwright.async_api import async_playwright  # noqa: E402
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import _build_client, build_profile_parameters, load_multilogin_config, parse_custom_proxy  # noqa: E402
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402

URL = "https://api.ipify.org/?format=json"


async def body_of(page) -> str:
    try:
        return (await page.inner_text("body"))[:40].replace("\n", " ")
    except Exception as exc:
        return "ERR " + str(exc)[:50]


async def variant(client, proxy, name: str) -> None:
    req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation="playwright",
                                is_headless=True, parameters=build_profile_parameters(proxy))
    conn = (await client.launcher.quick(req)).data
    base = f"http://127.0.0.1:{conn.port}"
    try:
        async with async_playwright() as pw:
            br = await pw.chromium.connect_over_cdp(base)
            ctx = br.contexts[0]
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            result = ""
            if name == "V1_json_new_after_attach":
                async with httpx.AsyncClient(trust_env=False) as h:
                    await h.put(f"{base}/json/new?{URL}")
                await asyncio.sleep(8)
                result = " | ".join([f"{p.url[:25]}={await body_of(p)}" for p in ctx.pages])
            elif name == "V2_new_page_goto":
                p2 = await ctx.new_page()
                try:
                    await p2.goto(URL, wait_until="domcontentloaded", timeout=20000)
                    result = await body_of(p2)
                except Exception as exc:
                    result = "FAIL " + str(exc).splitlines()[0][:60]
            elif name == "V3_js_location":
                await page.evaluate(f"location.href = '{URL}'")
                await asyncio.sleep(8)
                result = f"{page.url[:30]}={await body_of(page)}"
            elif name == "V4_cdp_page_navigate":
                s = await ctx.new_cdp_session(page)
                await s.send("Page.navigate", {"url": URL})
                await asyncio.sleep(8)
                result = f"{page.url[:30]}={await body_of(page)}"
            print(f"{name}: {result}", flush=True)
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
        for name in ("V1_json_new_after_attach", "V2_new_page_goto", "V3_js_location", "V4_cdp_page_navigate"):
            await variant(client, p, name)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
