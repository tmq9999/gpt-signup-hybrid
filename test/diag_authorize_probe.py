"""Diag: với từng TLS token, chạy prime/csrf/signin rồi authorize GET (hop-by-hop, KHÔNG register).

Chạy: python test/diag_authorize_probe.py [rounds] [modes] [n_tokens]
  modes: cur (header hiện tại của _step_oauth_init), nav (đủ header navigation như browser)
In: token/mode -> prime status, authorize hop statuses (+ cf-mitigated khi 403), auth cookie names.
Không in proxy/token.
"""
from __future__ import annotations

import random
import re
import string
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import request_phase as rp  # noqa: E402

PROXY = ""
for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
    m = re.match(r"^\s*PROXY\s*=(.*)$", line)
    if m:
        raw = m.group(1).strip().strip('"').strip("'")
        if "://" not in raw:
            host, port, user, pw = raw.split(":")
            raw = f"http://{user}:{pw}@{host}:{port}"
        PROXY = raw
if not PROXY:
    raise SystemExit("PROXY not set")
SECRET = [p for p in re.split(r"[:@/]", PROXY) if len(p) >= 6]


def mask(t: str) -> str:
    for s in SECRET:
        t = t.replace(s, "***")
    return t


def quiet(_m) -> None:
    return None


def names(session, dom):
    return sorted(c.name for c in session.cookies.jar if dom in (c.domain or ""))


NAV = {
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "cross-site",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Priority": "u=0, i",
}


def probe(imp: str, mode: str) -> str:
    s = rp._create_session(proxy=PROXY, impersonate=imp)
    out = [f"{imp}/{mode}:"]
    try:
        csrf = rp._step_csrf(s, quiet)
        did = str(uuid.uuid4())
        email = "gsh" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10)) + "@hotmail.com"
        url = rp._step_auth_url(s, csrf, quiet, device_id=did, login_hint=email)
        hdr = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
               "Accept-Language": "en-US,en;q=0.9",
               "Referer": "https://chatgpt.com/auth/login", "User-Agent": rp.USER_AGENT,
               "sec-ch-ua": rp.SEC_CH_UA, "sec-ch-ua-mobile": rp.SEC_CH_UA_MOBILE,
               "sec-ch-ua-platform": rp.SEC_CH_UA_PLATFORM}
        if mode == "nav":
            hdr.update(NAV)
            hdr["Referer"] = "https://chatgpt.com/"
        hops = []
        if mode == "auto":
            ra = s.get(url, headers=hdr, timeout=30, allow_redirects=True)
            hops.append(f"auto-final={ra.status_code}{urlparse(str(ra.url)).path} redirects={ra.redirect_count}")
            out.append("authorize=" + ">".join(hops))
            out.append(f"auth-cookies={len(names(s, 'openai.com'))} has-session={'auth-session-minimized' in names(s, 'openai.com')}")
            return mask(" ".join(out))
        if mode == "warm":
            w = s.get("https://auth.openai.com/", headers=hdr, timeout=30, allow_redirects=False)
            hops.append(f"warm={w.status_code}")
        if mode == "retry":
            for k in range(3):
                r0 = s.get(url, headers=hdr, timeout=30, allow_redirects=False)
                hops.append(f"try{k}={r0.status_code}")
                if r0.status_code != 403:
                    break
                time.sleep(4)
        for _ in range(6):
            r = s.get(url, headers=hdr, timeout=30, allow_redirects=False)
            hops.append(f"{r.status_code}{urlparse(url).path}")
            if r.status_code == 403:
                hops.append("[cf-mitigated=%s body=%r]" % (r.headers.get("cf-mitigated"), (r.text or "")[:50]))
            loc = r.headers.get("location", "")
            if r.status_code in (301, 302, 303, 307, 308) and loc:
                url = urljoin(url, loc)
                continue
            break
        out.append("authorize=" + ">".join(hops))
        out.append(f"auth-cookies={len(names(s, 'openai.com'))}")
    except Exception as exc:
        out.append(f"ERR {type(exc).__name__}: {str(exc)[:80]}")
    finally:
        s.close()
    return mask(" ".join(out))


if __name__ == "__main__":
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    modes = sys.argv[2].split(",") if len(sys.argv) > 2 else ["cur"]
    ntok = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    for _ in range(rounds):
        for imp in rp._IMPERSONATE_CANDIDATES[:ntok]:
            for mode in modes:
                print(probe(imp, mode), flush=True)
                time.sleep(6)

