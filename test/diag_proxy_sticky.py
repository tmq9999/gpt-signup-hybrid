"""Diag: sticky session của proxy có giữ IP không? 1 sid, N request cách nhau DIAG_GAP giây (env DIAG_PROXY)."""
from __future__ import annotations
import os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from curl_cffi import requests as cr  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402

url = materialize_proxy(os.environ["DIAG_PROXY"])  # 1 sid cố định
n, gap = int(os.environ.get("DIAG_N", "20")), float(os.environ.get("DIAG_GAP", "4"))
ips: list[str] = []
for i in range(n):
    s = cr.Session(); s.trust_env = False
    s.proxies = {"http": url, "https": url}
    t = time.monotonic()
    try:
        ip = s.get("https://api.ipify.org?format=json", timeout=20).json()["ip"]
    except Exception as exc:
        ip = f"ERR:{type(exc).__name__}"
    ips.append(ip)
    print(f"#{i} {ip} {time.monotonic() - t:.1f}s", flush=True)
    time.sleep(gap)
print("distinct:", len(set(ips)), "of", n)
