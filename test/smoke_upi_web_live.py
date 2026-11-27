"""Live verification of running Web UI server on 127.0.0.1:8083 + DB E2E readiness check.

Run:
    .\\.venv\\Scripts\\python.exe test/smoke_upi_web_live.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BASE = "http://127.0.0.1:8083"


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=15.0) as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200, f"GET / status={r_idx.status_code}"
        html = r_idx.text
        for elem_id in ("upi-verify-toggle", "upi-mandate-toggle", "upi-browser-fb-toggle"):
            assert elem_id in html, f"missing {elem_id} in index.html"

        m = re.search(r'<meta\s+name="auth-token"\s+content="([^"]*)"', html)
        assert m and m.group(1), "missing embedded loopback auth-token"
        token = m.group(1)
        headers = {"X-API-Token": token}

        # GET /api/upi/config
        r_cfg = client.get("/api/upi/config", headers=headers)
        assert r_cfg.status_code == 200, f"GET /api/upi/config status={r_cfg.status_code}"
        cfg = r_cfg.json()
        for key in (
            "confirm_mode",
            "passive_captcha_enabled",
            "browser_approve_fallback",
            "verify_instructions",
            "local_mandate_enabled",
        ):
            assert key in cfg, f"missing {key} in /api/upi/config response: {cfg}"
        print(f"[PASS] GET /api/upi/config :: confirm_mode={cfg['confirm_mode']} verify={cfg['verify_instructions']} mandate={cfg['local_mandate_enabled']} browser_fb={cfg['browser_approve_fallback']}", flush=True)

        # POST /api/upi/config round-trip write-through
        r_set = client.post(
            "/api/upi/config",
            headers=headers,
            json={"verify_instructions": False, "confirm_mode": "inline"},
        )
        assert r_set.status_code == 200, r_set.text
        assert r_set.json()["verify_instructions"] is False
        assert r_set.json()["confirm_mode"] == "inline"

        # Restore production defaults
        r_restore = client.post(
            "/api/upi/config",
            headers=headers,
            json={
                "confirm_mode": "pm_id",
                "verify_instructions": True,
                "local_mandate_enabled": True,
                "browser_approve_fallback": True,
                "passive_captcha_enabled": True,
            },
        )
        assert r_restore.status_code == 200, r_restore.text
        assert r_restore.json()["confirm_mode"] == "pm_id"
        assert r_restore.json()["verify_instructions"] is True
        print("[PASS] POST /api/upi/config write-through & restore defaults OK", flush=True)

        # Check proxy pool status (without printing credentials)
        r_pool = client.get("/api/proxy/pool", headers=headers)
        pool_info = r_pool.json() if r_pool.status_code == 200 else {}
        proxies = pool_info.get("proxies") or []
        print(f"[INFO] Configured proxies in DB: count={len(proxies)} mode={pool_info.get('rotation_mode')}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
