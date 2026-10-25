"""Mở Multilogin Quick Profile (HIỆN cửa sổ, is_headless=False), gắn Playwright qua CDP rồi goto thử.

Chạy:
  python IamTest/test_cdp.py                         # không proxy
  TEST_PROXY="host:port:user:pass" python IamTest/test_cdp.py          # proxy http (có {sid} cũng được)
  TEST_PROXY="socks5://user:pass@host:port" python IamTest/test_cdp.py
Tùy chọn:
  --no-attach   chỉ mở trình duyệt, KHÔNG gắn Playwright (để so sánh)
  --url URL     trang mở thử (mặc định https://api.ipify.org/?format=json)
  --no-wait     không chờ Enter, đóng profile ngay sau khi thử
  --headless    chạy ẩn (mặc định hiện cửa sổ)
Token Multilogin lấy từ Settings Store. Không in token/proxy.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright  # noqa: E402

from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import (  # noqa: E402
    _build_client,
    build_profile_parameters,
    load_multilogin_config,
    parse_custom_proxy,
)
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


def _arg(name: str, default: str | None = None) -> str | None:
    if name in sys.argv:
        i = sys.argv.index(name)
        return sys.argv[i + 1] if i + 1 < len(sys.argv) else default
    return default


async def main() -> int:
    attach = "--no-attach" not in sys.argv
    wait = "--no-wait" not in sys.argv
    headless = "--headless" in sys.argv
    url = _arg("--url", "https://api.ipify.org/?format=json")

    raw_proxy = os.environ.get("TEST_PROXY", "").strip()
    proxy = parse_custom_proxy(materialize_proxy(raw_proxy)) if raw_proxy else None
    print(f"proxy: {'none' if proxy is None else f'{proxy.type}://{proxy.host}:{proxy.port} (auth={bool(proxy.username)})'}")

    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()

    request = QuickProfileV3Request(
        browser_type="mimic",
        os_type="windows",
        automation="playwright",
        is_headless=False,  # mặc định hiện cửa sổ để quan sát; --headless để ẩn
        parameters=build_profile_parameters(proxy),
    )
    async with _build_client(config) as client:
        connection = (await client.launcher.quick(request)).data
        print(f"profile_id={connection.id} cdp_port={connection.port}")
        try:
            if attach:
                async with async_playwright() as pw:
                    browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{connection.port}")
                    ctx = browser.contexts[0]
                    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                    print(f"attached, contexts={len(browser.contexts)} pages={len(ctx.pages)}")
                    for attempt in (1, 2, 3):
                        try:
                            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                            print(f"goto #{attempt} OK:", (await page.inner_text("body"))[:80].replace("\n", " "))
                            break
                        except Exception as exc:
                            print(f"goto #{attempt} FAIL:", str(exc).splitlines()[0][:120])
                            await asyncio.sleep(2)
                            # Trình duyệt thật đang hiện gì sau lỗi?
                            try:
                                body = (await page.inner_text("body"))[:80].replace("\n", " ")
                            except Exception as read_exc:
                                body = f"(đọc body lỗi: {type(read_exc).__name__})"
                            print(f"   sau lỗi: url={page.url[:60]} body={body}")
                    if wait:
                        await asyncio.to_thread(input, "Enter để đóng profile... ")
            else:
                print(f"không attach Playwright; tự mở {url} trong cửa sổ Mimic để xem")
                if wait:
                    await asyncio.to_thread(input, "Enter để đóng profile... ")
        finally:
            await client.launcher.stop(str(connection.id))
            print("profile stopped")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
