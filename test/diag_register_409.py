"""Diag: bootstrap + register (dừng trước OTP) từ một root code tùy chọn để so baseline và hiện tại.

Chạy: python test/diag_register_409.py <root> [ua_major]
Không in proxy/mật khẩu. Không poll mail, không gửi/verify OTP, không create_account.
"""
from __future__ import annotations

import random
import re
import string
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
import request_phase as rp  # noqa: E402

def _load_proxy() -> str:
    for line in (HERE.parent / ".env").read_text(encoding="utf-8").splitlines():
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
    print("  " + mask(str(m))[:160], flush=True)


def main() -> int:
    import user_agent_profile as uap
    print(f"root={root.name} chrome={uap.CHROME_MAJOR} tls_primary={uap.CURL_IMPERSONATE_PRIMARY}")
    email = "gsh" + "".join(random.choices(string.ascii_lowercase + string.digits, k=10)) + "@hotmail.com"
    session, device_id, _ = rp._bootstrap_with_tls_rotation(PROXY, log, login_hint=email)
    print("bootstrap OK")
    try:
        session.get("https://auth.openai.com/create-account/password",
                    headers=rp._common_headers("https://auth.openai.com/create-account"), timeout=15)
    except Exception as exc:
        print("GET create-account/password error", type(exc).__name__)
    sentinel = rp._get_sentinel_token(session, device_id, "username_password_create", log)
    h = rp._common_headers("https://auth.openai.com/create-account/password")
    h["Content-Type"] = "application/json"
    h["openai-sentinel-token"] = sentinel
    h["oai-device-id"] = device_id
    resp = session.post("https://auth.openai.com/api/accounts/user/register", headers=h,
                        json={"password": "Zq7!" + "".join(random.choices(string.ascii_letters, k=10)), "username": email},
                        timeout=30)
    code = ""
    m = re.search(r'"code"\s*:\s*"([a-z_]+)"', resp.text or "")
    if m:
        code = m.group(1)
    print(f"REGISTER http={resp.status_code} code={code}")
    return 0


if __name__ == "__main__":
    sys.exit(main())