"""Offline: web manager persists a pure_request SignupResult (new cookie shape).

run_signup is stubbed with a SignupResult shaped like request_phase output
(cookies = list of {name,value,domain,path,secure}). Real SQLite repos on a temp DB.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from curl_cffi.requests import AsyncSession  # noqa: E402

from db.engine import DatabaseEngine  # noqa: E402
from db.repositories import JobRepository, SessionResultRepository, SettingsRepository  # noqa: E402
from gmail94_integration import Gmail94Purchase  # noqa: E402
from mfa_phase import _inject_session_cookies  # noqa: E402
from models import SignupResult  # noqa: E402
from session_phase import _cookies_to_header  # noqa: E402
from session_provider import SessionProvider, set_session_provider  # noqa: E402
from session_store import SessionStore, has_session_token  # noqa: E402
import web.manager as manager_module  # noqa: E402
from web.manager import JobManager  # noqa: E402

TOKEN_NAME = "__Secure-next-auth.session-token"
MFA = {"secret": "JBSWY3DPEHPK3PXP", "first_code": "123456", "factor_id": "f-1"}


def _cookie(name: str, value: str, domain: str) -> dict:
    return {"name": name, "value": value, "domain": domain, "path": "/", "secure": True}


def _chunked() -> tuple[list[dict], str]:
    cookies = [
        _cookie(TOKEN_NAME + ".0", "AAAA", ".chatgpt.com"),
        _cookie(TOKEN_NAME + ".1", "BBBB", ".chatgpt.com"),
        _cookie("oai-did", "did-1", "chatgpt.com"),
        _cookie("__cf_bm", "cf-1", ".chatgpt.com"),
    ]
    return cookies, "AAAABBBB"


def _single() -> tuple[list[dict], str]:
    cookies = [
        _cookie(TOKEN_NAME, "SINGLE", ".chatgpt.com"),
        _cookie("oai-did", "did-1", "chatgpt.com"),
    ]
    return cookies, "SINGLE"


class _Gateway:
    async def purchase_email(self):
        return Gmail94Purchase("paid@gmail.com", "order-1", "chatgpt")


async def _run_case(tmp: Path, label: str, cookies: list[dict], session_token: str) -> None:
    engine = DatabaseEngine(tmp / f"{label}.db")
    jobs, sessions, settings = JobRepository(engine), SessionResultRepository(engine), SettingsRepository(engine)
    settings.set("mail_mode.gmail94_api_key", "k-test")
    set_session_provider(SessionProvider(SessionStore(instance_id=label, runtime_dir=tmp / "runtime")))
    mgr = JobManager(
        job_repo=jobs, session_repo=sessions, settings_repo=settings,
        gmail94_gateway_factory=lambda key: _Gateway(),
    )
    mgr._ensure_workers = lambda: None
    job = mgr.add_gmail94_jobs(1, reg_mode="pure_request")[0]

    async def fake_proxy(j, log):
        j._active_proxy = None
        return None

    async def fake_signup(request, **kwargs):
        return SignupResult(
            success=True, email=request.email, password="Pw-123456", name="Ann Lee", age=30,
            user_id="user-abc", account_id="acc-1", session_token=session_token,
            access_token="at-xyz", cookies=cookies, two_factor=dict(MFA),
        )

    mgr._begin_job_proxy = fake_proxy
    original = manager_module.run_signup
    manager_module.run_signup = fake_signup
    try:
        await mgr._run_job(job)
    finally:
        manager_module.run_signup = original

    row = jobs.get_by_id(job.id)
    assert row["status"] == "success", row
    assert row["email"] == "paid@gmail.com" and row["user_id"] == "user-abc", row
    assert row["password"] == "Pw-123456" and row["secret"] == MFA["secret"], row

    srow = sessions.get_by_email("paid@gmail.com")
    assert srow["session_token"] == session_token and srow["access_token"] == "at-xyz"
    assert json.loads(srow["cookies"]) == cookies
    assert json.loads(srow["two_factor"])["secret"] == MFA["secret"]
    exported = sessions.export_json("paid@gmail.com")
    assert exported["cookies"] == cookies and exported["session_token"] == session_token

    saved = json.loads(Path(row["session_path"]).read_text(encoding="utf-8"))
    assert saved["cookies"] == cookies and saved["session_token"] == session_token
    assert saved["two_factor"]["secret"] == MFA["secret"]

    cached = SessionStore(instance_id=label, runtime_dir=tmp / "runtime").load("paid@gmail.com")
    assert cached is not None and cached["cookies"] == cookies
    assert cached["session_token"] == session_token and has_session_token(cached["cookies"])
    engine.close()


def _check_consumers() -> None:
    cookies, _ = _chunked()
    # extra keys that a browser export may add must not break any consumer
    rich = [dict(c, expires=1900000000, httpOnly=True, sameSite="Lax") for c in cookies]
    rich.append(_cookie("_cfuvid", "x", ".openai.com"))
    header = _cookies_to_header(rich)
    assert f"{TOKEN_NAME}.0=AAAA" in header and "oai-did=did-1" in header and "_cfuvid" not in header

    async def inject() -> int:
        async with AsyncSession() as session:
            n = _inject_session_cookies(session, rich, log=lambda m: None)
            names = {c.name for c in session.cookies.jar}
            assert {TOKEN_NAME + ".0", TOKEN_NAME + ".1", "oai-did", "_cfuvid"} <= names
            return n

    assert asyncio.run(inject()) == len(rich)


def main() -> None:
    saved_env = {k: os.environ.get(k) for k in ("GPT_REG_ROOT", "RUNTIME_DIR")}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        os.environ["GPT_REG_ROOT"] = str(tmp)
        os.environ["RUNTIME_DIR"] = str(tmp / "runtime")
        try:
            for label, (cookies, token) in (("single", _single()), ("chunked", _chunked())):
                asyncio.run(_run_case(tmp, label, cookies, token))
            _check_consumers()
        finally:
            set_session_provider(None)
            for key, value in saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    print("[PASS] manager persists pure_request result + cookie consumers")


def test_manager_pure_request_cookies() -> None:
    main()


if __name__ == "__main__":
    main()
