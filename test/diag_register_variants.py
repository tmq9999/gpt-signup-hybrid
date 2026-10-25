"""Diag 409 invalid_state: 1 lần chạy = 1 variant = 1 POST user/register (không OTP, không tạo account).

Chạy: python test/diag_register_variants.py <variant> [variant...]
Variant (có thể ghép bằng dấu '+', vd: manual+evpage):
  base      flow hiện tại (rp._bootstrap_with_tls_rotation + GET create-account/password + register)
  manual    bootstrap thủ công, authorize GET theo từng hop (không auto-redirect), log hop/cookie
  evpage    sau authorize: GET /email-verification (như browser R0030), KHÔNG GET create-account/password
  nopwpage  bỏ GET /create-account/password
  slid      thêm auth_session_logging_id vào signin/openai (như traffic R0028)
  hdrs      register thêm Sec-Fetch-*, Accept */* , x-openai-document-navigation-id, x-access-flow-invocation-id
  noorigin  register KHÔNG gửi header datadog/traceparent
Không in proxy/mật khẩu/token. Chỉ in tên cookie, status, path.
"""
from __future__ import annotations

import base64
import json
import random
import re
import string
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import request_phase as rp  # noqa: E402
import user_agent_profile as uap  # noqa: E402


def _load_proxy() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*PROXY\s*=(.*)$", line)
        if m:
            raw = m.group(1).strip().strip('"').strip("'")
            if "://" in raw:
                return raw
            host, port, user, pw = raw.split(":")
            return f"http://{user}:{pw}@{host}:{port}"
    raise SystemExit("PROXY not set")


PROXY = _load_proxy()
SECRET = [p for p in re.split(r"[:@/]", PROXY) if len(p) >= 6]


def mask(t: str) -> str:
    for s in SECRET:
        t = t.replace(s, "***")
    return t


def log(m) -> None:
    print("  " + mask(str(m))[:200], flush=True)


def cookie_names(session, domain_part: str) -> list[str]:
    out = []
    for c in session.cookies.jar:
        if domain_part in (c.domain or ""):
            out.append(c.name)
    return sorted(out)


def cookie_val(session, name: str, domain_part: str = "") -> str:
    for c in session.cookies.jar:
        if c.name == name and domain_part in (c.domain or ""):
            return c.value
    return ""


def short(v: str) -> str:
    return (v[:8] + "…") if v else "<none>"


def manual_authorize(session, auth_url: str, retry: bool = False) -> str:
    """GET authorize theo từng hop, log status + Location path + Set-Cookie names. Trả URL cuối."""
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://chatgpt.com/auth/login",
        "User-Agent": rp.USER_AGENT,
        "sec-ch-ua": rp.SEC_CH_UA,
        "sec-ch-ua-mobile": rp.SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": rp.SEC_CH_UA_PLATFORM,
    }
    url = auth_url
    for hop in range(8):
        resp = session.get(url, headers=headers, timeout=30, allow_redirects=False)
        tries = 0
        while retry and resp.status_code == 403 and tries < 6:
            tries += 1
            log(f"hop{hop} 403 cf-mitigated={resp.headers.get('cf-mitigated')} retry {tries}/6")
            time.sleep(3)
            resp = session.get(url, headers=headers, timeout=30, allow_redirects=False)
        loc = resp.headers.get("location", "")
        sc = []
        try:
            for k, v in resp.headers.multi_items():
                if k.lower() == "set-cookie":
                    sc.append(v.split("=", 1)[0])
        except Exception:
            pass
        log(f"hop{hop} {resp.status_code} {urlparse(url).netloc}{urlparse(url).path} -> "
            f"{urlparse(loc).path or '-'} set-cookie={sc}")
        if resp.status_code in (301, 302, 303, 307, 308) and loc:
            url = urljoin(url, loc)
            headers["Referer"] = "https://chatgpt.com/auth/login"
            continue
        return url
    return url


def decode_sentinel_id(tok: str) -> str:
    try:
        return json.loads(tok).get("id", "")
    except Exception:
        return "<unparsable>"


def run(variant: str) -> None:
    flags = set(variant.split("+"))
    print(f"=== variant={variant} chrome={uap.CHROME_MAJOR}", flush=True)
    email = "gsh" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10)) + "@hotmail.com"

    if flags & {"manual", "slid", "evpage", "retry", "extdid"}:
        # bootstrap thủ công (giữ fingerprint rotation tối thiểu: thử lần lượt các candidate)
        session = device_id = None
        for imp in rp._IMPERSONATE_CANDIDATES:
            s = rp._create_session(proxy=PROXY, impersonate=imp)
            try:
                did = str(uuid.uuid4())
                csrf = rp._step_csrf(s, log)
                if "slid" in flags:
                    auth_url = step_auth_url_slid(s, csrf, did, email)
                else:
                    auth_url = rp._step_auth_url(s, csrf, log, device_id=did, login_hint=email)
                log(f"impersonate={imp} ext-oai-did={short(did)}")
                final = manual_authorize(s, auth_url, retry="retry" in flags)
                log(f"authorize final path={urlparse(final).path}")
                if "auth-session-minimized" not in cookie_names(s, "openai.com"):
                    log(f"impersonate={imp}: no auth-session-minimized after authorize -> next token")
                    s.close()
                    continue
                session, device_id = s, did
                break
            except Exception as exc:
                log(f"impersonate={imp} failed: {type(exc).__name__}: {str(exc)[:100]}")
                s.close()
        if session is None:
            print("BOOTSTRAP FAILED"); return
        oai_did = cookie_val(session, "oai-did", "openai.com")
        log(f"auth oai-did={short(oai_did)} chatgpt oai-did={short(cookie_val(session, 'oai-did', 'chatgpt.com'))} "
            f"ext-oai-did={short(device_id)} equal={oai_did == device_id}")
        if oai_did and "extdid" not in flags:
            device_id = oai_did
        if "evpage" in flags:
            r = session.get("https://auth.openai.com/email-verification", timeout=20, headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": "https://chatgpt.com/auth/login", "User-Agent": rp.USER_AGENT,
                "sec-ch-ua": rp.SEC_CH_UA, "sec-ch-ua-mobile": rp.SEC_CH_UA_MOBILE,
                "sec-ch-ua-platform": rp.SEC_CH_UA_PLATFORM,
            })
            log(f"GET /email-verification -> {r.status_code}")
    else:
        session, device_id, auth_url = rp._bootstrap_with_tls_rotation(PROXY, log, login_hint=email)
        oai_did = cookie_val(session, "oai-did", "chatgpt.com")
        log(f"base: device_id used={short(device_id)}")

    per_dom = {(c.domain or "?"): short(c.value) for c in session.cookies.jar if c.name == "oai-did"}
    log(f"oai-did per domain={per_dom} ext-oai-did={short(device_id)}")
    log(f"auth.openai.com cookies={cookie_names(session, 'openai.com')}")
    log(f"chatgpt.com cookies={cookie_names(session, 'chatgpt.com')}")

    if not (flags & {"nopwpage", "evpage"}):
        try:
            r = session.get("https://auth.openai.com/create-account/password",
                            headers=rp._common_headers("https://auth.openai.com/create-account"), timeout=15)
            log(f"GET create-account/password -> {r.status_code}")
        except Exception as exc:
            log(f"GET create-account/password error {type(exc).__name__}")

    sentinel = rp._get_sentinel_token(session, device_id, "username_password_create", log)
    sid = decode_sentinel_id(sentinel)
    log(f"sentinel id={short(sid)} == oai-did cookie? {sid == cookie_val(session, 'oai-did', 'openai.com')} "
        f"(len token={len(sentinel)})")

    h = rp._common_headers("https://auth.openai.com/create-account/password")
    h["Content-Type"] = "application/json"
    h["openai-sentinel-token"] = sentinel
    h["oai-device-id"] = device_id
    if "noorigin" in flags:
        for k in list(h):
            if k.lower() in ("x-datadog-origin", "x-datadog-parent-id", "x-datadog-sampling-priority",
                             "x-datadog-trace-id", "traceparent", "tracestate"):
                h.pop(k)
    if "hdrs" in flags:
        h["Accept"] = "application/json"
        h["Sec-Fetch-Site"] = "same-origin"
        h["Sec-Fetch-Mode"] = "cors"
        h["Sec-Fetch-Dest"] = "empty"
        h["x-openai-document-navigation-id"] = str(uuid.uuid4())
        h["x-access-flow-invocation-id"] = str(uuid.uuid4())
    pw = "Zq7!" + "".join(random.choices(string.ascii_letters, k=10))
    resp = session.post("https://auth.openai.com/api/accounts/user/register", headers=h,
                        json={"password": pw, "username": email}, timeout=30)
    body = resp.text or ""
    code = (re.search(r'"code"\s*:\s*"([a-z_]+)"', body) or [None, ""])[1]
    ptype = (re.search(r'"type"\s*:\s*"([a-z_]+)"', body) or [None, ""])[1]
    sc = [v.split("=", 1)[0] for k, v in resp.headers.multi_items() if k.lower() == "set-cookie"] \
        if hasattr(resp.headers, "multi_items") else []
    print(f"REGISTER variant={variant} http={resp.status_code} code={code} page_type={ptype} set-cookie={sc}", flush=True)
    if resp.status_code != 200:
        log(f"body={body[:240]}")
    session.close()


def step_auth_url_slid(session, csrf_token: str, device_id: str, email: str) -> str:
    """signin/openai như traffic R0028: thêm auth_session_logging_id, đúng thứ tự tham số."""
    params = {
        "prompt": "login",
        "screen_hint": "login_or_signup",
        "auth_session_logging_id": str(uuid.uuid4()),
        "ext-oai-did": device_id,
        "login_hint": email,
    }
    headers = rp._common_headers("https://chatgpt.com/auth/login")
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    resp = session.post("https://chatgpt.com/api/auth/signin/openai?" + urlencode(params), headers=headers,
                        data={"callbackUrl": "https://chatgpt.com/", "csrfToken": csrf_token, "json": "true"},
                        timeout=30)
    url = resp.json().get("url", "")
    q = urlparse(url).query
    log(f"signin url params={sorted(k.split('=')[0] for k in q.split('&'))}")
    return url


if __name__ == "__main__":
    import time
    variants = sys.argv[1:] or ["base"]
    for i, v in enumerate(variants):
        if i:
            time.sleep(25)
        run(v)

