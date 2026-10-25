"""Sign in to Multilogin with MULTILOGIN_EMAIL/PASSWORD from .env, mint an
automation token and store it as MULTILOGIN_TOKEN in .env. Never prints secrets."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "MultiloginSDK" / "src"))

from multilogin_sdk import MultiloginClient  # noqa: E402
from multilogin_sdk.errors import ApiError, HttpError, TransportError  # noqa: E402

ENV = ROOT / ".env"
EXPIRY = "1w"


def read_env() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in ENV.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def write_token(token: str) -> None:
    text = ENV.read_text(encoding="utf-8")
    line = f"MULTILOGIN_TOKEN={token}"
    if re.search(r"(?m)^\s*MULTILOGIN_TOKEN\s*=", text):
        text = re.sub(r"(?m)^\s*MULTILOGIN_TOKEN\s*=.*$", lambda _: line, text)
    else:
        text = text.rstrip("\n") + "\n" + line + "\n"
    ENV.write_text(text, encoding="utf-8")


def main() -> int:
    env = read_env()
    email, password = env.get("MULTILOGIN_EMAIL"), env.get("MULTILOGIN_PASSWORD")
    if not email or not password:
        print("MISSING MULTILOGIN_EMAIL/MULTILOGIN_PASSWORD in .env")
        return 2
    try:
        with MultiloginClient() as anon:
            tokens = anon.auth.sign_in(email=email, password=password).data
        with MultiloginClient(tokens.token.get_secret_value()) as client:
            auto = client.auth.automation_token(EXPIRY).data
            token = auto.token.get_secret_value() if hasattr(auto.token, "get_secret_value") else str(auto.token)
    except (ApiError, HttpError, TransportError) as exc:
        print(f"FAILED: {type(exc).__name__} operation={getattr(exc, 'operation', '?')} "
              f"status={getattr(exc, 'status_code', None)} code={getattr(exc, 'api_error_code', None)}")
        return 1
    write_token(token)
    print(f"OK: MULTILOGIN_TOKEN saved to .env (expiry={EXPIRY}, length={len(token)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())