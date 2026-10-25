from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_phase
from browser_phase import BrowserPhaseError, _drive_signup_flow
from gmail94_integration import Gmail94IntegrationError


class _FakeLocator:
    def __init__(self, selector: str, body_text: str) -> None:
        self.selector = selector
        self.body_text = body_text

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def is_visible(self, *, timeout: int) -> bool:
        del timeout
        return "input[name=\"code\"]" in self.selector

    async def inner_text(self, *, timeout: int) -> str:
        del timeout
        return self.body_text if self.selector == "body" else ""


class _OtpSendErrorPage:
    url = "https://auth.openai.com/email-verification"

    def __init__(self) -> None:
        self.body_text = "Enter the verification code\nCouldn't send code. Please try again."

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(selector, self.body_text)


class _MailProviderThatMustNotPoll:
    def __init__(self) -> None:
        self.calls = 0

    async def poll_otp(self, *args, **kwargs) -> str:
        del args, kwargs
        self.calls += 1
        return "123456"


class BrowserOtpSendErrorTests(unittest.TestCase):
    def test_signup_fails_before_polling_when_openai_could_not_send_code(self) -> None:
        urls = (
            "https://auth.openai.com/email-verification",
            "https://auth.openai.com/log-in/password",
            "https://auth.openai.com/create-account/password",
        )
        for url in urls:
            with self.subTest(url=url):
                page = _OtpSendErrorPage()
                page.url = url
                provider = _MailProviderThatMustNotPoll()
                request = SimpleNamespace(email="buyer@gmail.com")

                with self.assertRaisesRegex(BrowserPhaseError, "Couldn.t send code"):
                    asyncio.run(
                        _drive_signup_flow(
                            ctx=object(),
                            page=page,
                            request=request,
                            mail_provider=provider,
                            callback_holder={},
                            otp_started_at=None,
                            log=lambda _: None,
                            overall_timeout=0.01,
                        )
                    )

                self.assertEqual(provider.calls, 0)

    def test_mail_api_error_stops_without_resend(self) -> None:
        failures = (
            Gmail94IntegrationError("invalid_response", "Invalid mail response"),
            RuntimeError("mail connection failed"),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                page = _OtpSendErrorPage()
                page.body_text = "Check your inbox"
                provider = _MailProviderThatMustNotPoll()
                logs = []

                async def fail_poll(*args, **kwargs):
                    provider.calls += 1
                    raise failure

                async def ready(*args, **kwargs):
                    return 'input[name="code"]'

                async def register_password(*args, **kwargs):
                    return None

                async def no_delay(*args, **kwargs):
                    return None

                request = SimpleNamespace(
                    email="buyer@gmail.com", source_email=None,
                    password="ValidPassword123!",
                    otp_timeout_seconds=0.01, otp_resend_after_seconds=90,
                    otp_poll_interval_seconds=3,
                )

                with (
                    patch.object(provider, "poll_otp", fail_poll),
                    patch.object(browser_phase, "_register_with_password", register_password),
                    patch.object(browser_phase, "_wait_otp_form", ready),
                    patch.object(browser_phase.asyncio, "sleep", no_delay),
                ):
                    with self.assertRaisesRegex(BrowserPhaseError, "OTP provider failed"):
                        asyncio.run(_drive_signup_flow(
                            ctx=object(), page=page, request=request, mail_provider=provider,
                            callback_holder={}, otp_started_at=None, log=logs.append,
                            overall_timeout=1,
                        ))

                self.assertEqual(provider.calls, 1)
                self.assertFalse(
                    any("Resend" in line or "resend" in line for line in logs)
                )


if __name__ == "__main__":
    unittest.main()
