"""Static check: Dockerfile/.dockerignore cai duoc MultiloginSDK (docker khong can co mat)."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MUST_BE_INCLUDED = (
    "MultiloginSDK",
    "MultiloginSDK/pyproject.toml",
    "MultiloginSDK/README.md",
    "MultiloginSDK/src",
    "MultiloginSDK/src/multilogin_sdk/__init__.py",
    "scripts/check_multilogin_sdk.py",
)
MUST_BE_EXCLUDED = (
    "MultiloginSDK/.git",
    "MultiloginSDK/.git/config",
    "MultiloginSDK/tests/test_x.py",
    "MultiloginSDK/docs/a.md",
    "MultiloginSDK/examples/e.py",
    "MultiloginSDK/src/multilogin_sdk/__pycache__/a.pyc",
)


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Docker pattern -> regex: '*' khong qua '/', '**' qua '/', '?' 1 ky tu."""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif c == "*":
            out += "[^/]*"
            i += 1
        elif c == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(c)
            i += 1
    return re.compile(f"^{out}$")


def _parse(path: Path) -> list[tuple[bool, re.Pattern[str]]]:
    rules = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate:
            line = line[1:]
        line = line.strip("/").removeprefix("./")
        rules.append((negate, _glob_to_regex(line)))
    return rules


def _matches(rule: re.Pattern[str], path: str) -> bool:
    """Rule khop path hoac bat ky thu muc cha nao (directory-prefix)."""
    parts = path.split("/")
    return any(rule.match("/".join(parts[: i + 1])) for i in range(len(parts)))


def is_excluded(rules: list[tuple[bool, re.Pattern[str]]], path: str) -> bool:
    excluded = False
    for negate, rule in rules:
        if _matches(rule, path):
            excluded = not negate
    return excluded


def main() -> int:
    errors: list[str] = []
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    if not re.search(r"^COPY\s+MultiloginSDK\s+/tmp/MultiloginSDK\s*$", docker, re.M):
        errors.append("Dockerfile thieu 'COPY MultiloginSDK /tmp/MultiloginSDK'")
    if not re.search(r"pip install /tmp/MultiloginSDK(?!\S)", docker) or "pip install -e" in docker:
        errors.append("Dockerfile phai 'pip install /tmp/MultiloginSDK' (khong -e)")
    if "test -f /tmp/MultiloginSDK/pyproject.toml" not in docker or "exit 1" not in docker:
        errors.append("Dockerfile thieu guard thu muc MultiloginSDK")
    if "rm -rf /tmp/MultiloginSDK" not in docker:
        errors.append("Dockerfile khong xoa ban copy tam")
    if "check_multilogin_sdk.py" not in docker:
        errors.append("Dockerfile thieu smoke check_multilogin_sdk.py")
    order = [docker.find(s) for s in ("pip install -r requirements.linux.txt", "pip install /tmp/MultiloginSDK")]
    if min(order) < 0 or order[0] > order[1]:
        errors.append("SDK phai cai sau requirements, cung stage")

    rules = _parse(ROOT / ".dockerignore")
    for p in MUST_BE_INCLUDED:
        if is_excluded(rules, p):
            errors.append(f".dockerignore loai nham: {p}")
    for p in MUST_BE_EXCLUDED:
        if not is_excluded(rules, p):
            errors.append(f".dockerignore khong loai: {p}")

    if errors:
        print("\n".join(f"[FAIL] {e}" for e in errors))
        return 1
    print("DOCKER_MULTILOGIN_STATIC_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
