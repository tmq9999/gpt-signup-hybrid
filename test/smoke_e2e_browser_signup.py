"""Full end-to-end Browser signup test via live Web UI JobManager API (http://127.0.0.1:8083).

Picks an unused combo from SQLite outlook_combos (skipping combos that are already
registered on OpenAI or have dead Outlook OAuth tokens), submits via POST /api/jobs
with reg_mode="browser", streams job logs until terminal status, and prints masked
diagnostics without leaking any secrets.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo

BASE_URL = "http://127.0.0.1:8083"


def _mask_email(email: str) -> str:
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else local[:1]
    return f"{prefix}***@{domain}"


def _scrub_line(line: str, raw_email: str) -> str:
    out = line.replace(raw_email, _mask_email(raw_email))
    out = re.sub(r"\b(\d{2})\d{4}\b", r"\1****", out)
    return out


def _api_request(method: str, path: str, token: str, payload: dict | None = None) -> dict:
    url = f"{BASE_URL}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"X-API-Token": token, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _list_unused_candidates(preferred_domain: str | None = None) -> list[tuple[str, str]]:
    engine = get_engine()
    try:
        with engine.transaction() as conn:
            rows = conn.execute(
                """
                SELECT email, password, refresh_token, client_id, COALESCE(last_error, '') AS last_error
                FROM outlook_combos
                WHERE used_for_signup = 0
                ORDER BY rowid DESC
                """
            ).fetchall()
    finally:
        engine.close()

    out: list[tuple[str, str]] = []
    for r in rows:
        email = r["email"]
        last_err = (r["last_error"] or "").lower()
        if any(k in last_err for k in ("invalid_auth_step", "outlookcomboerror", "invalid_grant", "service abuse")):
            continue
        if preferred_domain and not email.lower().endswith("@" + preferred_domain.lower()):
            continue
        combo_line = f"{email}|{r['password']}|{r['refresh_token']}|{r['client_id']}"
        out.append((email, combo_line))
    return out


def _run_one_job(token: str, email: str, combo_line: str) -> tuple[str, dict]:
    masked = _mask_email(email)
    print(f"[e2e] selected unused combo: {masked}", flush=True)
    resp = _api_request(
        "POST",
        "/api/jobs",
        token,
        {
            "combos": combo_line,
            "mail_mode": "outlook",
            "reg_mode": "browser",
        },
    )
    jobs = resp.get("jobs") or []
    if not jobs:
        raise RuntimeError(f"no job added: {resp}")

    job_id = jobs[0]["id"]
    print(f"[e2e] submitted job_id={job_id} reg_mode=browser mail_mode=outlook", flush=True)

    printed_lines = 0
    t0 = time.monotonic()
    deadline = t0 + 420.0
    final_job: dict | None = None

    while time.monotonic() < deadline:
        job_data = _api_request("GET", f"/api/jobs/{job_id}", token)
        log_resp = _api_request("GET", f"/api/jobs/{job_id}/log", token)
        lines = log_resp.get("log") or []

        while printed_lines < len(lines):
            print(_scrub_line(lines[printed_lines], email), flush=True)
            printed_lines += 1

        status = job_data.get("status")
        if status in ("success", "cancelled"):
            final_job = job_data
            break
        if status == "error":
            err_str = str(job_data.get("error") or "")
            # Wait briefly to see if auto-retry re-queues non-fatal errors
            is_no_retry = any(
                k in err_str
                for k in ("invalid_auth_step", "AccountAlreadyExistsError", "OutlookComboError", "invalid_grant")
            )
            if is_no_retry or job_data.get("retry_count", 0) >= 1:
                final_job = job_data
                break
            time.sleep(3.0)
            recheck = _api_request("GET", f"/api/jobs/{job_id}", token)
            if recheck.get("status") == "error" and len((_api_request("GET", f"/api/jobs/{job_id}/log", token).get("log") or [])) == len(lines):
                final_job = recheck
                break
            continue

        time.sleep(2.0)

    elapsed = time.monotonic() - t0
    if final_job is None:
        return "timeout", {"job_id": job_id, "email": masked, "status": "timeout", "elapsed_s": round(elapsed, 2)}

    log_resp = _api_request("GET", f"/api/jobs/{job_id}/log", token)
    lines = log_resp.get("log") or []
    while printed_lines < len(lines):
        print(_scrub_line(lines[printed_lines], email), flush=True)
        printed_lines += 1

    summary = {
        "job_id": final_job.get("id"),
        "email": masked,
        "status": final_job.get("status"),
        "error": _scrub_line(str(final_job.get("error") or ""), email) or None,
        "has_password": final_job.get("has_password"),
        "has_secret": final_job.get("has_secret"),
        "has_first_code": final_job.get("has_first_code"),
        "has_session_path": final_job.get("has_session_path"),
        "coupon_badges": final_job.get("coupon_badges"),
        "retry_count": final_job.get("retry_count"),
        "elapsed_s": round(elapsed, 2),
    }
    print(f"[e2e] RESULT: {json.dumps(summary, ensure_ascii=False)}", flush=True)
    return str(final_job.get("status")), summary


def main() -> int:
    domain_arg = sys.argv[1].strip() if len(sys.argv) > 1 else None
    engine = get_engine()
    try:
        token = get_settings_repo(engine).get("web.auth_token")
    finally:
        engine.close()
    if not token:
        print("ERROR: web.auth_token missing in settings DB")
        return 2

    candidates = _list_unused_candidates(domain_arg)
    if not candidates:
        print(f"ERROR: no unused candidates for domain={domain_arg!r}")
        return 2

    max_combo_tries = min(8, len(candidates))
    for idx in range(max_combo_tries):
        email, combo_line = candidates[idx]
        status, summary = _run_one_job(token, email, combo_line)
        if status == "success":
            return 0
        err = str(summary.get("error") or "")
        # Only try next combo if THIS combo itself was pre-registered or had dead Outlook OAuth
        if any(k in err for k in ("invalid_auth_step", "AccountAlreadyExistsError", "OutlookComboError", "invalid_grant")):
            print(f"[e2e] combo #{idx + 1} unusable ({err[:80]}) -> trying next unused combo...", flush=True)
            continue
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
