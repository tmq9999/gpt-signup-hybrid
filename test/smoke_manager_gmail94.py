"""Smoke LIVE qua JobManager: 1 job gmail94 + pure_request (TRẢ TIỀN ~2000, đúng 1 lần mua).

Khởi tạo manager giống web/server.py on_startup (DB thật, repos thật, Settings Store,
apply_settings, SessionProvider). Override CHỈ trong bộ nhớ: use_proxy=False,
auto_retry=False (tránh chạy lại sau lỗi). Không ghi lại Settings Store.
Chạy: python test/smoke_manager_gmail94.py            (inspect, không mua)
      python test/smoke_manager_gmail94.py buy        (MUA 1 email + reg)
Không in API key / token / cookie value / mật khẩu / secret 2FA.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import load_settings  # noqa: E402
from db import get_engine, get_repos, get_settings_repo  # noqa: E402
from gmail94_integration import Gmail94Gateway, Gmail94IntegrationError  # noqa: E402
from session_provider import SessionProvider, set_session_provider  # noqa: E402
from session_store import SessionStore  # noqa: E402
import web.manager as manager_mod  # noqa: E402

POLL_LIMIT_SECONDS = 6 * 60

_EMAIL = re.compile(r"([A-Za-z0-9._+-]{2})[A-Za-z0-9._+-]*@([A-Za-z0-9.-]+)")
_JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")
_B32 = re.compile(r"\b[A-Z2-7]{16,}\b")
_URL_CRED = re.compile(r"://[^/@\s]+@")
_KV = re.compile(r"(?i)(password|secret|token|cookie)(\W{1,3})[^\s,;]+")


def mask(text: str) -> str:
    text = _EMAIL.sub(r"\1***@\2", text)
    text = _JWT.sub("<jwt>", text)
    text = _B32.sub("<b32>", text)
    text = _URL_CRED.sub("://***@", text)
    return _KV.sub(r"\1\2<masked>", text)


def out(msg: str) -> None:
    print(msg, flush=True)


async def main() -> int:
    buy = len(sys.argv) > 1 and sys.argv[1] == "buy"
    engine = get_engine()
    combo_repo, job_repo, session_repo = get_repos(engine)
    settings_repo = get_settings_repo(engine)

    api_key = settings_repo.get("mail_mode.gmail94_api_key")
    if not isinstance(api_key, str) or not api_key.strip():
        raise SystemExit("GMAIL94_NOT_CONFIGURED")
    try:
        status = await Gmail94Gateway(api_key.strip()).inspect()
    except Gmail94IntegrationError as exc:
        out(f"inspect FAIL code={exc.code}")
        return 1
    out(f"gmail94 balance={status.balance} price={status.service_price} available={status.service_available}")
    if not buy:
        return 0
    if not status.service_available or status.balance < status.service_price:
        out("Không đủ điều kiện mua")
        return 1

    manager = manager_mod.get_manager(
        job_repo=job_repo, combo_repo=combo_repo,
        session_repo=session_repo, settings_repo=settings_repo,
    )
    manager.apply_settings(settings_repo.list())
    store = SessionStore(instance_id=Path(engine.db_path).stem, runtime_dir=load_settings().runtime_dir)
    set_session_provider(SessionProvider(store, settings_repo=settings_repo))

    # Override in-memory only.
    manager.set_use_proxy(False)
    manager.set_auto_retry(False)
    manager.set_max_concurrent(1)
    out(f"config: use_proxy={manager.use_proxy} auto_retry={manager.auto_retry} "
        f"mfa_inline={manager._mfa_inline} post_session={manager.post_reg_get_session} "
        f"post_link={manager.post_reg_get_link} job_timeout={manager.job_timeout}")

    pre_jobs = set(manager.jobs)
    reg_mode = "multilogin" if "multilogin" in sys.argv[2:] else "pure_request"
    (job,) = manager.add_gmail94_jobs(1, reg_mode=reg_mode)
    assert job.id not in pre_jobs
    out(f"job {job.id} queued (mail_mode={job.mail_mode} reg_mode={job.reg_mode})")

    printed = 0
    deadline = time.monotonic() + POLL_LIMIT_SECONDS
    while job.status in ("queued", "running") and time.monotonic() < deadline:
        await asyncio.sleep(2.0)
        while printed < len(job.log_lines):
            out("  " + mask(job.log_lines[printed]))
            printed += 1
    while printed < len(job.log_lines):
        out("  " + mask(job.log_lines[printed]))
        printed += 1

    timed_out = job.status in ("queued", "running")
    out(f"FINAL status={job.status} error={mask(job.error or '')!r} timed_out={timed_out}")
    if timed_out:
        await manager.stop_all()
        out("job còn chạy sau giới hạn — đã stop_all, KHÔNG mua lại")

    row = job_repo.get_by_id(job.id) or {}
    out(f"DB jobs row: status={row.get('status')} mail_order_id={'yes' if row.get('mail_order_id') else 'no'} "
        f"email_resolved={'yes' if row.get('email') and not str(row['email']).endswith('@gmail94.invalid') else 'no'} "
        f"session_path={'yes' if row.get('session_path') else 'no'} secret={'yes' if row.get('secret') else 'no'}")

    email = row.get("email") or job.email
    srow = session_repo.get_by_email(email) if email and not email.endswith("@gmail94.invalid") else None
    if srow is None:
        out("DB session_results: NO ROW")
    else:
        non_empty = sorted(k for k, v in srow.items() if v not in (None, "", "[]", "{}"))
        cookies = json.loads(srow["cookies"]) if srow.get("cookies") else []
        names = sorted({f"{c.get('name')}@{c.get('domain')}" for c in cookies})
        tf = json.loads(srow["two_factor"]) if srow.get("two_factor") else None
        out(f"DB session_results: non-empty columns={non_empty}")
        out(f"  cookies stored={len(cookies)} names={names}")
        out(f"  session_token={'yes' if srow.get('session_token') else 'no'} "
            f"access_token={'yes' if srow.get('access_token') else 'no'} "
            f"mfa_secret={'yes' if isinstance(tf, dict) and tf.get('secret') else 'no'}")
        rec = store.load(email)
        out(f"session cache record: {'yes' if rec else 'no'} "
            f"(cookies={len(rec['cookies']) if rec else 0})")
    return 0 if job.status == "success" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
