"""Offline lifecycle tests for the Gmail94 purchase gate."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gmail94_integration import Gmail94Purchase
from models import SignupResult
import web.manager as manager_module
from web.manager import Job, JobManager


class FakeSettings:
    def get(self, key):
        assert key == "mail_mode.gmail94_api_key"
        return "plain-api-key"


class FakeRepo:
    def __init__(self, events):
        self.events = events
        self.rows = {}

    def create(self, data):
        self.rows[data["id"]] = dict(data, mail_order_id=data.get("mail_order_id"), mail_service=data.get("mail_service"))

    def get_by_id(self, job_id):
        row = self.rows.get(job_id)
        return dict(row) if row else None

    def attach_mail_order(self, job_id, *, email, order_id, service):
        self.events.append("persist")
        self.rows[job_id].update(email=email, mail_order_id=order_id, mail_service=service)

    def update_status(self, job_id, status, **kwargs):
        self.rows[job_id].update(status=status, **{k: v for k, v in kwargs.items() if k != "log_line"})

    def append_log(self, job_id, line):
        return None

    def delete(self, job_id):
        self.rows.pop(job_id, None)


class FakeGateway:
    def __init__(self, events, *, fail=False):
        self.events = events
        self.fail = fail
        self.purchase_count = 0

    async def purchase_email(self):
        self.events.append("purchase")
        self.purchase_count += 1
        if self.fail:
            raise RuntimeError("purchase failed safely")
        return Gmail94Purchase("bought@gmail.com", "order-1", "chatgpt")


async def main() -> None:
    events = []
    repo = FakeRepo(events)
    gateway = FakeGateway(events)
    mgr = JobManager(
        max_concurrent=1,
        job_repo=repo,
        settings_repo=FakeSettings(),
        gmail94_gateway_factory=lambda key: gateway,
    )
    mgr._ensure_workers = lambda: None
    for invalid in (0, 201, True):
        try:
            mgr.add_gmail94_jobs(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid count accepted: {invalid!r}")
    created = mgr.add_gmail94_jobs(2, reg_mode="pure_request")
    assert len({job.email for job in created}) == 2
    assert all(job.email.endswith("@gmail94.invalid") for job in created)
    assert gateway.purchase_count == 0

    original_signup = manager_module.run_signup
    captured = {}

    async def fake_proxy(job, log):
        events.append("proxy")
        return None

    async def fake_persist(job, status, **kwargs):
        repo.update_status(job.id, status, **kwargs)
        return True

    async def fake_signup(request, *, mail_provider_override=None, **kwargs):
        events.append("signup")
        captured["request"] = request
        captured["provider"] = mail_provider_override
        return SignupResult(success=False, email=request.email, error="stop after contract assertion")

    async def fake_failure(job, error_msg):
        repo.update_status(job.id, "error", error=error_msg)
        job.status = "error"
        job.error = error_msg

    mgr._begin_job_proxy = fake_proxy
    mgr._persist_status = fake_persist
    mgr._persist_signup_failure = fake_failure
    manager_module.run_signup = fake_signup
    try:
        await mgr._run_job(created[0])
    finally:
        manager_module.run_signup = original_signup
    assert events[:4] == ["purchase", "persist", "proxy", "signup"]
    assert captured["request"].email == "bought@gmail.com"
    assert captured["request"].reg_mode == "pure_request"
    assert captured["provider"].order_id == "order-1"

    # Stored order is reused without another purchase.
    stored = created[0]
    before = gateway.purchase_count
    provider = await mgr._prepare_gmail94_job(stored, lambda line: None)
    assert gateway.purchase_count == before
    assert provider.order_id == "order-1"

    # An order paired with a placeholder is inconsistent and must never repurchase.
    bad = created[1]
    bad.mail_order_id = "order-bad"
    bad.mail_service = "chatgpt"
    repo.rows[bad.id].update(mail_order_id="order-bad", mail_service="chatgpt")
    before = gateway.purchase_count
    try:
        await mgr._prepare_gmail94_job(bad, lambda line: None)
    except RuntimeError as exc:
        assert "manual" in str(exc).lower()
    else:
        raise AssertionError("inconsistent order accepted")
    assert gateway.purchase_count == before

    # Queued cancellation costs nothing.
    cancel_events = []
    cancel_repo = FakeRepo(cancel_events)
    cancel_gateway = FakeGateway(cancel_events)
    cancel_mgr = JobManager(
        job_repo=cancel_repo, settings_repo=FakeSettings(),
        gmail94_gateway_factory=lambda key: cancel_gateway,
    )
    cancel_mgr._ensure_workers = lambda: None
    async def fake_cancel_persist(job, status, **kwargs):
        cancel_repo.update_status(job.id, status, **kwargs)
        return True
    cancel_mgr._persist_status = fake_cancel_persist
    cancel_mgr.add_gmail94_jobs(1)
    await cancel_mgr.stop_all()
    assert cancel_gateway.purchase_count == 0

    print("[PASS] Gmail94 job lifecycle")


if __name__ == "__main__":
    asyncio.run(main())
