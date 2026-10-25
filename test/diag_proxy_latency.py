"""Diag: độ trễ/tỉ lệ lỗi của proxy (env DIAG_PROXY, mỗi lần sid mới) tới auth.openai.com và chatgpt.com."""
from __future__ import annotations
import os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from curl_cffi import requests as cr  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402

raw = os.environ["DIAG_PROXY"]
for i in range(int(os.environ.get("DIAG_N", "10"))):
    url = materialize_proxy(raw)
    s = cr.Session(impersonate="chrome146"); s.trust_env = False
    s.proxies = {"http": url, "https": url}
    for target in ("https://auth.openai.com/", "https://chatgpt.com/"):
        t = time.monotonic()
        try:
            r = s.get(target, timeout=30)
            print(f"#{i} {target} {r.status_code} {time.monotonic() - t:.1f}s", flush=True)
        except Exception as exc:
            print(f"#{i} {target} FAIL {time.monotonic() - t:.1f}s {type(exc).__name__}", flush=True)
