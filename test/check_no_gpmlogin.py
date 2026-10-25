"""Fail if tracked project sources still mention GPMLogin / GPM.

Legacy mentions are allowed only for files listed in ALLOWLIST.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXTENSIONS = {".py", ".js", ".html", ".css", ".bat", ".sh", ".md", ".yml", ".yaml", ".txt", ".example"}
EXCLUDED_PREFIXES = (
    ".venv/", ".git/", ".gitnexus/", "MultiloginSDK/", "Documents-Reverse-Engineer-OPENAI/",
    ".kiro/specs/", "runtime/", "node_modules/",
)
# "gpmlogin" anywhere, or standalone "gpm" token (not inside random strings/tokens).
PATTERN = re.compile(r"gpmlogin|(?<![A-Za-z0-9])gpm(?![A-Za-z0-9])", re.IGNORECASE)

ALLOWLIST: dict[str, str] = {
    "db/schema.py": "migration v13/v14 history: legacy 'gpmlogin' reg_mode value and gpm.* settings cleanup",
    "test/test_multilogin_migration.py": "asserts legacy gpmlogin rows are migrated to browser",
    "test/test_reg_mode_persistence.py": "asserts v13->v14 legacy gpmlogin migration",
    "test/test_multilogin_settings.py": "asserts gpm.* keys and reg_mode 'gpmlogin' are rejected",
    "test/test_multilogin_api.py": "asserts reg_mode='gpmlogin' is rejected by the batch endpoint",
    "test/check_multilogin_wiring.py": "negative checks: gpmlogin rejected, no gpm_* fields/references",
    "test/check_multilogin_frontend.py": "asserts frontend files contain no gpm reference",
    "test/check_multilogin_install_scripts.py": "asserts install scripts contain no gpm reference",
    "test/check_multilogin_readme.py": "asserts README contains no gpm reference",
    "test/check_no_gpmlogin.py": "this checker defines the patterns",
}
ALLOWED_PREFIXES: dict[str, str] = {
    "docs/": "historical plans/specs",
}


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def main() -> int:
    offenders: list[str] = []
    for rel in tracked_files():
        if rel.startswith(EXCLUDED_PREFIXES) or Path(rel).suffix not in EXTENSIONS:
            continue
        if rel in ALLOWLIST or rel.startswith(tuple(ALLOWED_PREFIXES)):
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if PATTERN.search(line):
                offenders.append(f"{rel}:{no}: {line.strip()[:120]}")
    for rel in ALLOWLIST:
        if not (ROOT / rel).exists():
            offenders.append(f"{rel}: stale ALLOWLIST entry (file missing)")
    if offenders:
        print("GPMLOGIN_REFERENCES_FOUND")
        print("\n".join(offenders).encode("ascii", "backslashreplace").decode("ascii"))
        return 1
    print("NO_GPMLOGIN_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
