"""Unit test multilogin_integration với SDK/Playwright giả (không network, không token thật).

Chạy: python test/test_multilogin_integration.py
"""
from __future__ import annotations

import asyncio
import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "MultiloginSDK" / "src"))

import multilogin_integration as mi  # noqa: E402
from multilogin_sdk.errors import (  # noqa: E402
    ApiError,
    HttpError,
    LauncherUnavailable,
    TransportError,
)
from pydantic import SecretStr  # noqa: E402

TOKEN = "SENTINEL-TOKEN-7f3a9c"
PUSER = "sentinelUser7f3a"
PPASS = "sentinelPass9c1d"
PROXY_URL = f"http://{PUSER}:{PPASS}@10.0.0.1:8080"
SECRETS = (TOKEN, PUSER, PPASS)


def make_config(mode=mi.ProxyMode.CUSTOM, token=TOKEN, isp_id=None, country="vn",
                protocol="socks5", session_type="sticky"):
    return mi.MultiloginConfig(
        token=SecretStr(token), launcher_url=None, proxy_mode=mode, country=country,
        protocol=protocol, session_type=session_type, isp_proxy_id=isp_id,
    )


def http_error(status: int) -> HttpError:
    return HttpError("safe", operation="op", status_code=status)


class FakeLauncher:
    def __init__(self, owner: "FakeClient") -> None:
        self.owner = owner
        self.quick_calls: list = []
        self.stop_calls: list[str] = []

    async def version(self):
        if self.owner.version_error:
            raise self.owner.version_error
        return SimpleNamespace(data={"version": "1.2.3"})

    async def quick(self, request):
        self.quick_calls.append(request)
        if self.owner.quick_error:
            raise self.owner.quick_error
        return SimpleNamespace(data=SimpleNamespace(id="prof-1", port=9222))

    async def stop(self, profile_id):
        self.stop_calls.append(profile_id)


class FakeProxies:
    def __init__(self, owner: "FakeClient") -> None:
        self.owner = owner
        self.generate_calls: list = []

    async def generate(self, request):
        self.generate_calls.append(request)
        if self.owner.generate_error:
            raise self.owner.generate_error
        urls = self.owner.generate_urls
        return SimpleNamespace(data=SimpleNamespace(connection_urls=urls))

    async def user(self):
        if self.owner.user_error:
            raise self.owner.user_error
        return SimpleNamespace(data={"traffic": self.owner.traffic})

    async def isp_proxies(self):
        return SimpleNamespace(data=self.owner.isp_items)


class FakeAuth:
    calls: list[str] = []
    minted = "minted"

    def __init__(self, owner: "FakeClient") -> None:
        self.owner = owner

    async def automation_token(self, expiry):
        FakeAuth.calls.append(expiry)
        if self.owner.mint_error:
            raise self.owner.mint_error
        return SimpleNamespace(data=SimpleNamespace(token=SecretStr(FakeAuth.minted)))


class FakeClient:
    """Client giả; thuộc tính cấu hình đặt ở class, reset trong setUp."""
    mint_error = None

    last: "FakeClient"
    version_error = None
    quick_error = None
    generate_error = None
    user_error = None
    generate_urls: list = []
    traffic = 1000
    isp_items: list = []
    created_tokens: list = []

    def __init__(self, token=None, **_kw) -> None:
        FakeClient.created_tokens.append(token)
        self.launcher = FakeLauncher(self)
        self.proxies = FakeProxies(self)
        self.auth = FakeAuth(self)
        FakeClient.last = self

    async def aclose(self) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()


class FakeBrowser:
    def __init__(self, contexts=("ctx",)) -> None:
        self.contexts = list(contexts)

    async def close(self) -> None:
        pass

    async def new_context(self, **kwargs):
        self.new_context_kwargs = kwargs
        return "new-ctx"


class FakePlaywright:
    connect_error: Exception | None = None

    def __init__(self) -> None:
        self.chromium = SimpleNamespace(connect_over_cdp=self._connect)

    async def _connect(self, endpoint):
        if FakePlaywright.connect_error:
            raise FakePlaywright.connect_error
        return FakeBrowser()

    async def stop(self) -> None:
        pass


class FakePlaywrightStarter:
    async def start(self) -> FakePlaywright:
        return FakePlaywright()


class ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def chain_text(exc: BaseException | None) -> str:
    parts: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append(f"{type(exc).__name__}: {exc} | {exc!r}")
        # `from None` đặt __suppress_context__: traceback không hiển thị __context__.
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n".join(parts)


def assert_clean(test: unittest.TestCase, text: str) -> None:
    for secret in SECRETS:
        test.assertNotIn(secret, text)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._orig = (mi.AsyncMultiloginClient, mi.async_playwright, mi._CDP_CONNECT_BACKOFF)
        mi.AsyncMultiloginClient = FakeClient
        mi.async_playwright = FakePlaywrightStarter
        mi._CDP_CONNECT_BACKOFF = (0, 0)
        FakeClient.version_error = FakeClient.quick_error = None
        FakeClient.generate_error = FakeClient.user_error = None
        FakeClient.generate_urls = []
        FakeClient.traffic = 1000
        FakeClient.isp_items = []
        FakeClient.created_tokens = []
        FakePlaywright.connect_error = None
        self.handler = ListHandler()
        logging.getLogger().addHandler(self.handler)
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        mi.AsyncMultiloginClient, mi.async_playwright, mi._CDP_CONNECT_BACKOFF = self._orig
        logging.getLogger().removeHandler(self.handler)

    def open_ctx(self, logs, *, config=None, proxy=PROXY_URL):
        return mi.open_multilogin_signup_context(
            config=config or make_config(), proxy=proxy,
            viewport=(1280, 800), log=logs.append,
        )

    def code_of(self, coro) -> mi.MultiloginIntegrationError:
        with self.assertRaises(mi.MultiloginIntegrationError) as cm:
            asyncio.run(coro)
        return cm.exception


class ParseCustomProxyTest(Base):
    def test_schemes_normalized(self) -> None:
        expected = {"http": "http", "https": "https", "socks5": "socks5", "socks5h": "socks5"}
        for scheme, normalized in expected.items():
            p = mi.parse_custom_proxy(f"{scheme}://u:p@h.io:1080")
            self.assertEqual((p.type, p.host, p.port, p.username, p.password),
                             (normalized, "h.io", 1080, "u", "p"))

    def test_raw_format_with_colon_in_password(self) -> None:
        p = mi.parse_custom_proxy("h.io:9000:user:pa:ss", default_type="socks5")
        self.assertEqual((p.type, p.port, p.username, p.password), ("socks5", 9000, "user", "pa:ss"))
        self.assertEqual(mi.parse_custom_proxy("h.io:9000").username, "")

    def test_percent_decoded_credentials(self) -> None:
        p = mi.parse_custom_proxy(f"http://{quote('a@b', safe='')}:{quote('c:d/e', safe='')}@h.io:80")
        self.assertEqual((p.username, p.password), ("a@b", "c:d/e"))

    def test_invalid_cases(self) -> None:
        bad = ("", "   ", "ftp://h:1", "http://h", "http://:80", "h.io", "h.io:x:u:p",
               "h:1:u", "h:0:u:p", "h:70000:u:p", "http://h:99999", "http://h:abc")
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(mi.MultiloginIntegrationError) as cm:
                    mi.parse_custom_proxy(text)
                self.assertEqual(cm.exception.code, "invalid_proxy")

    def test_invalid_proxy_message_hides_credentials(self) -> None:
        for text in (f"ftp://{PUSER}:{PPASS}@h:1", f"h:70000:{PUSER}:{PPASS}",
                     f"http://{PUSER}:{PPASS}@h:abc"):
            with self.assertRaises(mi.MultiloginIntegrationError) as cm:
                mi.parse_custom_proxy(text)
            assert_clean(self, chain_text(cm.exception))


class ResolveProxyTest(Base):
    def test_custom_payload_sent_to_quick(self) -> None:
        async def run():
            async with self.open_ctx([]):
                pass
        asyncio.run(run())
        req = FakeClient.last.launcher.quick_calls[0]
        self.assertEqual(req.parameters.proxy.host, "10.0.0.1")
        self.assertEqual(req.parameters.proxy.port, 8080)
        self.assertEqual(req.parameters.flags.proxy_masking, "custom")
        self.assertFalse(FakeClient.last.proxies.generate_calls)

    def test_custom_without_proxy_returns_none(self) -> None:
        self.assertIsNone(asyncio.run(mi.resolve_proxy(FakeClient(), make_config(), None)))

    def test_residential_generates_once_and_parses_first(self) -> None:
        FakeClient.generate_urls = ["socks5://gu:gp@gen.host:1080", "http://x:y@other:1"]
        cfg = make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL)
        client = FakeClient()
        proxy = asyncio.run(mi.resolve_proxy(client, cfg, "ignored:1:u:p"))
        self.assertEqual(len(client.proxies.generate_calls), 1)
        req = client.proxies.generate_calls[0]
        self.assertEqual((req.count, req.country, req.protocol, req.session_type),
                         (1, "vn", "socks5", "sticky"))
        self.assertEqual((proxy.host, proxy.port, proxy.type, proxy.username),
                         ("gen.host", 1080, "socks5", "gu"))

    def test_residential_payload_in_quick(self) -> None:
        FakeClient.generate_urls = ["host.io:1080:gu:gp"]
        cfg = make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL)

        async def run():
            async with self.open_ctx([], config=cfg, proxy=None):
                pass
        asyncio.run(run())
        req = FakeClient.last.launcher.quick_calls[0]
        self.assertEqual(req.parameters.proxy.type, "socks5")  # default_type = protocol
        self.assertEqual(req.parameters.flags.proxy_masking, "custom")

    def test_residential_empty_list(self) -> None:
        cfg = make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL)
        err = self.code_of(mi.resolve_proxy(FakeClient(), cfg, None))
        self.assertEqual(err.code, "proxy_generate_failed")

    def test_residential_sdk_error(self) -> None:
        FakeClient.generate_error = http_error(500)
        cfg = make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL)
        err = self.code_of(mi.resolve_proxy(FakeClient(), cfg, None))
        self.assertEqual(err.code, "proxy_generate_failed")

    def test_isp_mode(self) -> None:
        cfg = make_config(mi.ProxyMode.MULTILOGIN_ISP, isp_id="isp-42")
        client = FakeClient()
        proxy = asyncio.run(mi.resolve_proxy(client, cfg, None))
        self.assertEqual((proxy.host, proxy.isp_ip_id), ("", "isp-42"))
        self.assertFalse(client.proxies.generate_calls)

    def test_isp_without_id(self) -> None:
        cfg = make_config(mi.ProxyMode.MULTILOGIN_ISP)
        self.assertEqual(self.code_of(mi.resolve_proxy(FakeClient(), cfg, None)).code,
                         "proxy_not_found")


class LifecycleTest(Base):
    def test_success_stops_once(self) -> None:
        logs: list[str] = []

        async def run():
            async with self.open_ctx(logs) as (ctx, pid):
                self.assertEqual((ctx, pid), ("new-ctx", "prof-1"))  # PROXY_URL là http có auth
        asyncio.run(run())
        launcher = FakeClient.last.launcher
        self.assertEqual(launcher.stop_calls, ["prof-1"])
        self.assertEqual(len(launcher.quick_calls), 1)

    def test_body_exception_stops_once_and_propagates(self) -> None:
        async def run():
            async with self.open_ctx([]):
                raise ValueError("boom")
        with self.assertRaises(ValueError):
            asyncio.run(run())
        self.assertEqual(FakeClient.last.launcher.stop_calls, ["prof-1"])

    def test_cancel_stops_once(self) -> None:
        entered_holder: list[asyncio.Event] = []

        async def run():
            entered = asyncio.Event()
            entered_holder.append(entered)

            async def body():
                async with self.open_ctx([]):
                    entered.set()
                    await asyncio.sleep(60)
            task = asyncio.create_task(body())
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        asyncio.run(run())
        launcher = FakeClient.last.launcher
        self.assertEqual(launcher.stop_calls, ["prof-1"])
        self.assertEqual(len(launcher.quick_calls), 1)

    def test_quick_timeout_called_once_no_stop(self) -> None:
        FakeClient.quick_error = TransportError("timeout", operation="quick")

        async def run():
            async with self.open_ctx([]):
                self.fail("không được vào body")
        err = self.code_of(run())
        self.assertEqual(err.code, "connection_failed")
        launcher = FakeClient.last.launcher
        self.assertEqual(len(launcher.quick_calls), 1)
        self.assertEqual(launcher.stop_calls, [])

    def test_cdp_failure_maps_and_still_stops(self) -> None:
        FakePlaywright.connect_error = RuntimeError("refused")

        async def run():
            async with self.open_ctx([]):
                self.fail("không được vào body")
        err = self.code_of(run())
        self.assertEqual(err.code, "cdp_connect_failed")
        self.assertEqual(err.profile_id, "prof-1")
        self.assertEqual(FakeClient.last.launcher.stop_calls, ["prof-1"])
        self.assertEqual(len(FakeClient.last.launcher.quick_calls), 1)

    def test_quick_profile_always_headless(self) -> None:
        FakeClient.generate_urls = ['socks5://gu:gp@gen.host:1080']
        for mode in mi.ProxyMode:
            with self.subTest(mode=mode):
                logs: list[str] = []

                async def run():
                    async with self.open_ctx(logs, config=make_config(mode, isp_id='isp-1')):
                        pass
                asyncio.run(run())
                self.assertIs(FakeClient.last.launcher.quick_calls[0].is_headless, True)
                self.assertTrue(any('quick profile headless=True' in line for line in logs))
                self.assertFalse(any('Warning: headless' in line for line in logs))

    def test_token_missing_before_any_client(self) -> None:
        async def run():
            async with self.open_ctx([], config=make_config(token="")):
                pass
        self.assertEqual(self.code_of(run()).code, "token_missing")
        self.assertEqual(FakeClient.created_tokens, [])


class MapSdkErrorTest(unittest.TestCase):
    def test_table(self) -> None:
        cases = [
            (LauncherUnavailable("x"), "start", "launcher_unavailable"),
            (LauncherUnavailable("x"), "inspect", "launcher_unavailable"),
            (TransportError("x"), "start", "connection_failed"),
            (TransportError("x"), "generate", "connection_failed"),
            (http_error(401), "start", "unauthorized"),
            (http_error(403), "generate", "unauthorized"),
            (ApiError("x", status_code=401), "inspect", "unauthorized"),
            (http_error(409), "start", "proxy_in_use"),
            (http_error(500), "start", "profile_start_failed"),
            (http_error(500), "generate", "proxy_generate_failed"),
            (http_error(500), "inspect", "inspect_failed"),
            (ApiError("x"), "start", "profile_start_failed"),
        ]
        for exc, stage, code in cases:
            with self.subTest(exc=type(exc).__name__, stage=stage, code=code):
                self.assertEqual(mi.map_sdk_error(exc, stage=stage).code, code)


class InspectPreflightTest(Base):
    def test_inspect_ok(self) -> None:
        FakeClient.isp_items = [{"ip_id": "a", "status": "active", "assignment_state": "available"},
                                {"status": "active"}]
        status = asyncio.run(mi.inspect_multilogin(make_config()))
        self.assertEqual(status.launcher_version, "1.2.3")
        self.assertEqual(status.traffic_bytes, 1000)
        self.assertEqual([i.id for i in status.isp_proxies], ["a"])

    def test_inspect_errors(self) -> None:
        cases = [
            ("token_missing", dict(), make_config(token="")),
            ("launcher_unavailable", dict(version_error=LauncherUnavailable("x")), make_config()),
            ("unauthorized", dict(user_error=http_error(401)), make_config()),
            ("connection_failed", dict(version_error=TransportError("x")), make_config()),
            ("inspect_failed", dict(user_error=http_error(500)), make_config()),
        ]
        for code, attrs, cfg in cases:
            with self.subTest(code=code):
                self.setUp_state(**attrs)
                self.assertEqual(self.code_of(mi.inspect_multilogin(cfg)).code, code)

    def setUp_state(self, **attrs) -> None:
        FakeClient.version_error = FakeClient.user_error = None
        for k, v in attrs.items():
            setattr(FakeClient, k, v)

    def test_preflight_error_codes(self) -> None:
        isp = lambda **kw: [{"ip_id": "isp-1", "status": "active",  # noqa: E731
                             "assignment_state": "available", **kw}]
        isp_cfg = make_config(mi.ProxyMode.MULTILOGIN_ISP, isp_id="isp-1")
        cases = [
            ("token_missing", {}, make_config(token=""), None),
            ("launcher_unavailable", dict(version_error=LauncherUnavailable("x")), make_config(), None),
            ("unauthorized", dict(user_error=http_error(403)), make_config(), None),
            ("invalid_proxy", {}, make_config(), "not-a-proxy"),
            ("proxy_not_found", dict(isp_items=isp()), make_config(mi.ProxyMode.MULTILOGIN_ISP, isp_id="zzz"), None),
            ("proxy_not_found", {}, make_config(mi.ProxyMode.MULTILOGIN_ISP), None),
            ("proxy_expired", dict(isp_items=isp(status="expired")), isp_cfg, None),
            ("proxy_in_use", dict(isp_items=isp(assignment_state="assigned")), isp_cfg, None),
            ("proxy_traffic_exhausted", dict(traffic=0), make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL), None),
        ]
        for code, attrs, cfg, req_proxy in cases:
            with self.subTest(code=code, mode=cfg.proxy_mode.value):
                self.setUp_state(**attrs)
                FakeClient.traffic = attrs.get("traffic", 1000)
                FakeClient.isp_items = attrs.get("isp_items", [])
                err = self.code_of(mi.preflight(cfg, request_proxy=req_proxy))
                self.assertEqual(err.code, code)
                client = getattr(FakeClient, "last", None)
                if code != "token_missing":
                    self.assertEqual(client.proxies.generate_calls, [])

    def test_preflight_ok_never_generates(self) -> None:
        FakeClient.isp_items = [{"ip_id": "isp-1", "status": "active", "assignment_state": "available"}]
        for cfg, req in ((make_config(), PROXY_URL), (make_config(), None),
                         (make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL), None),
                         (make_config(mi.ProxyMode.MULTILOGIN_ISP, isp_id="isp-1"), None)):
            with self.subTest(mode=cfg.proxy_mode.value):
                asyncio.run(mi.preflight(cfg, request_proxy=req))
                self.assertEqual(FakeClient.last.proxies.generate_calls, [])
                self.assertEqual(FakeClient.last.launcher.quick_calls, [])


class MintAutomationTokenTest(Base):
    MINTED = "MINTED-AUTOMATION-5e6f"

    def setUp(self) -> None:
        super().setUp()
        FakeClient.mint_error = None
        FakeAuth.calls = []
        FakeAuth.minted = self.MINTED

    def mint(self, token=TOKEN, expiry="1mo", **kw):
        return mi.mint_automation_token(token, expiry, **kw)

    def test_success_returns_token_and_uses_expiry(self) -> None:
        self.assertEqual(asyncio.run(self.mint(f"  {TOKEN}  ", "1w")), self.MINTED)
        self.assertEqual(FakeAuth.calls, ["1w"])
        self.assertEqual(FakeClient.created_tokens, [TOKEN])

    def test_all_allowed_expiries(self) -> None:
        self.assertEqual(set(mi.AUTOMATION_TOKEN_EXPIRIES), {
            "1h", "3h", "5h", "16h", "24h", "48h", "1w", "2w", "3w", "1mo", "no_exp"})
        for expiry in mi.AUTOMATION_TOKEN_EXPIRIES:
            asyncio.run(self.mint(expiry=expiry))

    def test_input_validation_never_calls_sdk(self) -> None:
        cases = [("invalid_config", TOKEN, "10y"), ("token_missing", "", "1mo"),
                 ("token_missing", "   ", "1mo"), ("invalid_config", "x" * 4097, "1mo")]
        for code, token, expiry in cases:
            with self.subTest(code=code, expiry=expiry):
                self.assertEqual(self.code_of(self.mint(token, expiry)).code, code)
        self.assertEqual(FakeClient.created_tokens, [])
        self.assertEqual(FakeAuth.calls, [])

    def test_error_stage_mapping(self) -> None:
        cases = [
            (http_error(401), "unauthorized"), (http_error(403), "unauthorized"),
            (ApiError("x", status_code=401), "unauthorized"),
            (http_error(500), "mint_failed"), (ApiError("x"), "mint_failed"),
            (TransportError("x"), "connection_failed"),
        ]
        for exc, code in cases:
            with self.subTest(exc=type(exc).__name__, code=code):
                FakeClient.mint_error = exc
                self.assertEqual(self.code_of(self.mint()).code, code)
        self.assertEqual(mi.map_sdk_error(http_error(500), stage="mint").code, "mint_failed")

    def test_empty_minted_token_is_mint_failed(self) -> None:
        FakeAuth.minted = "  "
        self.assertEqual(self.code_of(self.mint()).code, "mint_failed")

    def test_errors_do_not_leak_secrets(self) -> None:
        FakeClient.mint_error = HttpError(
            f"{TOKEN} {PUSER}:{PPASS}", operation="op", status_code=401)
        assert_clean(self, chain_text(self.code_of(self.mint())))
        FakeClient.mint_error = HttpError(
            f"{TOKEN} {PUSER}:{PPASS}", operation="op", status_code=500)
        assert_clean(self, chain_text(self.code_of(self.mint())))


class SecretHygieneTest(Base):
    def test_config_repr_and_str(self) -> None:
        cfg = make_config()
        assert_clean(self, repr(cfg) + str(cfg))

    def test_logs_clean_on_all_paths(self) -> None:
        logs: list[str] = []
        FakePlaywright.connect_error = RuntimeError("refused")

        async def fail_cdp():
            async with self.open_ctx(logs):
                pass
        self.code_of(fail_cdp())
        FakePlaywright.connect_error = None

        async def ok():
            async with self.open_ctx(logs):
                pass
        asyncio.run(ok())
        FakeClient.quick_error = http_error(500)

        async def quick_fail():
            async with self.open_ctx(logs):
                pass
        self.code_of(quick_fail())
        assert_clean(self, "\n".join(logs + self.handler.lines))

    def test_errors_and_chains_clean(self) -> None:
        # SDK lỗi chứa secret trong message/context: map_sdk_error không được chuyển tiếp.
        leaky = HttpError(f"{TOKEN} {PUSER}:{PPASS}", operation="op", status_code=500)
        for stage in ("start", "generate", "inspect"):
            assert_clean(self, chain_text(mi.map_sdk_error(leaky, stage=stage)))

        FakeClient.quick_error = leaky

        async def quick_fail():
            async with self.open_ctx([]):
                pass
        err = self.code_of(quick_fail())
        assert_clean(self, chain_text(err))

        FakeClient.quick_error = None
        FakeClient.generate_error = leaky
        cfg = make_config(mi.ProxyMode.MULTILOGIN_RESIDENTIAL)
        assert_clean(self, chain_text(self.code_of(mi.resolve_proxy(FakeClient(), cfg, None))))

        FakeClient.user_error = leaky
        assert_clean(self, chain_text(self.code_of(mi.inspect_multilogin(make_config()))))
        assert_clean(self, chain_text(self.code_of(mi.preflight(make_config(), request_proxy=PROXY_URL))))

    def test_missing_token_error_clean(self) -> None:
        err = self.code_of(mi.preflight(make_config(token=""), request_proxy=PROXY_URL))
        assert_clean(self, chain_text(err))


class HttpProxyCredentialsTest(Base):
    """Playwright chặn 407 của context mặc định -> HTTP proxy có auth cần context kèm http_credentials."""

    def _connect(self, proxy):
        state = mi._LaunchState()
        state.playwright = FakePlaywright()
        conn = SimpleNamespace(port=1234, id="prof-1")

        async def run():
            state.browser = FakeBrowser()
            state.playwright.chromium.connect_over_cdp = lambda endpoint: _ret(state.browser)
            return await mi._connect_cdp(state, conn, proxy)

        async def _ret(value):
            return value

        async def starter():
            return await run()

        orig = mi.async_playwright
        mi.async_playwright = lambda: SimpleNamespace(start=lambda: _ret(state.playwright))
        try:
            return asyncio.run(starter()), state
        finally:
            mi.async_playwright = orig

    def test_http_proxy_with_auth_uses_new_context(self) -> None:
        proxy = mi.parse_custom_proxy("http://user:pass@host.example:5959")
        ctx, state = self._connect(proxy)
        self.assertEqual(ctx, "new-ctx")
        self.assertEqual(
            state.browser.new_context_kwargs,
            {"http_credentials": {"username": "user", "password": "pass"}},
        )

    def test_socks5_and_no_proxy_use_default_context(self) -> None:
        for proxy in (mi.parse_custom_proxy("socks5://user:pass@host.example:1080"), None):
            ctx, state = self._connect(proxy)
            self.assertEqual(ctx, "ctx")
            self.assertFalse(hasattr(state.browser, "new_context_kwargs"))

    def test_http_proxy_without_auth_uses_default_context(self) -> None:
        ctx, _ = self._connect(mi.parse_custom_proxy("http://host.example:8080"))
        self.assertEqual(ctx, "ctx")


if __name__ == "__main__":
    unittest.main(verbosity=2)
