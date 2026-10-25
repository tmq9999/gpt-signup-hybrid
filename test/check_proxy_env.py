"""Kiểm tra PROXY trong .env: định dạng, IP thoát và khả năng chạm chatgpt.com. Không in proxy."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi import requests as cr

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from user_agent_profile import CURL_IMPERSONATE_PRIMARY, WINDOWS_USER_AGENT  # noqa: E402


def load_proxy() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    raise SystemExit("PROXY not set in .env")


def normalize(raw: str) -> str:
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
        return ("socks5h://" + rest) if scheme == "socks5" else raw
    parts = raw.split(":")
    if len(parts) == 4:  # host:port:user:pass
        host, port, user, pw = parts
        return f"http://{user}:{pw}@{host}:{port}"
    if len(parts) == 2:
        return f"http://{raw}"
    raise SystemExit(f"unrecognized proxy format ({len(parts)} parts)")


def main() -> int:
    raw = load_proxy()
    url = normalize(raw)
    sp = urlsplit(url)
    print(f"proxy scheme={sp.scheme} host_len={len(sp.hostname or '')} port={sp.port} has_auth={bool(sp.username)}")
    s = cr.Session(impersonate=CURL_IMPERSONATE_PRIMARY)
    s.trust_env = False
    s.proxies = {"http": url, "https": url}
    try:
        r = s.get("https://api.ipify.org?format=json", timeout=25)
        print("exit-ip http", r.status_code, r.text[:60])
    except Exception as exc:
        print("exit-ip FAIL", type(exc).__name__, str(exc).replace(sp.password or "\0", "***")[:200])
        return 1
    try:
        r = s.get("https://chatgpt.com/auth/login", headers={"User-Agent": WINDOWS_USER_AGENT}, timeout=30)
        print("chatgpt.com/auth/login http", r.status_code, "cf-ray" if "cf-ray" in {k.lower() for k in r.headers} else "")
    except Exception as exc:
        print("chatgpt FAIL", type(exc).__name__, str(exc).replace(sp.password or "\0", "***")[:200])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())