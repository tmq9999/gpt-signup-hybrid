"""Diag: mở N Quick Profile Multilogin song song (env DIAG_PROXY, DIAG_N), in metadata lỗi an toàn."""
from __future__ import annotations
import asyncio, os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import _build_client, build_profile_parameters, load_multilogin_config, parse_custom_proxy  # noqa: E402
from multilogin_sdk.errors import MultiloginError  # noqa: E402
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


async def one(client, i: int, raw: str, started: list) -> None:
    p = parse_custom_proxy(materialize_proxy(raw))
    req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation="playwright",
                                is_headless=True, parameters=build_profile_parameters(p))
    t = time.monotonic()
    try:
        conn = (await client.launcher.quick(req)).data
        started.append(conn.id)
        print(f"#{i} OK {time.monotonic() - t:.1f}s", flush=True)
    except MultiloginError as exc:
        print(f"#{i} FAIL {time.monotonic() - t:.1f}s {type(exc).__name__} status={exc.status_code} code={exc.api_error_code} op={exc.operation} msg={str(exc)[:160]}", flush=True)


async def main() -> int:
    n = int(os.environ.get("DIAG_N", "5"))
    raw = os.environ["DIAG_PROXY"]
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    started: list[str] = []
    async with _build_client(config) as client:
        await asyncio.gather(*(one(client, i, raw, started) for i in range(n)))
        for pid in started:
            try:
                await client.launcher.stop(pid)
            except MultiloginError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
