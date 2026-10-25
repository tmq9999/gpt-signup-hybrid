"""Static check: install/launch scripts reference the Multilogin SDK check and no GPM."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "setup.bat": ("check_multilogin_sdk.py", "MULTILOGIN_SDK_PATH"),
    "setup.sh": ("check_multilogin_sdk.py", "MULTILOGIN_SDK_PATH"),
    "run.bat": ("check_multilogin_sdk.py", "MULTILOGIN_SDK_PATH"),
}


def main() -> int:
    errors: list[str] = []
    for name, needles in FILES.items():
        text = (ROOT / name).read_text(encoding="utf-8")
        for needle in needles:
            if needle not in text:
                errors.append(f"{name}: missing {needle}")
        if "gpm" in text.lower():
            errors.append(f"{name}: contains 'gpm'")
    if not (ROOT / "scripts" / "check_multilogin_sdk.py").is_file():
        errors.append("scripts/check_multilogin_sdk.py missing")
    for err in errors:
        print(f"[FAIL] {err}")
    if errors:
        return 1
    print("[PASS] install scripts reference Multilogin SDK check, no gpm")
    return 0


if __name__ == "__main__":
    sys.exit(main())
