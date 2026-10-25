"""HTTP contracts for /api/multilogin/* and the Multilogin batch preflight."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import SettingsRepository
from gmail94_integration import Gmail94Preflight, Gmail94Status
from multilogin_integration import (
    IspProxyInfo,
    MultiloginIntegrationError,
    MultiloginStatus,
    ProxyMode,
)
import web.auth as auth
import web.server as server

TOKEN = "ml-token-abcdef123456"
TEMP_TOKEN = "temp-session-token-111111"
MINTED = "minted-automation-token-9z8y7x"
HEADERS = {"X-API-Token": "test-web-token"}
STATUS = MultiloginStatus("1.2.3", 1024, (IspProxyInfo("isp-1", "active / available"),))


class FakeManager:
    max_concurrent = 3
    use_proxy = False

    def __init__(self, events: list[str]):
        self.events = events
        self.added: list[tuple] = []

    def add_jobs(self, combos, **kwargs):
        self.events.append("add_jobs")
        self.added.append((combos, kwargs))
        return []

    def add_gmail94_jobs(self, count, **kwargs):
        self.events.append("add_gmail94_jobs")
        self.added.append((count, kwargs))
        return []


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    engine = DatabaseEngine(tmp_path / "api.db")
    repo = SettingsRepository(engine)
    events: list[str] = []
    manager = FakeManager(events)
    calls = SimpleNamespace(inspect=[], preflight=[], purchases=0, mint=[], mint_error=None)

    async def inspector(config):
        events.append("ml_inspect")
        calls.inspect.append(config)
        return STATUS

    async def preflight(config, *, request_proxy):
        events.append("ml_preflight")
        calls.preflight.append((config, request_proxy))

    class FakeGateway:
        def __init__(self, _key):
            pass

        async def preflight(self, job_count, concurrency):
            events.append("gmail94_preflight")
            status = Gmail94Status("o", "o@x.com", Decimal("1000"), Decimal("100"), True)
            return Gmail94Preflight(status, 1, Decimal("100"))

        async def purchase_email(self):
            calls.purchases += 1

    monkeypatch.setattr(server, "_settings_repo", repo)
    monkeypatch.setattr(server, "_multilogin_inspector", inspector)
    async def minter(api_token, expiry, *, launcher_url=None):
        events.append("ml_mint")
        calls.mint.append((api_token, expiry, launcher_url))
        if calls.mint_error is not None:
            raise calls.mint_error
        return MINTED

    monkeypatch.setattr(server, "_multilogin_minter", minter)
    monkeypatch.setattr(server, "_multilogin_preflight", preflight)
    monkeypatch.setattr(server, "_gmail94_gateway_factory", FakeGateway)
    monkeypatch.setattr(server, "get_manager", lambda *a, **k: manager)
    auth.reset_token_for_tests("test-web-token")
    try:
        yield SimpleNamespace(
            client=TestClient(server.app), repo=repo, manager=manager,
            events=events, calls=calls, monkeypatch=monkeypatch,
        )
    finally:
        auth.reset_token_for_tests(None)
        engine.close()


def _config_body(**over):
    body = {
        "token": TOKEN,
        "launcher_url": None,
        "proxy_mode": "multilogin_residential",
        "proxy_country": "VN",
        "proxy_protocol": "socks5",
        "proxy_session": "sticky",
        "isp_proxy_id": None,
    }
    body.update(over)
    return body


def _store_token(env, token: str = TOKEN) -> None:
    env.repo.set("multilogin.token", token)


# ── GET /api/multilogin/config ───────────────────────────────────────────


def test_get_config_never_returns_token(env) -> None:
    _store_token(env)
    response = env.client.get("/api/multilogin/config", headers=HEADERS)
    assert response.status_code == 200
    assert TOKEN not in response.text
    data = response.json()
    assert data["token_configured"] is True
    assert data["token_last4"] == TOKEN[-4:]
    assert "token" not in data
    assert data["proxy_mode"] == "custom"


def test_get_config_hides_tail_of_short_token(env) -> None:
    _store_token(env, "short-token")
    data = env.client.get("/api/multilogin/config", headers=HEADERS).json()
    assert data["token_configured"] is True
    assert data["token_last4"] is None


def test_get_config_unconfigured(env) -> None:
    data = env.client.get("/api/multilogin/config", headers=HEADERS).json()
    assert data["token_configured"] is False
    assert data["token_last4"] is None


# ── POST /api/multilogin/config ──────────────────────────────────────────


def test_post_config_persists_and_masks(env) -> None:
    response = env.client.post(
        "/api/multilogin/config",
        json=_config_body(token=f"  {TOKEN}  "),
        headers=HEADERS,
    )
    assert response.status_code == 200
    assert TOKEN not in response.text
    assert response.json()["token_last4"] == TOKEN[-4:]
    assert env.repo.get("multilogin.token") == TOKEN
    assert env.repo.get("multilogin.proxy_country") == "vn"
    assert env.repo.get("multilogin.proxy_mode") == "multilogin_residential"
    assert env.calls.inspect[0].token.get_secret_value() == TOKEN


def test_post_config_without_token_keeps_existing(env) -> None:
    _store_token(env)
    response = env.client.post(
        "/api/multilogin/config", json=_config_body(token=""), headers=HEADERS
    )
    assert response.status_code == 200
    assert env.repo.get("multilogin.token") == TOKEN
    assert env.calls.inspect == []  # chỉ inspect khi gửi token mới


def test_post_config_without_any_token_is_token_missing(env) -> None:
    response = env.client.post(
        "/api/multilogin/config", json=_config_body(token=""), headers=HEADERS
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "token_missing"
    assert env.repo.get("multilogin.proxy_mode") is None


def test_post_config_inspect_failure_persists_nothing(env) -> None:
    async def failing(_config):
        raise MultiloginIntegrationError("unauthorized", "Token Multilogin không hợp lệ.")

    env.monkeypatch.setattr(server, "_multilogin_inspector", failing)
    response = env.client.post("/api/multilogin/config", json=_config_body(), headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unauthorized"
    assert TOKEN not in response.text
    assert env.repo.get("multilogin.token") is None
    assert env.repo.get("multilogin.proxy_mode") is None


def test_post_config_isp_must_exist(env) -> None:
    response = env.client.post(
        "/api/multilogin/config",
        json=_config_body(proxy_mode="multilogin_isp", isp_proxy_id="missing"),
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "proxy_not_found"
    assert env.repo.get("multilogin.token") is None


def test_post_config_isp_saved_when_listed(env) -> None:
    response = env.client.post(
        "/api/multilogin/config",
        json=_config_body(proxy_mode="multilogin_isp", isp_proxy_id="isp-1"),
        headers=HEADERS,
    )
    assert response.status_code == 200
    assert env.repo.get("multilogin.isp_proxy_id") == "isp-1"


@pytest.mark.parametrize(
    "over",
    [
        {"proxy_mode": "multilogin_isp", "isp_proxy_id": None},
        {"proxy_mode": "bogus"},
        {"proxy_country": "vnm"},
        {"proxy_protocol": "ftp"},
        {"proxy_session": "forever"},
    ],
)
def test_post_config_rejects_invalid_fields(env, over) -> None:
    response = env.client.post(
        "/api/multilogin/config", json=_config_body(**over), headers=HEADERS
    )
    assert response.status_code == 422
    assert env.repo.get("multilogin.token") is None


def test_post_config_rejects_untrusted_launcher_url(env) -> None:
    response = env.client.post(
        "/api/multilogin/config",
        json=_config_body(launcher_url="http://example.com"),
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert env.repo.get("multilogin.token") is None


# ── POST /api/multilogin/test ────────────────────────────────────────────


def test_test_endpoint_uses_unsaved_token_stripped_and_does_not_write(env) -> None:
    response = env.client.post(
        "/api/multilogin/test", json={"token": f" {TOKEN}\t"}, headers=HEADERS
    )
    assert response.status_code == 200
    assert response.json() == {
        "launcher_version": "1.2.3",
        "traffic_bytes": 1024,
        "isp_proxies": [{"id": "isp-1", "label": "active / available"}],
    }
    assert env.calls.inspect[0].token.get_secret_value() == TOKEN
    assert env.repo.get("multilogin.token") is None


def test_test_endpoint_falls_back_to_stored_token(env) -> None:
    _store_token(env)
    assert env.client.post("/api/multilogin/test", json={}, headers=HEADERS).status_code == 200
    assert env.calls.inspect[0].token.get_secret_value() == TOKEN


def test_test_endpoint_without_token_is_token_missing(env) -> None:
    response = env.client.post("/api/multilogin/test", json={}, headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "token_missing"


EXPECTED_STATUS = {
    "token_missing": 422,
    "invalid_proxy": 422,
    "proxy_not_found": 422,
    "proxy_expired": 422,
    "proxy_in_use": 409,
    "proxy_traffic_exhausted": 422,
    "unauthorized": 422,
    "launcher_unavailable": 503,
    "connection_failed": 503,
    "inspect_failed": 502,
    "profile_start_failed": 502,
    "proxy_generate_failed": 502,
}


@pytest.mark.parametrize("code,status", sorted(EXPECTED_STATUS.items()))
def test_test_endpoint_error_mapping(env, code, status) -> None:
    async def failing(_config):
        raise MultiloginIntegrationError(code, f"msg {code}")

    env.monkeypatch.setattr(server, "_multilogin_inspector", failing)
    response = env.client.post(
        "/api/multilogin/test", json={"token": TOKEN}, headers=HEADERS
    )
    assert response.status_code == status
    assert response.json()["detail"] == {"code": code, "message": f"msg {code}"}
    assert TOKEN not in response.text


# ── POST /api/multilogin/automation-token ────────────────────────────────
MINT_URL = "/api/multilogin/automation-token"


def test_mint_stores_token_and_never_returns_it(env) -> None:
    response = env.client.post(
        MINT_URL, json={"token": f"  {TEMP_TOKEN} ", "expiry": "1w"}, headers=HEADERS
    )
    assert response.status_code == 200
    assert response.json() == {
        "token_configured": True, "token_last4": MINTED[-4:], "expiry": "1w",
    }
    assert MINTED not in response.text and TEMP_TOKEN not in response.text
    assert env.repo.get("multilogin.token") == MINTED
    assert env.calls.mint == [(TEMP_TOKEN, "1w", None)]


def test_mint_default_expiry_is_one_month(env) -> None:
    response = env.client.post(MINT_URL, json={"token": TEMP_TOKEN}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["expiry"] == "1mo"
    assert env.calls.mint[0][1] == "1mo"


def test_mint_passes_stored_launcher_url(env) -> None:
    env.repo.set("multilogin.launcher_url", "https://launcher.mlx.yt:45001")
    env.client.post(MINT_URL, json={"token": TEMP_TOKEN}, headers=HEADERS)
    assert env.calls.mint[0][2] == "https://launcher.mlx.yt:45001"


@pytest.mark.parametrize("body", [
    {"token": TEMP_TOKEN, "expiry": "10y"},
    {"token": TEMP_TOKEN, "expiry": ""},
    {"token": ""},
    {"token": "   "},
    {"token": "x" * 4097},
    {},
])
def test_mint_rejects_invalid_input_without_calling_sdk(env, body) -> None:
    response = env.client.post(MINT_URL, json=body, headers=HEADERS)
    assert response.status_code == 422
    assert env.calls.mint == []
    assert env.repo.get("multilogin.token") is None


def test_mint_unauthorized_keeps_existing_token(env) -> None:
    _store_token(env)
    env.calls.mint_error = MultiloginIntegrationError("unauthorized", "Token tạm hết hạn")
    response = env.client.post(MINT_URL, json={"token": TEMP_TOKEN}, headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "unauthorized", "message": "Token tạm hết hạn"}
    assert TEMP_TOKEN not in response.text
    assert env.repo.get("multilogin.token") == TOKEN


def test_mint_failed_maps_to_502(env) -> None:
    env.calls.mint_error = MultiloginIntegrationError("mint_failed", "fail")
    response = env.client.post(MINT_URL, json={"token": TEMP_TOKEN}, headers=HEADERS)
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "mint_failed"


def test_minted_token_not_exposed_by_config_or_settings(env) -> None:
    env.client.post(MINT_URL, json={"token": TEMP_TOKEN}, headers=HEADERS)
    config = env.client.get("/api/multilogin/config", headers=HEADERS)
    assert config.status_code == 200
    assert MINTED not in config.text and "token" not in config.json()
    settings = env.client.get("/api/settings", headers=HEADERS)
    assert settings.status_code == 200
    assert MINTED not in settings.text


def test_mint_requires_web_auth(env) -> None:
    assert env.client.post(MINT_URL, json={"token": TEMP_TOKEN}).status_code in (401, 403)
    assert env.calls.mint == []


def test_endpoints_require_web_auth(env) -> None:
    assert env.client.get("/api/multilogin/config").status_code == 401


# ── POST /api/jobs (batch) ───────────────────────────────────────────────


def _batch(env, **over):
    body = {"mail_mode": "outlook", "combos": "a@x.com|pw", "reg_mode": "multilogin"}
    body.update(over)
    return env.client.post("/api/jobs", json=body, headers=HEADERS)


def test_batch_multilogin_preflights_before_queueing(env) -> None:
    _store_token(env)
    response = _batch(env)
    assert response.status_code == 200
    assert env.events == ["ml_preflight", "add_jobs"]
    config, request_proxy = env.calls.preflight[0]
    assert config.token.get_secret_value() == TOKEN
    assert request_proxy is None
    assert env.manager.added[0][1]["reg_mode"] == "multilogin"


def test_batch_multilogin_preflight_runs_before_gmail94_purchase(env) -> None:
    _store_token(env)
    env.repo.set("mail_mode.gmail94_api_key", "key")
    response = _batch(env, mail_mode="gmail94", gmail94_count=2, combos="")
    assert response.status_code == 200
    assert env.events == ["ml_preflight", "gmail94_preflight", "add_gmail94_jobs"]


@pytest.mark.parametrize("code,status", sorted(EXPECTED_STATUS.items()))
def test_batch_multilogin_preflight_rejection(env, code, status) -> None:
    _store_token(env)
    env.repo.set("mail_mode.gmail94_api_key", "key")

    async def failing(_config, *, request_proxy):
        env.events.append("ml_preflight")
        raise MultiloginIntegrationError(code, f"msg {code}")

    env.monkeypatch.setattr(server, "_multilogin_preflight", failing)
    response = _batch(env, mail_mode="gmail94", gmail94_count=2, combos="")
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code
    assert TOKEN not in response.text
    assert env.events == ["ml_preflight"]  # không Gmail94 preflight/mua, không queue
    assert env.manager.added == []
    assert env.calls.purchases == 0


def test_batch_multilogin_without_token(env) -> None:
    response = _batch(env)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "token_missing"
    assert env.events == []


def test_batch_gpmlogin_rejected(env) -> None:
    response = _batch(env, reg_mode="gpmlogin")
    assert response.status_code == 422
    assert env.events == []


@pytest.mark.parametrize("mode", ["browser", "pure_request"])
def test_batch_other_modes_skip_multilogin(env, mode) -> None:
    assert _batch(env, reg_mode=mode).status_code == 200
    assert env.events == ["add_jobs"]


def test_request_proxy_is_pool_proxy_only_in_custom_mode() -> None:
    from multilogin_integration import MultiloginConfig
    from pydantic import SecretStr
    from web.proxy_pool import get_proxy_pool

    pool = get_proxy_pool()
    old_entries, old_mode = pool.entries, pool.mode
    pool.configure(["http://user:pass@proxy.example:8080"])
    try:
        def cfg(mode):
            return MultiloginConfig(
                SecretStr(TOKEN), None, mode, "us", "socks5", "sticky", None
            )

        manager = SimpleNamespace(use_proxy=True)
        custom = server._multilogin_request_proxy(manager, cfg(ProxyMode.CUSTOM))
        assert custom == "http://user:pass@proxy.example:8080"
        assert server._multilogin_request_proxy(
            manager, cfg(ProxyMode.MULTILOGIN_RESIDENTIAL)
        ) is None
        assert server._multilogin_request_proxy(
            SimpleNamespace(use_proxy=False), cfg(ProxyMode.CUSTOM)
        ) is None
    finally:
        pool.configure(old_entries, mode=old_mode)


def test_load_multilogin_config_reads_settings_store_only(env, monkeypatch) -> None:
    from multilogin_integration import load_multilogin_config

    monkeypatch.setenv("MULTILOGIN_TOKEN", "env-token-should-be-ignored")
    with pytest.raises(MultiloginIntegrationError) as caught:
        load_multilogin_config(env.repo)
    assert caught.value.code == "token_missing"

    _store_token(env)
    env.repo.set("multilogin.proxy_mode", "multilogin_isp")
    env.repo.set("multilogin.isp_proxy_id", "isp-1")
    config = load_multilogin_config(env.repo)
    assert config.token.get_secret_value() == TOKEN
    assert config.proxy_mode is ProxyMode.MULTILOGIN_ISP
    assert config.isp_proxy_id == "isp-1"
    assert (config.country, config.protocol, config.session_type) == ("us", "socks5", "sticky")
    assert TOKEN not in repr(config) and TOKEN not in str(config)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
