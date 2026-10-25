"""Diag: tỉ lệ 403 của GET https://chatgpt.com/auth/login theo (TLS token x UA).

Với mỗi token Chrome của curl_cffi, thử UA 'match' (cùng major với token) và/hoặc UA cố định (--ua-major).
Mỗi ô: N request, MỖI request một session mới (jar trống). Không proxy (IP hiện tại). Không đăng nhập, không tạo gì.
Chạy: python test/diag_prime_403_matrix.py [N] [--tokens chrome146,chrome145] [--ua-modes match,155]
  --ua-modes: 'match' = UA cùng major với token; số (vd 155) = UA major cố định. Mặc định: tất cả token x (match, CHROME_MAJOR).
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from curl_cffi import requests as cr
from curl_cffi.requests import BrowserType

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import user_agent_profile as uap  # noqa: E402

URL = "https://chatgpt.com/auth/login"


def ua_for(major: str) -> tuple[str, str]:
    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          f"Chrome/{major}.0.0.0 Safari/537.36")
    sec = f'"Chromium";v="{major}", "Google Chrome";v="{major}", "Not(A:Brand";v="24"'
    return ua, sec


def run_cell(token: str, ua: str, sec: str, n: int) -> str:
    codes = []
    for _ in range(n):
        s = cr.Session(impersonate=token)
        s.trust_env = False
        try:
            r = s.get(URL, timeout=30, headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "User-Agent": ua, "sec-ch-ua": sec, "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
                "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
                "Sec-Fetch-User": "?1", "Upgrade-Insecure-Requests": "1",
            })
            codes.append(r.status_code)
        except Exception as exc:
            codes.append(type(exc).__name__[:10])
        finally:
            s.close()
        time.sleep(2)
    ok = sum(1 for c in codes if c == 200)
    return f"200x{ok}/{n} codes={codes}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("n", nargs="?", type=int, default=5)
    ap.add_argument("--tokens", default="", help="danh sách token, phẩy; mặc định 7 token Chrome mới nhất")
    ap.add_argument("--ua-modes", default="", help="'match' hoặc major cố định, phẩy; mặc định match + CHROME_MAJOR")
    args = ap.parse_args()
    if args.tokens:
        tokens = args.tokens.split(",")
    else:
        tokens = [b.value for b in BrowserType if re.fullmatch(r"chrome\d+a?", b.value)]
        tokens.sort(key=lambda t: int(re.sub(r"\D", "", t)), reverse=True)
        tokens = tokens[:7]
    modes = args.ua_modes.split(",") if args.ua_modes else ["match", uap.CHROME_MAJOR]
    print("tokens:", tokens, "ua-modes:", modes, flush=True)
    for tok in tokens:
        for mode in modes:
            ver = re.sub(r"\D", "", tok) if mode == "match" else mode
            ua, sec = ua_for(ver)
            print(f"{tok:10s} UA={ver} ({mode}): {run_cell(tok, ua, sec, args.n)}", flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())