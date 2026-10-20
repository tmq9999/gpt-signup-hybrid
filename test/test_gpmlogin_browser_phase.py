"""Browser-phase dispatch contracts for GPMLogin mode."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_phase
from models import BrowserHandoff, SignupRequest


def make_settings(tmp_path: Path, *, engine: str = "chrome"):
    return SimpleNamespace(
        browser_engine=engine,
        profiles_dir=tmp_path / "profiles",
        browser_camoufox_profile_dir=tmp_path / "cf-template",
        browser_profile_template_dir=tmp_path / "chrome-template",
        profile_dir_for=lambda job_id: tmp_path / "profiles" / job_id,
        runtime_dir=tmp_path,
        browser_viewport_width=1440,
        browser_viewport_height=800,
        browser_random_screen=True,
        browser_channel=None,
    )


def valid_cookies():
    return [
        {"name": name, "value": "v", "domain": ".openai.com", "path": "/"}
        for name in browser_phase._REQUIRED_AUTH_COOKIES
    ]


def install_success_fakes(monkeypatch, calls, logs=None):
    context = SimpleNamespace(pages=[])

    @asynccontextmanager
    async def open_context(**kwargs):
        calls.append(kwargs)
        try:
            yield context, "profile-123"
        finally:
            if logs is not None:
                logs.append("[GPMLogin] Warning: could not stop profile profile-123")

    async def drive(**kwargs):
        assert kwargs["ctx"] is context
        return "https://chatgpt.com/api/auth/callback/openai?code=c&state=s", 4.5, "state-1", valid_cookies()

    monkeypatch.setattr(browser_phase, "open_gpmlogin_signup_context", open_context)
    monkeypatch.setattr(browser_phase, "_drive_signup_in_context", drive)


def run_phase(tmp_path, monkeypatch, *, proxy="http://u:p@127.0.0.1:9000", headless=True, logs=None):
    calls = []
    install_success_fakes(monkeypatch, calls, logs)
    request = SignupRequest(
        email="user@example.com",
        reg_mode="gpmlogin",
        gpm_api_port=9495,
        gpm_group_id="group-1",
        proxy=proxy,
        headless=headless,
        profile_template=False,
        mfa_inline=False,
    )
    handoff, otp_seconds = asyncio.run(browser_phase.run_browser_phase(
        request=request,
        settings=make_settings(tmp_path),
        mail_provider=SimpleNamespace(),
        otp_started_at=datetime.now(timezone.utc),
        log=(logs.append if logs is not None else lambda _message: None),
    ))
    return calls, handoff, otp_seconds


def test_gpmlogin_mode_dispatches_to_gpm_context(tmp_path, monkeypatch) -> None:
    calls, _handoff, _seconds = run_phase(tmp_path, monkeypatch)
    assert len(calls) == 1


def test_gpmlogin_runner_passes_email_proxy_group_port_headless_and_viewport(tmp_path, monkeypatch) -> None:
    calls, _handoff, _seconds = run_phase(tmp_path, monkeypatch)
    assert calls[0] == {
        "port": 9495,
        "group_id": "group-1",
        "email": "user@example.com",
        "proxy": "http://u:p@127.0.0.1:9000",
        "headless": True,
        "viewport": (1440, 800),
        "log": calls[0]["log"],
    }


def test_gpmlogin_success_returns_standard_handoff(tmp_path, monkeypatch) -> None:
    _calls, handoff, seconds = run_phase(tmp_path, monkeypatch, proxy=None, headless=False)
    assert isinstance(handoff, BrowserHandoff)
    assert handoff.state_param == "state-1"
    assert handoff.callback_url.endswith("code=c&state=s")
    assert seconds == 4.5


def test_gpmlogin_does_not_enter_non_idempotent_launch_retry(tmp_path, monkeypatch) -> None:
    calls = []

    @asynccontextmanager
    async def failing_context(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("Target page, context or browser has been closed")
        yield

    monkeypatch.setattr(browser_phase, "open_gpmlogin_signup_context", failing_context)
    request = SignupRequest(
        email="user@example.com", reg_mode="gpmlogin", gpm_api_port=9495,
        gpm_group_id="group-1", profile_template=False,
    )
    with pytest.raises(browser_phase.BrowserPhaseError):
        asyncio.run(browser_phase.run_browser_phase(
            request=request, settings=make_settings(tmp_path), mail_provider=SimpleNamespace(),
            otp_started_at=datetime.now(timezone.utc), log=lambda _message: None,
        ))
    assert len(calls) == 1


def test_cleanup_warning_does_not_replace_success(tmp_path, monkeypatch) -> None:
    logs = []
    _calls, handoff, _seconds = run_phase(tmp_path, monkeypatch, logs=logs)
    assert handoff.state_param == "state-1"
    assert any("Warning" in line for line in logs)


def test_existing_browser_mode_still_selects_camoufox_or_chromium() -> None:
    source = (ROOT / "browser_phase.py").read_text(encoding="utf-8")
    assert 'runner = _run_camoufox_once if engine == "camoufox" else _run_chromium_once' in source
    assert 'if request.reg_mode == "gpmlogin"' in source
