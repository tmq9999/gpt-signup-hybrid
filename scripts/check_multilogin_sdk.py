"""Non-network Multilogin SDK check used by setup and launchers (fail-fast)."""
from __future__ import annotations

import sys

MIN_PYTHON = (3, 11)
HINT = "Chay setup.bat (hoac setup.sh), hoac set MULTILOGIN_SDK_PATH toi repo MultiloginSDK roi chay lai."


def _fail(message: str) -> int:
    print(f"[FAIL] {message}")
    print(HINT)
    return 1


def main() -> int:
    if sys.version_info < MIN_PYTHON:
        return _fail(
            f"Python {sys.version_info.major}.{sys.version_info.minor} qua cu: "
            "multilogin-sdk yeu cau Python >= 3.11."
        )
    try:
        from multilogin_sdk import AsyncMultiloginClient, MultiloginClient
        from multilogin_sdk.models.launcher import QuickProfileV3Request
        from multilogin_sdk.models.proxies import ProxyGenerateRequest
        from multilogin_sdk.resources.proxies import AsyncProxiesResource, ProxiesResource
    except ImportError as exc:
        return _fail(f"Khong import duoc multilogin_sdk: {exc}")

    for name, obj in (
        ("MultiloginClient", MultiloginClient),
        ("AsyncMultiloginClient", AsyncMultiloginClient),
        ("QuickProfileV3Request", QuickProfileV3Request),
        ("ProxyGenerateRequest", ProxyGenerateRequest),
    ):
        if obj is None:
            return _fail(f"multilogin_sdk thieu {name}.")
    for name, resource in (("proxies", ProxiesResource), ("async proxies", AsyncProxiesResource)):
        if not callable(getattr(resource, "generate", None)):
            return _fail(
                f"client.{name} khong co generate(); SDK can nhanh feat/generate-proxy."
            )
    print("MULTILOGIN_SDK_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
