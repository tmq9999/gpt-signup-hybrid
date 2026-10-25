"""Diag: có phải Playwright (connect_over_cdp) làm hỏng auth HTTP proxy? Mở tab bằng /json/new TRƯỚC khi attach Playwright."""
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


async def main() -> int:
    p = parse_custom_proxy(materialize_proxy(os.environ["DIAG_PROXY"]))
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    async with _build_client(config) as client:
        req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation="playwright",
                                    is_headless=True, parameters=build_profile_parameters(p))
        conn = (await client.launcher.quick(req)).data
        pid = getattr(conn, "profile_id", None) or getattr(conn, "id", None)
        base = f"http://127.0.0.1:{conn.port}"
        try:
            async with httpx.AsyncClient(trust_env=False) as h:
                r = await h.put(f"{base}/json/new?https://api.ipify.org/?format=json")
                print("json/new status", r.status_code)
            await asyncio.sleep(8)
            async with async_playwright() as pw:
                br = await pw.chromium.connect_over_cdp(base)
                for pg in br.contexts[0].pages:
                    try:
                        body = (await pg.inner_text("body"))[:60]
                    except Exception as exc:
                        body = "ERR " + str(exc)[:50]
                    print("page", pg.url[:40], "|", body.replace("\n", " "))
        finally:
            if pid:
                await client.launcher.stop(str(pid))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
