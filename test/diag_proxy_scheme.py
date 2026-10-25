"""Diag: PROXY trong .env nói HTTP hay SOCKS5? Thử CONNECT qua http/socks5/socks5h, in status (che creds)."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi import requests as cr

ROOT = Path(__file__).resolve().parent.parent


def raw_proxy() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            raw = m.group(1).strip().strip('"').strip("'")
            if "://" in raw:
                return raw
            host, port, user, pw = raw.split(":", 3)
            return f"http://{user}:{pw}@{host}:{port}"
    raise SystemExit("PROXY not set")


raw = raw_proxy()
sp = urlsplit(raw)
secrets = [s for s in (sp.username, sp.password, sp.hostname) if s]
for scheme in ("http", "socks5", "socks5h"):
    url = f"{scheme}://{sp.username}:{sp.password}@{sp.hostname}:{sp.port}"
    try:
        r = cr.get("https://api.ipify.org?format=json", proxies={"http": url, "https": url}, timeout=20, impersonate="chrome146")
        print(f"{scheme}: HTTP {r.status_code} {r.text[:40]}")
    except Exception as exc:
        msg = str(exc)
        for s in secrets:
            msg = msg.replace(s, "***")
        print(f"{scheme}: FAIL {type(exc).__name__}: {msg[:110]}")