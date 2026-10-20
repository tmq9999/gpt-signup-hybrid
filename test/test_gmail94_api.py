"""FastAPI handler contracts for Gmail94 settings and preflight."""
from __future__ import annotations

import asyncio
from decimal import Decimal
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import ValidationError
from gmail94_integration import Gmail94Preflight, Gmail94Status
import web.server as server


class FakeSettings:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value


class FakeManager:
    max_concurrent = 5

    def __init__(self):
        self.calls = []

    def add_gmail94_jobs(self, count, **kwargs):
        self.calls.append((count, kwargs))
        return [SimpleNamespace(to_dict=lambda i=i: {"id": str(i)}) for i in range(count)]

    def add_jobs(self, combos, **kwargs):
        self.calls.append((combos, kwargs))
        return []


class FakeGateway:
    purchases = 0

    def __init__(self, key):
        assert key == "api-key"

    async def inspect(self):
        return Gmail94Status("Owner", "owner@example.com", Decimal("10000"), Decimal("1000"), True)

    async def preflight(self, job_count, concurrency):
        status = await self.inspect()
        return Gmail94Preflight(status, min(job_count, concurrency), Decimal("1000") * min(job_count, concurrency))

    async def purchase_email(self):
        type(self).purchases += 1
        raise AssertionError("preflight/test must not purchase")


async def main() -> None:
    settings = FakeSettings()
    manager = FakeManager()
    original_repo = server._settings_repo
    original_manager = server.get_manager
    original_factory = getattr(server, "_gmail94_gateway_factory", None)
    server._settings_repo = settings
    server.get_manager = lambda *args, **kwargs: manager
    server._gmail94_gateway_factory = FakeGateway
    try:
        response = await server.set_gmail94_config(server.SetGmail94ConfigRequest(api_key="  api-key  "))
        assert json.loads(response.body) == {"api_key": "api-key", "configured": True}
        response = await server.get_gmail94_config()
        assert json.loads(response.body) == {"api_key": "api-key", "configured": True}

        tested = json.loads((await server.test_gmail94_config()).body)
        assert tested["account_name"] == "Owner"
        assert tested["balance"] == "10000"
        assert tested["service_available"] is True
        assert tested["service_price"] == "1000"
        assert FakeGateway.purchases == 0

        payload = server.AddJobsRequest(
            mail_mode="gmail94", gmail94_count=9, combos="", reg_mode="browser"
        )
        added = json.loads((await server.add_jobs(payload)).body)
        assert added["added"] == 9
        assert added["preflight"]["workers_to_cover"] == 5
        assert added["preflight"]["required_balance"] == "5000"
        assert manager.calls[0][0] == 9
        assert FakeGateway.purchases == 0

        for invalid in (0, 201, True, None):
            try:
                server.AddJobsRequest(mail_mode="gmail94", gmail94_count=invalid, combos="")
            except ValidationError:
                pass
            else:
                if invalid is None:
                    try:
                        await server.add_jobs(server.AddJobsRequest(mail_mode="gmail94", combos=""))
                    except Exception:
                        pass
                    else:
                        raise AssertionError("missing count accepted")
                else:
                    raise AssertionError(f"invalid count accepted: {invalid!r}")

        before = len(manager.calls)
        await server.add_jobs(server.AddJobsRequest(mail_mode="outlook", combos="a|b|c|d"))
        assert len(manager.calls) == before + 1
        assert manager.calls[-1][0] == ["a|b|c|d"]
    finally:
        server._settings_repo = original_repo
        server.get_manager = original_manager
        if original_factory is None:
            del server._gmail94_gateway_factory
        else:
            server._gmail94_gateway_factory = original_factory

    print("[PASS] Gmail94 API contracts")


if __name__ == "__main__":
    asyncio.run(main())
