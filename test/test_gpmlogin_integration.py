"""Offline contracts for the GPMLogin application adapter."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gpmlogin_integration as integration
from gpmlogin import BrowserType, OSType


class FakeGroups:
    def __init__(self, groups):
        self.groups = groups

    async def iter_all(self):
        for group in self.groups:
            yield group


class FakeProfiles:
    def __init__(self, *, start_error: Exception | None = None, stop_error: Exception | None = None):
        self.created = []
        self.started = []
        self.stopped = []
        self.start_error = start_error
        self.stop_error = stop_error

    async def create(self, request):
        self.created.append(request)
        return SimpleNamespace(id="profile-1")

    async def start(self, profile_id, options=None):
        self.started.append((profile_id, options))
        if self.start_error:
            raise self.start_error
        return SimpleNamespace(profile_id=profile_id, websocket_debugging_url="ws://local")

    async def stop(self, profile_id):
        self.stopped.append(profile_id)
        if self.stop_error:
            raise self.stop_error


class FakePlaywright:
    def __init__(self, *, connect_failures: int = 0):
        self.connect_failures = connect_failures
        self.connect_calls = 0
        self.context = SimpleNamespace(name="context")

    def connect(self, start_result):
        @asynccontextmanager
        async def manager():
            self.connect_calls += 1
            if self.connect_calls <= self.connect_failures:
                raise RuntimeError("CDP not ready")
            yield SimpleNamespace(contexts=[self.context])

        return manager()


class FakeClient:
    def __init__(
        self,
        *,
        groups=(),
        profiles: FakeProfiles | None = None,
        playwright: FakePlaywright | None = None,
        enter_error: Exception | None = None,
    ):
        self.groups = FakeGroups(groups)
        self.profiles = profiles or FakeProfiles()
        self.playwright = playwright or FakePlaywright()
        self.enter_error = enter_error
        self.closed = False
        self.sender = "GPM Login 4.0"

    async def __aenter__(self):
        if self.enter_error:
            raise self.enter_error
        return self

    async def __aexit__(self, *_args):
        self.closed = True


def install_client(monkeypatch, client: FakeClient):
    ports = []

    def factory(*, port):
        ports.append(port)
        return client

    monkeypatch.setattr(integration, "GPMLoginClient", factory)
    return ports


def test_inspect_lists_all_groups(monkeypatch) -> None:
    client = FakeClient(groups=[
        SimpleNamespace(id="2", name="Zulu"),
        SimpleNamespace(id="1", name="Alpha"),
    ])
    ports = install_client(monkeypatch, client)
    status = asyncio.run(integration.inspect_gpmlogin(9495))
    assert ports == [9495]
    assert [(group.id, group.name) for group in status.groups] == [("1", "Alpha"), ("2", "Zulu")]
    assert status.sender == "GPM Login 4.0"
    assert client.closed


def test_inspect_rejects_missing_group(monkeypatch) -> None:
    client = FakeClient(groups=[SimpleNamespace(id="1", name="Alpha")])
    install_client(monkeypatch, client)
    with pytest.raises(integration.GPMLoginIntegrationError) as caught:
        asyncio.run(integration.inspect_gpmlogin(9495, "missing"))
    assert caught.value.code == "group_not_found"


def test_inspect_translates_connection_error(monkeypatch) -> None:
    from gpmlogin import GPMLoginConnectionError

    client = FakeClient(enter_error=GPMLoginConnectionError("secret transport details"))
    install_client(monkeypatch, client)
    with pytest.raises(integration.GPMLoginIntegrationError) as caught:
        asyncio.run(integration.inspect_gpmlogin(9495))
    assert caught.value.code == "connection_failed"
    assert "secret" not in str(caught.value)


def run_context(client: FakeClient, monkeypatch, **overrides):
    install_client(monkeypatch, client)
    values = {
        "port": 9495,
        "group_id": "group-1",
        "email": "new@example.com",
        "proxy": "http://user:pass@127.0.0.1:9000",
        "headless": False,
        "viewport": (1440, 800),
        "log": lambda _message: None,
    }
    values.update(overrides)

    async def scenario():
        async with integration.open_gpmlogin_signup_context(**values) as result:
            return result

    return asyncio.run(scenario())


def test_context_creates_profile_with_group_proxy_and_windows_chrome(monkeypatch) -> None:
    client = FakeClient()
    context, profile_id = run_context(client, monkeypatch)
    request = client.profiles.created[0]
    assert (context, profile_id) == (client.playwright.context, "profile-1")
    assert request.name == "new@example.com"
    assert request.group_id == "group-1"
    assert request.raw_proxy == "127.0.0.1:9000:user:pass"
    assert request.browser_type == BrowserType.CHROME
    assert request.os_type == OSType.WINDOWS
    assert client.profiles.stopped == ["profile-1"]


def test_context_omits_proxy_for_direct_job(monkeypatch) -> None:
    client = FakeClient()
    run_context(client, monkeypatch, proxy=None)
    assert client.profiles.created[0].raw_proxy is None


def test_brightdata_proxy_gets_a_sticky_session_per_profile() -> None:
    raw = integration._to_gpmlogin_raw_proxy(
        "http://brd-customer-acct-zone-isp:secret@brd.superproxy.io:44445"
    )

    assert re.fullmatch(
        r"brd\.superproxy\.io:44445:"
        r"brd-customer-acct-zone-isp-session-[0-9a-f]{12}:secret",
        raw or "",
    )


def test_brightdata_custom_username_gets_a_sticky_session() -> None:
    raw = integration._to_gpmlogin_raw_proxy(
        "http://legacy-user:secret@brd.superproxy.io:44445"
    )

    assert re.fullmatch(
        r"brd\.superproxy\.io:44445:"
        r"legacy-user-session-[0-9a-f]{12}:secret",
        raw or "",
    )


def test_brightdata_proxy_preserves_explicit_session() -> None:
    raw = integration._to_gpmlogin_raw_proxy(
        "http://brd-customer-acct-zone-isp-session-fixed:secret@"
        "brd.superproxy.io:44445"
    )

    assert raw == (
        "brd.superproxy.io:44445:"
        "brd-customer-acct-zone-isp-session-fixed:secret"
    )


def test_brightdata_proxy_uses_a_new_session_for_each_profile() -> None:
    proxy = "http://brd-customer-acct-zone-isp:secret@brd.superproxy.io:44445"

    first = integration._to_gpmlogin_raw_proxy(proxy)
    second = integration._to_gpmlogin_raw_proxy(proxy)

    assert first != second


def test_context_uses_headless_new_only_when_enabled(monkeypatch) -> None:
    headed = FakeClient()
    run_context(headed, monkeypatch, headless=False)
    assert headed.profiles.started[0][1].addition_args is None
    headless = FakeClient()
    run_context(headless, monkeypatch, headless=True)
    assert headless.profiles.started[0][1].addition_args == "--headless=new"


def test_context_falls_back_to_parameterless_start_for_beta_api(monkeypatch) -> None:
    from gpmlogin import GPMLoginAPIError

    class BetaProfiles(FakeProfiles):
        async def start(self, profile_id, options=None):
            self.started.append((profile_id, options))
            if len(self.started) == 1:
                raise GPMLoginAPIError("Object reference not set to an instance of an object.")
            return SimpleNamespace(profile_id=profile_id, websocket_debugging_url="ws://local")

    profiles = BetaProfiles()
    client = FakeClient(profiles=profiles)
    context, profile_id = run_context(client, monkeypatch, headless=True)

    assert (context, profile_id) == (client.playwright.context, "profile-1")
    assert len(profiles.started) == 2
    assert profiles.started[0][1].addition_args == "--headless=new"
    assert profiles.started[1] == ("profile-1", None)


def test_context_retries_cdp_connect_without_recreating_profile(monkeypatch) -> None:
    client = FakeClient(playwright=FakePlaywright(connect_failures=1))
    run_context(client, monkeypatch)
    assert len(client.profiles.created) == 1
    assert client.playwright.connect_calls == 2


def test_context_stops_once_after_body_error(monkeypatch) -> None:
    client = FakeClient()
    install_client(monkeypatch, client)

    async def scenario():
        async with integration.open_gpmlogin_signup_context(
            port=9495, group_id="g", email="e@example.com", proxy=None,
            headless=False, viewport=(1000, 700), log=lambda _message: None,
        ):
            raise RuntimeError("signup failed")

    with pytest.raises(RuntimeError, match="signup failed"):
        asyncio.run(scenario())
    assert client.profiles.stopped == ["profile-1"]


def test_context_stops_once_when_start_fails(monkeypatch) -> None:
    client = FakeClient(profiles=FakeProfiles(start_error=RuntimeError("start failed")))
    with pytest.raises(integration.GPMLoginIntegrationError):
        run_context(client, monkeypatch)
    assert client.profiles.stopped == ["profile-1"]


def test_context_cancellation_stops_once_and_reraises(monkeypatch) -> None:
    client = FakeClient()
    install_client(monkeypatch, client)

    async def scenario():
        async with integration.open_gpmlogin_signup_context(
            port=9495, group_id="g", email="e@example.com", proxy=None,
            headless=False, viewport=(1000, 700), log=lambda _message: None,
        ):
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scenario())
    assert client.profiles.stopped == ["profile-1"]


def test_context_stop_failure_warns_without_replacing_body_result(monkeypatch) -> None:
    logs = []
    client = FakeClient(profiles=FakeProfiles(stop_error=RuntimeError("stop failed")))
    _context, profile_id = run_context(client, monkeypatch, log=logs.append)
    assert profile_id == "profile-1"
    assert any("stop" in message.lower() for message in logs)
