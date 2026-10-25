"""Check live: curl qua AuthProxyForwarder (không auth) ra cùng IP với proxy thật (env DIAG_PROXY)."""
from __future__ import annotations
import asyncio, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from curl_cffi import requests as cr  # noqa: E402
from auth_proxy_forwarder import AuthProxyForwarder  # noqa: E402
from multilogin_integration import parse_custom_proxy  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402


def fetch(proxy_url: str) -> str:
    s = cr.Session(); s.trust_env = False
    s.proxies = {"http": proxy_url, "https": proxy_url}
    return s.get("https://api.ipify.org?format=json", timeout=25).text


async def main() -> int:
    url = materialize_proxy(os.environ["DIAG_PROXY"])
    p = parse_custom_proxy(url)
    async with AuthProxyForwarder(host=p.host, port=p.port, username=p.username, password=p.password) as fw:
        local = f"http://127.0.0.1:{fw.port}"
        results = await asyncio.gather(*(asyncio.to_thread(fetch, local) for _ in range(5)))
        print("via forwarder:", results)
    print("direct       :", fetch(url))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
