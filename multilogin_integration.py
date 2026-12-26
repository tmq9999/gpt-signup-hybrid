"""Ranh giới duy nhất giữa project và multilogin_sdk (lỗi, cấu hình, proxy)."""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, get_args
from urllib.parse import unquote, urlsplit
from urllib.request import ProxyHandler, build_opener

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
from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright
from pydantic import SecretStr


_SUPPORTED_SCHEMES = {"http": "http", "https": "https", "socks5": "socks5", "socks5h": "socks5"}
_RAW_PROXY_PARTS_MIN = 2
_RAW_PROXY_PARTS_MAX = 4
_CDP_CONNECT_ATTEMPTS = 8
_CDP_CONNECT_BACKOFF = (0.3, 0.5, 0.8, 1.0, 1.5, 2.0, 2.5)
_CDP_CONNECT_ATTEMPT_TIMEOUT = 10.0
_CDP_CONNECT_TOTAL_TIMEOUT = 30.0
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
    cloud_url: str | None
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
    cloud_url = repo.get("multilogin.cloud_url")
    if cloud_url is not None and not isinstance(cloud_url, str):
        raise MultiloginIntegrationError(
            "invalid_config", "Cài đặt multilogin.cloud_url không hợp lệ."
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
        cloud_url=cloud_url or None,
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
        if not request_proxy:
            return None
        proxy = parse_custom_proxy(request_proxy)
        if proxy.host == "brd.superproxy.io":
            return await pin_brightdata_us(proxy)
        return proxy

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


_BRIGHTDATA_HOST = "brd.superproxy.io"
_BRIGHTDATA_US_MAX_TRIES = 5


def pin_brightdata_username(username: str, *, session: str) -> str:
    """Ghim Bright Data về US + sticky session.

    Zone ISP là pool global (đo: US → US → Israel). Định dạng
    ``brd-customer-<id>-zone-<zone>-country-us-session-<id>`` cho 8/8 US
    (định dạng customer-country-zone chỉ 7/8). Session giữ nguyên IP trong
    suốt job (đo: cùng IP 3/3 lần).
    """
    head, sep, _rest = username.partition("-zone-")
    if not sep:
        raise MultiloginIntegrationError(
            "invalid_proxy", "Proxy Bright Data thiếu segment -zone-."
        )
    zone = _rest
    for marker in ("-country-", "-session-", "-state-", "-city-"):
        zone = zone.split(marker, 1)[0]
    return f"{head}-zone-{zone}-country-us-session-{session}"


def _brightdata_proxy_url(proxy: Proxy) -> str:
    return (
        f"{proxy.type}://{proxy.username}:{proxy.password}"
        f"@{proxy.host}:{proxy.port}"
    )


def _probe_proxy_country(proxy: Proxy, *, timeout: float = 20.0) -> str | None:
    """Trả countryCode qua ip-api.com đi qua proxy; None khi lỗi."""
    try:
        opener = build_opener(
            ProxyHandler({"http": _brightdata_proxy_url(proxy),
                          "https": _brightdata_proxy_url(proxy)})
        )
        with opener.open(
            "http://ip-api.com/json/?fields=countryCode,status", timeout=timeout
        ) as resp:
            data = json.loads(resp.read().decode())
        return data.get("countryCode") if data.get("status") == "success" else None
    except Exception:
        return None


async def pin_brightdata_us(proxy: Proxy) -> Proxy:
    """Thử tối đa 5 session sticky cho tới khi probe ra US."""
    last: Proxy | None = None
    for _ in range(_BRIGHTDATA_US_MAX_TRIES):
        candidate = Proxy(
            host=proxy.host,
            type=proxy.type,
            port=proxy.port,
            username=pin_brightdata_username(
                proxy.username, session=secrets.token_hex(4)
            ),
            password=proxy.password,
        )
        last = candidate
        if await asyncio.to_thread(_probe_proxy_country, candidate) == "US":
            return candidate
    return last  # type: ignore[return-value]


def build_profile_parameters(proxy: Proxy | None) -> ProfileParameters:
    """Tạo ProfileParameters; có proxy thì luôn đặt proxy_masking='custom'.

    Launcher chạy dưới Wine (VPS) không có WMI/GPU/media/fonts thật, nên mọi
    masking phụ thuộc máy phải để 'natural' (trừ geolocation='mask', lấy từ
    fingerprint donor trong vault). Mask mặc định gây LAUNCH_FAILED.
    """
    flags = Flags(
        audio_masking="natural",
        fonts_masking="natural",
        geolocation_masking="mask",
        graphics_masking="natural",
        # timezone/localization/webrtc phải "mask" để adapter điền theo IP ngoài
        # (proxy). "natural" lấy giá trị donor fingerprint ngẫu nhiên (vd Israel)
        # dù exit IP là US. Cần kèm timezone/geolocation_fill_based_on_external_ip
        # phía launcher (desktop.go buildReadyProfilePayloadForCore).
        localization_masking="mask",
        media_devices_masking="natural",
        navigator_masking="natural",
        ports_masking="natural",
        screen_masking="natural",
        timezone_masking="mask",
        webrtc_masking="mask",
        canvas_noise="natural",
        graphics_noise="natural",
        quic_mode="disabled",
        proxy_masking="custom" if proxy is not None else "disabled",
        startup_behavior="recover",
        geolocation_popup="prompt",
    )
    if proxy is None:
        return ProfileParameters(flags=flags)
    return ProfileParameters(proxy=proxy, flags=flags)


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
    kwargs: dict = {}
    if config.cloud_url:
        kwargs["cloud_url"] = config.cloud_url
    if config.launcher_url:
        kwargs["launcher_url"] = config.launcher_url
    return AsyncMultiloginClient(token, config=ClientConfig(**kwargs)) if kwargs else AsyncMultiloginClient(token)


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
    # Official cloud returns "traffic"; the local crack returns
    # "traffic_balance"/"traffic_limit" instead.
    traffic = data.get("traffic")
    if isinstance(traffic, bool) or not isinstance(traffic, (int, float)):
        traffic = data.get("traffic_balance")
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
        cloud_url=None,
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
    deadline = time.monotonic() + _CDP_CONNECT_TOTAL_TIMEOUT
    for attempt in range(_CDP_CONNECT_ATTEMPTS):
        remaining = deadline - time.monotonic()
        if attempt > 0 and remaining <= 0:
            break
        try:
            attempt_timeout = min(_CDP_CONNECT_ATTEMPT_TIMEOUT, max(1.0, remaining))
            state.browser = await asyncio.wait_for(
                state.playwright.chromium.connect_over_cdp(endpoint),
                timeout=attempt_timeout,
            )
            break
        except Exception as exc:
            last_error = exc
            if attempt + 1 < _CDP_CONNECT_ATTEMPTS:
                delay = (
                    _CDP_CONNECT_BACKOFF[min(attempt, len(_CDP_CONNECT_BACKOFF) - 1)]
                    if _CDP_CONNECT_BACKOFF
                    else 0.0
                )
                sleep_for = min(delay, max(0.0, deadline - time.monotonic()))
                if sleep_for > 0:
                    await asyncio.sleep(sleep_for)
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


async def _close_open_pages(browser: Browser) -> None:
    """Đóng các tab còn mở trước khi disconnect CDP để tránh kẹt renderer dưới Wine."""
    for ctx in list(getattr(browser, "contexts", ()) or ()):
        pages = getattr(ctx, "pages", None)
        if not pages:
            continue
        for page in list(pages):
            close_fn = getattr(page, "close", None)
            if callable(close_fn):
                try:
                    await asyncio.wait_for(close_fn(), timeout=2.0)
                except Exception:
                    pass


async def _cleanup(
    client: AsyncMultiloginClient, state: _LaunchState, log: Callable[[str], None]
) -> None:
    """Dọn theo thứ tự browser, playwright, stop profile (đúng một lần), client."""
    if state.browser is not None:
        await _warn_on_failure(
            "close open pages", lambda: _close_open_pages(state.browser), log
        )
        await _warn_on_failure("CDP disconnect", state.browser.close, log)
    if state.playwright is not None:
        await _warn_on_failure("Playwright stop", state.playwright.stop, log)
    if state.profile_id is not None:
        profile_id = state.profile_id
        await _warn_on_failure(
            "profile stop", lambda: client.launcher.stop(profile_id), log
        )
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


async def _warmup_proxy_auth(
    context: BrowserContext, log: Callable[[str], None]
) -> None:
    """Đánh thức proxy-auth của adapter.exe (đo: 2 lần goto đầu fail 407/ABORTED).

    Adapter áp proxy-auth qua extension load lazy; request thật đầu tiên
    (chatgpt.com) sẽ chết 407 nếu không warm-up. Thử tối đa 3 lần, không raise.
    """
    page = None
    try:
        page = await context.new_page()
        for attempt in range(1, 4):
            try:
                await page.goto("https://example.com", timeout=15000)
                if attempt > 1:
                    log(f"{_LOG_PREFIX} proxy-auth warm-up OK sau {attempt} lần thử.")
                return
            except Exception:
                if attempt == 3:
                    log(f"{_LOG_PREFIX} proxy-auth warm-up thất bại 3 lần (tiếp tục).")
    except Exception as exc:
        log(f"{_LOG_PREFIX} proxy-auth warm-up lỗi: {type(exc).__name__}")
    finally:
        if page is not None:
            try:
                await page.close()
            except Exception:
                pass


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
        connection = await _start_quick_profile(client, resolved)
        state.profile_id = connection.id
        context = await _connect_cdp(state, connection)
        if resolved is not None:
            await _warmup_proxy_auth(context, log)
        yield context, connection.id
    finally:
        await _shielded_cleanup(client, state, log)
