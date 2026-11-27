"""Live E2E smoke test for UPI QR & AutoPay Mandate creation.

Usage:
    # Auto-picks proxy pool from SQLite Settings Store if --proxy omitted:
    .\\.venv\\Scripts\\python.exe test/smoke_upi_e2e.py --combo "email|password|totp_secret"

    # Or explicit Indian residential proxy:
    .\\.venv\\Scripts\\python.exe test/smoke_upi_e2e.py \\
        --combo "email|password|totp_secret" \\
        --proxy "host:port:user:pass" \\
        --proxy-from-step 1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_db_proxies() -> list[str]:
    try:
        from db import get_engine, get_settings_repo

        repo = get_settings_repo(get_engine())
        pool = repo.get("proxy.pool")
        if isinstance(pool, list):
            return [str(x).strip() for x in pool if str(x).strip()]
    except Exception:
        pass
    return []


async def _run(args: argparse.Namespace) -> int:
    from web.upi_runner import run_upi_qr_probe

    parts = [p.strip() for p in args.combo.split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        print("[ERROR] --combo phải có dạng email|password[|totp_secret]", file=sys.stderr)
        return 2
    email, password = parts[0], parts[1]
    secret = parts[2] if len(parts) >= 3 and parts[2] else None

    proxies = [args.proxy.strip()] if args.proxy else _load_db_proxies()
    out_qr = Path(args.qr_out)

    print("=== Live UPI E2E Smoke ===", flush=True)
    print(f"  account         : {email}", flush=True)
    print(f"  proxy_pool_size : {len(proxies)}", flush=True)
    print(f"  proxy_from_step : {args.proxy_from_step}", flush=True)
    print(f"  qr_out          : {out_qr}", flush=True)
    print("==========================", flush=True)

    res = await run_upi_qr_probe(
        email=email,
        password=password,
        secret=secret,
        proxy_pool=proxies,
        approve_retries=args.approve_retries,
        qr_out_path=out_qr,
        log=lambda line: print(line, flush=True),
        restart_threshold=args.restart_threshold,
        max_restarts=args.max_restarts,
        proxy_from_step=args.proxy_from_step,
        approve_retry_delay=args.delay,
        confirm_mode=args.confirm_mode,
        passive_captcha_enabled=not args.no_passive_captcha,
        browser_approve_fallback=not args.no_browser_fallback,
        verify_instructions=not args.no_verify,
        local_mandate_enabled=not args.no_mandate,
    )
    summary = res.to_dict()
    print("\n=== Result Summary ===", flush=True)
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
    return 0 if res.ok else 1


def main() -> int:
    p = argparse.ArgumentParser(description="Live E2E smoke test for UPI QR generation.")
    p.add_argument("--combo", required=True, help="email|password[|totp_secret]")
    p.add_argument("--proxy", default="", help="Proxy line/URL (defaults to proxy.pool in SQLite)")
    p.add_argument("--proxy-from-step", type=int, default=3, choices=range(1, 7))
    p.add_argument("--approve-retries", type=int, default=15)
    p.add_argument("--delay", type=float, default=3.0)
    p.add_argument("--restart-threshold", type=int, default=1)
    p.add_argument("--max-restarts", type=int, default=3)
    p.add_argument("--confirm-mode", choices=("pm_id", "inline"), default="pm_id")
    p.add_argument("--qr-out", default=str(ROOT / "runtime" / "upi_smoke_qr.png"))
    p.add_argument("--no-verify", action="store_true")
    p.add_argument("--no-mandate", action="store_true")
    p.add_argument("--no-passive-captcha", action="store_true")
    p.add_argument("--no-browser-fallback", action="store_true")
    return asyncio.run(_run(p.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
