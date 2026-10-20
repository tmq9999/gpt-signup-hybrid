"""Persistence contracts for Gmail94 jobs and API-key settings."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import JobRepository, RepositoryError, SettingsRepository
from db.schema import CURRENT_VERSION


def _job(job_id: str, *, status: str = "queued", order_id=None, email="pending@gmail94.local") -> dict:
    return {
        "id": job_id,
        "email": email,
        "combo": "",
        "mail_mode": "gmail94",
        "status": status,
        "created_at": time.time(),
        "job_type": "signup",
        "mail_order_id": order_id,
        "mail_service": "chatgpt" if order_id else None,
    }


def main() -> None:
    assert CURRENT_VERSION == 13
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "fresh.db"
        engine = DatabaseEngine(db_path)
        cols = {row["name"] for row in engine.raw_connection().execute("PRAGMA table_info(jobs)")}
        assert {"mail_order_id", "mail_service"} <= cols

        settings = SettingsRepository(engine)
        settings.set("mail_mode.gmail94_api_key", "plain-secret")
        assert settings.get("mail_mode.gmail94_api_key") == "plain-secret"
        audit = engine.raw_connection().execute(
            "SELECT payload_json FROM icloud_audit_log WHERE event_type='settings.set' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert json.loads(audit["payload_json"])["new_value"] == "***"
        for bad in (123, "x" * 513):
            try:
                settings.set("mail_mode.gmail94_api_key", bad)
            except RepositoryError:
                pass
            else:
                raise AssertionError("invalid API key accepted")

        jobs = JobRepository(engine)
        jobs.create(_job("attach"))
        jobs.attach_mail_order("attach", email="paid@gmail.com", order_id="o-1", service="chatgpt")
        attached = jobs.get_by_id("attach")
        assert (attached["email"], attached["mail_order_id"], attached["mail_service"]) == (
            "paid@gmail.com", "o-1", "chatgpt"
        )
        try:
            jobs.attach_mail_order("missing", email="x@gmail.com", order_id="o-x", service="chatgpt")
        except RepositoryError:
            pass
        else:
            raise AssertionError("missing job accepted")

        jobs.create(_job("with-order", status="running", order_id="o-2", email="reuse@gmail.com"))
        jobs.create(_job("without-order", status="running"))
        jobs.create(_job("inconsistent", status="running", order_id="o-3"))
        recovered = {row["id"]: row for row in jobs.recover_interrupted()}
        assert recovered["with-order"]["status"] == "queued"
        assert recovered["with-order"]["mail_order_id"] == "o-2"
        assert "without-order" not in recovered
        assert jobs.get_by_id("without-order")["status"] == "error"
        assert "manual" in jobs.get_by_id("without-order")["error"].lower()
        assert recovered["inconsistent"]["mail_order_id"] == "o-3"
        assert recovered["inconsistent"]["email"] == "pending@gmail94.local"
        engine.close()

    with tempfile.TemporaryDirectory() as td:
        legacy = Path(td) / "v11.db"
        conn = sqlite3.connect(legacy)
        conn.executescript(
            """
            CREATE TABLE _schema_version (version INTEGER PRIMARY KEY, applied_at TEXT, description TEXT);
            INSERT INTO _schema_version(version) VALUES (11);
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY, email TEXT NOT NULL, combo TEXT NOT NULL,
                mail_mode TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL,
                job_type TEXT NOT NULL DEFAULT 'signup'
            );
            CREATE TABLE job_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                line TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            INSERT INTO jobs VALUES (
                'legacy','old@example.com','','outlook','queued',1.0,'signup'
            );
            """
        )
        conn.commit()
        conn.close()
        migrated = DatabaseEngine(legacy)
        row = migrated.raw_connection().execute("SELECT * FROM jobs WHERE id='legacy'").fetchone()
        assert row is not None and row["email"] == "old@example.com"
        assert row["mail_order_id"] is None and row["mail_service"] is None
        version = migrated.raw_connection().execute("SELECT MAX(version) FROM _schema_version").fetchone()[0]
        assert version == 13
        migrated.close()

    print("[PASS] Gmail94 persistence")


if __name__ == "__main__":
    main()
