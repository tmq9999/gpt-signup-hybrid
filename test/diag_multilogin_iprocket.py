"""Diag proxy host:port:user:pass (env DIAG_PROXY, có {sid}): curl http/socks5 rồi Multilogin. Không in credential."""
from __future__ import annotations
import asyncio, dataclasses, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from curl_cffi import requests as cr  # noqa: E402
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import ProxyMode, load_multilogin_config, open_multilogin_signup_context  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


def curl_check(url: str, label: str) -> None:
    s = cr.Session(); s.trust_env = False
    s.proxies = {"http": url, "https": url}
    try:
        r = s.get("https://api.ipify.org?format=json", timeout=25)
        print(f"curl {label}: {r.status_code} {r.text[:50]}")
    except Exception as exc:
        print(f"curl {label} FAIL: {type(exc).__name__} {str(exc)[:120]}")


async def ml_check(url: str, label: str, config) -> None:
    try:
        async with open_multilogin_signup_context(config=config, proxy=url, viewport=(1280, 800), log=lambda m: None) as (ctx, _):
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto("https://api.ipify.org?format=json", wait_until="domcontentloaded", timeout=30000)
            print(f"multilogin {label}: OK {(await page.inner_text('body'))[:50]}")
    except Exception as exc:
        print(f"multilogin {label} FAIL: {str(exc).splitlines()[0][:140]}")


async def main() -> int:
    raw = os.environ["DIAG_PROXY"]
    http_url = materialize_proxy(raw)
    print("materialized:", http_url.split("://")[0], "sid substituted:", "{" not in http_url and "%7B" not in http_url)
    rest = http_url.split("://", 1)[1]
    curl_check(http_url, "http")
    curl_check("socks5h://" + rest, "socks5")
    engine = get_engine()
    try:
        base = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    config = dataclasses.replace(base, proxy_mode=ProxyMode.CUSTOM)
    await ml_check(http_url, "http", config)
    await ml_check("socks5://" + rest, "socks5", config)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
