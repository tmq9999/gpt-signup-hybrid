"""Verify README.md, docs/, setup scripts, and Docker artifacts for v3.1.0 release."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_DOC_FILES = [
    "README.md",
    "docs/README.md",
    "docs/deployment-guide.md",
    "docs/system-architecture.md",
    "docs/pay_upi_runbook.md",
    "docs/upi_qr_api.md",
    "docs/codebase-summary.md",
    "docs/project-overview-pdr.md",
    "docs/project-roadmap.md",
    "docs/rust-hybrid-core.md",
    "docs/code-standards.md",
]

REQUIRED_DEPLOY_FILES = [
    "Dockerfile",
    "docker-compose.yml",
    "docker-entrypoint.sh",
    ".dockerignore",
    ".env.docker.example",
    "setup.bat",
    "setup.sh",
    "run.bat",
]

MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
MERMAID_BLOCK_RE = re.compile(r"```mermaid\r?\n(.*?)```", re.DOTALL)
ALLOWED_MERMAID_HEADERS = (
    "flowchart ",
    "graph ",
    "sequenceDiagram",
    "stateDiagram-v2",
    "stateDiagram",
    "classDiagram",
    "erDiagram",
    "xychart-beta",
)


def _check_markdown_links(md_path: Path, content: str, errors: list[str]) -> None:
    for match in MD_LINK_RE.finditer(content):
        target = match.group(1).strip()
        if (
            not target
            or target.startswith("#")
            or target.startswith("http://")
            or target.startswith("https://")
            or target.startswith("file://")
            or target.startswith("mailto:")
        ):
            continue
        rel_path = target.split("#", 1)[0].strip()
        if not rel_path:
            continue
        resolved = (md_path.parent / rel_path).resolve()
        if not resolved.exists():
            errors.append(f"{md_path.relative_to(ROOT)}: broken link -> {target}")


def _check_mermaid_blocks(md_path: Path, content: str, errors: list[str]) -> int:
    blocks = MERMAID_BLOCK_RE.findall(content)
    for idx, block in enumerate(blocks, 1):
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        if not lines:
            errors.append(f"{md_path.relative_to(ROOT)}: empty mermaid block #{idx}")
            continue
        if not lines[0].startswith(ALLOWED_MERMAID_HEADERS):
            errors.append(
                f"{md_path.relative_to(ROOT)}: unsupported mermaid diagram '{lines[0]}' in block #{idx}"
            )
        if "<br" in block.lower():
            errors.append(
                f"{md_path.relative_to(ROOT)}: HTML <br> tag inside mermaid block #{idx}"
            )
    return len(blocks)


def main() -> int:
    errors: list[str] = []

    for rel in REQUIRED_DOC_FILES + REQUIRED_DEPLOY_FILES:
        path = ROOT / rel
        if not path.exists():
            errors.append(f"Missing required file: {rel}")

    total_mermaid = 0
    for rel in REQUIRED_DOC_FILES:
        path = ROOT / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        _check_markdown_links(path, text, errors)
        total_mermaid += _check_mermaid_blocks(path, text, errors)

    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_mermaid_count = len(MERMAID_BLOCK_RE.findall(readme_text))
    if readme_mermaid_count < 4:
        errors.append(f"README.md expected >= 4 Mermaid diagrams, found {readme_mermaid_count}")

    for keyword in (
        "v3.1.0",
        "upi_protocol.py",
        "upi_browser_assist.py",
        "docker compose up -d --build",
        "gsh-docker-desktop",
        "-sid-",
    ):
        if keyword not in readme_text:
            errors.append(f"README.md missing expected section/keyword: {keyword}")

    setup_bat = (ROOT / "setup.bat").read_text(encoding="utf-8")
    if "playwright install chromium firefox" not in setup_bat:
        errors.append("setup.bat does not install both chromium and firefox")
    if "[optional] Gmail94 SDK not found" not in setup_bat:
        errors.append("setup.bat still hard-fails when Gmail94 is absent")

    setup_sh = (ROOT / "setup.sh").read_text(encoding="utf-8")
    if "playwright install chromium firefox" not in setup_sh:
        errors.append("setup.sh does not install both chromium and firefox")
    if "[optional] Gmail94 SDK not found" not in setup_sh:
        errors.append("setup.sh still hard-fails when Gmail94 is absent")

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    for token in ("playwright install chromium firefox", "nodejs", "xvfb", "tini"):
        if token not in dockerfile:
            errors.append(f"Dockerfile missing '{token}'")

    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    if "gpt-signup-hybrid:latest" not in compose or "gsh-docker-desktop" not in compose:
        errors.append("docker-compose.yml missing image tag or default token")

    if errors:
        for err in errors:
            print(f"[FAIL] {err}")
        return 1

    print(
        f"[PASS] Docs & Release check OK "
        f"(files={len(REQUIRED_DOC_FILES) + len(REQUIRED_DEPLOY_FILES)}, "
        f"readme_mermaid={readme_mermaid_count}, total_mermaid={total_mermaid})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
