from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_phase


class _Page:
    url = "https://auth.openai.com/email-verification"


class _FailingMailProvider:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def poll_otp(self, **_kwargs):
        self.events.append("poll")
        raise RuntimeError("stop after ordering assertion")


class _FakeRequest:
    method = "POST"


class _FakeResponse:
    def __init__(self, *, url: str, status: int, body=None) -> None:
        self.url = url
        self.status = status
        self.request = _FakeRequest()
        self._body = body

    async def json(self):
        return self._body


class _FakeLocator:
    def __init__(self, page: "_PasswordFormPage", selector: str) -> None:
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    async def is_visible(self, *, timeout: int) -> bool:
        del timeout
        return True

    async def fill(self, value: str) -> None:
        self.page.events.append(("fill", self.selector, value))

    async def click(self, **_kwargs) -> None:
        self.page.events.append(("click", self.selector))
        self.page.on_click()


class _NavigationResponse:
    def __init__(self, status: int, url: str) -> None:
        self.status = status
        self.url = url


class _PasswordFormPage:
    def __init__(
        self,
        *,
        register_status: int = 200,
        register_body=None,
        otp_send_status: int = 200,
        silent_clicks: int = 0,
        sentinel_ready_after_loads: int = 0,
    ) -> None:
        self.url = "https://auth.openai.com/email-verification"
        self.events: list[tuple] = []
        self.register_response = _FakeResponse(
            url="https://auth.openai.com/api/accounts/user/register",
            status=register_status,
            body=register_body,
        )
        self.otp_send_status = otp_send_status
        self.silent_clicks = silent_clicks
        self.sentinel_ready_after_loads = sentinel_ready_after_loads
        self.password_loads = 0
        self.clicks = 0
        self.listeners: dict[str, list] = {}

    async def evaluate(self, js: str, *_args):
        if "SentinelSDK ===" in js:
            return self.password_loads > self.sentinel_ready_after_loads
        return {}

    def on(self, event: str, handler) -> None:
        self.listeners.setdefault(event, []).append(handler)

    def remove_listener(self, event: str, handler) -> None:
        self.listeners[event].remove(handler)

    def on_click(self) -> None:
        self.clicks += 1
        if self.clicks <= self.silent_clicks:
            return  # form chưa hydrate: click không phát sinh request
        request = SimpleNamespace(url=self.register_response.url, method="POST")
        for handler in list(self.listeners.get("request", [])):
            handler(request)
        for handler in list(self.listeners.get("response", [])):
            handler(self.register_response)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    async def wait_for_url(self, *_args, **_kwargs) -> None:
        raise TimeoutError("frontend did not follow continuation in fake")

    async def goto(self, url: str, **_kwargs):
        self.events.append(("goto", url))
        if url.endswith("/create-account/password"):
            self.url = url
            self.password_loads += 1
            return _NavigationResponse(200, url)
        self.url = "https://auth.openai.com/email-verification"
        return _NavigationResponse(self.otp_send_status, self.url)


class _LoginLocator:
    def __init__(self, page: "_LoginPage", selector: str) -> None:
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    async def is_visible(self, *, timeout: int) -> bool:
        del timeout
        return "password" in self.selector

    async def click(self, **_kwargs) -> None:
        if "one-time code" in self.selector:
            self.page.one_time_code_clicked = True

    async def fill(self, _value: str) -> None:
        return None

    async def type(self, _value: str, **_kwargs) -> None:
        return None

    async def text_content(self, **_kwargs) -> str:
        if "role=\"alert\"" in self.selector or "class*=" in self.selector:
            return "Incorrect password"
        return ""


class _LoginPage:
    url = "https://auth.openai.com/log-in/password"

    def __init__(self) -> None:
        self.one_time_code_clicked = False

    def locator(self, selector: str) -> _LoginLocator:
        return _LoginLocator(self, selector)

    async def click(self, _selector: str, **_kwargs) -> None:
        return None


class BrowserPasswordBeforeOtpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        patcher = patch.object(browser_phase, "_FRONTEND_OTP_WAIT_SECONDS", 0.1)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_direct_otp_registers_password_before_mailbox_poll(self) -> None:
        """Catches a direct /email-verification branch that skips password."""
        events: list[str] = []

        async def detect_otp(_page):
            return "otp"

        async def register_password(_page, *, email, password, log):
            del email, password, log
            events.append("register")

        async def otp_form_ready(*_args, **_kwargs):
            return 'input[name="code"]'

        request = SimpleNamespace(
            email="new@example.com",
            password="ValidPassword123!",
            source_email=None,
            otp_timeout_seconds=1.0,
            otp_resend_after_seconds=1.0,
            otp_poll_interval_seconds=0.01,
        )

        with (
            patch.object(browser_phase, "_detect_screen", detect_otp),
            patch.object(browser_phase, "_register_with_password", register_password),
            patch.object(browser_phase, "_wait_otp_form", otp_form_ready),
        ):
            with self.assertRaisesRegex(
                browser_phase.BrowserPhaseError,
                "OTP provider failed",
            ):
                await browser_phase._drive_signup_flow(
                    ctx=object(),
                    page=_Page(),
                    request=request,
                    mail_provider=_FailingMailProvider(events),
                    callback_holder={},
                    otp_started_at=None,
                    log=lambda _message: None,
                    overall_timeout=3.0,
                )

        self.assertEqual(events[:2], ["register", "poll"])

    async def test_register_helper_submits_native_form_before_otp_send(self) -> None:
        """Catches direct fetch registration that bypasses the password form."""
        page = _PasswordFormPage(
            register_body={
                "continue_url": "https://auth.openai.com/api/accounts/email-otp/send"
            }
        )

        await browser_phase._register_with_password(
            page,
            email="new@example.com",
            password="ValidPassword123!",
            log=lambda _message: None,
        )

        self.assertIn(
            ("goto", "https://auth.openai.com/create-account/password"),
            page.events,
        )
        self.assertTrue(any(event[0] == "fill" for event in page.events))
        self.assertTrue(any(event[0] == "click" for event in page.events))
        self.assertEqual(
            page.events[-1],
            ("goto", "https://auth.openai.com/api/accounts/email-otp/send"),
        )

    async def test_register_reclicks_when_form_not_hydrated(self) -> None:
        """Click đầu không phát sinh request (form chưa hydrate) -> click lại, không đăng ký hai lần."""
        page = _PasswordFormPage(
            register_body={"continue_url": "https://auth.openai.com/api/accounts/email-otp/send"},
            silent_clicks=1,
        )
        logs: list[str] = []
        with patch.object(browser_phase, "_REGISTER_CLICK_WINDOW_SECONDS", 0.3):
            await browser_phase._register_with_password(
                page, email="new@example.com", password="ValidPassword123!", log=logs.append
            )
        self.assertEqual(page.clicks, 2)
        self.assertTrue(any("click #1" in line for line in logs))

    async def test_register_no_request_after_all_clicks_fails_with_detail(self) -> None:
        page = _PasswordFormPage(silent_clicks=99)
        with (
            patch.object(browser_phase, "_REGISTER_CLICK_WINDOW_SECONDS", 0.2),
            patch.object(browser_phase, "_REGISTER_RESPONSE_TIMEOUT_SECONDS", 0.2),
        ):
            with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "request_sent=False"):
                await browser_phase._register_with_password(
                    page, email="new@example.com", password="ValidPassword123!", log=lambda _m: None
                )
        self.assertEqual(page.clicks, browser_phase._REGISTER_CLICK_ATTEMPTS * browser_phase._REGISTER_FORM_LOADS)

    async def test_reload_when_sentinel_sdk_not_ready(self) -> None:
        """sdk.js chưa nạp ở lần đầu -> không bấm, nạp lại trang; lần sau sẵn sàng thì bấm đúng 1 lần."""
        page = _PasswordFormPage(
            register_body={"continue_url": "https://auth.openai.com/api/accounts/email-otp/send"},
            sentinel_ready_after_loads=1,
        )
        logs: list[str] = []
        with patch.object(browser_phase, "_SENTINEL_READY_TIMEOUT_SECONDS", 0.3):
            await browser_phase._register_with_password(
                page, email="new@example.com", password="ValidPassword123!", log=logs.append
            )
        self.assertEqual(page.password_loads, 2)
        self.assertEqual(page.clicks, 1)
        self.assertTrue(any("Sentinel SDK chưa sẵn sàng" in line for line in logs))

    async def test_register_http_error_blocks_otp_send(self) -> None:
        """Catches treating a rejected password registration as success."""
        page = _PasswordFormPage(register_status=400, register_body={"error": "bad"})

        with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "HTTP 400"):
            await browser_phase._register_with_password(
                page,
                email="new@example.com",
                password="ValidPassword123!",
                log=lambda _message: None,
            )

        self.assertFalse(
            any(event == ("goto", "https://auth.openai.com/api/accounts/email-otp/send") for event in page.events)
        )

    async def test_register_rejects_foreign_otp_continuation(self) -> None:
        """Catches following an untrusted or wrong authorization continuation."""
        page = _PasswordFormPage(
            register_body={"continue_url": "https://example.com/api/accounts/email-otp/send"}
        )

        with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "continue_url"):
            await browser_phase._register_with_password(
                page,
                email="new@example.com",
                password="ValidPassword123!",
                log=lambda _message: None,
            )

    async def test_otp_send_http_error_is_fatal(self) -> None:
        """Catches polling a mailbox after OpenAI rejected OTP delivery."""
        page = _PasswordFormPage(
            register_body={"continue_url": "/api/accounts/email-otp/send"},
            otp_send_status=429,
        )

        with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "OTP send HTTP 429"):
            await browser_phase._register_with_password(
                page,
                email="new@example.com",
                password="ValidPassword123!",
                log=lambda _message: None,
            )

    async def test_about_you_without_confirmed_password_is_fatal(self) -> None:
        """Catches onboarding an account that reached About You via OTP-only."""

        async def detect_about_you(_page):
            return "about_you"

        request = SimpleNamespace(
            email="new@example.com",
            password="ValidPassword123!",
            name="Test User",
            birthdate="1995-06-15",
        )

        async def no_wait(*_args, **_kwargs):
            return None

        async def forbidden_about_you(*_args, **_kwargs):
            raise AssertionError("About You must not run before password confirmation")

        with (
            patch.object(browser_phase, "_detect_screen", detect_about_you),
            patch.object(browser_phase, "_wait_oai_sc", no_wait),
            patch.object(browser_phase, "_fill_about_you", forbidden_about_you),
        ):
            with self.assertRaisesRegex(
                browser_phase.BrowserPhaseError,
                "password.*not confirmed",
            ):
                await browser_phase._drive_signup_flow(
                    ctx=object(),
                    page=_Page(),
                    request=request,
                    mail_provider=object(),
                    callback_holder={},
                    otp_started_at=None,
                    log=lambda _message: None,
                    overall_timeout=0.1,
                )

    async def test_wrong_password_does_not_fallback_to_one_time_code(self) -> None:
        """Catches returning success with a password the server rejected."""
        page = _LoginPage()

        async def detect_login(_page):
            return "password_login"

        async def no_delay(_seconds):
            return None

        request = SimpleNamespace(
            email="existing@example.com",
            password="WrongPassword123!",
        )

        with (
            patch.object(browser_phase, "_detect_screen", detect_login),
            patch.object(browser_phase.asyncio, "sleep", no_delay),
        ):
            with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "login error"):
                await browser_phase._drive_signup_flow(
                    ctx=object(),
                    page=page,
                    request=request,
                    mail_provider=object(),
                    callback_holder={},
                    otp_started_at=None,
                    log=lambda _message: None,
                    overall_timeout=0.1,
                )

        self.assertFalse(page.one_time_code_clicked)

    async def test_delayed_password_input_hydration_and_auth_page_query_preserved(self) -> None:
        """Trang /create-account/password?auth_page=... chưa mount input ngay lúc đầu -> đợi hydrate thành công và giữ nguyên ?auth_page khi reload."""
        page = _PasswordFormPage(
            register_body={"continue_url": "https://auth.openai.com/email-verification?auth_page=tok123"},
            sentinel_ready_after_loads=1,
        )
        page.url = "https://auth.openai.com/create-account/password?auth_page=tok123"
        page.password_loads = 1
        visibility_checks = 0

        orig_locator = page.locator

        class _DelayedLocator(_FakeLocator):
            async def is_visible(self, *, timeout: int) -> bool:
                nonlocal visibility_checks
                del timeout
                visibility_checks += 1
                return visibility_checks >= 5

        page.locator = lambda selector: _DelayedLocator(page, selector)  # type: ignore[assignment]
        orig_goto = page.goto

        async def _goto_preserve_query(url: str, **kwargs):
            self.events_urls.append(url)
            if "/create-account/password" in url:
                page.url = url
                page.password_loads += 1
                return _NavigationResponse(200, url)
            return await orig_goto(url, **kwargs)

        self.events_urls: list[str] = []
        page.goto = _goto_preserve_query  # type: ignore[assignment]

        with (
            patch.object(browser_phase, "_SENTINEL_READY_TIMEOUT_SECONDS", 0.2),
            patch.object(browser_phase.asyncio, "sleep", lambda _s: _noop_async()),
        ):
            await browser_phase._register_with_password(
                page,
                email="new@example.com",
                password="ValidPassword123!",
                log=lambda _m: None,
            )

        self.assertGreaterEqual(visibility_checks, 5)
        self.assertIn(
            "https://auth.openai.com/create-account/password?auth_page=tok123",
            self.events_urls,
        )

    async def test_account_creation_failed_fails_fast_with_clear_error(self) -> None:
        """Domain vùng (vd @outlook.in, @outlook.com.tr) trả HTTP 400 account_creation_failed -> báo lỗi rõ ngay, không treo chờ OTP 6 phút."""
        page = _PasswordFormPage(
            register_status=400,
            register_body={"error": {"code": "account_creation_failed", "message": "Failed to create account."}},
        )
        page.url = "https://auth.openai.com/email-verification?auth_page=orig999"

        with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "account_creation_failed"):
            await browser_phase._register_with_password(
                page,
                email="regional@outlook.in",
                password="ValidPassword123!",
                log=lambda _m: None,
            )

    async def test_continue_screen_does_not_loop_after_password_attempt(self) -> None:
        """Sau khi đã thử tạo mật khẩu (hoặc fallback về /email-verification), nút password trên trang không được gây vòng lặp vô hạn."""
        events: list[str] = []

        class _EmailVerificationWithPwdBtnPage:
            url = "https://auth.openai.com/email-verification"

            def locator(self, selector: str):
                visible = "password" in selector or 'name="code"' in selector

                class _Loc:
                    @property
                    def first(self):
                        return self

                    async def is_visible(self, *, timeout: int = 0) -> bool:
                        del timeout
                        return visible

                    async def inner_text(self, *, timeout: int = 0) -> str:
                        del timeout
                        return "Check your inbox"

                return _Loc()

        async def register_once(_page, *, email, password, log):
            del email, password, log
            events.append("register")

        async def otp_form_ready(*_args, **_kwargs):
            return 'input[name="code"]'

        request = SimpleNamespace(
            email="regional@outlook.in",
            password="ValidPassword123!",
            source_email=None,
            otp_timeout_seconds=1.0,
            otp_resend_after_seconds=1.0,
            otp_poll_interval_seconds=0.01,
        )

        with (
            patch.object(browser_phase, "_register_with_password", register_once),
            patch.object(browser_phase, "_wait_otp_form", otp_form_ready),
            patch.object(browser_phase.asyncio, "sleep", lambda _s: _noop_async()),
        ):
            with self.assertRaisesRegex(browser_phase.BrowserPhaseError, "OTP provider failed"):
                await browser_phase._drive_signup_flow(
                    ctx=object(),
                    page=_EmailVerificationWithPwdBtnPage(),
                    request=request,
                    mail_provider=_FailingMailProvider(events),
                    callback_holder={},
                    otp_started_at=None,
                    log=lambda _m: None,
                    overall_timeout=3.0,
                )

        self.assertEqual(events, ["register", "poll"])


async def _noop_async() -> None:
    return None


if __name__ == "__main__":
    unittest.main()
