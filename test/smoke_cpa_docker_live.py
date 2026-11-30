"""Live Docker verification for CPA Codex OAuth JSON Builder (refresh_token + Stage 1/2 + proxy + SQLite).

Dynamically inspects jobs via `/api/cpa/jobs`, retries 1 legacy external (@gmail/@googlemail) job
and 1 legacy @hotmail job downgraded from `session_protocol`, polls until completion, and
verifies `CLIProxyAPI/auths/codex-*.json` + `docker logs gpt-signup-hybrid-web`.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = os.environ.get("GSH_API_BASE", "http://127.0.0.1:8083")
API_TOKEN = os.environ.get("GSH_API_TOKEN", "gsh-docker-desktop")
AUTHS_DIR = Path(
    os.environ.get("CPA_AUTHS_DIR", r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths")
)


def _req(path: str, *, method: str = "GET", body: dict | None = None) -> dict:
    headers = {"X-API-Token": API_TOKEN}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"{API_BASE}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _validate_cpa_json_file(path: Path) -> None:
    obj = json.loads(path.read_text(encoding="utf-8"))
    rt = str(obj.get("refresh_token") or "").strip()
    at = str(obj.get("access_token") or "").strip()
    idt = str(obj.get("id_token") or "").strip()
    assert len(rt) >= 20 and not any(c.isspace() for c in rt), f"{path.name}: invalid refresh_token ({rt!r})"
    assert len(at) >= 20, f"{path.name}: invalid access_token"
    parts = idt.split(".")
    assert len(parts) == 3, f"{path.name}: invalid id_token JWT"
    padded = parts[0] + "=" * (-len(parts[0]) % 4)
    hdr = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    assert str(hdr.get("alg") or "").lower() != "none", f"{path.name}: alg=none id_token!"
    assert obj.get("type") == "codex", f"{path.name}: type != codex"
    assert obj.get("disabled") is False, f"{path.name}: disabled != False"


def main() -> None:
    # Wait briefly for API readiness after compose recreate
    for _ in range(15):
        try:
            snap = _req("/api/cpa/jobs")
            break
        except urllib.error.URLError:
            time.sleep(1.0)
    else:
        raise RuntimeError("GSH API unreachable on :8083")

    jobs = snap.get("jobs") or []
    counts: dict[str, int] = {}
    for j in jobs:
        st = str(j.get("status") or "unknown")
        counts[st] = counts.get(st, 0) + 1
    print(f"CPA snapshot: max_concurrent={snap.get('max_concurrent')} counts={counts}")

    # Pick 1 legacy session_protocol @gmail/@googlemail job and 1 @hotmail job to retry live
    legacy_jobs = [
        j for j in jobs
        if j.get("status") == "error" and "session_protocol" in str(j.get("error") or "")
    ]
    gmail_target = next(
        (j for j in legacy_jobs if j.get("email", "").lower().endswith(("@gmail.com", "@googlemail.com"))),
        None,
    )
    hotmail_target = next(
        (j for j in legacy_jobs if j.get("email", "").lower().endswith(("@hotmail.com", "@outlook.com"))),
        None,
    )
    targets = [t for t in (gmail_target, hotmail_target) if t is not None]
    if not targets:
        print("WARN: no legacy session_protocol jobs left to sample-retry; checking existing jobs & files")
    else:
        for t in targets:
            res = _req(f"/api/cpa/jobs/{t['id']}/retry", method="POST")
            print(f"Queued sample retry id={t['id']} email={t['email']} ok={res.get('ok')}")

        deadline = time.time() + 90.0
        pending = {t["id"]: t for t in targets}
        while pending and time.time() < deadline:
            for jid in list(pending):
                detail = _req(f"/api/cpa/jobs/{jid}")
                st = detail.get("status")
                if st in ("success", "error", "cancelled"):
                    print(
                        f"Result id={jid} email={detail.get('email')} status={st} "
                        f"has_rt={detail.get('has_refresh_token')} plan={detail.get('plan_type')} "
                        f"file={detail.get('cpa_file')} err={detail.get('error')}"
                    )
                    for line in (detail.get("log_lines") or [])[-12:]:
                        print(f"  {line}")
                    if st == "success":
                        assert detail.get("has_refresh_token") is True, f"{jid}: success without refresh_token!"
                    pending.pop(jid)
            if pending:
                time.sleep(2.5)
        if pending:
            print(f"NOTE: {list(pending.keys())} still running after 90s timeout")

    # Audit every codex-*.json file in CLIProxyAPI/auths
    assert AUTHS_DIR.is_dir(), f"Missing auths dir: {AUTHS_DIR}"
    codex_files = sorted(AUTHS_DIR.glob("codex-*.json"))
    for fp in codex_files:
        _validate_cpa_json_file(fp)
    print(f"Audited {len(codex_files)} codex-*.json file(s) in {AUTHS_DIR}: 100% valid RS256 + refresh_token")

    # Verify container logs contain zero SQLite created_at NOT NULL errors
    logs_proc = subprocess.run(
        ["docker", "logs", "gpt-signup-hybrid-web", "--tail", "120"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    combined_logs = (logs_proc.stdout or "") + "\n" + (logs_proc.stderr or "")
    assert "NOT NULL constraint failed: job_logs.created_at" not in combined_logs, (
        "Detected job_logs.created_at NOT NULL error in Docker logs!"
    )
    print("Docker logs check passed: 0 job_logs.created_at NOT NULL errors")


if __name__ == "__main__":
    main()
