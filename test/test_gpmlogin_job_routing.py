"""Contracts for GPMLogin job validation, preflight, and request routing."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gpmlogin_integration import GPMConnectionStatus, GPMGroupInfo, GPMLoginIntegrationError
from models import SignupRequest, SignupResult
from db.repositories import _validate_type_constraint
import web.manager as manager_module
import web.server as server


class FakeSettings:
    def __init__(self, values):
        self.values = values

    def get(self, key):
        return self.values.get(key)


class FakeManager:
    max_concurrent = 3

    def __init__(self):
        self.add_calls = []

    def add_jobs(self, combos, **kwargs):
        self.add_calls.append((combos, kwargs))
        return []

    def add_gmail94_jobs(self, count, **kwargs):
        self.add_calls.append((count, kwargs))
        return []


def test_signup_request_accepts_gpmlogin() -> None:
    request = SignupRequest(email="user@example.com", reg_mode="gpmlogin")
    assert request.reg_mode == "gpmlogin"
    with pytest.raises(ValidationError):
        SignupRequest(email="user@example.com", reg_mode="unknown")


def test_reg_mode_setting_accepts_gpmlogin() -> None:
    _validate_type_constraint("reg_mode.current", "gpmlogin")


def test_add_jobs_gpmlogin_preflights_before_manager(monkeypatch) -> None:
    manager = FakeManager()
    settings = FakeSettings({"gpm.api_port": 9495, "gpm.group_id": "g1"})
    calls = []

    async def inspect(port, group_id=None):
        calls.append((port, group_id))
        return GPMConnectionStatus(port, "GPM", (GPMGroupInfo("g1", "Main"),))

    monkeypatch.setattr(server, "_settings_repo", settings)
    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    monkeypatch.setattr(server, "get_manager", lambda: manager)
    asyncio.run(server.add_jobs(server.AddJobsRequest(
        mail_mode="outlook", combos="a|b|c|d", reg_mode="gpmlogin"
    )))
    assert calls == [(9495, "g1")]
    assert len(manager.add_calls) == 1


def test_gpmlogin_preflight_failure_queues_nothing(monkeypatch) -> None:
    manager = FakeManager()
    monkeypatch.setattr(server, "_settings_repo", FakeSettings({"gpm.api_port": 9495, "gpm.group_id": "gone"}))
    monkeypatch.setattr(server, "get_manager", lambda: manager)

    async def inspect(_port, _group_id=None):
        raise GPMLoginIntegrationError("group_not_found", "missing")

    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(server.add_jobs(server.AddJobsRequest(
            mail_mode="outlook", combos="a|b|c|d", reg_mode="gpmlogin"
        )))
    assert caught.value.status_code == 422
    assert manager.add_calls == []


def test_gmail94_gpmlogin_preflight_happens_before_worker_purchase(monkeypatch) -> None:
    order = []
    manager = FakeManager()
    monkeypatch.setattr(server, "_settings_repo", FakeSettings({
        "gpm.api_port": 9495,
        "gpm.group_id": "g1",
        "mail_mode.gmail94_api_key": "key",
    }))
    monkeypatch.setattr(server, "get_manager", lambda: manager)

    async def inspect(port, group_id=None):
        order.append("gpm")
        return GPMConnectionStatus(port, "GPM", (GPMGroupInfo(group_id, "Main"),))

    class Gateway:
        def __init__(self, _key):
            pass

        async def preflight(self, **_kwargs):
            order.append("gmail94")
            return SimpleNamespace(to_api_dict=lambda: {})

        async def purchase_email(self):
            raise AssertionError("submission must not purchase email")

    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    monkeypatch.setattr(server, "_gmail94_gateway_factory", Gateway)
    asyncio.run(server.add_jobs(server.AddJobsRequest(
        mail_mode="gmail94", gmail94_count=2, combos="", reg_mode="gpmlogin"
    )))
    assert order == ["gpm", "gmail94"]
    assert len(manager.add_calls) == 1


def test_manager_injects_current_gpm_config_into_request(monkeypatch) -> None:
    settings = FakeSettings({"gpm.api_port": 9496, "gpm.group_id": "g-current"})
    manager = manager_module.JobManager(settings_repo=settings)
    manager.set_use_proxy(False)
    job = manager_module.Job(
        id="job-1",
        email="user@example.com",
        combo="user@example.com",
        mail_mode="worker",
        reg_mode="gpmlogin",
    )
    manager.jobs[job.id] = job
    manager.order.append(job.id)
    captured = []

    class Spec:
        @staticmethod
        def parse_line(raw):
            return SimpleNamespace(email=raw, raw=raw)

        @staticmethod
        def build_request(parsed, **kwargs):
            return SignupRequest(email=parsed.email, reg_mode=kwargs["reg_mode"])

    async def fake_run_signup(request, **_kwargs):
        captured.append(request)
        return SignupResult(success=False, email=request.email, error="expected stop")

    monkeypatch.setattr(manager_module, "get_spec", lambda _mode: Spec())
    monkeypatch.setattr(manager_module, "run_signup", fake_run_signup)
    asyncio.run(manager._run_job(job))
    assert captured[0].gpm_api_port == 9496
    assert captured[0].gpm_group_id == "g-current"


def test_gpmlogin_failed_job_requires_manual_retry() -> None:
    manager = manager_module.JobManager()
    manager.set_auto_retry(True, max_retries=3, delay=5)
    job = manager_module.Job(
        id="job-gpm-failed",
        email="user@example.com",
        combo="user@example.com",
        reg_mode="gpmlogin",
        status="error",
        error="profile start failed",
    )
    requeued = asyncio.run(manager._maybe_auto_retry(job))
    assert requeued is False
    assert job.retry_count == 0
    assert any("retry thủ công" in line for line in job.log_lines)
