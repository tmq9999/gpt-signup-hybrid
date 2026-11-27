"""Functional verification for upgraded register flow, sentinel_vm.dll FFI, and wire headers."""
from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import request_phase
import sentinel_native
import sentinel_pow
import sentinel_quickjs
import user_agent_profile


class _FakeResponse:
    def __init__(self, status_code: int, payload: Any = None, headers: dict[str, str] | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.content = self.text.encode("utf-8")

    def json(self) -> Any:
        if self._payload is None:
            return json.loads(self.text or "{}")
        return self._payload


class _FakeCookie:
    def __init__(self, name: str, value: str, domain: str = "chatgpt.com") -> None:
        self.name = name
        self.value = value
        self.domain = domain
        self.path = "/"
        self.secure = True


class _FakeCookies:
    def __init__(self, items: list[_FakeCookie] | None = None) -> None:
        self.jar = list(items or [])


class _FakeSession:
    def __init__(self, impersonate: str = "chrome146") -> None:
        self._impersonate_token = impersonate
        self._doc_nav_id = str(uuid.uuid4())
        self.cookies = _FakeCookies()
        self.post_calls: list[tuple[str, dict[str, str], Any]] = []
        self.get_calls: list[tuple[str, dict[str, str]]] = []
        self._sentinel_req_count = 0

    def post(self, url: str, *, data: Any = None, json: Any = None, headers: dict[str, str] | None = None, timeout: int = 30) -> _FakeResponse:
        _ = timeout
        hdrs = dict(headers or {})
        self.post_calls.append((url, hdrs, data if data is not None else json))
        if url == sentinel_quickjs.SENTINEL_REQ_URL:
            self._sentinel_req_count += 1
            return _FakeResponse(
                200,
                {
                    "token": f"server-c-token-{self._sentinel_req_count}",
                    "proofofwork": {"required": True, "seed": "0.123456", "difficulty": "0"},
                    "turnstile": {"required": False, "dx": ""},
                    "so": {"required": False},
                },
            )
        if url.endswith("/api/accounts/email-otp/validate"):
            return _FakeResponse(
                200,
                {"page": {"type": "about_you"}, "continue_url": "https://auth.openai.com/about-you"},
            )
        if url.endswith("/api/accounts/create_account"):
            return _FakeResponse(
                200,
                {"continue_url": "https://auth.openai.com/choose-an-account"},
            )
        if url.endswith("/api/accounts/session/select"):
            return _FakeResponse(
                200,
                {"continue_url": "https://chatgpt.com/api/auth/callback/openai?code=abc123&state=xyz"},
            )
        return _FakeResponse(200, {})

    def get(self, url: str, *, headers: dict[str, str] | None = None, timeout: int = 30, allow_redirects: bool = True) -> _FakeResponse:
        _ = (timeout, allow_redirects)
        hdrs = dict(headers or {})
        self.get_calls.append((url, hdrs))
        if url.endswith("/choose-an-account"):
            return _FakeResponse(200, text='<html><script>window.__SESSION = "us_testsession123456";</script></html>')
        if url == "https://chatgpt.com/api/auth/session":
            # Simulate delayed accessToken propagation: empty on 1st call, populated on 2nd call
            session_calls = sum(1 for u, _ in self.get_calls if u == "https://chatgpt.com/api/auth/session")
            if session_calls == 1:
                return _FakeResponse(200, {})
            return _FakeResponse(200, {"accessToken": "eyJ_live_access_token", "user": {"id": "user-123"}})
        return _FakeResponse(200, {})


def test_user_agent_profile() -> None:
    assert user_agent_profile.SENTINEL_SDK_VERSION == "20260810913b"
    # GREASE brand and UA rotation per impersonate token
    ua146 = user_agent_profile.user_agent_for_impersonate("chrome146")
    ch146 = user_agent_profile.sec_ch_ua_for_impersonate("chrome146")
    assert "Chrome/146.0.0.0" in ua146
    assert '"Not-A.Brand";v="24"' in ch146

    ua145 = user_agent_profile.user_agent_for_impersonate("chrome145")
    ch145 = user_agent_profile.sec_ch_ua_for_impersonate("chrome145")
    assert "Chrome/145.0.0.0" in ua145
    assert '"Not:A-Brand";v="99"' in ch145

    uaff = user_agent_profile.user_agent_for_impersonate("firefox135")
    chff = user_agent_profile.sec_ch_ua_for_impersonate("firefox135")
    assert "Firefox/135.0" in uaff
    assert chff == ""

    # Time origin + performance.now() real-time invariant
    did1 = str(uuid.uuid4())
    prof = user_agent_profile.sentinel_navigator_payload(device_id=did1, impersonate="chrome146")
    now_ms = time.time() * 1000.0
    reconstructed = float(prof["time_origin"]) + float(prof["performance_now"])
    assert abs(now_ms - reconstructed) < 2000.0, f"TimeOrigin invariant broken: {now_ms} vs {reconstructed}"
    print("[OK] user_agent_profile per-impersonate headers & timeOrigin invariant verified.")


def test_sentinel_native_ffi() -> None:
    assert sentinel_native.is_native_available(), "sentinel_vm.dll must be available"
    ver = sentinel_native.native_version()
    assert ver, "srs_version returned empty"

    did = str(uuid.uuid4())
    prof = user_agent_profile.sentinel_navigator_payload(device_id=did, impersonate="chrome146")
    req_p = sentinel_native.requirements_token(prof)
    assert req_p.startswith("gAAAAAC") and req_p.endswith("~S"), f"Bad requirements_token: {req_p[:30]}"

    # Decode requirements_token payload to verify 25-tuple
    b64_part = req_p[len("gAAAAAC") : -len("~S")]
    arr = json.loads(base64.b64decode(b64_part).decode("utf-8"))
    assert isinstance(arr, list) and len(arr) == 25, f"Expected 25-tuple, got {len(arr)}"

    # Test full solve_challenge in-process
    challenge = {
        "token": "test-server-token-abc",
        "proofofwork": {"required": True, "seed": "0.98765", "difficulty": "0"},
        "turnstile": {"required": False},
        "so": {"required": False},
    }
    opts = {**prof, "flow": "username_password_create", "device_id": did, "challenge_proof": req_p}
    solved_raw = sentinel_native.solve_challenge(challenge, opts)
    solved = json.loads(solved_raw)
    assert solved["c"] == "test-server-token-abc"
    assert solved["id"] == did
    assert solved["flow"] == "username_password_create"
    assert str(solved["p"]).startswith("gAAAAAB") and str(solved["p"]).endswith("~S")
    print(f"[OK] sentinel_vm.dll native FFI verified (version={ver}, 25-tuple PoW solved in-process).")


def test_single_challenge_and_wire_headers() -> None:
    sess = _FakeSession(impersonate="chrome145")
    did = str(uuid.uuid4())
    logs: list[str] = []

    # 1. Verify OTP step calls /sentinel/req ONLY ONCE and does NOT leak oai-device-id to auth.openai.com
    res = request_phase._step_verify_otp(sess, "123456", did, logs.append)
    assert res.get("_ok") is True
    assert sess._sentinel_req_count == 1, f"Expected 1 /sentinel/req call, got {sess._sentinel_req_count}"

    otp_url, otp_hdrs, _ = sess.post_calls[-1]
    assert otp_url.endswith("/api/accounts/email-otp/validate")
    assert "oai-device-id" not in otp_hdrs, "oai-device-id must NOT be sent to auth.openai.com"
    assert "sec-ch-ua-platform-version" not in otp_hdrs, "High-entropy hints must NOT be sent on wire"
    assert "x-openai-document-navigation-id" in otp_hdrs
    assert "x-access-flow-invocation-id" in otp_hdrs
    assert "Chrome/145.0.0.0" in otp_hdrs["User-Agent"], "UA must match session impersonate token (chrome145)"
    assert '"Not:A-Brand";v="99"' in otp_hdrs["sec-ch-ua"]

    # 2. Verify create_account step also calls /sentinel/req ONLY ONCE
    cont_url = request_phase._step_create_account(sess, "Alex Smith", "1998-05-14", did, logs.append)
    assert cont_url == "https://auth.openai.com/choose-an-account"
    assert sess._sentinel_req_count == 2, f"Expected 2 total /sentinel/req calls, got {sess._sentinel_req_count}"

    # 3. Verify _step_follow_redirects resolves /choose-an-account HTTP 200 interstitial
    cb_url, _ = request_phase._step_follow_redirects(sess, cont_url, logs.append)
    assert "/api/auth/callback/openai" in cb_url and "code=abc123" in cb_url

    # 4. Verify _get_session_tokens polls readiness when 1st call returns {}
    sess.cookies.jar.append(_FakeCookie("__Secure-next-auth.session-token", "sess-jwt-value", "chatgpt.com"))
    st, at, uid = request_phase._get_session_tokens(sess, logs.append)
    assert st == "sess-jwt-value"
    assert at == "eyJ_live_access_token"
    assert uid == "user-123"
    print("[OK] Single /sentinel/req challenge, clean wire headers, interstitial resolution & session readiness poll verified.")


def test_python_pow_25_tuple() -> None:
    did = str(uuid.uuid4())
    req_p = sentinel_pow._generate_requirements_token(did, user_agent_profile.WINDOWS_USER_AGENT)
    assert req_p.startswith("gAAAAAC") and req_p.endswith("~S")
    arr = json.loads(base64.b64decode(req_p[len("gAAAAAC") : -len("~S")]).decode("utf-8"))
    assert len(arr) == 25
    print("[OK] sentinel_pow 25-tuple format verified.")


def main() -> int:
    test_user_agent_profile()
    test_sentinel_native_ffi()
    test_single_challenge_and_wire_headers()
    test_python_pow_25_tuple()
    print("[ALL PASS] Register flow upgrade checks succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
