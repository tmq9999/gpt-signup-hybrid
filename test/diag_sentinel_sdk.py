"""Diag: tải sentinel sdk.js qua proxy (env DIAG_PROXY, mỗi lần sid mới) để xem có bị chặn/chậm không."""
from __future__ import annotations
import os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from curl_cffi import requests as cr  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402

raw = os.environ["DIAG_PROXY"]
targets = ("https://sentinel.openai.com/backend-api/sentinel/sdk.js", "https://chatgpt.com/backend-api/sentinel/sdk.js")
for i in range(int(os.environ.get("DIAG_N", "6"))):
    url = materialize_proxy(raw) if raw else None
    for target in targets:
        s = cr.Session(impersonate="chrome146"); s.trust_env = False
        if url:
            s.proxies = {"http": url, "https": url}
        t = time.monotonic()
        try:
            r = s.get(target, timeout=30)
            print(f"#{i} {target.split('/')[2]} {r.status_code} {len(r.content)}B {time.monotonic() - t:.1f}s", flush=True)
        except Exception as exc:
            print(f"#{i} {target.split('/')[2]} FAIL {type(exc).__name__} {time.monotonic() - t:.1f}s", flush=True)
