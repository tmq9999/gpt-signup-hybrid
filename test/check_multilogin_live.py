"""Kiểm tra chỉ đọc cấu hình Multilogin đã lưu trong Settings Store.

Chỉ gọi inspect_multilogin (launcher.version, proxies.user, proxies.isp_proxies).
Không gọi Generate Proxy, launcher.quick/start và không in token.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo
from multilogin_integration import (
    MultiloginIntegrationError,
    inspect_multilogin,
    load_multilogin_config,
)

_HINTS = {
    "token_missing": "Lưu automation token trong Settings → Multilogin.",
    "launcher_unavailable": "Hãy mở Multilogin desktop/agent rồi chạy lại.",
    "unauthorized": (
        "Token sai hoặc hết hạn (token phiên chỉ sống ~1 giờ); vào Settings → Multilogin → "
        "'Tạo automation token' để tạo automation token từ API token tạm."
    ),
}


async def main() -> int:
    engine = get_engine()
    try:
        repo = get_settings_repo(engine)
        try:
            config = load_multilogin_config(repo)
            status = await inspect_multilogin(config)
        except MultiloginIntegrationError as exc:
            hint = _HINTS.get(exc.code, "")
            print(f"MULTILOGIN_LIVE_FAIL code={exc.code} {exc} {hint}".rstrip())
            return 1
    finally:
        engine.close()
    print(
        "MULTILOGIN_LIVE_OK "
        f"launcher={status.launcher_version or 'unknown'} "
        f"traffic_bytes={status.traffic_bytes if status.traffic_bytes is not None else 'unknown'} "
        f"isp_proxies={len(status.isp_proxies)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
