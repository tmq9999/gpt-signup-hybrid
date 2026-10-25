"""MFA enroll/activate HTTP body schema trên transport in-page và sync curl.

**Validates: Requirements 2.5, 2.6, 3.3**
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mfa_phase  # noqa: E402

ENROLL_BODY = {"factor_type": "totp", "source": "settings"}
ENROLL_RESPONSE = {
    "secret": "JBSWY3DPEHPK3PXP",
    "session_id": "sess-abc",
    "factor": {"id": "factor-xyz-1234567890abcdef", "factor_type": "totp"},
}


def _assert_activate_body(body: dict, code_holder: str | None = None) -> None:
    assert set(body) == {"factor_type", "session_id", "code", "source"}
    assert "factor_id" not in body
    assert body["factor_type"] == "totp"
    assert body["session_id"] == "sess-abc"
    assert body["source"] == "settings"
    assert len(body["code"]) == 6 and body["code"].isdigit()


def _assert_result(res: dict) -> None:
    assert res["factor_id"] == ENROLL_RESPONSE["factor"]["id"]
    assert res["session_id"] == "sess-abc"
    assert res["activated"] is True


class _FakePage:
    def __init__(self, activate_status: int = 200):
        self.calls: list[dict] = []
        self.activate_status = activate_status

    async def evaluate(self, _js, arg):
        self.calls.append(arg)
        path = arg["path"]
        if path == "/api/auth/session":
            return {"status": 200, "text": json.dumps({"accessToken": "tok"})}
        if path.endswith("/mfa/enroll"):
            return {"status": 200, "text": json.dumps(ENROLL_RESPONSE)}
        return {"status": self.activate_status, "text": "{}"}


class _FakeResp:
    def __init__(self, status: int, payload: dict):
        self.status_code = status
        self.text = json.dumps(payload)


class _FakeSession:
    def __init__(self, activate_status: int = 200):
        self.calls: list[tuple[str, dict]] = []
        self.activate_status = activate_status

    def post(self, url, headers=None, data=None, timeout=None):
        self.calls.append((url, json.loads(data)))
        if url.endswith("/mfa/enroll"):
            return _FakeResp(200, ENROLL_RESPONSE)
        return _FakeResp(self.activate_status, {})


def test_in_page_bodies():
    page = _FakePage()
    res = asyncio.run(mfa_phase.enable_2fa_in_page(page, log=lambda *_: None))
    bodies = {c["path"]: c["body"] for c in page.calls}
    assert bodies["/backend-api/accounts/mfa/enroll"] == ENROLL_BODY
    _assert_activate_body(bodies["/backend-api/accounts/mfa/user/activate_enrollment"])
    _assert_result(res)


def test_in_session_bodies():
    session = _FakeSession()
    res = mfa_phase.enable_2fa_in_session(
        session, access_token="tok", user_agent="UA", log=lambda *_: None,
    )
    bodies = {url.rsplit("/backend-api", 1)[1]: body for url, body in session.calls}
    assert bodies["/accounts/mfa/enroll"] == ENROLL_BODY
    _assert_activate_body(bodies["/accounts/mfa/user/activate_enrollment"])
    _assert_result(res)


def test_partial_state_keeps_factor_id_in_page():
    page = _FakePage(activate_status=500)
    try:
        asyncio.run(mfa_phase.enable_2fa_in_page(page, log=lambda *_: None))
    except mfa_phase.MfaError as exc:
        assert exc.partial_state == {
            "secret": mfa_phase.normalize_secret(ENROLL_RESPONSE["secret"]),
            "factor_id": ENROLL_RESPONSE["factor"]["id"],
            "session_id": "sess-abc",
        }
    else:
        raise AssertionError("expected MfaError")


def test_partial_state_keeps_factor_id_in_session():
    session = _FakeSession(activate_status=500)
    try:
        mfa_phase.enable_2fa_in_session(
            session, access_token="tok", user_agent="UA", log=lambda *_: None,
        )
    except mfa_phase.MfaError as exc:
        assert exc.partial_state["factor_id"] == ENROLL_RESPONSE["factor"]["id"]
        assert exc.partial_state["session_id"] == "sess-abc"
    else:
        raise AssertionError("expected MfaError")
