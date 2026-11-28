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
    CpaOAuthLinkManager,
    build_cpa_authorize_url,
    build_cpa_token_storage,
    cpa_credential_filename,
    generate_cpa_pkce,
    generate_cpa_state,
    parse_cpa_callback_input,
    parse_cpa_id_token_claims,
    save_cpa_auth_file,
)
from codex_auth.pkce import PKCECodes


def _make_fake_jwt(payload: dict) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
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
        "refresh_token": "rt_test_refresh_token",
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
    }
    assert set(storage.keys()) == required_keys
    assert storage["type"] == "codex"
    assert storage["email"] == "eldenirdutra49@gmail.com"
    assert storage["account_id"] == account_id
    assert storage["plan_type"] == "plus"

    with tempfile.TemporaryDirectory() as tmpdir:
        saved = save_cpa_auth_file(storage, filename=built_fname, auths_dir=tmpdir)
        assert saved.exists()
        assert saved.name == expected_fname
        loaded = json.loads(saved.read_text(encoding="utf-8"))
        assert loaded == storage

    # Verify synthetic id_token generation when id_token is empty (ChatGPT Session Protocol fallback)
    fake_access_token = _make_fake_jwt({
        "exp": 1900000000,
        "https://api.openai.com/profile": {"email": "synthetic_user@example.com"},
        "https://api.openai.com/auth": {
            "chatgpt_account_id": account_id,
            "chatgpt_plan_type": "free",
            "chatgpt_user_id": "user-synth-1",
        },
    })
    sess_storage, sess_fname = build_cpa_token_storage(
        {"id_token": "", "access_token": fake_access_token, "refresh_token": ""},
        fallback_email="synthetic_user@example.com",
        fallback_plan="free",
        fallback_account_id=account_id,
        fallback_user_id="user-synth-1",
    )
    assert sess_fname == f"codex-{expected_hash8}-synthetic_user@example.com-free.json"
    assert sess_storage["id_token"].count(".") == 2
    synth_claims = parse_cpa_id_token_claims(sess_storage["id_token"])
    assert synth_claims["email"] == "synthetic_user@example.com"
    assert synth_claims["account_id"] == account_id
    assert synth_claims["plan_type"] == "free"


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
    """Verify the live Docker container exposes /api/cpa/* and sees /cpa_auths."""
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
        with urllib.request.urlopen(req, timeout=10) as resp:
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
    with urllib.request.urlopen(req_cfg, timeout=10) as resp:
        assert resp.status == 200
        cfg = json.loads(resp.read().decode("utf-8"))
        assert "auths_dir" in cfg
        assert "login_attempts" in cfg


def main() -> None:
    test_authorize_url_matches_user_sample()
    test_cpa_jwt_claims_and_storage_schema()
    test_callback_parser_and_db_keys()
    asyncio.run(test_link_manager_lifecycle())
    test_live_docker_cpa_endpoints()
    print("ALL CPA CODEX OAUTH TESTS PASSED (UNIT + LIVE DOCKER)")


if __name__ == "__main__":
    main()
