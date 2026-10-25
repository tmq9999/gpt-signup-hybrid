"""Smoke: vòng đời Quick Profile với SDK + Playwright giả (không gọi API thật)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "MultiloginSDK" / "src"))

import multilogin_integration as mi  # noqa: E402
from multilogin_sdk.errors import HttpError  # noqa: E402
from pydantic import SecretStr  # noqa: E402

TOKEN = "SECRET-TOKEN-XYZ"
PROXY = "http://proxyuser:proxypass@10.0.0.1:8080"


class FakeLauncher:
    def __init__(self, quick_error: Exception | None) -> None:
        self.quick_calls = 0
        self.stop_calls: list[str] = []
        self._quick_error = quick_error

    async def quick(self, request):
        self.quick_calls += 1
        if self._quick_error:
            raise self._quick_error
        data = SimpleNamespace(id="prof-1", port=9222)
        return SimpleNamespace(data=data)

    async def stop(self, profile_id):
        self.stop_calls.append(profile_id)


class FakeClient:
    last: "FakeClient"
    quick_error: Exception | None = None

    def __init__(self, token=None, **_kw) -> None:
        self.launcher = FakeLauncher(FakeClient.quick_error)
        FakeClient.last = self

    async def aclose(self) -> None:
        pass


class FakeBrowser:
    def __init__(self) -> None:
        self.contexts = ["ctx"]

    async def close(self) -> None:
        pass


class FakePlaywright:
    chromium = SimpleNamespace()

    def __init__(self) -> None:
        self.chromium.connect_over_cdp = self._connect

    async def _connect(self, endpoint):
        return FakeBrowser()

    async def stop(self) -> None:
        pass


class FakePlaywrightStarter:
    async def start(self) -> FakePlaywright:
        return FakePlaywright()


mi.AsyncMultiloginClient = FakeClient
mi.async_playwright = FakePlaywrightStarter

CONFIG = mi.MultiloginConfig(
    token=SecretStr(TOKEN), launcher_url=None, proxy_mode=mi.ProxyMode.CUSTOM,
    country="us", protocol="http", session_type="sticky", isp_proxy_id=None,
)


def open_ctx(logs: list[str], headless: bool = False):
    return mi.open_multilogin_signup_context(
        config=CONFIG, proxy=PROXY, headless=headless, viewport=(1280, 800), log=logs.append
    )


async def case_success() -> None:
    logs: list[str] = []
    async with open_ctx(logs, headless=True) as (ctx, pid):
        assert (ctx, pid) == ("ctx", "prof-1")
    launcher = FakeClient.last.launcher
    assert launcher.stop_calls == ["prof-1"] and launcher.quick_calls == 1
    assert any("headless" in line for line in logs)
    joined = "\n".join(logs)
    assert TOKEN not in joined and "proxypass" not in joined and "proxyuser" not in joined


async def case_body_error() -> None:
    logs: list[str] = []
    try:
        async with open_ctx(logs):
            raise ValueError("boom")
    except ValueError:
        pass
    else:
        raise AssertionError("ValueError bị nuốt")
    assert FakeClient.last.launcher.stop_calls == ["prof-1"]


async def case_cancel() -> None:
    logs: list[str] = []
    entered = asyncio.Event()

    async def body() -> None:
        async with open_ctx(logs):
            entered.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(body())
    await entered.wait()
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("task không bị hủy")
    launcher = FakeClient.last.launcher
    assert launcher.stop_calls == ["prof-1"] and launcher.quick_calls == 1


async def case_quick_failure_no_retry_no_stop() -> None:
    FakeClient.quick_error = HttpError("x", operation="quick", status_code=500)
    try:
        try:
            async with open_ctx([]):
                raise AssertionError("không được vào body")
        except mi.MultiloginIntegrationError as exc:
            assert exc.code == "profile_start_failed", exc.code
        else:
            raise AssertionError("thiếu lỗi")
    finally:
        FakeClient.quick_error = None
    launcher = FakeClient.last.launcher
    assert launcher.quick_calls == 1 and launcher.stop_calls == []


async def main() -> None:
    for case in (case_success, case_body_error, case_cancel, case_quick_failure_no_retry_no_stop):
        await case()
        print(f"OK {case.__name__}")


if __name__ == "__main__":
    asyncio.run(main())
