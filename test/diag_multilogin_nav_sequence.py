"""Diag: sau khi attach, mỗi lần goto qua HTTP proxy có auth: lỗi bao nhiêu lần, trang có tự load sau lỗi không?
Chỉ lần đầu fail (race lúc khởi động) hay lần nào cũng fail? (env TEST_PROXY)"""
from __future__ import annotations
import asyncio, os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from playwright.async_api import async_playwright  # noqa: E402
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import _build_client, build_profile_parameters, load_multilogin_config, parse_custom_proxy  # noqa: E402
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402

URLS = ["https://api.ipify.org/?format=json", "https://example.com/", "https://api.ipify.org/?format=json"]


async def main() -> int:
    p = parse_custom_proxy(materialize_proxy(os.environ["TEST_PROXY"]))
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    async with _build_client(config) as client:
        req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation="playwright",
                                    is_headless=True, parameters=build_profile_parameters(p))
        conn = (await client.launcher.quick(req)).data
        t0 = time.monotonic()
        try:
            async with async_playwright() as pw:
                br = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{conn.port}")
                ctx = br.contexts[0]
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                warmup = float(os.environ.get("WARMUP", "0"))
                if warmup:
                    print(f"warmup {warmup}s sau attach", flush=True)
                    await asyncio.sleep(warmup)
                for i, url in enumerate(URLS, 1):
                    t = time.monotonic()
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        result = "goto OK"
                    except Exception as exc:
                        result = "goto FAIL " + str(exc).splitlines()[0][-45:]
                    await asyncio.sleep(2)
                    try:
                        title = (await page.title())[:30]
                    except Exception:
                        title = "?"
                    print(f"#{i} +{time.monotonic() - t0:4.1f}s {url[8:30]:22} {result:55} | after 2s: url={page.url[8:34]} title={title!r}", flush=True)
        finally:
            await client.launcher.stop(str(conn.id))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
