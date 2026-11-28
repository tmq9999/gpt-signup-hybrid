"""End-to-end verification for Get Session UI controls, Clear Done/All, and Retry settings."""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import (
    JobRepository,
    RepositoryError,
    SettingsRepository,
    _EXACT_KEYS,
    _validate_type_constraint,
)
from web.manager import SessionJob, SessionJobManager


def test_settings_whitelist_and_constraints() -> None:
    expected_keys = (
        "session.max_concurrent",
        "session.job_timeout",
        "session.auto_retry",
        "session.auto_retry_max",
        "session.auto_retry_delay",
        "session.login_attempts",
    )
    for k in expected_keys:
        assert k in _EXACT_KEYS, f"Missing {k} in _EXACT_KEYS"

    _validate_type_constraint("session.max_concurrent", 5)
    _validate_type_constraint("session.job_timeout", 90)
    _validate_type_constraint("session.auto_retry", False)
    _validate_type_constraint("session.auto_retry_max", 0)
    _validate_type_constraint("session.auto_retry_delay", 15)
    _validate_type_constraint("session.login_attempts", 1)

    for bad_key, bad_val in (
        ("session.max_concurrent", 0),
        ("session.job_timeout", 10),
        ("session.auto_retry", 1),
        ("session.auto_retry_max", -1),
        ("session.auto_retry_delay", 2),
        ("session.login_attempts", 0),
    ):
        try:
            _validate_type_constraint(bad_key, bad_val)
            raise AssertionError(f"Expected RepositoryError for {bad_key}={bad_val!r}")
        except RepositoryError:
            pass
    print("[PASS] TC-01 session.* Settings Store whitelist & constraints OK")


async def _async_manager_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test_ses.db"
        engine = DatabaseEngine(str(db_path))
        job_repo = JobRepository(engine)
        settings_repo = SettingsRepository(engine)

        # Ensure another job_type row is untouched by session clear operations
        job_repo.create({
            "id": "reg001",
            "email": "keep@reg.com",
            "combo": "keep@reg.com|pw",
            "mail_mode": "outlook",
            "status": "cancelled",
            "created_at": 1.0,
            "job_type": "signup",
        })

        sm = SessionJobManager(max_concurrent=1, job_repo=job_repo)

        # Seed cancelled, error, success session jobs directly (no worker race)
        for jid, st in (("s_cancel", "cancelled"), ("s_err", "error"), ("s_ok", "success")):
            sj = SessionJob(
                id=jid,
                email=f"{jid}@icloud.com",
                password="pw123",
                secret="JBSWY3DPEBLW64TMMQ======",
                status=st,  # type: ignore[arg-type]
                session_data={"accessToken": f"tok_{jid}", "account": {"planType": "plus"}} if st == "success" else None,
            )
            job_repo.create({
                "id": sj.id,
                "email": sj.email,
                "combo": f"{sj.email}|pw123|JBSWY3DPEBLW64TMMQ======",
                "mail_mode": "outlook",
                "status": st,
                "password": sj.password,
                "secret": sj.secret,
                "created_at": sj.created_at,
                "job_type": "session",
            })
            sm.jobs[jid] = sj
            sm.order.append(jid)

        secrets_map = sm.get_secrets_map()
        assert secrets_map["s_ok"]["access_token"] == "tok_s_ok"
        assert secrets_map["s_ok"]["secret"] == "JBSWY3DPEBLW64TMMQ======"

        # 1. Clear Done MUST clear cancelled + error + success!
        removed = sm.clear_finished()
        assert removed == 3, f"Expected Clear Done to remove 3 terminal jobs (incl. cancelled), got {removed}"
        assert len(sm.jobs) == 0
        remaining_db = job_repo.list_all()
        assert [r["id"] for r in remaining_db] == ["reg001"], f"Unexpected DB rows: {remaining_db}"

        # 2. Seed queued + cancelled jobs and test Clear All
        for jid, st in (("s_q1", "queued"), ("s_c2", "cancelled")):
            sj = SessionJob(id=jid, email=f"{jid}@icloud.com", password="pw", status=st)  # type: ignore[arg-type]
            job_repo.create({
                "id": sj.id,
                "email": sj.email,
                "combo": f"{sj.email}|pw|",
                "mail_mode": "outlook",
                "status": st,
                "created_at": sj.created_at,
                "job_type": "session",
            })
            sm.jobs[jid] = sj
            sm.order.append(jid)

        cleared_all = await sm.clear_all()
        assert cleared_all == 2, f"Expected clear_all=2, got {cleared_all}"
        assert len(sm.jobs) == 0
        assert [r["id"] for r in job_repo.list_all()] == ["reg001"]

        # 3. Verify disabling retry (auto_retry_max=0, login_attempts=1) & Settings hydration
        sm.set_auto_retry(False, max_retries=0, delay=25)
        sm.set_login_attempts(1)
        assert sm.auto_retry is False
        assert sm.auto_retry_max == 0
        assert sm.auto_retry_delay == 25.0
        assert sm.login_attempts == 1

        settings_repo.bulk_set({
            "session.job_timeout": 95,
            "session.max_concurrent": 4,
            "session.auto_retry": False,
            "session.auto_retry_max": 0,
            "session.auto_retry_delay": 30,
            "session.login_attempts": 1,
        })
        sm2 = SessionJobManager(max_concurrent=1, job_repo=job_repo)
        sm2.apply_settings(settings_repo.list())
        assert sm2.job_timeout == 95.0
        assert sm2.max_concurrent == 4
        assert sm2.auto_retry is False
        assert sm2.auto_retry_max == 0
        assert sm2.auto_retry_delay == 30.0
        assert sm2.login_attempts == 1

        engine.close()
    print("[PASS] TC-02 SessionJobManager Clear Done (cancelled), Clear All, Retry=0 & Settings hydration OK")


def test_frontend_dom_and_wiring() -> None:
    html = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
    ses_js = (ROOT / "web/static/session.js").read_text(encoding="utf-8")
    app_js = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
    server_py = (ROOT / "web/server.py").read_text(encoding="utf-8")

    required_ids = (
        "ses-job-timeout",
        "ses-login-attempts",
        "ses-auto-retry-max",
        "ses-auto-retry-delay",
        "ses-reuse-toggle",
        "ses-btn-retry-failed",
        "ses-btn-clear-done",
        "ses-btn-clear-all",
        "ses-success-pane",
        "ses-badge-filters",
        "ses-btn-copy-tokens",
        "ses-btn-copy-success",
    )
    for dom_id in required_ids:
        assert f'id="{dom_id}"' in html, f"index.html missing id={dom_id}"
        assert dom_id in ses_js, f"session.js not wiring id={dom_id}"

    for endpoint in (
        "/api/session/jobs/clear-all",
        "/api/session/jobs/retry-failed",
        "/api/session/jobs/secrets",
        "/api/session/config",
    ):
        assert endpoint in server_py, f"web/server.py missing {endpoint}"
        assert endpoint in ses_js, f"session.js missing call to {endpoint}"

    assert "ensureAuthTokenOn401" in app_js and "ensureAuthTokenOn401" in ses_js
    print("[PASS] TC-03 Frontend DOM controls, session.js wiring, 401 prompt & FastAPI routes OK")


def main() -> int:
    test_settings_whitelist_and_constraints()
    asyncio.run(_async_manager_checks())
    test_frontend_dom_and_wiring()
    print("[ALL PASS] Get Session UI & Backend controls verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
