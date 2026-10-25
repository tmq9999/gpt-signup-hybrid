"""Ranh giới duy nhất giữa project và multilogin_sdk (lỗi, cấu hình, proxy)."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, get_args
from urllib.parse import unquote, urlsplit

from multilogin_sdk.client import AsyncMultiloginClient
from multilogin_sdk.config import ClientConfig
from multilogin_sdk.errors import (
    ApiError,
    HttpError,
    LauncherUnavailable,
    MultiloginError,
    TransportError,
)
from multilogin_sdk.models.auth import ExpirationPeriod
from multilogin_sdk.models.launcher import BrowserConnection, QuickProfileV3Request
from multilogin_sdk.models.profiles import Flags, ProfileParameters, Proxy
from multilogin_sdk.models.proxies import ProxyGenerateRequest
from auth_proxy_forwarder import AuthProxyForwarder
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright
from pydantic import SecretStr


_SUPPORTED_SCHEMES = {"http": "http", "https": "https", "socks5": "socks5", "socks5h": "socks5"}
_RAW_PROXY_PARTS_MIN = 2
_RAW_PROXY_PARTS_MAX = 4
_CDP_CONNECT_ATTEMPTS = 3
_CDP_CONNECT_BACKOFF = (0.2, 0.5)
_LOG_PREFIX = "[Multilogin]"


class MultiloginIntegrationError(RuntimeError):
    """Lỗi tích hợp an toàn để hiển thị, kèm mã máy đọc được."""

    def __init__(self, code: str, message: str, profile_id: str | None = None) -> None:
        self.code = code
        self.profile_id = profile_id
        super().__init__(message)


class ProxyMode(StrEnum):
    CUSTOM = "custom"
    MULTILOGIN_RESIDENTIAL = "multilogin_residential"
    MULTILOGIN_ISP = "multilogin_isp"


@dataclass(frozen=True)
class MultiloginConfig:
    """Cấu hình đã validate từ Settings Store; repr không bao giờ lộ token."""

    token: SecretStr
    launcher_url: str | None
    proxy_mode: ProxyMode
    country: str
    protocol: str
    session_type: str
    isp_proxy_id: str | None

    def __repr__(self) -> str:
        return (
            f"MultiloginConfig(token=[REDACTED], launcher_url={self.launcher_url!r}, "
            f"proxy_mode={self.proxy_mode.value!r}, country={self.country!r}, "
            f"protocol={self.protocol!r}, session_type={self.session_type!r}, "
            f"isp_proxy_id={self.isp_proxy_id!r})"
        )

    __str__ = __repr__


_DEFAULT_COUNTRY = "us"
_DEFAULT_PROTOCOL = "socks5"
_DEFAULT_SESSION = "sticky"


def _setting_str(repo, key: str, default: str) -> str:
    value = repo.get(key)
    if value is None:
        return default
    if not isinstance(value, str) or not value:
        raise MultiloginIntegrationError(
            "invalid_config", f"Cài đặt {key} không hợp lệ."
        )
    return value


def load_multilogin_config(repo) -> MultiloginConfig:
    """Dựng MultiloginConfig từ Settings Store (nguồn duy nhất, token không đọc từ env).

    Key chưa đặt dùng mặc định: proxy_mode=custom, country=us, protocol=socks5,
    session=sticky. Chưa có token -> token_missing.
    """
    token = repo.get("multilogin.token")
    if not isinstance(token, str) or not token.strip():
        raise MultiloginIntegrationError(
            "token_missing", "Chưa cấu hình token Multilogin."
        )
    launcher_url = repo.get("multilogin.launcher_url")
    if launcher_url is not None and not isinstance(launcher_url, str):
        raise MultiloginIntegrationError(
            "invalid_config", "Cài đặt multilogin.launcher_url không hợp lệ."
        )
    try:
        mode = ProxyMode(_setting_str(repo, "multilogin.proxy_mode", ProxyMode.CUSTOM.value))
    except ValueError:
        raise MultiloginIntegrationError(
            "invalid_config", "Cài đặt multilogin.proxy_mode không hợp lệ."
        ) from None
    isp_proxy_id = repo.get("multilogin.isp_proxy_id")
    if isp_proxy_id is not None and not isinstance(isp_proxy_id, str):
        raise MultiloginIntegrationError(
            "invalid_config", "Cài đặt multilogin.isp_proxy_id không hợp lệ."
        )
    return MultiloginConfig(
        token=SecretStr(token.strip()),
        launcher_url=launcher_url or None,
        proxy_mode=mode,
        country=_setting_str(repo, "multilogin.proxy_country", _DEFAULT_COUNTRY),
        protocol=_setting_str(repo, "multilogin.proxy_protocol", _DEFAULT_PROTOCOL),
        session_type=_setting_str(repo, "multilogin.proxy_session", _DEFAULT_SESSION),
        isp_proxy_id=isp_proxy_id or None,
    )


@dataclass(frozen=True)
class IspProxyInfo:
    id: str
    label: str | None = None


@dataclass(frozen=True)
class MultiloginStatus:
    launcher_version: str | None
    traffic_bytes: int | None
    isp_proxies: tuple[IspProxyInfo, ...]


def _invalid_proxy() -> MultiloginIntegrationError:
    return MultiloginIntegrationError(
        "invalid_proxy",
        "Proxy không đúng định dạng (scheme://[user:pass@]host:port hoặc host:port:user:pass).",
    )


def parse_custom_proxy(proxy: str, *, default_type: str = "http") -> Proxy:
    """Phân tích proxy URL hoặc host:port[:user:pass] thành Proxy của SDK.

    default_type áp dụng cho dạng không có scheme (host:port:user:pass).
    """
    text = (proxy or "").strip()
    if not text:
        raise _invalid_proxy()

    if "://" in text:
        parts = urlsplit(text)
        proxy_type = _SUPPORTED_SCHEMES.get(parts.scheme.lower())
        if proxy_type is None:
            raise _invalid_proxy()
        try:
            port = parts.port
        except ValueError:
            raise _invalid_proxy() from None
        if not parts.hostname or port is None:
            raise _invalid_proxy()
        host = parts.hostname
        username = unquote(parts.username) if parts.username is not None else ""
        password = unquote(parts.password) if parts.password is not None else ""
    else:
        proxy_type = default_type
        fields = text.split(":", _RAW_PROXY_PARTS_MAX - 1)
        if len(fields) not in (_RAW_PROXY_PARTS_MIN, _RAW_PROXY_PARTS_MAX):
            raise _invalid_proxy()
        host, port_text = fields[0], fields[1]
        if not host or not port_text.isdigit():
            raise _invalid_proxy()
        port = int(port_text)
        username, password = (fields[2], fields[3]) if len(fields) == 4 else ("", "")

    if not 1 <= port <= 65535:
        raise _invalid_proxy()
    return Proxy(
        host=host, type=proxy_type, port=port, username=username, password=password
    )


def map_sdk_error(
    exc: MultiloginError, *, stage: Literal["start", "generate", "inspect", "mint"]
) -> MultiloginIntegrationError:
    """Ánh xạ lỗi SDK sang mã ổn định; không đưa token/body/proxy vào thông điệp."""
    if isinstance(exc, LauncherUnavailable):
        return MultiloginIntegrationError(
            "launcher_unavailable", "Không kết nối được Multilogin launcher."
        )
    if isinstance(exc, TransportError):
        return MultiloginIntegrationError(
            "connection_failed", "Không kết nối được tới dịch vụ Multilogin."
        )
    if isinstance(exc, (HttpError, ApiError)):
        status = exc.status_code
        if status in (401, 403) and stage == "mint":
            return MultiloginIntegrationError(
                "unauthorized",
                "Token tạm không hợp lệ hoặc đã hết hạn (chỉ sống khoảng 30–60 phút); "
                "hãy copy lại API token từ Multilogin → Info.",
            )
        if status in (401, 403):
            return MultiloginIntegrationError(
                "unauthorized", "Token Multilogin không hợp lệ hoặc đã hết hạn."
            )
        if status == 409:
            return MultiloginIntegrationError(
                "proxy_in_use", "Proxy Multilogin đang được gán cho profile khác."
            )
    if stage == "mint":
        return MultiloginIntegrationError(
            "mint_failed", "Multilogin không tạo được automation token."
        )
    if stage == "generate":
        return MultiloginIntegrationError(
            "proxy_generate_failed", "Multilogin không tạo được proxy."
        )
    if stage == "inspect":
        return MultiloginIntegrationError(
            "inspect_failed", "Không đọc được dữ liệu từ Multilogin."
        )
    detail = ", ".join(
        part
        for part in (
            type(exc).__name__,
            f"HTTP {exc.status_code}" if exc.status_code is not None else "",
            f"code={exc.api_error_code}" if exc.api_error_code else "",
            f"op={exc.operation}" if exc.operation else "",
        )
        if part
    )
    return MultiloginIntegrationError(
        "profile_start_failed", f"Không khởi động được profile Multilogin ({detail})."
    )


async def resolve_proxy(
    client, config: MultiloginConfig, request_proxy: str | None
) -> Proxy | None:
    """Xác định Proxy theo proxy_mode; caller chịu trách nhiệm log."""
    if config.proxy_mode is ProxyMode.CUSTOM:
        return parse_custom_proxy(request_proxy) if request_proxy else None

    if config.proxy_mode is ProxyMode.MULTILOGIN_ISP:
        if not config.isp_proxy_id:
            raise MultiloginIntegrationError(
                "proxy_not_found", "Chưa chọn ISP proxy của Multilogin."
            )
        return Proxy(host="", isp_ip_id=config.isp_proxy_id)

    request = ProxyGenerateRequest(
        country=config.country,
        protocol=config.protocol,
        session_type=config.session_type,
        count=1,
    )
    try:
        response = await client.proxies.generate(request)
    except MultiloginError as exc:
        raise map_sdk_error(exc, stage="generate") from None
    urls = response.data.connection_urls
    if not urls:
        raise MultiloginIntegrationError(
            "proxy_generate_failed", "Multilogin không trả về proxy nào."
        )
    return parse_custom_proxy(str(urls[0]), default_type=config.protocol)


def build_profile_parameters(proxy: Proxy | None) -> ProfileParameters:
    """Tạo ProfileParameters; có proxy thì luôn đặt proxy_masking='custom'."""
    if proxy is None:
        return ProfileParameters()
    return ProfileParameters(proxy=proxy, flags=Flags(proxy_masking="custom"))


# --------------------------------------------------------------------------
# Trạng thái, preflight (chỉ đọc; không bao giờ gọi Generate Proxy)
# --------------------------------------------------------------------------


def _build_client(config: MultiloginConfig) -> AsyncMultiloginClient:
    """Tạo client SDK; TLS verify giữ mặc định của SDK."""
    token = config.token.get_secret_value()
    if not token:
        raise MultiloginIntegrationError(
            "token_missing", "Chưa cấu hình token Multilogin."
        )
    if config.launcher_url:
        return AsyncMultiloginClient(
            token, config=ClientConfig(launcher_url=config.launcher_url)
        )
    return AsyncMultiloginClient(token)


async def _fetch_launcher_version(client: AsyncMultiloginClient) -> str | None:
    try:
        data = (await client.launcher.version()).data
    except MultiloginError as exc:
        raise map_sdk_error(exc, stage="inspect") from None
    version = data.get("version")
    return str(version) if version is not None else None


async def _fetch_traffic_bytes(client: AsyncMultiloginClient) -> int:
    try:
        data = (await client.proxies.user()).data
    except MultiloginError as exc:
        raise map_sdk_error(exc, stage="inspect") from None
    traffic = data.get("traffic")
    if isinstance(traffic, bool) or not isinstance(traffic, (int, float)):
        raise MultiloginIntegrationError(
            "inspect_failed", "Multilogin trả về dung lượng traffic không hợp lệ."
        )
    return int(traffic)


def _isp_label(item: dict[str, object]) -> str | None:
    parts = [str(item[key]) for key in ("status", "assignment_state") if item.get(key)]
    return " / ".join(parts) or None


async def _fetch_isp_proxies(
    client: AsyncMultiloginClient,
) -> tuple[IspProxyInfo, ...]:
    try:
        items = (await client.proxies.isp_proxies()).data
    except MultiloginError as exc:
        raise map_sdk_error(exc, stage="inspect") from None
    return tuple(
        IspProxyInfo(id=str(item["ip_id"]), label=_isp_label(item))
        for item in items
        if item.get("ip_id")
    )


async def inspect_multilogin(config: MultiloginConfig) -> MultiloginStatus:
    """Đọc launcher version, traffic còn lại và danh sách ISP proxy (chỉ đọc)."""
    async with _build_client(config) as client:
        return MultiloginStatus(
            launcher_version=await _fetch_launcher_version(client),
            traffic_bytes=await _fetch_traffic_bytes(client),
            isp_proxies=await _fetch_isp_proxies(client),
        )


AUTOMATION_TOKEN_EXPIRIES: tuple[str, ...] = get_args(ExpirationPeriod)
_MINT_TOKEN_MAX_LEN = 4096


async def mint_automation_token(
    api_token: str, expiry: str, *, launcher_url: str | None = None
) -> str:
    """Đổi token tạm (Multilogin → Info → API token) thành automation token.

    Có tác dụng phụ: tạo token mới trên tài khoản Multilogin. Trả về token (chỉ để lưu).
    """
    if expiry not in AUTOMATION_TOKEN_EXPIRIES:
        raise MultiloginIntegrationError(
            "invalid_config", "Thời hạn automation token không hợp lệ."
        )
    temp_token = (api_token or "").strip()
    if not temp_token:
        raise MultiloginIntegrationError(
            "token_missing", "Chưa nhập token tạm của Multilogin."
        )
    if len(temp_token) > _MINT_TOKEN_MAX_LEN:
        raise MultiloginIntegrationError(
            "invalid_config", "Token tạm của Multilogin quá dài."
        )
    config = MultiloginConfig(
        token=SecretStr(temp_token),
        launcher_url=launcher_url,
        proxy_mode=ProxyMode.CUSTOM,
        country=_DEFAULT_COUNTRY,
        protocol=_DEFAULT_PROTOCOL,
        session_type=_DEFAULT_SESSION,
        isp_proxy_id=None,
    )
    async with _build_client(config) as client:
        try:
            response = await client.auth.automation_token(expiry)
        except MultiloginError as exc:
            raise map_sdk_error(exc, stage="mint") from None
    minted = response.data.token.get_secret_value().strip()
    if not minted:
        raise MultiloginIntegrationError(
            "mint_failed", "Multilogin không trả về automation token."
        )
    return minted


def _check_isp_proxy(
    config: MultiloginConfig, raw_items: tuple[dict[str, object], ...]
) -> None:
    item = next(
        (i for i in raw_items if str(i.get("ip_id")) == config.isp_proxy_id), None
    )
    if item is None:
        raise MultiloginIntegrationError(
            "proxy_not_found", "ISP proxy đã chọn không tồn tại trong workspace."
        )
    if item.get("status") != "active":
        raise MultiloginIntegrationError(
            "proxy_expired", "ISP proxy đã chọn đã hết hạn."
        )
    if item.get("assignment_state") != "available":
        raise MultiloginIntegrationError(
            "proxy_in_use", "ISP proxy đã chọn đang được gán cho profile khác."
        )


async def preflight(config: MultiloginConfig, *, request_proxy: str | None) -> None:
    """Kiểm tra trước khi queue job (Req 7); fail-fast, không gọi Generate Proxy."""
    client = _build_client(config)
    async with client:
        await _fetch_launcher_version(client)
        traffic = await _fetch_traffic_bytes(client)  # 401/403 -> unauthorized
        if config.proxy_mode is ProxyMode.CUSTOM:
            if request_proxy:
                parse_custom_proxy(request_proxy)
        elif config.proxy_mode is ProxyMode.MULTILOGIN_RESIDENTIAL:
            if traffic <= 0:
                raise MultiloginIntegrationError(
                    "proxy_traffic_exhausted", "Multilogin đã hết traffic residential."
                )
        else:
            if not config.isp_proxy_id:
                raise MultiloginIntegrationError(
                    "proxy_not_found", "Chưa chọn ISP proxy của Multilogin."
                )
            try:
                raw_items = (await client.proxies.isp_proxies()).data
            except MultiloginError as exc:
                raise map_sdk_error(exc, stage="inspect") from None
            _check_isp_proxy(config, tuple(raw_items))


# --------------------------------------------------------------------------
# Vòng đời Quick Profile
# --------------------------------------------------------------------------


class _LaunchState:
    """Tài nguyên cần dọn trong finally."""

    def __init__(self) -> None:
        self.profile_id: str | None = None
        self.playwright: Playwright | None = None
        self.browser: Browser | None = None
        self.forwarder: AuthProxyForwarder | None = None


async def _start_quick_profile(
    client: AsyncMultiloginClient, proxy: Proxy | None
) -> BrowserConnection:
    """Gọi quick đúng một lần, không retry (Req 8.2)."""
    request = QuickProfileV3Request(
        browser_type="mimic",
        os_type="windows",
        automation="playwright",
        is_headless=True,
        parameters=build_profile_parameters(proxy),
    )
    try:
        return (await client.launcher.quick(request)).data
    except MultiloginError as exc:
        raise map_sdk_error(exc, stage="start") from None


async def _connect_cdp(
    state: _LaunchState, connection: BrowserConnection
) -> BrowserContext:
    endpoint = f"http://127.0.0.1:{connection.port}"
    state.playwright = await async_playwright().start()
    last_error: Exception | None = None
    for attempt in range(_CDP_CONNECT_ATTEMPTS):
        try:
            state.browser = await state.playwright.chromium.connect_over_cdp(endpoint)
            break
        except Exception as exc:
            last_error = exc
            if attempt + 1 < _CDP_CONNECT_ATTEMPTS:
                await asyncio.sleep(_CDP_CONNECT_BACKOFF[attempt])
    if state.browser is None:
        raise MultiloginIntegrationError(
            "cdp_connect_failed",
            "Không thể kết nối Playwright vào profile Multilogin.",
            connection.id,
        ) from last_error
    if not state.browser.contexts:
        raise MultiloginIntegrationError(
            "cdp_context_missing",
            "Profile Multilogin không có browser context.",
            connection.id,
        )
    return state.browser.contexts[0]


async def _warn_on_failure(
    step: str, action: Callable[[], Awaitable[object]], log: Callable[[str], None]
) -> None:
    try:
        await action()
    except Exception as exc:
        log(f"{_LOG_PREFIX} Warning: {step} failed: {type(exc).__name__}")


async def _cleanup(
    client: AsyncMultiloginClient, state: _LaunchState, log: Callable[[str], None]
) -> None:
    """Dọn theo thứ tự browser, playwright, stop profile (đúng một lần), client."""
    if state.browser is not None:
        await _warn_on_failure("CDP disconnect", state.browser.close, log)
    if state.playwright is not None:
        await _warn_on_failure("Playwright stop", state.playwright.stop, log)
    if state.profile_id is not None:
        profile_id = state.profile_id
        await _warn_on_failure(
            "profile stop", lambda: client.launcher.stop(profile_id), log
        )
    if state.forwarder is not None:
        await _warn_on_failure("proxy forwarder stop", state.forwarder.stop, log)
    await _warn_on_failure("client close", client.aclose, log)


async def _shielded_cleanup(
    client: AsyncMultiloginClient, state: _LaunchState, log: Callable[[str], None]
) -> None:
    """Chạy cleanup đến hết kể cả khi task bị hủy (kể cả hủy lần hai)."""
    task = asyncio.ensure_future(_cleanup(client, state, log))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def _log_proxy_mode(
    config: MultiloginConfig, proxy: Proxy | None, log: Callable[[str], None]
) -> None:
    if proxy is None:
        log(f"{_LOG_PREFIX} proxy_mode=custom nhưng không có proxy: chạy không proxy.")
    else:
        log(f"{_LOG_PREFIX} proxy_mode={config.proxy_mode.value}")


@asynccontextmanager
async def open_multilogin_signup_context(
    *,
    config: MultiloginConfig,
    proxy: str | None,
    viewport: tuple[int, int],
    log: Callable[[str], None],
) -> AsyncIterator[tuple[BrowserContext, str]]:
    """Mở Quick Profile, kết nối Playwright qua CDP, yield (context, profile_id).

    viewport do fingerprint Mimic quyết định nên không được áp dụng ở đây.
    Quick Profile luôn chạy ẩn (is_headless=True), không phụ thuộc request.headless.
    """
    client = _build_client(config)
    state = _LaunchState()
    try:
        log(f"{_LOG_PREFIX} quick profile headless=True")
        resolved = await resolve_proxy(client, config, proxy)
        _log_proxy_mode(config, resolved, log)
        if resolved is not None and resolved.type == "http" and (resolved.username or resolved.password):
            # Mimic + Playwright CDP làm hỏng xác thực 407 của HTTP proxy -> trỏ trình duyệt vào
            # forwarder cục bộ không auth, forwarder tự thêm Proxy-Authorization.
            state.forwarder = AuthProxyForwarder(
                host=resolved.host,
                port=resolved.port,
                username=resolved.username,
                password=resolved.password,
            )
            local_port = await state.forwarder.start()
            resolved = Proxy(host="127.0.0.1", type="http", port=local_port)
            log(f"{_LOG_PREFIX} HTTP proxy có auth: dùng forwarder cục bộ 127.0.0.1:{local_port}")
        connection = await _start_quick_profile(client, resolved)
        state.profile_id = connection.id
        context = await _connect_cdp(state, connection)
        yield context, connection.id
    finally:
        await _shielded_cleanup(client, state, log)
