"""Regression tests for durable signup registration mode."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
import sys
import time


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import JobRepository
import web.manager as manager_module


def _job(job_id: str, *, reg_mode: str, status: str = "error") -> dict:
    return {
        "id": job_id,
        "email": f"{job_id}@example.com",
        "combo": f"{job_id}@example.com",
        "mail_mode": "gmail94",
        "reg_mode": reg_mode,
        "status": status,
        "created_at": time.time(),
        "job_type": "signup",
    }


def test_job_repository_persists_reg_mode(tmp_path: Path) -> None:
    engine = DatabaseEngine(tmp_path / "fresh.db")
    jobs = JobRepository(engine)

    jobs.create(_job("gpm-job", reg_mode="gpmlogin"))

    assert jobs.get_by_id("gpm-job")["reg_mode"] == "gpmlogin"
    engine.close()


def test_v12_migration_backfills_legacy_gpmlogin_jobs(tmp_path: Path) -> None:
    db_path = tmp_path / "v12.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE _schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT,
            description TEXT
        );
        INSERT INTO _schema_version(version) VALUES (12);
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL,
            combo TEXT NOT NULL,
            mail_mode TEXT NOT NULL DEFAULT 'outlook',
            status TEXT NOT NULL DEFAULT 'queued',
            created_at REAL NOT NULL,
            job_type TEXT NOT NULL DEFAULT 'signup'
        );
        CREATE TABLE job_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            line TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        INSERT INTO jobs VALUES
            ('gpm-old', 'gpm@example.com', '', 'gmail94', 'error', 1.0, 'signup'),
            ('browser-old', 'browser@example.com', '', 'gmail94', 'error', 2.0, 'signup');
        INSERT INTO job_logs(job_id, line, created_at) VALUES
            ('gpm-old', '[GPMLogin] profile created: profile-1', 1.0),
            ('browser-old', '[browser] camoufox runner exception', 2.0);
        """
    )
    conn.commit()
    conn.close()

    engine = DatabaseEngine(db_path)
    rows = {
        row["id"]: row["reg_mode"]
        for row in engine.raw_connection().execute(
            "SELECT id, reg_mode FROM jobs ORDER BY id"
        )
    }

    assert rows == {"browser-old": "browser", "gpm-old": "gpmlogin"}
    engine.close()


def test_manager_restores_persisted_gpmlogin_mode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    engine = DatabaseEngine(tmp_path / "manager.db")
    jobs = JobRepository(engine)
    jobs.create(_job("restart-gpm", reg_mode="gpmlogin"))
    monkeypatch.setattr(manager_module, "_manager", None)

    async def restore() -> str:
        manager = manager_module.get_manager(job_repo=jobs)
        restored_mode = manager.jobs["restart-gpm"].reg_mode
        manager.shutdown()
        return restored_mode

    assert asyncio.run(restore()) == "gpmlogin"
    engine.close()
