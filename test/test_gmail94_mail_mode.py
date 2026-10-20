"""Registry and provider-injection contracts for Gmail94 mode."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from models import SignupRequest, SignupResult
from web.mail_modes import serialize_for_api
import signup


class FakeProvider:
    pass


async def main() -> None:
    modes = {item["id"]: item for item in serialize_for_api()}
    assert modes["gmail94"]["input_kind"] == "count"
    assert modes["gmail_advanced"]["input_kind"] == "lines"
    SignupRequest(email="x@gmail.com", mail_provider="gmail94")

    provider = FakeProvider()
    original_build = signup._build_mail_provider
    original_request = signup.run_request_phase
    original_browser = signup.run_browser_phase
    original_http = signup.run_http_phase
    seen: list[tuple[str, str, object]] = []

    def forbidden_build(*args, **kwargs):
        raise AssertionError("_build_mail_provider must not run when override is supplied")

    async def fake_request_phase(*, request, mail_provider, **kwargs):
        seen.append(("pure_request", request.email, mail_provider))
        return SignupResult(success=True, email=request.email)

    async def fake_browser_phase(*, request, mail_provider, **kwargs):
        seen.append(("browser", request.email, mail_provider))
        return SimpleNamespace(two_factor=None, two_factor_partial=None), 0.1

    async def fake_http_phase(**kwargs):
        return {"session_token": "session", "access_token": "access", "cookies": []}

    signup._build_mail_provider = forbidden_build
    signup.run_request_phase = fake_request_phase
    signup.run_browser_phase = fake_browser_phase
    signup.run_http_phase = fake_http_phase
    try:
        for mode in ("pure_request", "browser"):
            request = SignupRequest(
                email="paid@gmail.com",
                mail_provider="gmail94",
                reg_mode=mode,
                password="Password123!",
                name="Tester",
                birthdate="1990-01-01",
            )
            result = await signup.run_signup(request, mail_provider_override=provider, log=lambda line: None)
            assert result.success is True
        assert seen == [
            ("pure_request", "paid@gmail.com", provider),
            ("browser", "paid@gmail.com", provider),
        ]
    finally:
        signup._build_mail_provider = original_build
        signup.run_request_phase = original_request
        signup.run_browser_phase = original_browser
        signup.run_http_phase = original_http

    missing = await signup.run_signup(
        SignupRequest(
            email="paid@gmail.com", mail_provider="gmail94", password="Password123!",
            name="Tester", birthdate="1990-01-01",
        ),
        log=lambda line: None,
    )
    assert missing.success is False
    assert "override" in (missing.error or "").lower()
    print("[PASS] Gmail94 mail mode and provider injection")


if __name__ == "__main__":
    asyncio.run(main())
