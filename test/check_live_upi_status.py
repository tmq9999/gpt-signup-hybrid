"""Read-only live monitor for currently running UPI jobs on 127.0.0.1:8083.
Does NOT modify config or jobs. Never prints secrets.
"""
from __future__ import annotations

import re
import httpx

BASE = "http://127.0.0.1:8083"


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=15.0) as c:
        html = c.get("/").text
        token = re.search(r'<meta\s+name="auth-token"\s+content="([^"]*)"', html).group(1)
        hdrs = {"X-API-Token": token}
        jobs = c.get("/api/upi/jobs", headers=hdrs).json().get("jobs", [])
        counts: dict[str, int] = {}
        qr_count = 0
        for j in jobs:
            st = j.get("status", "?")
            counts[st] = counts.get(st, 0) + 1
            if j.get("has_qr") or j.get("payment_link"):
                qr_count += 1
        print(f"Total jobs: {len(jobs)} | Status counts: {counts} | QR/Link produced: {qr_count}", flush=True)

        for j in jobs[:10]:
            jid = j["id"]
            full = c.get(f"/api/upi/jobs/{jid}", headers=hdrs).json()
            print(
                f"\n--- Job {jid} | {j.get('email')} | status={j.get('status')} | amount={j.get('amount')} "
                f"| rail={j.get('rail')} | has_qr={j.get('has_qr')} | link={j.get('payment_link')} "
                f"| err={j.get('error')} ---",
                flush=True,
            )
            for ln in (full.get("log_lines") or [])[-18:]:
                print(" ", ln, flush=True)
            if full.get("confirm_attempts"):
                print("  confirm_attempts:", full.get("confirm_attempts")[-2:], flush=True)
            if full.get("approve_attempts"):
                print("  approve_attempts (last 3):", full.get("approve_attempts")[-3:], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
