"""Smoke LIVE: mua 1 email Gmail94 (TRẢ TIỀN) rồi reg pure_request.

API key đọc từ Settings Store (mail_mode.gmail94_api_key), không in ra.
Chạy:
  python test/smoke_reg_gmail94.py inspect          # chỉ xem số dư/giá, không mua
  python test/smoke_reg_gmail94.py buy [proxy]      # MUA 1 email + reg (mặc định không proxy)
Email/order_id được in ngay sau khi mua để không mất đơn nếu reg lỗi.
"""
from __future__ import annotations

import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo  # noqa: E402
from gmail94_integration import Gmail94Gateway, Gmail94IntegrationError, Gmail94MailProvider  # noqa: E402
from models import SignupRequest  # noqa: E402
from signup import run_signup  # noqa: E402


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _proxy_url() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            raw = m.group(1).strip().strip('"').strip("'")
            if "://" in raw:
                return raw
            host, port, user, pw = raw.split(":")
            return f"http://{user}:{pw}@{host}:{port}"
    raise SystemExit("PROXY not set in .env")


def _api_key() -> str:
    engine = get_engine()
    try:
        key = get_settings_repo(engine).get("mail_mode.gmail94_api_key")
    finally:
        engine.close()
    if not isinstance(key, str) or not key.strip():
        raise SystemExit("GMAIL94_NOT_CONFIGURED: lưu API key trong Settings → Gmail94 trước")
    return key.strip()


async def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "inspect"
    use_proxy = "proxy" in sys.argv[2:]
    gateway = Gmail94Gateway(_api_key())
    try:
        status = await gateway.inspect()
    except Gmail94IntegrationError as exc:
        log(f"inspect FAIL code={exc.code} {exc}")
        return 1
    log(f"Gmail94 account={status.account_name} balance={status.balance} "
        f"price={status.service_price} available={status.service_available}")
    if mode != "buy":
        return 0
    if not status.service_available or status.balance < status.service_price:
        log("Không đủ điều kiện mua (service/số dư)")
        return 1

    log("MUA 1 email Gmail94 ...")
    purchase = await gateway.purchase_email()
    log(f"PURCHASED email={purchase.email} order_id={purchase.order_id} service={purchase.service}")

    request = SignupRequest(
        email=purchase.email,
        mail_provider="gmail94",
        reg_mode="pure_request",
        proxy=_proxy_url() if use_proxy else None,
        otp_timeout_seconds=240.0,
        otp_poll_interval_seconds=5.0,
    )
    provider = Gmail94MailProvider(gateway, order_id=purchase.order_id, service=purchase.service)
    t0 = datetime.now()
    result = await run_signup(request, log=log, mail_provider_override=provider)
    dt = (datetime.now() - t0).total_seconds()
    if result.success:
        log(f"[PASS] reg OK in {dt:.1f}s user_id={result.user_id} "
            f"session_token={'yes' if result.session_token else 'no'} "
            f"access_token={'yes' if result.access_token else 'no'} "
            f"2fa={'yes' if result.two_factor else 'no'}")
        names = sorted({c.get('name', '?') + '@' + (c.get('domain') or '?') for c in (result.cookies or [])})
        log(f"cookies in result ({len(names)}): {names}")
        return 0
    log(f"[FAIL] reg FAILED in {dt:.1f}s error={result.error}")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))