"""Migration v14: jobs.reg_mode CHECK gpmlogin -> multilogin, drop gpm.* settings.

Run: .venv\\Scripts\\python.exe test/test_multilogin_migration.py
"""
from __future__ import annotations

import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.schema import CURRENT_VERSION, MIGRATIONS

JOB_COLUMNS = (
    "id", "email", "combo", "mail_mode", "reg_mode", "status", "error", "password",
    "secret", "first_code", "user_id", "session_path", "payment_link", "session_data",
    "region", "mail_order_id", "mail_service", "created_at", "started_at",
    "finished_at", "job_type",
)

# jobs exactly as a DB that went v3 -> v13 has it: columns added by ALTER at the end.
V13_JOBS_DDL = """
CREATE TABLE jobs (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    combo TEXT NOT NULL,
    mail_mode TEXT NOT NULL DEFAULT 'outlook',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued', 'running', 'success', 'error', 'cancelled')),
    error TEXT,
    password TEXT,
    secret TEXT,
    first_code TEXT,
    user_id TEXT,
    session_path TEXT,
    payment_link TEXT,
    session_data TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    job_type TEXT NOT NULL DEFAULT 'signup',
    region TEXT,
    mail_order_id TEXT,
    mail_service TEXT,
    reg_mode TEXT NOT NULL DEFAULT 'browser'
        CHECK(reg_mode IN ('browser', 'gpmlogin', 'pure_request'))
);
CREATE INDEX idx_jobs_status ON jobs(status);
CREATE INDEX idx_jobs_email ON jobs(email);
CREATE TABLE job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    line TEXT NOT NULL,
    created_at REAL NOT NULL DEFAULT (unixepoch('subsec'))
);
CREATE INDEX idx_job_logs_job_id ON job_logs(job_id);
CREATE TABLE settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    value TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX idx_settings_key ON settings(key);
CREATE TABLE _schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    description TEXT
);
INSERT INTO _schema_version(version) VALUES (13);
"""

REG_MODES = ("browser", "gpmlogin", "pure_request")


def _normalize(sql: str) -> str:
    """ALTER TABLE RENAME quotes the table name; strip quotes and whitespace."""
    return re.sub(r"\s+", " ", sql.replace('"', "")).strip()


def _jobs_schema(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE tbl_name = 'jobs' AND sql IS NOT NULL ORDER BY name"
    ).fetchall()
    return {name: _normalize(sql) for name, sql in rows}


def _build_v13(path: Path) -> list[tuple]:
    conn = sqlite3.connect(path)
    conn.executescript(V13_JOBS_DDL)
    placeholders = ",".join("?" for _ in JOB_COLUMNS)
    expected: list[tuple] = []
    for i, mode in enumerate(REG_MODES * 2):
        row = (
            f"job-{i}", f"u{i}@example.com", f"combo-{i}", "gmail94", mode,
            "error" if i % 2 else "success", f"err-{i}", f"pw-{i}", f"sec-{i}",
            f"code-{i}", f"uid-{i}", f"/s/{i}", f"link-{i}", f"data-{i}",
            "US", f"order-{i}", "svc", float(i + 1), float(i + 2), float(i + 3),
            "signup",
        )
        conn.execute(f"INSERT INTO jobs ({','.join(JOB_COLUMNS)}) VALUES ({placeholders})", row)
        conn.execute(
            "INSERT INTO job_logs(job_id, line, created_at) VALUES (?, ?, ?)",
            (f"job-{i}", f"line-a-{i}", 1.0),
        )
        conn.execute(
            "INSERT INTO job_logs(job_id, line, created_at) VALUES (?, ?, ?)",
            (f"job-{i}", f"line-b-{i}", 2.0),
        )
        expected.append(row)
    conn.executemany(
        "INSERT INTO settings(key, value) VALUES (?, ?)",
        [("gpm.api_port", "\"9495\""), ("gpm.group_id", "\"3\""), ("reg.headless", "true")],
    )
    conn.commit()
    conn.close()
    return expected


class MultiloginMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.v13_path = self.dir / "v13.db"
        self.expected = _build_v13(self.v13_path)
        probe = sqlite3.connect(self.v13_path)
        try:
            self.logs_before = probe.execute(
                "SELECT id, job_id, line, created_at FROM job_logs ORDER BY id"
            ).fetchall()
        finally:
            probe.close()

    def _migrate(self) -> DatabaseEngine:
        engine = DatabaseEngine(self.v13_path)
        self.addCleanup(engine.close)
        return engine

    def test_version_is_14_and_recorded(self) -> None:
        self.assertEqual(CURRENT_VERSION, 14)
        self.assertIn(14, MIGRATIONS)
        engine = self._migrate()
        version = engine.raw_connection().execute(
            "SELECT MAX(version) FROM _schema_version"
        ).fetchone()[0]
        self.assertEqual(version, 14)

    def test_rows_preserved_and_only_gpmlogin_mapped(self) -> None:
        engine = self._migrate()
        conn = engine.raw_connection()
        rows = conn.execute(
            f"SELECT {','.join(JOB_COLUMNS)} FROM jobs ORDER BY created_at"
        ).fetchall()
        self.assertEqual(len(rows), len(self.expected))
        reg_idx = JOB_COLUMNS.index("reg_mode")
        for got, want in zip(rows, self.expected):
            want = list(want)
            if want[reg_idx] == "gpmlogin":
                want[reg_idx] = "browser"
            self.assertEqual(list(tuple(got)), want)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM jobs WHERE reg_mode='gpmlogin'").fetchone()[0], 0
        )

    def test_child_rows_and_foreign_keys_intact(self) -> None:
        engine = self._migrate()
        conn = engine.raw_connection()
        logs = conn.execute(
            "SELECT id, job_id, line, created_at FROM job_logs ORDER BY id"
        ).fetchall()
        self.assertEqual([tuple(r) for r in logs], self.logs_before)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        fk = conn.execute("PRAGMA foreign_key_list(job_logs)").fetchall()
        self.assertEqual([(r["table"], r["to"], r["on_delete"]) for r in fk],
                         [("jobs", "id", "CASCADE")])

    def test_fk_cascade_still_works(self) -> None:
        engine = self._migrate()
        with engine.transaction() as conn:
            conn.execute("DELETE FROM jobs WHERE id = 'job-0'")
        left = engine.raw_connection().execute(
            "SELECT COUNT(*) FROM job_logs WHERE job_id = 'job-0'"
        ).fetchone()[0]
        self.assertEqual(left, 0)

    def test_gpm_settings_removed_others_kept(self) -> None:
        engine = self._migrate()
        keys = {r["key"] for r in engine.raw_connection().execute("SELECT key FROM settings")}
        self.assertEqual(keys, {"reg.headless"})

    def test_check_constraint_replaced(self) -> None:
        engine = self._migrate()
        base = list(self.expected[0])
        reg_idx = JOB_COLUMNS.index("reg_mode")
        id_idx = JOB_COLUMNS.index("id")
        sql = (f"INSERT INTO jobs ({','.join(JOB_COLUMNS)}) "
               f"VALUES ({','.join('?' for _ in JOB_COLUMNS)})")

        def insert(job_id: str, mode: str) -> None:
            row = list(base)
            row[id_idx], row[reg_idx] = job_id, mode
            with engine.transaction() as conn:
                conn.execute(sql, row)

        insert("ml-ok", "multilogin")
        for bad in ("gpmlogin", "unknown"):
            with self.assertRaises(sqlite3.IntegrityError, msg=bad):
                insert(f"bad-{bad}", bad)

    def test_indexes_exist(self) -> None:
        engine = self._migrate()
        names = {r["name"] for r in engine.raw_connection().execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='jobs'"
        )}
        self.assertTrue({"idx_jobs_status", "idx_jobs_email"} <= names)
        triggers = engine.raw_connection().execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        ).fetchall()
        self.assertEqual(triggers, [])  # none existed on v13, none must appear

    def test_fresh_equals_migrated_jobs_schema(self) -> None:
        migrated = self._migrate()
        fresh = DatabaseEngine(self.dir / "fresh.db")
        self.addCleanup(fresh.close)
        self.assertEqual(
            _jobs_schema(fresh.raw_connection()), _jobs_schema(migrated.raw_connection())
        )
        cols = lambda e: [tuple(r)[1:3] for r in e.raw_connection().execute("PRAGMA table_info(jobs)")]
        self.assertEqual(cols(fresh), cols(migrated))


if __name__ == "__main__":
    unittest.main(verbosity=2)
