"""FastAPI handler contracts for GPMLogin settings."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gpmlogin_integration import (
    GPMConnectionStatus,
    GPMGroupInfo,
    GPMLoginIntegrationError,
)
import web.server as server


class FakeSettings:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.bulk_calls = []

    def get(self, key):
        return self.values.get(key)

    def bulk_set(self, items):
        self.bulk_calls.append(dict(items))
        self.values.update(items)


def decode(response):
    return json.loads(response.body)


def test_get_config_uses_defaults_when_unset(monkeypatch) -> None:
    settings = FakeSettings()
    monkeypatch.setattr(server, "_settings_repo", settings)
    data = decode(asyncio.run(server.get_gpmlogin_config()))
    assert data == {
        "port": 9495,
        "group_id": None,
        "group_name": None,
        "configured": False,
    }


def test_test_endpoint_returns_groups_without_writing(monkeypatch) -> None:
    settings = FakeSettings()
    monkeypatch.setattr(server, "_settings_repo", settings)

    async def inspect(port, group_id=None):
        assert (port, group_id) == (9496, None)
        return GPMConnectionStatus(
            port=port,
            sender="GPM 4.0",
            groups=(GPMGroupInfo("g1", "Main"), GPMGroupInfo("g2", "Other")),
        )

    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    response = asyncio.run(server.test_gpmlogin_config(server.TestGPMLoginRequest(port=9496)))
    data = decode(response)
    assert data["sender"] == "GPM 4.0"
    assert data["groups"] == [{"id": "g1", "name": "Main"}, {"id": "g2", "name": "Other"}]
    assert settings.bulk_calls == []


def test_save_validates_then_bulk_writes(monkeypatch) -> None:
    settings = FakeSettings()
    monkeypatch.setattr(server, "_settings_repo", settings)
    calls = []

    async def inspect(port, group_id=None):
        calls.append((port, group_id))
        return GPMConnectionStatus(port, "GPM", (GPMGroupInfo("g1", "Main"),))

    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    response = asyncio.run(
        server.set_gpmlogin_config(server.SetGPMLoginConfigRequest(port=9495, group_id="g1"))
    )
    assert calls == [(9495, "g1")]
    assert settings.bulk_calls == [{"gpm.api_port": 9495, "gpm.group_id": "g1"}]
    assert decode(response)["group_name"] == "Main"


def test_save_rejects_missing_group_without_writing(monkeypatch) -> None:
    settings = FakeSettings()
    monkeypatch.setattr(server, "_settings_repo", settings)

    async def inspect(_port, _group_id=None):
        raise GPMLoginIntegrationError("group_not_found", "missing")

    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            server.set_gpmlogin_config(server.SetGPMLoginConfigRequest(port=9495, group_id="gone"))
        )
    assert caught.value.status_code == 422
    assert settings.bulk_calls == []


def test_unreachable_port_returns_503(monkeypatch) -> None:
    async def inspect(_port, _group_id=None):
        raise GPMLoginIntegrationError("connection_failed", "unavailable")

    monkeypatch.setattr(server, "_gpmlogin_inspector", inspect)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(server.test_gpmlogin_config(server.TestGPMLoginRequest(port=9495)))
    assert caught.value.status_code == 503
