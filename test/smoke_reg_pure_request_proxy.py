"""Smoke LIVE: signup pure_request qua PROXY trong .env, combo hotmail lấy từ smoke_reg_pure_request.

CẢNH BÁO: tạo account ChatGPT thật + tiêu 1 OTP của combo. Không in proxy/mật khẩu/token.
Chạy: python test/smoke_reg_pure_request_proxy.py [combo_index] [noproxy]
"""
from __future__ import annotations

import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "test"))

from models import SignupRequest  # noqa: E402
from signup import run_signup  # noqa: E402
from smoke_reg_pure_request import COMBOS  # noqa: E402
from check_proxy_env import load_proxy, normalize  # noqa: E402

_PROXY_URL = normalize(load_proxy())
_SECRET_PARTS = [p for p in re.split(r"[:@/]", _PROXY_URL) if len(p) >= 6]


def _mask(text: str) -> str:
    for part in _SECRET_PARTS:
        text = text.replace(part, "***")
    return text


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {_mask(str(msg))}", flush=True)


async def main() -> int:
    args = [a for a in sys.argv[1:] if a != "noproxy"]
    use_proxy = "noproxy" not in sys.argv[1:]
    idx = int(args[0]) if args else 1
    combo = COMBOS[max(1, min(idx, len(COMBOS))) - 1]
    email = combo.split("|", 1)[0].strip()
    log(f"=== SMOKE pure_request proxy={use_proxy} — combo #{idx} email={email} ===")
    request = SignupRequest(
        email=email,
        mail_provider="outlook",
        outlook_combo=combo,
        reg_mode="pure_request",
        proxy=_PROXY_URL if use_proxy else None,
        otp_timeout_seconds=180.0,
        otp_poll_interval_seconds=5.0,
    )
    t0 = datetime.now()
    result = await run_signup(request, log=log)
    dt = (datetime.now() - t0).total_seconds()
    if result.success:
        log(f"[PASS] reg OK in {dt:.1f}s user_id={result.user_id} "
            f"session_token={'yes' if result.session_token else 'no'} "
            f"access_token={'yes' if result.access_token else 'no'}")
        return 0
    log(f"[FAIL] reg FAILED in {dt:.1f}s error={result.error}")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))