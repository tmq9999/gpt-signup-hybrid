"""Non-network Gmail94 SDK import check used by setup and launchers."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path
import sys


def _add_source_fallback() -> None:
    configured = os.environ.get("GMAIL94_SDK_PATH", "").strip()
    roots = [Path(configured)] if configured else []
    roots.append(Path(__file__).resolve().parents[3] / "Gmail94")
    for root in roots:
        if (root / "pyproject.toml").is_file() and (root / "src").is_dir():
            sys.path.insert(0, str(root / "src"))
            return


try:
    import gmail94
except ModuleNotFoundError:
    _add_source_fallback()
    import gmail94


def main() -> int:
    client = getattr(gmail94, "Gmail94Client", None)
    if client is None:
        print("[FAIL] gmail94 does not export Gmail94Client")
        return 1
    try:
        version = importlib.metadata.version("gmail94")
    except importlib.metadata.PackageNotFoundError:
        version = "source-checkout"
    print(f"[PASS] gmail94 {version} imported from {Path(gmail94.__file__).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
