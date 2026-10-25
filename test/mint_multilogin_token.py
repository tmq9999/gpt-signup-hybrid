"""Đổi MULTILOGIN_TOKEN tạm trong .env thành automation token và lưu vào Settings Store.

Dùng đúng hàm của dự án (multilogin_integration.mint_automation_token). Không in token.
Chạy: python test/mint_multilogin_token.py [expiry=1mo]
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import MultiloginIntegrationError, mint_automation_token  # noqa: E402


def env_value(name: str) -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(rf"^\s*{name}\s*=(.*)$", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return ""


def jwt_exp(token: str) -> int | None:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload)).get("exp"))
    except Exception:
        return None


async def main() -> int:
    expiry = sys.argv[1] if len(sys.argv) > 1 else "1mo"
    temp = env_value("MULTILOGIN_TOKEN")
    if not temp:
        print("MULTILOGIN_TOKEN not set in .env")
        return 1
    exp = jwt_exp(temp)
    if exp is not None:
        left = exp - time.time()
        print(f"temp token expires in {left / 60:.0f} min" if left > 0 else f"temp token EXPIRED {-left / 3600:.1f} h ago")
        if left <= 0:
            return 2
    try:
        minted = await mint_automation_token(temp, expiry)
    except MultiloginIntegrationError as exc:
        print(f"MINT FAILED code={exc.code} {exc}")
        return 1
    engine = get_engine()
    try:
        repo = get_settings_repo(engine)
        repo.set("multilogin.token", minted)
        if repo.get("multilogin.proxy_mode") is None:
            repo.set("multilogin.proxy_mode", "custom")
    finally:
        engine.close()
    print(f"MINT OK expiry={expiry} stored token_len={len(minted)} last4={minted[-4:]} differs_from_temp={minted != temp}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))