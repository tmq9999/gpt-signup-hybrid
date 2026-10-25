"""Diag: gọi thẳng launcher /api/v3/profile/quick (không proxy) và in trường status của phản hồi lỗi.

Token đọc từ Settings Store, không in. Dùng khi SDK chỉ báo 'HTTP 400' mà không có lý do.
Chạy: python test/diag_multilogin_quick_error.py [automation]   (mặc định playwright)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import load_multilogin_config  # noqa: E402


def main() -> int:
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    base = config.launcher_url or "https://launcher.mlx.yt:45001"
    automation = sys.argv[1] if len(sys.argv) > 1 else "playwright"
    body = {"browser_type": "mimic", "os_type": "windows", "automation": automation,
            "is_headless": True, "parameters": {}}
    headers = {"Authorization": f"Bearer {config.token.get_secret_value()}", "Accept": "application/json"}
    with httpx.Client(timeout=120) as client:
        r = client.post(f"{base}/api/v3/profile/quick", json=body, headers=headers)
        print("HTTP", r.status_code)
        try:
            data = r.json()
        except ValueError:
            print("non-JSON body:", r.text[:300])
            return 1
        print("status:", json.dumps(data.get("status"), ensure_ascii=False))
        conn = data.get("data") or {}
        if r.status_code == 200 and conn.get("id"):
            client.get(f"{base}/api/v1/profile/stop/p/{conn['id']}", headers=headers)
            print("started + stopped profile", conn["id"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
