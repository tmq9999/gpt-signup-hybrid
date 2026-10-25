"""Diag: launcher /api/v1/proxy/validate với type http vs socks5 (env DIAG_PROXY). Không in credential."""
from __future__ import annotations
import asyncio, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import _build_client, load_multilogin_config, parse_custom_proxy  # noqa: E402
from multilogin_sdk._operations import Operation, RequestSpec  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


async def main() -> int:
    url = materialize_proxy(os.environ["DIAG_PROXY"])
    p = parse_custom_proxy(url)
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    async with _build_client(config) as client:
        for t in ("http", "socks5"):
            body = {"type": t, "host": p.host, "port": p.port, "username": p.username, "password": p.password}
            spec = RequestSpec(Operation("validate_proxy", "launcher", "POST", "/api/v1/proxy/validate"), json_body=body)
            try:
                r = await client.launcher._transport.send(spec, dict[str, object])
                d = r.data
                print(t, "OK ip=", d.get("ip") if isinstance(d, dict) else d)
            except Exception as exc:
                print(t, "FAIL", type(exc).__name__, str(exc)[:200].replace(p.password, "***"))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
