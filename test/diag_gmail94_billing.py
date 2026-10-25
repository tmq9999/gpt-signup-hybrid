"""Diag READ-ONLY: vì sao Gmail94 trừ 2000/email trong khi giá niêm yết 1000.

Chỉ gọi GET /profile, GET /services và (tùy chọn) GET /otp/read. KHÔNG gọi otp/create.
SDK không có endpoint list-orders/history/transactions nên không thể tra trạng thái
đơn/hoàn tiền; script in toàn bộ field thô (extra="allow") để xem server có trả thêm
price/cost/refund hay không.

Chạy:
  python test/diag_gmail94_billing.py                 # profile + services
  python test/diag_gmail94_billing.py --read-otp      # thêm otp/read cho các order đã biết
  python test/diag_gmail94_billing.py --read-otp --order <id> ...
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo  # noqa: E402
from gmail94_integration import GMAIL94_SERVICE, Gmail94Client  # noqa: E402

KNOWN_ORDERS = ("6adcc111c6c29", "6adcc7e43f424")
_HIDDEN = {"token", "api_key", "email", "password", "otp", "otps"}


def _api_key() -> str:
    engine = get_engine()
    try:
        key = get_settings_repo(engine).get("mail_mode.gmail94_api_key")
    finally:
        engine.close()
    if not isinstance(key, str) or not key.strip():
        raise SystemExit("GMAIL94_NOT_CONFIGURED")
    return key.strip()


def _safe(payload: object) -> object:
    if isinstance(payload, dict):
        return {k: ("<hidden>" if str(k).lower() in _HIDDEN else _safe(v)) for k, v in payload.items()}
    if isinstance(payload, list):
        return [_safe(v) for v in payload]
    return payload


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--read-otp", action="store_true")
    parser.add_argument("--order", action="append", default=[])
    args = parser.parse_args()
    orders = tuple(args.order) or KNOWN_ORDERS

    async with Gmail94Client(_api_key()) as client:
        profile = await client.transport.request_json("GET", "profile", idempotent=True)
        print("profile raw (hidden keys masked):", _safe(profile))

        services = await client.transport.request_json("GET", "services", authenticated=False, idempotent=True)
        data = services.get("data", [])
        print(f"services: {len(data)} items; top-level keys={sorted(k for k in services if k != 'data')}")
        for item in data:
            if item.get("slug") == GMAIL94_SERVICE:
                print("service chatgpt raw:", item)
        print("service price list:", sorted((i.get("slug"), str(i.get("price"))) for i in data))

        if not args.read_otp:
            print("otp/read skipped (use --read-otp)")
            return 0
        for order_id in orders:
            payload = await client.transport.request_json(
                "GET",
                "otp/read",
                params={"order_id": order_id, "service": GMAIL94_SERVICE},
                idempotent=True,
            )
            otps = payload.get("otps")
            print(
                f"order {order_id}: keys={sorted(payload)} otp_received={bool(payload.get('otp'))} "
                f"otps_count={len(otps) if isinstance(otps, list) else None} is_new={payload.get('is_new')} "
                f"extra={_safe({k: v for k, v in payload.items() if k not in ('otp', 'otps', 'is_new')})}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
