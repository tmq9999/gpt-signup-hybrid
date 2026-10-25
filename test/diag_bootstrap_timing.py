"""Diag: thời gian + số lần xoay token / retry 403 của rp._bootstrap_with_tls_rotation.

Không proxy, không mail, không tạo account (chỉ GET/POST bootstrap tới auth_url + oauth init).
Chạy: python test/diag_bootstrap_timing.py [RUNS=6] [PAUSE_S=25]
"""
from __future__ import annotations

import random
import string
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import request_phase as rp  # noqa: E402


def main() -> int:
    runs = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    pause = float(sys.argv[2]) if len(sys.argv) > 2 else 25.0
    rows = []
    for i in range(1, runs + 1):
        retries_403 = 0
        rotations = 0

        def log(msg: str) -> None:
            nonlocal retries_403, rotations
            if "403, retrying" in msg:
                retries_403 += 1
            if "fingerprint rotation" in msg:
                rotations += 1

        hint = "diag" + "".join(random.choices(string.ascii_lowercase + string.digits, k=8)) + "@example.com"
        t0 = time.time()
        token = cookie = "-"
        status = "ok"
        try:
            session, _did, _url = rp._bootstrap_with_tls_rotation(None, log, login_hint=hint)
            token = str(getattr(session, "impersonate", "?"))
            cookie = str(any(c.name == "auth-session-minimized" for c in session.cookies.jar))
            session.close()
        except Exception as exc:
            status = f"FAIL {type(exc).__name__}: {str(exc)[:60]}"
        dt = time.time() - t0
        rows.append((i, dt, token, retries_403, rotations, cookie, status))
        print(f"run={i} secs={dt:.1f} token={token} retries403={retries_403} rotations={rotations} "
              f"auth_cookie={cookie} {status}", flush=True)
        if i < runs:
            time.sleep(pause)
    oks = [r for r in rows if r[6] == "ok"]
    print(f"SUMMARY ok={len(oks)}/{len(rows)} mean_secs={sum(r[1] for r in rows) / len(rows):.1f} "
          f"mean_retries403={sum(r[3] for r in rows) / len(rows):.1f} "
          f"mean_rotations={sum(r[4] for r in rows) / len(rows):.1f}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
