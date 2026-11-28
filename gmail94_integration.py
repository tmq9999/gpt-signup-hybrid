"""Safe, testable boundary around the local Gmail94 SDK."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Final


def _load_sdk() -> None:
    """Resolve the editable SDK without reading credentials or contacting the API."""
    configured = os.environ.get("GMAIL94_SDK_PATH", "").strip()
    candidates = [Path(configured)] if configured else []
    candidates.append(Path(__file__).resolve().parents[2] / "Gmail94")
    for root in candidates:
        source = root / "src"
        if (root / "pyproject.toml").is_file() and source.is_dir():
            source_text = str(source)
            if source_text not in sys.path:
                sys.path.insert(0, source_text)
            return


try:
    from gmail94 import (  # type: ignore[import-not-found]
        Gmail94APIError,
        Gmail94Client,
        Gmail94ConnectionError,
        Gmail94Error,
        Gmail94OTPTimeoutError,
        Gmail94ResponseError,
        OTPResult,
    )
except ModuleNotFoundError:
    _load_sdk()
    try:
        from gmail94 import (  # type: ignore[import-not-found,no-redef]
            Gmail94APIError,
            Gmail94Client,
            Gmail94ConnectionError,
            Gmail94Error,
            Gmail94OTPTimeoutError,
            Gmail94ResponseError,
            OTPResult,
        )
    except ModuleNotFoundError:
        class Gmail94Error(Exception):  # type: ignore[no-redef]
            pass

        class Gmail94APIError(Gmail94Error):  # type: ignore[no-redef]
            status_code: int = 0

        class Gmail94ConnectionError(Gmail94Error):  # type: ignore[no-redef]
            pass

        class Gmail94OTPTimeoutError(Gmail94Error):  # type: ignore[no-redef]
            pass

        class Gmail94ResponseError(Gmail94Error):  # type: ignore[no-redef]
            pass

        class OTPResult:  # type: ignore[no-redef]
            otp: str = ""

        def Gmail94Client(_api_key: str) -> Any:  # type: ignore[misc,no-redef]
            raise Gmail94IntegrationError(
                "sdk_unavailable",
                "Gmail94 SDK chưa được cài đặt trong môi trường hiện tại.",
            )


GMAIL94_SERVICE: Final[str] = "chatgpt"


class Gmail94IntegrationError(Exception):
    """An error safe to expose to the internal UI and API."""

    def __init__(
        self,
        code: str,
        safe_message: str,
        details: dict[str, str | int] | None = None,
    ) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.details = details

    def to_api_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"code": self.code, "message": self.safe_message}
        if self.details:
            result["details"] = self.details
        return result


class Gmail94PurchaseUncertainError(Gmail94IntegrationError):
    """Purchase request may have reached Gmail94; automatic retry is unsafe."""


@dataclass(frozen=True)
class Gmail94Status:
    account_name: str
    account_email: str
    balance: Decimal
    service_price: Decimal | None
    service_available: bool

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "account_name": self.account_name,
            "account_email": self.account_email,
            "balance": str(self.balance),
            "service_price": None if self.service_price is None else str(self.service_price),
            "service_available": self.service_available,
        }


@dataclass(frozen=True)
class Gmail94Preflight:
    status: Gmail94Status
    workers_to_cover: int
    required_balance: Decimal

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.to_api_dict(),
            "workers_to_cover": self.workers_to_cover,
            "required_balance": str(self.required_balance),
        }


@dataclass(frozen=True)
class Gmail94Purchase:
    email: str
    order_id: str
    service: str


def _safe_sdk_error(exc: Exception) -> Gmail94IntegrationError:
    if isinstance(exc, Gmail94APIError) and exc.status_code in (401, 403):
        return Gmail94IntegrationError("invalid_api_key", "API key Gmail94 không hợp lệ.")
    if isinstance(exc, Gmail94ConnectionError):
        return Gmail94IntegrationError("connection_failed", "Không thể kết nối Gmail94.")
    if isinstance(exc, Gmail94ResponseError):
        return Gmail94IntegrationError("invalid_response", "Gmail94 trả về dữ liệu không hợp lệ.")
    if isinstance(exc, Gmail94OTPTimeoutError):
        return Gmail94IntegrationError("otp_timeout", "Hết thời gian chờ OTP từ Gmail94.")
    return Gmail94IntegrationError("gmail94_error", "Gmail94 API báo lỗi.")


class Gmail94Gateway:
    def __init__(
        self,
        api_key: str,
        *,
        client_factory: Callable[[str], Gmail94Client] = Gmail94Client,
    ) -> None:
        resolved = api_key.strip() if isinstance(api_key, str) else ""
        if not resolved:
            raise Gmail94IntegrationError("missing_api_key", "Chưa cấu hình API key Gmail94.")
        self._api_key = resolved
        self._client_factory = client_factory

    async def inspect(self) -> Gmail94Status:
        try:
            async with self._client_factory(self._api_key) as client:
                profile = await client.get_profile()
                services = await client.list_services()
        except Gmail94IntegrationError:
            raise
        except Exception as exc:
            raise _safe_sdk_error(exc) from None

        service = next((item for item in services if item.slug == GMAIL94_SERVICE), None)
        price = Decimal(str(service.price)) if service is not None else None
        return Gmail94Status(
            account_name=str(profile.name),
            account_email=str(profile.email),
            balance=Decimal(str(profile.money)),
            service_price=price,
            service_available=service is not None and price is not None and price > 0,
        )

    async def preflight(self, job_count: int, concurrency: int) -> Gmail94Preflight:
        if not isinstance(job_count, int) or isinstance(job_count, bool) or not 1 <= job_count <= 200:
            raise Gmail94IntegrationError("invalid_request", "Số lượng email phải trong khoảng 1–200.")
        if not isinstance(concurrency, int) or isinstance(concurrency, bool) or concurrency < 1:
            raise Gmail94IntegrationError("invalid_request", "Số luồng phải lớn hơn hoặc bằng 1.")

        status = await self.inspect()
        if status.service_price is None:
            raise Gmail94IntegrationError("service_unavailable", "Gmail94 chưa có service chatgpt.")
        if status.service_price <= 0:
            raise Gmail94IntegrationError("invalid_service_price", "Giá service chatgpt không hợp lệ.")
        workers = min(job_count, concurrency)
        required = status.service_price * workers
        if status.balance < required:
            raise Gmail94IntegrationError(
                "insufficient_balance",
                "Số dư Gmail94 không đủ cho số luồng sắp chạy.",
                {"balance": str(status.balance), "required_balance": str(required)},
            )
        return Gmail94Preflight(status=status, workers_to_cover=workers, required_balance=required)

    async def purchase_email(self) -> Gmail94Purchase:
        try:
            async with self._client_factory(self._api_key) as client:
                order = await client.create_otp_order(service=GMAIL94_SERVICE)
        except (Gmail94ConnectionError, TimeoutError) as exc:
            raise Gmail94PurchaseUncertainError(
                "purchase_uncertain",
                "Không xác định được giao dịch mua email Gmail94; cần kiểm tra thủ công trước khi thử lại.",
            ) from None
        except Exception as exc:
            raise _safe_sdk_error(exc) from None

        email = str(order.email).strip()
        order_id = str(order.order_id).strip()
        if not email or not order_id:
            raise Gmail94PurchaseUncertainError(
                "purchase_uncertain",
                "Gmail94 trả về đơn hàng thiếu dữ liệu; cần kiểm tra thủ công.",
            )
        return Gmail94Purchase(email=email, order_id=order_id, service=GMAIL94_SERVICE)

    async def wait_for_otp(
        self,
        order_id: str,
        timeout_seconds: float,
        poll_interval_seconds: float,
    ) -> OTPResult:
        try:
            async with self._client_factory(self._api_key) as client:
                return await client.wait_for_otp(
                    order_id=order_id,
                    service=GMAIL94_SERVICE,
                    timeout=timeout_seconds,
                    poll_interval=poll_interval_seconds,
                )
        except Exception as exc:
            raise _safe_sdk_error(exc) from None


class Gmail94MailProvider:
    def __init__(
        self,
        gateway: Gmail94Gateway,
        order_id: str,
        service: str = GMAIL94_SERVICE,
    ) -> None:
        self.gateway = gateway
        self.order_id = order_id
        self.service = service

    async def poll_otp(
        self,
        recipient: str,
        *,
        started_at: Any,
        timeout_seconds: float,
        poll_interval_seconds: float,
        log: Callable[[str], None] | None = None,
    ) -> str:
        del recipient, started_at
        if self.service != GMAIL94_SERVICE:
            raise Gmail94IntegrationError("service_unavailable", "Service Gmail94 không được hỗ trợ.")
        if log:
            log(f"[otp:gmail94] waiting for order {self.order_id}")
        result = await self.gateway.wait_for_otp(
            self.order_id,
            timeout_seconds,
            poll_interval_seconds,
        )
        return result.otp
