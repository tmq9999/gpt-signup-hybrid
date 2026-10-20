"""Offline contract tests for the Gmail94 integration boundary."""
from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gmail94_integration import (
    Gmail94Gateway,
    Gmail94IntegrationError,
    Gmail94MailProvider,
    Gmail94PurchaseUncertainError,
)
from gmail94 import Gmail94APIError, Gmail94ConnectionError


TOKEN = "g94_secret_token_123456"


class FakeClient:
    def __init__(self, token: str, *, balance: str = "10000", price: str = "1000", services=None):
        assert token == TOKEN
        self.calls: list[object] = []
        self.balance = Decimal(balance)
        self.price = Decimal(price)
        self.services = services
        self.purchase_error: Exception | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def get_profile(self):
        self.calls.append("get_profile")
        return SimpleNamespace(name="Tester", email="owner@example.com", money=self.balance)

    async def list_services(self):
        self.calls.append("list_services")
        if self.services is not None:
            return self.services
        return [SimpleNamespace(slug="chatgpt", price=self.price)]

    async def create_otp_order(self, *, service: str):
        self.calls.append(("create_otp_order", service))
        if self.purchase_error:
            raise self.purchase_error
        return SimpleNamespace(email="new@gmail.com", order_id="order-1")

    async def wait_for_otp(self, *, order_id: str, service: str, timeout: float, poll_interval: float):
        self.calls.append(("wait_for_otp", order_id, service, timeout, poll_interval))
        return SimpleNamespace(otp="123456")


async def _main() -> None:
    fake = FakeClient(TOKEN)
    gateway = Gmail94Gateway(TOKEN, client_factory=lambda token: fake)
    status = await gateway.inspect()
    assert status.service_available is True
    assert fake.calls == ["get_profile", "list_services"]
    assert status.to_api_dict()["balance"] == "10000"

    fake.calls.clear()
    preflight = await gateway.preflight(job_count=9, concurrency=5)
    assert preflight.required_balance == Decimal("5000")
    assert preflight.workers_to_cover == 5

    exact = FakeClient(TOKEN, balance="5000", price="1000")
    exact_result = await Gmail94Gateway(TOKEN, client_factory=lambda token: exact).preflight(9, 5)
    assert exact_result.required_balance == exact_result.status.balance

    for services, expected_code in (
        ([], "service_unavailable"),
        ([SimpleNamespace(slug="chatgpt", price=Decimal("0"))], "invalid_service_price"),
    ):
        candidate = FakeClient(TOKEN, services=services)
        try:
            await Gmail94Gateway(TOKEN, client_factory=lambda token, c=candidate: c).preflight(1, 1)
        except Gmail94IntegrationError as exc:
            assert exc.code == expected_code
        else:
            raise AssertionError(expected_code)

    for count, concurrency in ((0, 1), (1, 0), (201, 1)):
        try:
            await gateway.preflight(count, concurrency)
        except Gmail94IntegrationError as exc:
            assert exc.code == "invalid_request"
        else:
            raise AssertionError((count, concurrency))

    poor = FakeClient(TOKEN, balance="4999", price="1000")
    try:
        await Gmail94Gateway(TOKEN, client_factory=lambda token: poor).preflight(9, 5)
    except Gmail94IntegrationError as exc:
        assert exc.code == "insufficient_balance"
        assert exc.details == {"balance": "4999", "required_balance": "5000"}
    else:
        raise AssertionError("insufficient balance accepted")

    try:
        Gmail94Gateway("   ")
    except Gmail94IntegrationError as exc:
        assert exc.code == "missing_api_key"
    else:
        raise AssertionError("blank key accepted")

    class FailingClient(FakeClient):
        async def get_profile(self):
            raise Gmail94APIError(f"invalid token {TOKEN}", status_code=401)

    try:
        await Gmail94Gateway(TOKEN, client_factory=lambda token: FailingClient(token)).inspect()
    except Gmail94IntegrationError as exc:
        assert exc.code == "invalid_api_key"
        assert TOKEN not in str(exc)
        assert TOKEN not in exc.safe_message
    else:
        raise AssertionError("invalid key accepted")

    purchase = FakeClient(TOKEN)
    result = await Gmail94Gateway(TOKEN, client_factory=lambda token: purchase).purchase_email()
    assert (result.email, result.order_id, result.service) == ("new@gmail.com", "order-1", "chatgpt")
    assert purchase.calls == [("create_otp_order", "chatgpt")]

    uncertain = FakeClient(TOKEN)
    uncertain.purchase_error = Gmail94ConnectionError(f"timeout with {TOKEN}")
    try:
        await Gmail94Gateway(TOKEN, client_factory=lambda token: uncertain).purchase_email()
    except Gmail94PurchaseUncertainError as exc:
        assert exc.code == "purchase_uncertain"
        assert TOKEN not in str(exc)
        assert uncertain.calls == [("create_otp_order", "chatgpt")]
    else:
        raise AssertionError("uncertain purchase did not fail")

    otp_client = FakeClient(TOKEN)
    provider = Gmail94MailProvider(
        Gmail94Gateway(TOKEN, client_factory=lambda token: otp_client),
        order_id="order-7",
    )
    otp = await provider.poll_otp(
        "ignored@gmail.com",
        timeout_seconds=300.0,
        poll_interval_seconds=5.0,
        started_at=123.0,
    )
    assert otp == "123456"
    assert otp_client.calls == [("wait_for_otp", "order-7", "chatgpt", 300.0, 5.0)]

    print("[PASS] Gmail94 integration boundary")


if __name__ == "__main__":
    asyncio.run(_main())
