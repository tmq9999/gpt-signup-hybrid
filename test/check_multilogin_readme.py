"""Kiểm tra README mô tả đúng tích hợp Multilogin và không còn nhắc GPM."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")

REQUIRED = [
    "Multilogin signup mode",
    "Multilogin Local Launcher + Cloud API",
    "multilogin_integration",
    "Proxy tự dùng",
    "Multilogin Residential",
    "Multilogin ISP",
    "multilogin.token",
    "Settings Store",
    "token_missing", "launcher_unavailable", "unauthorized", "invalid_proxy",
    "proxy_not_found", "proxy_expired", "proxy_in_use", "proxy_traffic_exhausted",
    "proxy_generate_failed", "profile_start_failed", "cdp_connect_failed",
]


def main() -> int:
    missing = [s for s in REQUIRED if s not in README]
    gpm = re.search(r"gpm", README, re.IGNORECASE)
    if missing:
        print(f"README_MISSING: {missing}")
        return 1
    if gpm:
        print(f"README_HAS_GPM at offset {gpm.start()}")
        return 1
    print("MULTILOGIN_README_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
