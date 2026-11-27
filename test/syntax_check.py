"""AST syntax verification for all Python files in the Main Tool workspace."""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", ".gitnexus", ".pytest_cache"}


def main() -> int:
    checked = 0
    errors: list[str] = []
    for py_file in sorted(ROOT.rglob("*.py")):
        if any(part in SKIP_DIRS for part in py_file.parts):
            continue
        try:
            source = py_file.read_text(encoding="utf-8", errors="replace")
            ast.parse(source, filename=str(py_file))
            checked += 1
        except SyntaxError as exc:
            errors.append(f"{py_file.relative_to(ROOT)}:{exc.lineno}: {exc.msg}")

    if errors:
        for err in errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        return 1

    print(f"[OK] Parsed AST successfully for {checked} Python files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
