"""Kiểm tra parse_custom_proxy, build_profile_parameters, map_sdk_error."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "MultiloginSDK" / "src"))

from multilogin_sdk.errors import HttpError, LauncherUnavailable, TransportError  # noqa: E402

from multilogin_integration import (  # noqa: E402
    MultiloginConfig,
    MultiloginIntegrationError,
    ProxyMode,
    build_profile_parameters,
    map_sdk_error,
    parse_custom_proxy,
)
from pydantic import SecretStr  # noqa: E402


def expect_invalid(text: str) -> None:
    try:
        parse_custom_proxy(text)
    except MultiloginIntegrationError as exc:
        assert exc.code == "invalid_proxy", exc.code
        return
    raise AssertionError(f"expected invalid_proxy for {text!r}")


p = parse_custom_proxy("http://u:p@1.2.3.4:8080")
assert (p.type, p.host, p.port, p.username, p.password) == ("http", "1.2.3.4", 8080, "u", "p")
assert parse_custom_proxy("https://h.io:443").type == "https"
assert parse_custom_proxy("socks5h://a%40b:c%3Ad@h.io:1080").type == "socks5"
q = parse_custom_proxy("socks5h://a%40b:c%3Ad@h.io:1080")
assert (q.username, q.password) == ("a@b", "c:d")
r = parse_custom_proxy("h.io:9000:user:pa:ss", default_type="socks5")
assert (r.type, r.port, r.username, r.password) == ("socks5", 9000, "user", "pa:ss")
assert parse_custom_proxy("h.io:9000").username == ""
for bad in ("", "ftp://h:1", "http://h", "http://:80", "h.io", "h.io:x:u:p", "h:1:u", "h:70000:u:p"):
    expect_invalid(bad)

params = build_profile_parameters(p)
assert params.flags.proxy_masking == "custom" and params.proxy is p
assert build_profile_parameters(None).proxy is None

cfg = MultiloginConfig(SecretStr("SECRET-TOKEN"), None, ProxyMode.CUSTOM, "us", "http", "sticky", None)
assert "SECRET-TOKEN" not in repr(cfg) and "SECRET-TOKEN" not in str(cfg)

cases = [
    (LauncherUnavailable("x"), "start", "launcher_unavailable"),
    (TransportError("x"), "start", "connection_failed"),
    (HttpError("x", status_code=401), "start", "unauthorized"),
    (HttpError("x", status_code=403), "generate", "unauthorized"),
    (HttpError("x", status_code=409), "start", "proxy_in_use"),
    (HttpError("x", status_code=500), "start", "profile_start_failed"),
    (HttpError("x", status_code=500), "generate", "proxy_generate_failed"),
]
for exc, stage, code in cases:
    mapped = map_sdk_error(exc, stage=stage)
    assert mapped.code == code, (mapped.code, code)

print("OK")
