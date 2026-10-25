"""Diag: Quick Profile Multilogin + PROXY trong .env, mở https://api.ipify.org (không mua mail).

In cấu trúc proxy gửi đi (che username/password), rồi kết quả điều hướng.
"""
from __future__ import annotations

import asyncio
import dataclasses
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import (  # noqa: E402
    ProxyMode,
    load_multilogin_config,
    open_multilogin_signup_context,
    parse_custom_proxy,
)


def env_proxy_raw() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    raise SystemExit("PROXY not set")


async def main() -> int:
    raw = env_proxy_raw()
    if "://" not in raw:
        host, port, user, pw = raw.split(":", 3)
        raw = f"http://{user}:{pw}@{host}:{port}"
    scheme = sys.argv[1] if len(sys.argv) > 1 else "http"
    raw = scheme + "://" + raw.split("://", 1)[1]
    sp = urlsplit(raw)
    parsed = parse_custom_proxy(raw)
    print(f"raw: scheme={sp.scheme} port={sp.port} user_len={len(sp.username or '')} pw_len={len(sp.password or '')} "
          f"pw_has_pct={'%' in (sp.password or '')} user_has_pct={'%' in (sp.username or '')}")
    print(f"sent: type={parsed.type} host_len={len(parsed.host)} port={parsed.port} "
          f"user_len={len(parsed.username)} pw_len={len(parsed.password)} "
          f"user_changed_by_unquote={parsed.username != (sp.username or '')} pw_changed_by_unquote={parsed.password != (sp.password or '')}")
    engine = get_engine()
    try:
        base = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    config = dataclasses.replace(base, proxy_mode=ProxyMode.CUSTOM)
    try:
        async with open_multilogin_signup_context(
            config=config, proxy=raw, headless=False, viewport=(1280, 800), log=lambda m: print("  " + m),
        ) as (ctx, pid):
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            try:
                await page.goto("https://api.ipify.org?format=json", wait_until="domcontentloaded", timeout=30000)
                print("goto OK:", (await page.inner_text("body"))[:60])
            except Exception as exc:
                print("goto FAIL:", str(exc).splitlines()[0][:160])
    except Exception as exc:
        print("context FAIL:", type(exc).__name__, str(exc)[:160])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))