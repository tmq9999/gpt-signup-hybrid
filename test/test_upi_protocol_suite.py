"""Comprehensive unit, integration-mock, and regression suite for the UPI protocol fix.

Run:
    .\\.venv\\Scripts\\python.exe test/test_upi_protocol_suite.py
"""
from __future__ import annotations

import ast
import asyncio
import base64
import json
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PASSED = 0
FAILED = 0


def _check(label: str, fn) -> None:
    global PASSED, FAILED
    try:
        res = fn()
        if asyncio.iscoroutine(res):
            asyncio.run(res)
        print(f"[PASS] {label}", flush=True)
        PASSED += 1
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] {label} :: {type(exc).__name__}: {exc}", flush=True)
        FAILED += 1


class _FakeResp:
    def __init__(self, status_code: int = 200, payload: Any = None, text: str = "", headers: dict[str, str] | None = None, content: bytes = b"") -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        if content:
            self.content = content
            self.text = text or content.decode("utf-8", errors="replace")
        elif payload is not None:
            self.text = json.dumps(payload)
            self.content = self.text.encode("utf-8")
        else:
            self.text = text
            self.content = text.encode("utf-8")

    def json(self) -> Any:
        if self._payload is not None:
            return self._payload
        return json.loads(self.text)


def _encode_meta_html(payload_obj: dict[str, Any], qr_png: str = "https://qr.stripe.com/test_qr.png") -> str:
    raw = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return (
        f'<!doctype html><html><head>'
        f'<meta id="payload" data-message="{b64}">'
        f'</head><body><img class="QrCode" src="{qr_png}" /></body></html>'
    )


def t01_ast_all_files() -> None:
    targets = [
        "db/repositories.py",
        "random_profile.py",
        "upi_verify.py",
        "upi_browser_assist.py",
        "upi_protocol.py",
        "web/upi_runner.py",
        "pay_upi_http.py",
        "web/manager.py",
        "web/server.py",
    ]
    for rel in targets:
        p = ROOT / rel
        assert p.exists(), f"missing {rel}"
        ast.parse(p.read_text(encoding="utf-8"), filename=str(p))


def t02_india_profile_verified_pins() -> None:
    from random_profile import _IN_VERIFIED_ADDRESSES, random_india_profile

    valid_pins = {row[3] for row in _IN_VERIFIED_ADDRESSES}
    valid_pairs = {(row[0], row[1], row[3]) for row in _IN_VERIFIED_ADDRESSES}
    for _ in range(50):
        prof = random_india_profile()
        assert len(prof["postal_code"]) == 6 and prof["postal_code"].isdigit()
        assert prof["postal_code"] in valid_pins
        assert (prof["city"], prof["state"], prof["postal_code"]) in valid_pairs
        assert prof["country_code"] == "IN" and prof["country"] == "India"

    # City/region hint matching
    mumbai = random_india_profile(city_hint="Mumbai")
    assert mumbai["city"] == "Mumbai" and mumbai["state"] == "Maharashtra"
    delhi = random_india_profile(region_hint="Delhi")
    assert delhi["state"] == "Delhi"


def t03_upi_verify_classifier() -> None:
    from upi_verify import (
        VERDICT_ALREADY_AUTHORIZED,
        VERDICT_MANDATE_NOT_SIGNED,
        VERDICT_OK,
        VERDICT_PAYMENT_CHAIN,
        classify_instructions_payload,
        decode_instructions_html,
    )

    good_html = _encode_meta_html({
        "intent_state": "requires_action",
        "mobile_auth_url": "upi://mandate?pa=openai@icici&am=1999.00&fam=0.00&tr=123",
        "expires_at": 1795900000,
    })
    hydrated = decode_instructions_html(good_html)
    assert hydrated["upi_uri"].startswith("upi://mandate")
    assert hydrated["expires_at"] == 1795900000
    assert hydrated["qr_image_url_png"] == "https://qr.stripe.com/test_qr.png"
    ok, label, code = classify_instructions_payload(hydrated["payload"])
    assert ok is True and code == VERDICT_OK, (ok, label, code)

    # Processing state is also valid
    ok2, _, code2 = classify_instructions_payload({"intent_state": "processing", "mobile_auth_url": "upi://mandate?pa=x"})
    assert ok2 is True and code2 == VERDICT_OK

    # Rejects unsigned mandate
    ok3, _, code3 = classify_instructions_payload({"intent_state": "requires_payment_method", "mobile_auth_url": "upi://pay"})
    assert ok3 is False and code3 == VERDICT_MANDATE_NOT_SIGNED

    # Rejects non-zero ₹1999 immediate charge chain
    ok4, _, code4 = classify_instructions_payload({
        "intent_state": "requires_action",
        "mobile_auth_url": "upi://pay?pa=openai@icici&am=1999.00&fam=1999.00",
    })
    assert ok4 is False and code4 == VERDICT_PAYMENT_CHAIN

    # Rejects already succeeded
    ok5, _, code5 = classify_instructions_payload({"intent_state": "succeeded"})
    assert ok5 is False and code5 == VERDICT_ALREADY_AUTHORIZED


def t04_settings_store_and_manager_keys() -> None:
    from db.repositories import RepositoryError, _EXACT_KEYS, _validate_type_constraint
    from web.manager import UpiJobManager
    from web.server import SetUpiConfigRequest

    bool_keys = (
        "upi.passive_captcha_enabled",
        "upi.browser_approve_fallback",
        "upi.verify_instructions",
        "upi.local_mandate_enabled",
    )
    for k in (*bool_keys, "upi.confirm_mode"):
        assert k in _EXACT_KEYS, f"missing {k}"

    for k in bool_keys:
        _validate_type_constraint(k, True)
        _validate_type_constraint(k, False)
        try:
            _validate_type_constraint(k, "true")
            raise AssertionError(f"expected reject str for {k}")
        except RepositoryError:
            pass

    _validate_type_constraint("upi.confirm_mode", "pm_id")
    _validate_type_constraint("upi.confirm_mode", "inline")
    try:
        _validate_type_constraint("upi.confirm_mode", "invalid")
        raise AssertionError("expected reject invalid confirm_mode")
    except RepositoryError:
        pass

    mgr = UpiJobManager()
    try:
        assert mgr.confirm_mode == "pm_id"
        assert mgr.verify_instructions is True
        assert mgr.local_mandate_enabled is True
        assert mgr.browser_approve_fallback is True
        assert mgr.passive_captcha_enabled is True
        mgr.apply_settings({
            "upi.confirm_mode": "inline",
            "upi.verify_instructions": False,
            "upi.local_mandate_enabled": False,
            "upi.browser_approve_fallback": False,
            "upi.passive_captcha_enabled": False,
        })
        assert mgr.confirm_mode == "inline"
        assert mgr.verify_instructions is False
        assert mgr.local_mandate_enabled is False
        assert mgr.browser_approve_fallback is False
        assert mgr.passive_captcha_enabled is False
    finally:
        mgr.shutdown()

    req = SetUpiConfigRequest(
        confirm_mode="pm_id",
        verify_instructions=True,
        local_mandate_enabled=True,
        browser_approve_fallback=False,
    )
    assert req.confirm_mode == "pm_id" and req.browser_approve_fallback is False


async def t05_identity_and_return_url() -> None:
    from upi_protocol import UpiAttemptIdentity, build_return_url

    ident = UpiAttemptIdentity.from_login_session({
        "__cookies": [
            {"name": "oai-did", "value": "11111111-2222-3333-4444-555555555555"},
            {"name": "__Secure-next-auth.session-token", "value": "tok_xyz"},
        ]
    })
    assert ident.device_id == "11111111-2222-3333-4444-555555555555"
    assert len(ident.guid) == 42 and len(ident.muid) == 42 and len(ident.sid) == 42
    assert "oai-did=11111111-2222-3333-4444-555555555555" in ident.cookie_header
    ident.attestation = "att_live_abc"
    hdrs = ident.chatgpt_headers(
        "at_123",
        referer="https://chatgpt.com/checkout/openai_ie/cs_live_1",
        target_path="/backend-api/payments/checkout/approve",
        sentinel_headers={"OpenAI-Sentinel-Token": "sen_1", "OpenAI-Sentinel-SO-Token": "so_1"},
    )
    assert hdrs["oai-device-id"] == ident.device_id
    assert hdrs["oai-web-deployment-attestation"] == "att_live_abc"
    assert hdrs["OpenAI-Sentinel-Token"] == "sen_1"
    assert hdrs["OpenAI-Sentinel-SO-Token"] == "so_1"

    ret_url = build_return_url(
        "cs_live_123",
        "openai_ie",
        {"stripe_hosted_url": "https://checkout.stripe.com/c/pay/cs_live_123?foo=bar"},
        ident,
    )
    assert ret_url.startswith("https://pay.openai.com/c/pay/cs_live_123?")
    assert "redirect_pm_type=upi" in ret_url
    assert f"lid={ident.return_lid}" in ret_url


async def t06_pm_create_confirm_and_mandate_rescue() -> None:
    from random_profile import random_india_profile
    from upi_protocol import (
        UpiAttemptIdentity,
        confirm_stripe_payment_page,
        create_stripe_upi_payment_method,
        extract_intent_secrets,
        poll_stripe_upi_artifacts,
        resolve_and_verify_instructions,
    )

    calls: list[tuple[str, str, Any]] = []

    class _MockSession:
        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            data = dict(kwargs.get("data") or [])
            calls.append(("POST", url, data))
            if url.endswith("/v1/payment_methods"):
                # Verify QR mode omits upi[vpa]
                assert "upi[vpa]" not in data, f"unexpected upi[vpa] in QR mode: {data}"
                assert data.get("type") == "upi"
                return _FakeResp(200, {"id": "pm_test_qr_001"})
            if url.endswith("/confirm") and "/payment_pages/" in url:
                assert data.get("payment_method") == "pm_test_qr_001"
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_test_001",
                        "client_secret": "seti_test_001_secret_abc",
                        "status": "requires_confirmation",
                    }
                })
            if url.endswith("/v1/setup_intents/seti_test_001/confirm"):
                assert data.get("payment_method") == "pm_test_qr_001"
                assert data.get("payment_method_options[upi][mandate_options][amount]") == "199900"
                return _FakeResp(200, {
                    "id": "seti_test_001",
                    "status": "requires_action",
                    "next_action": {
                        "redirect_to_url": {"url": "https://hooks.stripe.com/redirect/acct_123"}
                    },
                })
            raise AssertionError(f"unexpected POST {url}")

        async def get(self, url: str, **kwargs: Any) -> _FakeResp:
            calls.append(("GET", url, kwargs.get("params")))
            if "/v1/payment_pages/" in url:
                # Simulate Stripe omitting client_secret on subsequent payment_pages GET
                return _FakeResp(200, {"setup_intent": {"id": "seti_test_001", "status": "requires_confirmation"}})
            if "/v1/setup_intents/seti_test_001" in url:
                return _FakeResp(200, {"id": "seti_test_001", "status": "requires_confirmation"})
            if url == "https://hooks.stripe.com/redirect/acct_123":
                return _FakeResp(
                    302,
                    headers={"Location": "https://payments.stripe.com/upi/instructions/ins_live_001"},
                )
            if url == "https://payments.stripe.com/upi/instructions/ins_live_001":
                html_doc = _encode_meta_html({
                    "intent_state": "requires_action",
                    "mobile_auth_url": "upi://mandate?pa=openai@icici&am=1999.00&fam=0.00",
                    "expires_at": 1796000000,
                })
                return _FakeResp(200, text=html_doc)
            raise AssertionError(f"unexpected GET {url}")

    sess = _MockSession()
    ident = UpiAttemptIdentity.from_login_session({})
    prof = random_india_profile(city_hint="Bengaluru")
    pm_id = await create_stripe_upi_payment_method(
        sess,
        cs_id="cs_live_abc",
        publishable_key="pk_live_test",
        identity=ident,
        profile=prof,
        email="user@example.com",
        vpa=None,
        proxies=None,
    )
    assert pm_id == "pm_test_qr_001"

    conf = await confirm_stripe_payment_page(
        sess,
        cs_id="cs_live_abc",
        publishable_key="pk_live_test",
        processor_entity="openai_ie",
        identity=ident,
        init_data={"id": "ppage_1", "config_id": "cfg_1", "init_checksum": "chk_1"},
        elements_data={"session_id": "es_1", "config_id": "ecfg_1"},
        profile=prof,
        email="user@example.com",
        amount=0,
        pm_id=pm_id,
    )
    assert conf["ok"] is True
    secrets_cache = extract_intent_secrets(conf["data"])
    assert secrets_cache == {"seti_test_001": "seti_test_001_secret_abc"}

    poll = await poll_stripe_upi_artifacts(
        sess,
        cs_id="cs_live_abc",
        publishable_key="pk_live_test",
        identity=ident,
        elements_session_id="es_1",
        intent_secrets=secrets_cache,
        current_pm_id=pm_id,
        return_url=conf["return_url"],
        amount=0,
        enable_local_mandate=True,
        timeout_seconds=10.0,
        poll_interval=0.05,
        proxies=None,
    )
    assert poll["ok"] is True, poll

    verified = await resolve_and_verify_instructions(
        sess,
        artifacts=poll["artifacts"],
        proxies=None,
        verify_enabled=True,
    )
    assert verified["verdict_ok"] is True
    assert verified["verdict_code"] == "ok"
    assert verified["hosted_instructions_url"] == "https://payments.stripe.com/upi/instructions/ins_live_001"
    assert verified["upi_uri"].startswith("upi://mandate")
    assert verified["expires_at"] == 1796000000


async def t07_e2e_mocked_upi_runner() -> None:
    """Verify full run_upi_qr_probe pipeline end-to-end with mocked HTTP & Sentinel."""
    import qrcode
    import io
    from web.upi_runner import run_upi_qr_probe

    buf = io.BytesIO()
    qrcode.make("upi://mandate?pa=openai@icici&fam=0.00").save(buf, format="PNG")
    fake_png_bytes = buf.getvalue()

    seen_approve_bodies: list[dict[str, Any]] = []
    seen_approve_headers: list[dict[str, str]] = []

    class _FakeRotatingSession:
        current_impersonate = "chrome142"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.cookies: dict[str, str] = {}

        async def __aenter__(self) -> "_FakeRotatingSession":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            if url.endswith("/backend-api/payments/checkout"):
                hdrs = kwargs.get("headers") or {}
                assert hdrs.get("OpenAI-Sentinel-Token") == "tok_checkout"
                return _FakeResp(200, {
                    "checkout_session_id": "cs_live_e2e_999",
                    "publishable_key": "pk_live_e2e",
                    "processor_entity": "openai_ie",
                    "checkout_ui_mode": "custom",
                })
            if url.endswith("/m.stripe.com/6") or "m.stripe.com/6" in url:
                return _FakeResp(200, {"muid": "m"})
            if url.endswith("/init"):
                return _FakeResp(200, {
                    "id": "ppage_e2e_1",
                    "init_checksum": "init_chk_e2e",
                    "config_id": "cfg_e2e",
                    "total_summary": {"due": 0, "total": 0},
                })
            if url.endswith("/v1/payment_pages/cs_live_e2e_999"):
                return _FakeResp(200, {"id": "ppage_e2e_1"})
            if url.endswith("/backend-api/payments/checkout/snapshot"):
                return _FakeResp(204, {})
            if url.endswith("/backend-api/sentinel/ping"):
                return _FakeResp(200, {"ok": True})
            if url.endswith("/v1/payment_methods"):
                return _FakeResp(200, {"id": "pm_e2e_upi_1"})
            if url.endswith("/v1/payment_pages/cs_live_e2e_999/confirm"):
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_e2e_1",
                        "client_secret": "seti_e2e_1_secret_xyz",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_e2e_1",
                                "qr_code": {
                                    "data": "upi://mandate?pa=openai@icici&am=1999.00&fam=0.00",
                                    "image_url_png": "https://qr.stripe.com/qr_e2e_1.png",
                                    "expires_at": 1796111222,
                                },
                            }
                        },
                    }
                })
            if url.endswith("/backend-api/payments/checkout/approve"):
                seen_approve_bodies.append(kwargs.get("json") or {})
                seen_approve_headers.append(kwargs.get("headers") or {})
                return _FakeResp(200, {"result": "approved"})
            raise AssertionError(f"unexpected POST {url}")

        async def get(self, url: str, **kwargs: Any) -> _FakeResp:
            if "/checkout/openai_ie/cs_live_e2e_999" in url:
                return _FakeResp(200, text='<html data-build="prod-123" data-seq="7999999">"webDeploymentAttestation":"att_e2e_ok"</html>')
            if "/v1/elements/sessions" in url:
                return _FakeResp(200, {
                    "session_id": "elements_session_e2e_1",
                    "config_id": "el_cfg_1",
                    "ordered_payment_method_types": ["card", "upi"],
                })
            if "/v1/payment_pages/cs_live_e2e_999" in url:
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_e2e_1",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_e2e_1",
                                "qr_code": {
                                    "data": "upi://mandate?pa=openai@icici&am=1999.00&fam=0.00",
                                    "image_url_png": "https://qr.stripe.com/qr_e2e_1.png",
                                    "expires_at": 1796111222,
                                },
                            }
                        },
                    }
                })
            if url == "https://payments.stripe.com/upi/instructions/ins_e2e_1":
                return _FakeResp(200, text=_encode_meta_html({
                    "intent_state": "requires_action",
                    "mobile_auth_url": "upi://mandate?pa=openai@icici&am=1999.00&fam=0.00",
                    "expires_at": 1796111222,
                }, qr_png="https://qr.stripe.com/qr_e2e_1.png"))
            if url == "https://qr.stripe.com/qr_e2e_1.png":
                return _FakeResp(200, headers={"content-type": "image/png"}, content=fake_png_bytes)
            if url == "https://chatgpt.com/":
                return _FakeResp(200, text="ok")
            raise AssertionError(f"unexpected GET {url}")

    def _fake_mint_sync(*, flow: str, **kwargs: Any) -> tuple[str, str]:
        if flow == "chatgpt_checkout":
            return "tok_checkout", "so_checkout_preserved"
        return "tok_approval", "so_approval_ignored"

    async def _fake_login(**kwargs: Any) -> dict[str, Any]:
        return {
            "accessToken": "at_e2e_live",
            "user": {"email": "tester@outlook.com"},
            "__cookies": [
                {"name": "oai-did", "value": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
                {"name": "__Secure-next-auth.session-token", "value": "sess_tok"},
            ],
        }

    with tempfile.TemporaryDirectory() as td:
        qr_file = Path(td) / "e2e_qr.png"
        logs: list[str] = []
        with (
            patch("web.upi_runner._RotatingSession", _FakeRotatingSession),
            patch("upi_protocol._mint_sentinel_sync", _fake_mint_sync),
        ):
            res = await run_upi_qr_probe(
                email="tester@outlook.com",
                password="pass",
                secret="JBSWY3DPEHPK3PXP",
                proxy_pool=["http://u:p@127.0.0.1:8080"],
                approve_retries=5,
                qr_out_path=qr_file,
                log=logs.append,
                login_fn=_fake_login,
            )

        assert res.ok is True, f"expected ok=True, got error={res.error}, logs={logs}"
        assert res.processor_entity == "openai_ie"
        assert res.pm_id == "pm_e2e_upi_1"
        assert res.verdict_code == "ok"
        assert res.payment_link == "https://payments.stripe.com/upi/instructions/ins_e2e_1"
        assert res.qr_path and Path(res.qr_path).exists()
        # Verify dynamic processor_entity & reused checkout Sentinel + SO token on 1st /approve!
        assert seen_approve_bodies[0]["processor_entity"] == "openai_ie"
        assert seen_approve_headers[0]["OpenAI-Sentinel-Token"] in {"tok_checkout", "tok_approval"}
        assert seen_approve_headers[0]["OpenAI-Sentinel-SO-Token"] == "so_checkout_preserved"
        assert seen_approve_headers[0]["oai-web-deployment-attestation"] == "att_e2e_ok"


async def t08_401_token_revoked_auto_relogin() -> None:
    """Verify HTTP 401 token_revoked from stale pre-MFA session_cache triggers force_fresh re-login and succeeds."""
    import io
    import qrcode
    from web.upi_runner import run_upi_qr_probe

    buf = io.BytesIO()
    qrcode.make("upi://mandate?pa=openai@icici&fam=0.00").save(buf, format="PNG")
    fake_png = buf.getvalue()

    login_calls: list[bool] = []
    checkout_tokens: list[str] = []

    class _FakeSession401:
        current_impersonate = "chrome142"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.cookies: dict[str, str] = {}

        async def __aenter__(self) -> "_FakeSession401":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            if url.endswith("/backend-api/payments/checkout"):
                auth = (kwargs.get("headers") or {}).get("Authorization", "")
                checkout_tokens.append(auth)
                if "at_stale_revoked" in auth:
                    return _FakeResp(401, {
                        "error": {
                            "message": "Encountered invalidated oauth token for user, failing request",
                            "code": "token_revoked",
                        },
                        "status": 401,
                    })
                return _FakeResp(200, {
                    "checkout_session_id": "cs_live_401_ok",
                    "publishable_key": "pk_live_e2e",
                    "processor_entity": "openai_ie",
                    "checkout_ui_mode": "custom",
                })
            if "m.stripe.com/6" in url:
                return _FakeResp(200, {"muid": "m"})
            if url.endswith("/init"):
                return _FakeResp(200, {"id": "ppage_1", "init_checksum": "chk", "config_id": "cfg", "total_summary": {"due": 0}})
            if url.endswith("/v1/payment_pages/cs_live_401_ok"):
                return _FakeResp(200, {"id": "ppage_1"})
            if url.endswith("/backend-api/payments/checkout/snapshot"):
                return _FakeResp(204, {})
            if url.endswith("/backend-api/sentinel/ping"):
                return _FakeResp(200, {"ok": True})
            if url.endswith("/v1/payment_methods"):
                return _FakeResp(200, {"id": "pm_fresh_1"})
            if url.endswith("/v1/payment_pages/cs_live_401_ok/confirm"):
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_1",
                        "client_secret": "seti_1_secret_1",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_401",
                                "qr_code": {
                                    "data": "upi://mandate?pa=openai@icici&fam=0.00",
                                    "image_url_png": "https://qr.stripe.com/qr_401.png",
                                    "expires_at": 1796222333,
                                },
                            }
                        },
                    }
                })
            if url.endswith("/backend-api/payments/checkout/approve"):
                return _FakeResp(200, {"result": "approved"})
            raise AssertionError(f"unexpected POST {url}")

        async def get(self, url: str, **kwargs: Any) -> _FakeResp:
            if "/checkout/openai_ie/cs_live_401_ok" in url:
                return _FakeResp(200, text="<html></html>")
            if "/v1/elements/sessions" in url:
                return _FakeResp(200, {"session_id": "es_1", "config_id": "ecfg_1"})
            if "/v1/payment_pages/cs_live_401_ok" in url:
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_1",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_401",
                                "qr_code": {
                                    "data": "upi://mandate?pa=openai@icici&fam=0.00",
                                    "image_url_png": "https://qr.stripe.com/qr_401.png",
                                    "expires_at": 1796222333,
                                },
                            }
                        },
                    }
                })
            if url == "https://payments.stripe.com/upi/instructions/ins_401":
                return _FakeResp(200, text=_encode_meta_html({
                    "intent_state": "requires_action",
                    "mobile_auth_url": "upi://mandate?pa=openai@icici&fam=0.00",
                    "expires_at": 1796222333,
                }, qr_png="https://qr.stripe.com/qr_401.png"))
            if url == "https://qr.stripe.com/qr_401.png":
                return _FakeResp(200, headers={"content-type": "image/png"}, content=fake_png)
            if url == "https://chatgpt.com/":
                return _FakeResp(200, text="ok")
            raise AssertionError(f"unexpected GET {url}")

    async def _fake_login(*, force_fresh: bool = False, proxy: str | None = None) -> dict[str, Any]:
        login_calls.append(force_fresh)
        tok = "at_fresh_post_mfa" if force_fresh else "at_stale_revoked"
        return {
            "accessToken": tok,
            "user": {"email": "revoked@outlook.com"},
            "__cookies": [{"name": "oai-did", "value": "12345678-1234-1234-1234-123456789abc"}],
        }

    with tempfile.TemporaryDirectory() as td:
        qr_file = Path(td) / "401_qr.png"
        logs: list[str] = []
        with (
            patch("web.upi_runner._RotatingSession", _FakeSession401),
            patch("upi_protocol._mint_sentinel_sync", lambda **kw: ("tok", "so")),
        ):
            res = await run_upi_qr_probe(
                email="revoked@outlook.com",
                password="pass",
                secret="JBSWY3DPEHPK3PXP",
                proxy_pool=["http://u:p@127.0.0.1:8080"],
                approve_retries=3,
                qr_out_path=qr_file,
                log=logs.append,
                login_fn=_fake_login,
            )
        assert res.ok is True, f"expected ok=True after 401 self-heal, got error={res.error}"
        assert login_calls == [False, True], f"expected [False, True], got {login_calls}"
        assert len(checkout_tokens) == 2 and "at_fresh_post_mfa" in checkout_tokens[1]


async def t09_billing_country_mismatch_sid_rotation() -> None:
    """Verify HTTP 400 'Billing country must match request country.' rotates proxy SID and succeeds."""
    import io
    import tempfile
    from unittest.mock import patch
    import qrcode
    from web.upi_runner import run_upi_qr_probe

    buf = io.BytesIO()
    qrcode.make("upi://mandate?pa=openai@icici&fam=0.00").save(buf, format="PNG")
    fake_png = buf.getvalue()

    checkout_proxies: list[Any] = []

    class _FakeSessionGeo:
        current_impersonate = "chrome142"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.cookies: dict[str, str] = {}

        async def __aenter__(self) -> "_FakeSessionGeo":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            if url.endswith("/backend-api/payments/checkout"):
                prx = (kwargs.get("proxies") or {}).get("https")
                checkout_proxies.append(prx)
                if len(checkout_proxies) == 1:
                    return _FakeResp(400, {"detail": "Billing country must match request country."})
                return _FakeResp(200, {
                    "checkout_session_id": "cs_live_geo_ok",
                    "publishable_key": "pk_live_geo",
                    "processor_entity": "openai_ie",
                    "checkout_ui_mode": "custom",
                })
            if "m.stripe.com/6" in url:
                return _FakeResp(200, {"muid": "m"})
            if url.endswith("/init"):
                return _FakeResp(200, {
                    "id": "ppage_geo_1",
                    "init_checksum": "init_chk_geo",
                    "config_id": "cfg_geo",
                    "total_summary": {"due": 0, "total": 0},
                })
            if url.endswith("/v1/payment_pages/cs_live_geo_ok"):
                return _FakeResp(200, {"id": "ppage_geo_1", "init_checksum": "init_chk_geo_post_tax"})
            if url.endswith("/backend-api/payments/checkout/snapshot"):
                return _FakeResp(204, {})
            if url.endswith("/v1/payment_methods"):
                return _FakeResp(200, {"id": "pm_geo_1"})
            if url.endswith("/v1/payment_pages/cs_live_geo_ok/confirm"):
                return _FakeResp(200, {"id": "ppage_geo_1", "status": "requires_approval"})
            if url.endswith("/backend-api/sentinel/ping"):
                return _FakeResp(200, {"ok": True})
            if url.endswith("/backend-api/payments/checkout/approve"):
                return _FakeResp(200, {"result": "approved"})
            raise AssertionError(f"unexpected POST {url}")

        async def get(self, url: str, **kwargs: Any) -> _FakeResp:
            if "/checkout/openai_ie/cs_live_geo_ok" in url:
                return _FakeResp(200, text="<html></html>")
            if "/v1/elements/sessions" in url:
                return _FakeResp(200, {"session_id": "es_1", "config_id": "ecfg_1"})
            if "/v1/payment_pages/cs_live_geo_ok" in url:
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_1",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_geo",
                                "qr_code": {
                                    "data": "upi://mandate?pa=openai@icici&fam=0.00",
                                    "image_url_png": "https://qr.stripe.com/qr_geo.png",
                                    "expires_at": 1796222333,
                                },
                            }
                        },
                    }
                })
            if url == "https://payments.stripe.com/upi/instructions/ins_geo":
                return _FakeResp(200, text=_encode_meta_html({
                    "intent_state": "requires_action",
                    "mobile_auth_url": "upi://mandate?pa=openai@icici&fam=0.00",
                    "expires_at": 1796222333,
                }, qr_png="https://qr.stripe.com/qr_geo.png"))
            if url == "https://qr.stripe.com/qr_geo.png":
                return _FakeResp(200, headers={"content-type": "image/png"}, content=fake_png)
            if url == "https://chatgpt.com/":
                return _FakeResp(200, text="ok")
            raise AssertionError(f"unexpected GET {url}")

    async def _fake_login(*, force_fresh: bool = False, proxy: str | None = None) -> dict[str, Any]:
        return {
            "accessToken": "at_valid_geo",
            "user": {"email": "geo@gmail.com"},
            "__cookies": [{"name": "oai-did", "value": "12345678-1234-1234-1234-123456789abc"}],
        }

    with tempfile.TemporaryDirectory() as td:
        qr_file = Path(td) / "geo_qr.png"
        logs: list[str] = []
        with (
            patch("web.upi_runner._RotatingSession", _FakeSessionGeo),
            patch("upi_protocol._mint_sentinel_sync", lambda **kw: ("tok", "so")),
        ):
            res = await run_upi_qr_probe(
                email="geo@gmail.com",
                password="pass",
                secret=None,
                proxy_pool=["http://user-sid-{sid}:pass@127.0.0.1:8080"],
                approve_retries=2,
                qr_out_path=qr_file,
                log=logs.append,
                proxy_from_step=3,  # even with default 3, Step 2 uses proxy & rotates SID on 400
                login_fn=_fake_login,
            )
        assert res.ok is True, f"expected ok=True after billing country SID rotation, got {res.error}"
        assert len(checkout_proxies) == 2 and all(checkout_proxies), f"expected 2 proxy attempts, got {checkout_proxies}"
        assert checkout_proxies[0] != checkout_proxies[1], "expected rotated SID on retry"


def t10_novproxy_port_normalization() -> None:
    from web.proxy_format import mask_proxy, materialize_proxy, normalize_curl_proxy

    assert (
        normalize_curl_proxy("socks5://user-session-123:pass@hk.novproxy.io:443")
        == "http://user-session-123:pass@hk.novproxy.io:1000"
    )
    assert (
        normalize_curl_proxy("socks5h://user:pass@HK.NovProxy.io:443")
        == "http://user:pass@HK.NovProxy.io:1000"
    )
    assert (
        normalize_curl_proxy("socks5://user:pass@other.proxy.example:1080")
        == "socks5h://user:pass@other.proxy.example:1080"
    )
    assert (
        normalize_curl_proxy("http://user:pass@127.0.0.1:8080")
        == "http://user:pass@127.0.0.1:8080"
    )
    # Inverted host:port@user:pass syntax + automatic NovProxy -sid-<8hex>-t-5 sticky session injection
    m1 = materialize_proxy("http://us.novproxy.io:1000@user-region-IN:secretpass")
    assert m1.startswith("http://user-region-IN-sid-") and m1.endswith("-t-5:secretpass@us.novproxy.io:1000"), m1
    m2 = materialize_proxy("us.novproxy.io:1000@user-region-IN:secretpass")
    assert m2.startswith("http://user-region-IN-sid-") and m2.endswith("-t-5:secretpass@us.novproxy.io:1000"), m2
    assert m1 != m2, "each materialize_proxy call must generate a fresh sticky SID"
    masked = mask_proxy("http://us.novproxy.io:1000@user-region-IN:secretpass")
    assert masked == "http://***@us.novproxy.io:1000" and "secretpass" not in masked


async def t11_mandate_rescue_exhausted_fast_decline() -> None:
    """Verify poll_stripe_upi_artifacts fast-returns declined=True (no 45s spin) when seti_ rescue fails."""
    from upi_protocol import UpiAttemptIdentity, poll_stripe_upi_artifacts

    class _MockDeclineSess:
        async def get(self, url: str, **kwargs: Any) -> _FakeResp:
            if "/v1/payment_pages/" in url:
                return _FakeResp(200, {"id": "ppage_1"})
            if "/v1/setup_intents/seti_dead" in url:
                return _FakeResp(200, {
                    "id": "seti_dead",
                    "status": "requires_payment_method",
                    "last_setup_error": {
                        "code": "setup_attempt_failed",
                        "decline_code": "generic_decline",
                        "message": "The latest attempt to set up the payment method has failed.",
                        "payment_method": {"id": "pm_initial"},
                    },
                })
            raise AssertionError(f"unexpected GET {url}")

        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            if "/v1/setup_intents/seti_dead/confirm" in url:
                return _FakeResp(400, {"error": {"message": "You cannot confirm SetupIntents created by Checkout."}})
            raise AssertionError(f"unexpected POST {url}")

    async def _swap_pm() -> str:
        return "pm_swapped"

    ident = UpiAttemptIdentity.from_login_session({})
    res = await poll_stripe_upi_artifacts(
        _MockDeclineSess(),
        cs_id="cs_live_dead",
        publishable_key="pk_live_1",
        identity=ident,
        elements_session_id="es_1",
        intent_secrets={"seti_dead": "seti_dead_secret_1"},
        current_pm_id="pm_initial",
        return_url="https://pay.openai.com/c/pay/cs_live_dead",
        amount=0,
        enable_local_mandate=True,
        on_generic_decline_swap_pm=_swap_pm,
        timeout_seconds=10.0,
        poll_interval=0.02,
        proxies=None,
    )
    assert res["ok"] is False and res.get("declined") is True
    assert not res.get("timeout"), f"must not timeout: {res}"


async def t12_tilian_git5_telemetry_snapshot_and_split_config() -> None:
    """Verify tilian upi-git5 telemetry/account headers, snapshot endpoint, #fragment, and split config_id."""
    import base64
    import json
    from upi_protocol import (
        UpiAttemptIdentity,
        build_return_url,
        confirm_stripe_payment_page,
        submit_checkout_billing_snapshot,
    )

    payload_b64 = base64.urlsafe_b64encode(
        json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": "acc_tilian_99"}}).encode()
    ).decode().rstrip("=")
    fake_jwt = f"eyJhbGciOiJSUzI1NiJ9.{payload_b64}.sig"

    ident = UpiAttemptIdentity.from_login_session({})
    ident.initial_checkout_config_id = "cfg_init_pre_tax"
    ident.checkout_client_secret_fragment = "frag_secret_123"

    hdrs = ident.chatgpt_headers(fake_jwt, target_path="/backend-api/payments/checkout")
    assert hdrs.get("Chatgpt-Account-Id") == "acc_tilian_99"
    assert hdrs.get("x-openai-web-frontend") == "core_web"
    assert hdrs.get("oai-telemetry", "").startswith("[1,")

    ret_u = build_return_url("cs_live_1", "openai_llc", {}, ident)
    assert ret_u.endswith("#frag_secret_123"), f"expected #frag_secret_123 in {ret_u}"

    seen_posts: list[tuple[str, Any]] = []

    class _MockSnapConfirmSess:
        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            seen_posts.append((url, kwargs.get("data") or kwargs.get("json")))
            return _FakeResp(200, {"id": "ppage_1", "submission_attempt": {"state": "requires_approval"}})

    prof = {
        "name": "Aarav Sharma",
        "address_line1": "14 Linking Road",
        "city": "Mumbai",
        "state": "Maharashtra",
        "postal_code": "400050",
    }
    snap_ok = await submit_checkout_billing_snapshot(
        _MockSnapConfirmSess(),
        access_token=fake_jwt,
        identity=ident,
        processor_entity="openai_llc",
        cs_id="cs_live_1",
        profile=prof,
        proxies=None,
    )
    assert snap_ok is True

    await confirm_stripe_payment_page(
        _MockSnapConfirmSess(),
        cs_id="cs_live_1",
        publishable_key="pk_live_1",
        processor_entity="openai_llc",
        identity=ident,
        init_data={"id": "ppage_1", "config_id": "cfg_post_tax", "init_checksum": "chk_1"},
        elements_data={"session_id": "es_1", "config_id": "ecfg_1"},
        profile=prof,
        email="tester@gmail.com",
        amount=0,
        pm_id="",
    )
    confirm_pairs = dict(seen_posts[-1][1])
    assert confirm_pairs.get("client_attribution_metadata[checkout_config_id]") == "cfg_post_tax"
    assert (
        confirm_pairs.get("payment_method_data[client_attribution_metadata][checkout_config_id]")
        == "cfg_init_pre_tax"
    )
    assert "passive_captcha_ekey" in confirm_pairs


async def t13_phase_restart_rotates_proxy_and_profile_plus_check_plan_and_telegram() -> None:
    """Verify:
    1. Phase restart on poll-upi SetupIntent generic_decline rotates proxy SID and billing profile.
    2. UpiJobManager.check_plan prefers freshly minted accessToken and falls back to proxy=None on expired sticky proxy.
    3. TelegramNotifier.notify_upi_qr builds CurlMime multipart with payment_link and force=True without mutating enabled.
    """
    import io
    import qrcode
    from web.manager import UpiJob, UpiJobManager
    from web.telegram_notifier import TelegramNotifier
    from web.upi_runner import run_upi_qr_probe

    buf = io.BytesIO()
    qrcode.make("upi://mandate?pa=openai@icici&fam=1.00").save(buf, format="PNG")
    fake_png = buf.getvalue()

    seen_checkout_proxies: list[str] = []
    seen_pm_cities: list[str] = []
    phase_counter = 0

    class _FakePhaseRestartSess:
        current_impersonate = "chrome142"

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.cookies: dict[str, str] = {}

        async def __aenter__(self) -> "_FakePhaseRestartSess":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> _FakeResp:
            nonlocal phase_counter
            proxies = kwargs.get("proxies") or {}
            px = str(proxies.get("https") or proxies.get("http") or "")
            if url.endswith("/backend-api/payments/checkout"):
                phase_counter += 1
                seen_checkout_proxies.append(px)
                return _FakeResp(200, {
                    "checkout_session_id": f"cs_live_phase_{phase_counter}",
                    "processor_entity": "openai_llc",
                    "publishable_key": "pk_live_test",
                })
            if "/v1/payment_pages/" in url and url.endswith("/init"):
                return _FakeResp(200, {
                    "id": f"ppage_{phase_counter}",
                    "config_id": f"cfg_{phase_counter}",
                    "init_checksum": f"chk_{phase_counter}",
                    "currency": "inr",
                    "total_summary": {"due": 0},
                    "line_item_group": {"due": 0, "total": 0},
                })
            if "/tax_region" in url:
                return _FakeResp(200, {"id": f"ppage_{phase_counter}", "config_id": f"cfg_tax_{phase_counter}"})
            if url.endswith("/backend-api/payments/checkout/snapshot"):
                return _FakeResp(200, {"ok": True})
            if url.endswith("/backend-api/sentinel/ping"):
                return _FakeResp(200, {"ok": True})
            if url.endswith("/v1/payment_methods"):
                data_pairs = dict(kwargs.get("data") or [])
                seen_pm_cities.append(
                    f"{data_pairs.get('billing_details[address][city]')}/{data_pairs.get('billing_details[address][postal_code]')}"
                )
                return _FakeResp(200, {"id": f"pm_phase_{phase_counter}"})
            if "/v1/payment_pages/" in url and url.endswith("/confirm"):
                if phase_counter == 1:
                    # Phase 1: SetupIntent that will fail with generic_decline in poll_stripe_upi_artifacts
                    return _FakeResp(200, {
                        "setup_intent": {
                            "id": "seti_p1_dead",
                            "client_secret": "seti_p1_dead_secret_1",
                            "status": "requires_payment_method",
                        }
                    })
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_p2_ok",
                        "client_secret": "seti_p2_ok_secret_1",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_p2_ok",
                                "qr_code": {
                                    "image_url_png": "https://qr.stripe.com/qr_p2_ok.png",
                                    "expires_at": 1796333444,
                                },
                            }
                        },
                    }
                })
            if "/v1/setup_intents/seti_p1_dead/confirm" in url:
                return _FakeResp(400, {"error": {"message": "You cannot confirm SetupIntents created by Checkout."}})
            if url.endswith("/backend-api/payments/checkout/approve"):
                return _FakeResp(200, {"result": "approved"})
            raise AssertionError(f"unexpected POST {url}")

        async def get(self, url: str, **kwargs: Any) -> _FakeResp:
            if "/checkout/openai_llc/cs_live_phase_" in url:
                return _FakeResp(200, text="<html></html>")
            if "/v1/elements/sessions" in url:
                return _FakeResp(200, {
                    "session_id": f"es_{phase_counter}",
                    "config_id": f"ecfg_{phase_counter}",
                    "ordered_payment_method_types": ["card", "upi"],
                })
            if "/v1/payment_pages/cs_live_phase_1" in url:
                return _FakeResp(200, {"id": "ppage_1"})
            if "/v1/setup_intents/seti_p1_dead" in url:
                return _FakeResp(200, {
                    "id": "seti_p1_dead",
                    "status": "requires_payment_method",
                    "last_setup_error": {
                        "code": "setup_attempt_failed",
                        "decline_code": "generic_decline",
                        "payment_method": {"id": "pm_phase_1"},
                    },
                })
            if "/v1/payment_pages/cs_live_phase_2" in url:
                return _FakeResp(200, {
                    "setup_intent": {
                        "id": "seti_p2_ok",
                        "status": "requires_action",
                        "next_action": {
                            "upi_handle_redirect_or_display_qr_code": {
                                "hosted_instructions_url": "https://payments.stripe.com/upi/instructions/ins_p2_ok",
                                "qr_code": {
                                    "image_url_png": "https://qr.stripe.com/qr_p2_ok.png",
                                    "expires_at": 1796333444,
                                },
                            }
                        },
                    }
                })
            if url == "https://payments.stripe.com/upi/instructions/ins_p2_ok":
                return _FakeResp(200, text=_encode_meta_html({
                    "intent_state": "requires_action",
                    "mobile_auth_url": "upi://mandate?pa=openaillc.cfp@cashfreensdlpb&am=1999.00&fam=1.00",
                    "expires_at": 1796333444,
                }, qr_png="https://qr.stripe.com/qr_p2_ok.png"))
            if url == "https://qr.stripe.com/qr_p2_ok.png":
                return _FakeResp(200, headers={"content-type": "image/png"}, content=fake_png)
            if url == "https://chatgpt.com/":
                return _FakeResp(200, text="ok")
            raise AssertionError(f"unexpected GET {url}")

    async def _fake_login(**kwargs: Any) -> dict[str, Any]:
        return {
            "accessToken": "at_phase_restart",
            "user": {"email": "phase@gmail.com"},
            "__cookies": [{"name": "oai-did", "value": "11111111-2222-3333-4444-555555555555"}],
        }

    profiles_seq = iter([
        {"name": "Aarav Sharma", "address_line1": "12 MG Rd", "city": "New Delhi", "state": "Delhi", "postal_code": "110001"},
        {"name": "Vihaan Patel", "address_line1": "44 Park St", "city": "Hyderabad", "state": "Telangana", "postal_code": "500081"},
    ])

    with tempfile.TemporaryDirectory() as td:
        qr_file = Path(td) / "phase_qr.png"
        logs: list[str] = []
        with (
            patch("web.upi_runner._RotatingSession", _FakePhaseRestartSess),
            patch("upi_protocol._mint_sentinel_sync", lambda **kw: ("tok", "so")),
            patch("random_profile.random_india_profile", lambda: next(profiles_seq)),
        ):
            res = await run_upi_qr_probe(
                email="phase@gmail.com",
                password="pass",
                secret=None,
                proxy_pool=["http://us.novproxy.io:1000@user-region-IN:secretpass"],
                approve_retries=6,
                qr_out_path=qr_file,
                log=logs.append,
                restart_threshold=1,
                max_restarts=2,
                login_fn=_fake_login,
            )

        assert res.ok is True, f"expected Phase 2 success, got {res.error}, logs={logs}"
        assert res.restart_count == 1
        assert len(seen_checkout_proxies) == 2
        assert seen_checkout_proxies[0] != seen_checkout_proxies[1], (
            f"expected fresh sticky SID on Phase 2 restart, got {seen_checkout_proxies}"
        )
        assert seen_pm_cities[0] == "New Delhi/110001"
        assert seen_pm_cities[-1] == "Hyderabad/500081", f"expected rotated profile in Phase 2, got {seen_pm_cities}"

        # 2. Verify UpiJobManager.check_plan fresh token priority & expired sticky proxy -> direct fallback
        mgr = UpiJobManager(max_concurrent=1)
        mgr._broadcast_job = lambda _j: None  # type: ignore[method-assign]
        mgr._broadcast = lambda _ev: None  # type: ignore[method-assign]
        job = UpiJob(id="j_poll_1", email="poll@gmail.com", password="pw", status="success")
        job._session_cookies = [{"name": "__Secure-next-auth.session-token", "value": "st_1"}]
        job._access_token = "stale_login_token"
        job._active_proxy = "http://user-region-IN-sid-deadbeef-t-5:pass@us.novproxy.io:1000"
        mgr.jobs[job.id] = job

        ent_calls: list[tuple[str, str | None]] = []

        async def _fake_fetch_session(*, cookies: Any, proxy: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
            return {"accessToken": "fresh_minted_token", "expires": "2026-12-31T00:00:00Z"}

        async def _fake_fetch_entitlement(*, access_token: str, proxy: str | None = None, timeout: float = 20.0, **kw: Any) -> dict[str, Any]:
            from session_phase import SessionError
            ent_calls.append((access_token, proxy))
            if proxy is not None:
                raise SessionError("network error: sticky proxy expired")
            return {"plan": "plus", "is_plus": True, "has_active_subscription": True, "expires": "2026-12-28"}

        with (
            patch("session_phase.fetch_session_via_http", _fake_fetch_session),
            patch("session_phase.fetch_account_entitlement", _fake_fetch_entitlement),
        ):
            plan_res = await mgr.check_plan(job.id)

        assert plan_res["ok"] is True and plan_res["is_plus"] is True and plan_res["plan"] == "plus"
        assert job._access_token == "fresh_minted_token"
        assert len(ent_calls) == 2
        assert ent_calls[0] == ("fresh_minted_token", "http://user-region-IN-sid-deadbeef-t-5:pass@us.novproxy.io:1000")
        assert ent_calls[1] == ("fresh_minted_token", None)

        # 3. Verify TelegramNotifier.notify_upi_qr multipart upload + force=True
        tg_posts: list[dict[str, Any]] = []

        class _FakeTgSession:
            async def __aenter__(self) -> "_FakeTgSession":
                return self

            async def __aexit__(self, *args: Any) -> None:
                return None

            async def post(self, url: str, **kwargs: Any) -> _FakeResp:
                tg_posts.append({"url": url, "multipart": kwargs.get("multipart"), "data": kwargs.get("data")})
                return _FakeResp(200, {"ok": True, "result": {"message_id": 42}})

        notifier = TelegramNotifier()
        notifier.set_enabled(False)
        notifier.set_credentials("123456:ABCDEF", "-100987654321")
        with patch("curl_cffi.requests.AsyncSession", _FakeTgSession):
            sent = await notifier.notify_upi_qr(
                email="coryzjuou018@gmail.com",
                password="pw",
                secret="SEC",
                amount=0,
                qr_path=str(qr_file),
                qr_expires_at=1795820947,
                payment_link="https://payments.stripe.com/upi/instructions/CDQQARoX",
                force=True,
            )
        assert sent is True
        assert notifier.enabled is False, "force=True must not permanently mutate notifier.enabled"
        assert len(tg_posts) == 1 and tg_posts[0]["url"].endswith("/sendPhoto")
        assert tg_posts[0]["multipart"] is not None


async def t14_caching_keepalive_sqlite_persistence_and_telegram_plus_reply() -> None:
    """Verify:
    1. stripe_token.extract_config_live process-level TTL cache (0 network calls on 2nd call).
    2. _RotatingSession enables HTTP/2 keep-alive on sticky (-sid-) proxies and resets on SID change / TLS recover.
    3. UpiJobManager persists UPI jobs + logs + _plus_cache to SQLite and sends Telegram Plus reply with reply_to_message_id.
    """
    import stripe_token as st
    from db.engine import DatabaseEngine
    from db.repositories import JobRepository
    import web.manager as mgr_mod
    from web.telegram_notifier import TelegramNotifier, get_telegram_notifier
    from web.upi_runner import _RotatingSession

    # 1. Process-level StripeTokenConfig memory cache
    st.clear_config_cache()
    fetch_calls = 0

    async def _fake_fetch_bundles(*args: Any, **kwargs: Any) -> tuple[str, str]:
        nonlocal fetch_calls
        fetch_calls += 1
        return ("cc_dummy", "entry_dummy")

    fake_cfg = st.StripeTokenConfig(
        bundle_hash="deadbeef" * 8,
        shift=11,
        rv_ts="2026-01-01 00:00:00 -0000",
        rv="01fea00c12345678",
        sv="9988776655443322",
    )
    with (
        patch("stripe_token.fetch_bundles_live", _fake_fetch_bundles),
        patch("stripe_token.extract_config", lambda *_a, **_kw: fake_cfg),
    ):
        c1 = await st.extract_config_live(None, log=lambda _m: None, use_cache=True)
        c2 = await st.extract_config_live(None, log=lambda _m: None, use_cache=True)
    assert c1 == fake_cfg and c2 == fake_cfg
    assert fetch_calls == 1, f"expected 1 bundle fetch due to mem-cache, got {fetch_calls}"
    st.clear_config_cache()

    # 2. _RotatingSession keep-alive on sticky -sid- proxy vs no-reuse on rotating proxy
    assert _RotatingSession._is_sticky_proxy("http://user-region-IN-sid-abcd1234-t-5:pw@us.novproxy.io:1000") is True
    assert _RotatingSession._is_sticky_proxy("http://user:pw@rotating.proxy.example:8080") is False
    opened_opts: list[dict[str, Any]] = []

    class _DummyAsyncSession:
        def __init__(self, *, impersonate: str, curl_options: dict[str, Any] | None = None) -> None:
            opened_opts.append(dict(curl_options or {}))

        async def __aenter__(self) -> "_DummyAsyncSession":
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    rs = _RotatingSession(("chrome142", "chrome145"), log=lambda _m: None, keep_alive=True)
    rs._bound_proxy = "http://u-sid-11111111:p@host:1000"
    with patch.object(_RotatingSession, "_AsyncSessionClass", return_value=_DummyAsyncSession):
        await rs.__aenter__()
        assert opened_opts[-1] == {}, f"sticky proxy should enable keep-alive (empty curl_options), got {opened_opts[-1]}"
        # Same sticky proxy -> no recreate
        await rs.bind_sticky_proxy("http://u-sid-11111111:p@host:1000")
        assert len(opened_opts) == 1
        # New sticky proxy SID -> recreate fresh keep-alive session
        await rs.bind_sticky_proxy("http://u-sid-22222222:p@host:1000")
        assert len(opened_opts) == 2 and opened_opts[-1] == {}
        # TLS recover -> disables keep-alive for recovery safety
        await rs._recover(RuntimeError("curl: (35) TLS connect error"))
        assert len(opened_opts) == 3 and len(opened_opts[-1]) == 2
        await rs.__aexit__(None, None, None)

    # 3. SQLite persistence & recovery + Telegram Plus reply
    with tempfile.TemporaryDirectory() as td:
        db_file = Path(td) / "test_upi_persist.db"
        engine = DatabaseEngine(db_path=str(db_file))
        try:
            job_repo = JobRepository(engine)
            m1 = mgr_mod.UpiJobManager(max_concurrent=1, job_repo=job_repo)
            m1._ensure_workers = lambda: None  # type: ignore[method-assign]
            m1._broadcast_job = lambda _j: None  # type: ignore[method-assign]
            m1._broadcast = lambda _ev: None  # type: ignore[method-assign]

            created = m1.add_jobs(["persist_me@gmail.com|SecPass123|JBSWY3DPEHPK3PXP"])
            assert len(created) == 1
            j = created[0]
            j.status = "success"
            j.payment_link = "https://payments.stripe.com/upi/instructions/ins_persist_1"
            j.tg_message_id = 777
            j._session_cookies = [{"name": "__Secure-next-auth.session-token", "value": "st_ok"}]
            j._access_token = "at_ok"
            m1._job_log(j, "[upi] saved QR")
            m1._persist_upi_sync(j)

            sent_tg_replies: list[dict[str, Any]] = []

            class _FakeTgReplySess:
                async def __aenter__(self) -> "_FakeTgReplySess":
                    return self

                async def __aexit__(self, *args: Any) -> None:
                    return None

                async def post(self, url: str, **kwargs: Any) -> _FakeResp:
                    sent_tg_replies.append({"url": url, "data": kwargs.get("data")})
                    return _FakeResp(200, {"ok": True, "result": {"message_id": 778}})

            tg_singleton = get_telegram_notifier()
            prev_en, prev_tok, prev_chat = tg_singleton.enabled, tg_singleton.bot_token, tg_singleton.chat_id
            tg_singleton.set_enabled(True)
            tg_singleton.set_credentials("999:BOT", "-100111")
            try:
                with (
                    patch("session_phase.fetch_session_via_http", lambda **kw: asyncio.sleep(0, result={"accessToken": "at_fresh", "expires": None})),
                    patch("session_phase.fetch_account_entitlement", lambda **kw: asyncio.sleep(0, result={"plan": "plus", "is_plus": True})),
                    patch("curl_cffi.requests.AsyncSession", _FakeTgReplySess),
                ):
                    cp = await m1.check_plan(j.id)
                assert cp["is_plus"] is True
                assert j.tg_plus_notified is True
                assert len(sent_tg_replies) == 1
                assert sent_tg_replies[0]["data"]["reply_to_message_id"] == 777
                assert "<tg-spoiler><pre>persist_me@gmail.com|SecPass123|JBSWY3DPEHPK3PXP</pre></tg-spoiler>" in sent_tg_replies[0]["data"]["text"]
            finally:
                tg_singleton.set_enabled(prev_en)
                tg_singleton.set_credentials(prev_tok, prev_chat)

            # Simulate server restart: reset singleton _upi_manager and recover from SQLite
            prev_mgr = mgr_mod._upi_manager
            mgr_mod._upi_manager = None
            try:
                m2 = mgr_mod.get_upi_manager(job_repo=job_repo)
                assert j.id in m2.jobs, "persisted UPI job must be recovered after restart"
                rec_job = m2.jobs[j.id]
                assert rec_job.email == "persist_me@gmail.com"
                assert rec_job.payment_link == "https://payments.stripe.com/upi/instructions/ins_persist_1"
                assert rec_job.plan_check and rec_job.plan_check.get("is_plus") is True
                assert "persist_me@gmail.com" in m2._plus_cache
                assert any("[upi] saved QR" in ln for ln in rec_job.log_lines)
                m2.shutdown()
            finally:
                mgr_mod._upi_manager = prev_mgr
        finally:
            engine.close()


def main() -> int:
    print("=== test_upi_protocol_suite ===", flush=True)
    _check("TC-01 AST syntax check across all 9 UPI/web files", t01_ast_all_files)
    _check("TC-02 Verified 6-digit Indian PIN codes & city hints", t02_india_profile_verified_pins)
    _check("TC-03 Hosted instructions <meta id=payload> parser & mandate classifier", t03_upi_verify_classifier)
    _check("TC-04 Settings Store + UpiJobManager + SetUpiConfigRequest 5 new keys", t04_settings_store_and_manager_keys)
    _check("TC-05 Sticky UpiAttemptIdentity headers & pay.openai.com return_url", t05_identity_and_return_url)
    _check("TC-06 Explicit pm_id confirm + SetupIntent AutoPay mandate rescue + redirect verify", t06_pm_create_confirm_and_mandate_rescue)
    _check("TC-07 Full mocked E2E run_upi_qr_probe (openai_ie + Sentinel SO + QR PNG)", t07_e2e_mocked_upi_runner)
    _check("TC-08 Self-healing HTTP 401 token_revoked -> force_fresh re-login", t08_401_token_revoked_auto_relogin)
    _check("TC-09 Billing country mismatch -> Step 2 IN proxy & SID rotation self-heal", t09_billing_country_mismatch_sid_rotation)
    _check("TC-10 NovProxy SOCKS5:443 -> HTTP:1000, socks5h & host:port@user:pass normalization", t10_novproxy_port_normalization)
    _check("TC-11 Fast-fail declined=True when SetupIntent mandate rescue is exhausted", t11_mandate_rescue_exhausted_fast_decline)
    _check("TC-12 Tilian upi-git5 telemetry/account headers, snapshot & split checkout_config_id", t12_tilian_git5_telemetry_snapshot_and_split_config)
    _check("TC-13 Phase restart proxy/profile rotation + check_plan direct fallback + Telegram multipart", t13_phase_restart_rotates_proxy_and_profile_plus_check_plan_and_telegram)
    _check("TC-14 Token-config cache, sticky H2 keep-alive, SQLite UPI recovery & Telegram Plus reply", t14_caching_keepalive_sqlite_persistence_and_telegram_plus_reply)
    print(f"\n=== Summary: {PASSED} passed, {FAILED} failed ===", flush=True)
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
