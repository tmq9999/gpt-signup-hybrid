"""Preflight LIVE (chỉ đọc) cho cả 3 proxy mode Multilogin với token trong Settings Store.

Không gọi Generate Proxy, không mở browser, không mua mail. Không in token/proxy.
"""
from __future__ import annotations

import asyncio
import dataclasses
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import (  # noqa: E402
    MultiloginIntegrationError,
    ProxyMode,
    load_multilogin_config,
    preflight,
)


def env_proxy() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            raw = m.group(1).strip().strip('"').strip("'")
            if "://" in raw:
                return raw
            host, port, user, pw = raw.split(":")
            return f"http://{user}:{pw}@{host}:{port}"
    return ""


async def run_case(label: str, config, proxy: str | None) -> bool:
    try:
        await preflight(config, request_proxy=proxy)
    except MultiloginIntegrationError as exc:
        print(f"{label}: {exc.code} ({exc})")
        return False
    print(f"{label}: OK")
    return True


async def main() -> int:
    engine = get_engine()
    try:
        base = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    results = [
        await run_case("custom (no proxy)", dataclasses.replace(base, proxy_mode=ProxyMode.CUSTOM), None),
        await run_case("custom (proxy from .env)", dataclasses.replace(base, proxy_mode=ProxyMode.CUSTOM), env_proxy()),
        await run_case("custom (bad proxy)", dataclasses.replace(base, proxy_mode=ProxyMode.CUSTOM), "nonsense"),
        await run_case("residential", dataclasses.replace(base, proxy_mode=ProxyMode.MULTILOGIN_RESIDENTIAL), None),
        await run_case("isp (nothing selected)", dataclasses.replace(base, proxy_mode=ProxyMode.MULTILOGIN_ISP), None),
    ]
    # Mong đợi: 3 OK đầu/residential, bad proxy -> invalid_proxy, isp -> proxy_not_found
    expected = [True, True, False, True, False]
    print("EXPECTED_PATTERN_OK" if results == expected else f"UNEXPECTED {results}")
    return 0 if results == expected else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))