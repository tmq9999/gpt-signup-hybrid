"""Sao lưu runtime/data.db sang file đích bằng SQLite backup API (an toàn khi app đang chạy / có WAL).

Chạy: python test/backup_db_for_deploy.py <đích.db>
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python test/backup_db_for_deploy.py <dest.db>")
        return 2
    src_path = ROOT / "runtime" / "data.db"
    dest_path = Path(sys.argv[1])
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists():
        dest_path.unlink()
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    dest = sqlite3.connect(dest_path)
    try:
        src.backup(dest)
        version = dest.execute("PRAGMA user_version").fetchone()[0]
        tables = [r[0] for r in dest.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        integrity = dest.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dest.close()
        src.close()
    print(f"backup OK -> {dest_path} ({dest_path.stat().st_size} bytes) user_version={version} integrity={integrity}")
    print("tables:", ", ".join(tables))
    return 0 if integrity == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
