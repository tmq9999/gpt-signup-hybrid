"""Diag Phase 2 TLS: curl_cffi GET chatgpt.com/api/auth/session qua proxy (PROXY trong .env, {sid} cố định).
Lặp N lần với cùng 1 sid để xem curl (35) có tái hiện không. Không in credential.
"""
from __future__ import annotations
import re
import sys
import time
from pathlib import Path
from curl_cffi import requests as cr
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from user_agent_profile import CURL_IMPERSONATE_PRIMARY, WINDOWS_USER_AGENT  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


def env_proxy() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    raise SystemExit("PROXY not set")


def main() -> int:
    url = materialize_proxy(env_proxy())
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    for reuse in (True, False):
        s = cr.Session(impersonate=CURL_IMPERSONATE_PRIMARY)
        s.trust_env = False
        s.proxies = {"http": url, "https": url}
        print(f"--- session reuse={reuse}")
        for i in range(n):
            if not reuse:
                s = cr.Session(impersonate=CURL_IMPERSONATE_PRIMARY)
                s.trust_env = False
                s.proxies = {"http": url, "https": url}
            t = time.monotonic()
            try:
                r = s.get("https://chatgpt.com/api/auth/session",
                          headers={"User-Agent": WINDOWS_USER_AGENT, "Accept": "application/json"}, timeout=30)
                print(f"#{i} HTTP {r.status_code} {time.monotonic()-t:.1f}s")
            except Exception as exc:
                print(f"#{i} FAIL {type(exc).__name__}: {str(exc)[:110]} {time.monotonic()-t:.1f}s")
            try:
                r = s.get("https://api.ipify.org?format=json", timeout=20)
                print(f"   ip {r.text[:40]}")
            except Exception as exc:
                print(f"   ip FAIL {type(exc).__name__}: {str(exc)[:80]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())