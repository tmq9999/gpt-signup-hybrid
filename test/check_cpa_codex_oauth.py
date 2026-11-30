"""Verify CPA Codex OAuth URL builder, JWT parser, filename convention, flat JSON storage, and callback listener."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from codex_auth.cpa import (
    CPA_CLIENT_ID,
    CPA_REDIRECT_URI,
    CpaCodexError,
    CpaOAuthLinkManager,
    _resolve_codex_interstitial,
    build_cpa_authorize_url,
    build_cpa_token_storage,
    cpa_credential_filename,
    generate_cpa_pkce,
    generate_cpa_state,
    looks_like_codex_refresh_token,
    parse_cpa_callback_input,
    parse_cpa_id_token_claims,
    save_cpa_auth_file,
)
from codex_auth.pkce import PKCECodes


def _make_fake_jwt(payload: dict, alg: str = "RS256") -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": alg, "typ": "JWT"}).encode()).rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    sig = base64.urlsafe_b64encode(b"fake-signature").rstrip(b"=").decode()
    return f"{header}.{body}.{sig}"


def test_authorize_url_matches_user_sample() -> None:
    """Verify build_cpa_authorize_url produces the exact query parameter set and order as the user's sample URL."""
    sample = (
        "https://auth.openai.com/oauth/authorize?"
        "client_id=app_EMoamEEZ73f0CkXaXp7hrann&"
        "code_challenge=sBQc2MQP4N_dD4VbDOSKzxPJ8z2kbp2RSMKK2yGzCC8&"
        "code_challenge_method=S256&"
        "codex_cli_simplified_flow=true&"
        "id_token_add_organizations=true&"
        "prompt=login&"
        "redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback&"
        "response_type=code&"
        "scope=openid+email+profile+offline_access&"
        "state=ed5a1cfcc54a2bc7cbfdc350d74f7b06"
    )
    pkce = PKCECodes(
        code_verifier="dummy_verifier",
        code_challenge="sBQc2MQP4N_dD4VbDOSKzxPJ8z2kbp2RSMKK2yGzCC8",
    )
    built = build_cpa_authorize_url(pkce, "ed5a1cfcc54a2bc7cbfdc350d74f7b06")
    assert built == sample, f"URL mismatch:\n  built:  {built}\n  sample: {sample}"

    # Generated PKCE & state format check
    gen_pkce = generate_cpa_pkce()
    gen_state = generate_cpa_state()
    assert len(gen_pkce.code_verifier) == 128
    assert len(gen_pkce.code_challenge) == 43
    assert len(gen_state) == 32
    parsed = urlparse(build_cpa_authorize_url(gen_pkce, gen_state))
    qs = parse_qs(parsed.query)
    assert qs["client_id"] == [CPA_CLIENT_ID]
    assert qs["redirect_uri"] == [CPA_REDIRECT_URI]
    assert qs["codex_cli_simplified_flow"] == ["true"]
    assert qs["id_token_add_organizations"] == ["true"]
    assert qs["prompt"] == ["login"]


def test_cpa_jwt_claims_and_storage_schema() -> None:
    """Verify JWT parsing, filename `codex-{hash8}-{email}-{plan}.json`, and flat CodexTokenStorage JSON."""
    account_id = "c4578bf4-d977-4090-80c3-402be5126fd3"
    expected_hash8 = hashlib.sha256(account_id.encode("utf-8")).hexdigest()[:8]
    assert len(expected_hash8) == 8

    fake_id_token = _make_fake_jwt({
        "email": "eldenirdutra49@gmail.com",
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account_id,
            "chatgpt_plan_type": "plus",
            "chatgpt_user_id": "user-test123",
        },
    })
    claims = parse_cpa_id_token_claims(fake_id_token)
    assert claims["email"] == "eldenirdutra49@gmail.com"
    assert claims["account_id"] == account_id
    assert claims["plan_type"] == "plus"
    assert claims["hash_account_id"] == expected_hash8

    expected_fname = f"codex-{expected_hash8}-eldenirdutra49@gmail.com-plus.json"
    fname = cpa_credential_filename(
        claims["email"],
        claims["plan_type"],
        claims["hash_account_id"],
    )
    assert fname == expected_fname, f"Got {fname}"

    storage, built_fname = build_cpa_token_storage({
        "id_token": fake_id_token,
        "access_token": "eyJhbGciOiJSUzI1NiJ9.access.sig",
        "refresh_token": "rt.1.test_refresh_token_0123456789",
        "expires_in": 864000,
    })
    assert built_fname == expected_fname
    required_keys = {
        "id_token",
        "access_token",
        "refresh_token",
        "account_id",
        "last_refresh",
        "email",
        "type",
        "expired",
        "plan_type",
        "disabled",
    }
    assert set(storage.keys()) == required_keys
    assert storage["type"] == "codex"
    assert storage["email"] == "eldenirdutra49@gmail.com"
    assert storage["account_id"] == account_id
    assert storage["plan_type"] == "plus"
    assert storage["disabled"] is False
    assert storage["last_refresh"].endswith("Z")
    assert storage["expired"].endswith("Z")
    assert looks_like_codex_refresh_token(storage["refresh_token"])

    with tempfile.TemporaryDirectory() as tmpdir:
        saved = save_cpa_auth_file(storage, filename=built_fname, auths_dir=tmpdir)
        assert saved.exists()
        assert saved.name == expected_fname
        loaded = json.loads(saved.read_text(encoding="utf-8"))
        assert loaded == storage

    # Reject empty refresh_token or alg:none id_token
    for bad_tokens in (
        {"id_token": fake_id_token, "access_token": "at_123", "refresh_token": ""},
        {"id_token": "", "access_token": "at_123", "refresh_token": "rt.1.test_refresh_token_0123456789"},
        {
            "id_token": _make_fake_jwt({"email": "x@y.com"}, alg="none"),
            "access_token": "at_123",
            "refresh_token": "rt.1.test_refresh_token_0123456789",
        },
    ):
        try:
            build_cpa_token_storage(bad_tokens)
            raise AssertionError(f"Expected CpaCodexError for {bad_tokens}")
        except CpaCodexError:
            pass

    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            save_cpa_auth_file({"id_token": fake_id_token, "access_token": "at", "refresh_token": ""}, auths_dir=tmpdir)
            raise AssertionError("save_cpa_auth_file must reject empty refresh_token")
        except CpaCodexError:
            pass
        assert list(Path(tmpdir).iterdir()) == []


def test_rsc_escaped_interstitial_and_so_token() -> None:
    """Verify Next.js RSC escaped JSON workspace extraction and dual Sentinel headers."""
    import request_phase

    class _FakeResp:
        status_code = 200

        def __init__(self, payload: dict) -> None:
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self) -> dict:
            return self._payload

    class _FakeSession:
        def __init__(self) -> None:
            self.cookies = type("C", (), {"jar": []})()
            self.calls: list[tuple[str, dict, dict]] = []

        def post(self, url: str, headers: dict, json: dict, timeout: int = 20):
            self.calls.append((url, headers, json))
            return _FakeResp({"continue_url": "https://auth.openai.com/oauth/consent?ok=1"})

    orig_pair = request_phase._get_sentinel_tokens_pair
    request_phase._get_sentinel_tokens_pair = lambda *a, **kw: ("tok-main-123", "tok-so-456")
    try:
        sess = _FakeSession()
        rsc_html = r'<script>self.__next_f.push([1,"{\"workspaces\":[{\"id\":\"ws-rsc-9988\"}]}"])</script>'
        logs: list[str] = []
        cont = _resolve_codex_interstitial(
            sess,
            "https://auth.openai.com/sign-in-with-chatgpt/codex/consent",
            rsc_html,
            "dev-111",
            {},
            logs.append,
        )
        assert cont == "https://auth.openai.com/oauth/consent?ok=1", cont
        assert len(sess.calls) == 1
        post_url, post_hdrs, post_json = sess.calls[0]
        assert post_url == "https://auth.openai.com/api/accounts/workspace/select"
        assert post_json == {"workspace_id": "ws-rsc-9988"}
        assert post_hdrs.get("openai-sentinel-token") == "tok-main-123"
        assert post_hdrs.get("openai-sentinel-so-token") == "tok-so-456"
    finally:
        request_phase._get_sentinel_tokens_pair = orig_pair


def test_job_logs_explicit_created_at_and_cpa_recovery() -> None:
    """Verify JobRepository inserts created_at without DEFAULT, and CpaJobManager downgrades RT-less legacy rows."""
    import sqlite3
    from db.engine import DatabaseEngine
    from db.repositories import JobRepository
    from db.schema import DDL_JOBS
    from web.manager import CpaJob, CpaJobManager, _cleanup_rtless_cpa_file

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test.db"
        conn_raw = sqlite3.connect(str(db_path))
        conn_raw.execute(DDL_JOBS)
        conn_raw.execute(
            "CREATE TABLE job_logs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, "
            "line TEXT NOT NULL, created_at REAL NOT NULL)"
        )
        conn_raw.commit()
        conn_raw.close()

        eng = DatabaseEngine(db_path)
        try:
            repo = JobRepository(eng)
            repo.create({
                "id": "job_test_1",
                "email": "test@example.com",
                "combo": "test@example.com|pass|SECRET",
                "mail_mode": "outlook",
                "status": "queued",
                "created_at": 1700000000.0,
                "job_type": "cpa",
            })
            repo.append_log("job_test_1", "explicit created_at ok")
            repo.update_status("job_test_1", "success", log_line="updated ok", session_data=json.dumps({
                "ok": True,
                "mode": "session_protocol",
                "file_name": "codex-broken.json",
                "saved_path": str(Path(tmpdir) / "codex-broken.json"),
                "storage": {"access_token": "at", "refresh_token": ""},
            }))
            logs = repo.get_logs("job_test_1")
            assert len(logs) == 2
            assert logs[0]["created_at"] > 0 and logs[1]["created_at"] > 0

            broken_file = Path(tmpdir) / "codex-broken.json"
            broken_file.write_text(json.dumps({"refresh_token": ""}), encoding="utf-8")
            assert _cleanup_rtless_cpa_file({"saved_path": str(broken_file)}, tmpdir) is True
            assert not broken_file.exists()

            valid_file = Path(tmpdir) / "codex-valid.json"
            valid_file.write_text(json.dumps({"refresh_token": "rt.1.valid_refresh_token_1234567890"}), encoding="utf-8")
            assert _cleanup_rtless_cpa_file({"saved_path": str(valid_file)}, tmpdir) is False
            assert valid_file.exists()

            # Verify CpaJob._has_refresh_token + CpaJobManager._begin_job_proxy
            j_bad = CpaJob(id="1", email="a@b.com", password="p", cpa_data={"storage": {"refresh_token": ""}})
            assert j_bad._has_refresh_token() is False
            j_good = CpaJob(
                id="2",
                email="a@b.com",
                password="p",
                cpa_data={"storage": {"refresh_token": "rt.1.valid_refresh_token_1234567890"}},
            )
            assert j_good._has_refresh_token() is True
            mgr = CpaJobManager(max_concurrent=1)
            assert hasattr(mgr, "_begin_job_proxy") and hasattr(mgr, "_note_proxy_failure")

            mgr.set_auto_retry(True, max_retries=3, delay=5.0)
            fatal_job = CpaJob(
                id="fatal1",
                email="fatal@example.com",
                password="p",
                status="error",
                error="MFA verify failed: HTTP 403 — Incorrect code",
            )
            mgr.jobs[fatal_job.id] = fatal_job
            retried = asyncio.run(mgr._maybe_auto_retry(fatal_job))
            assert retried is False, "Fatal MFA/login errors must not be auto-retried"

            async def _check_scale() -> None:
                m2 = CpaJobManager(max_concurrent=1)
                m2._worker_started = True
                m2.apply_settings({"cpa.max_concurrent": 4})
                assert m2.max_concurrent == 4
                assert len(m2._workers) == 4
                m2.shutdown()

            asyncio.run(_check_scale())
        finally:
            eng.close()


def test_callback_parser_and_db_keys() -> None:
    code, state = parse_cpa_callback_input(
        "http://localhost:1455/auth/callback?code=ac_123456&state=ed5a1cfcc54a2bc7cbfdc350d74f7b06"
    )
    assert code == "ac_123456"
    assert state == "ed5a1cfcc54a2bc7cbfdc350d74f7b06"

    from db.repositories import _EXACT_KEYS, _validate_type_constraint

    assert "session.cpa_export_enabled" in _EXACT_KEYS
    assert "session.cpa_auths_dir" in _EXACT_KEYS
    assert "cpa.max_concurrent" in _EXACT_KEYS
    assert "cpa.job_timeout" in _EXACT_KEYS
    assert "cpa.auto_retry" in _EXACT_KEYS
    assert "cpa.auto_retry_max" in _EXACT_KEYS
    assert "cpa.auto_retry_delay" in _EXACT_KEYS
    assert "cpa.login_attempts" in _EXACT_KEYS
    assert "cpa.auths_dir" in _EXACT_KEYS
    _validate_type_constraint("ui.active_tab", "cpa")
    _validate_type_constraint("cpa.max_concurrent", 5)
    _validate_type_constraint("cpa.job_timeout", 120)
    _validate_type_constraint("cpa.auto_retry", False)
    _validate_type_constraint("cpa.auto_retry_max", 0)
    _validate_type_constraint("cpa.auto_retry_delay", 15)
    _validate_type_constraint("cpa.login_attempts", 2)
    _validate_type_constraint("cpa.auths_dir", r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths")

    html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="cpa">CPA Auth</button>' in html
    assert 'id="tab-cpa"' in html
    assert 'id="cpa-btn-run"' in html
    assert '/static/cpa.js' in html


async def test_link_manager_lifecycle() -> None:
    mgr = CpaOAuthLinkManager()
    info = await mgr.create_oauth_link(auths_dir=r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths")
    assert info["url"].startswith("https://auth.openai.com/oauth/authorize?client_id=app_EMoamEEZ73f0CkXaXp7hrann&")
    assert len(info["state"]) == 32
    status = mgr.get_session_status(info["state"])
    assert status["found"] is True
    assert status["completed"] is False
    await mgr.stop_listener()


def test_live_docker_cpa_endpoints() -> None:
    """Verify the live Docker container exposes /api/cpa/* and sees /cpa_auths (skips if container is offline)."""
    import urllib.error
    import urllib.request

    headers = {
        "Content-Type": "application/json",
        "X-API-Token": "gsh-docker-desktop",
    }
    for ep in ("http://127.0.0.1:8083/api/cpa/oauth-link", "http://127.0.0.1:8083/api/session/cpa/oauth-link"):
        req = urllib.request.Request(
            ep,
            data=b"{}",
            headers=headers,
            method="POST",
        )
        try:
            resp_ctx = urllib.request.urlopen(req, timeout=5)
        except urllib.error.URLError:
            print("SKIP live docker check (container offline)")
            return
        with resp_ctx as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body["client_id"] == CPA_CLIENT_ID
            assert body["redirect_uri"] == CPA_REDIRECT_URI
            assert body["url"].startswith(
                "https://auth.openai.com/oauth/authorize?client_id=app_EMoamEEZ73f0CkXaXp7hrann&code_challenge="
            )
            assert "codex_cli_simplified_flow=true" in body["url"]
            assert "id_token_add_organizations=true" in body["url"]
            assert "prompt=login" in body["url"]
            assert "redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback" in body["url"]
            assert body["resolved_auths_dir"] == "/cpa_auths"

    req_cfg = urllib.request.Request(
        "http://127.0.0.1:8083/api/cpa/config",
        headers=headers,
        method="GET",
    )
    with urllib.request.urlopen(req_cfg, timeout=5) as resp:
        assert resp.status == 200
        cfg = json.loads(resp.read().decode("utf-8"))
        assert "auths_dir" in cfg
        assert "login_attempts" in cfg


def main() -> None:
    test_authorize_url_matches_user_sample()
    test_cpa_jwt_claims_and_storage_schema()
    test_rsc_escaped_interstitial_and_so_token()
    test_job_logs_explicit_created_at_and_cpa_recovery()
    test_callback_parser_and_db_keys()
    asyncio.run(test_link_manager_lifecycle())
    test_live_docker_cpa_endpoints()
    print("ALL CPA CODEX OAUTH TESTS PASSED")


if __name__ == "__main__":
    main()
