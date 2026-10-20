"""GPMLogin boundary for read-only inspection and signup browser lifecycle."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
import secrets
import sys
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from gpmlogin import (
    BrowserType,
    GPMLoginClient,
    OSType,
    ProfileCreate,
    StartProfileOptions,
)
from gpmlogin import GPMLoginAPIError, GPMLoginError

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext


_CDP_CONNECT_ATTEMPTS = 3
_CDP_CONNECT_BACKOFF = (0.2, 0.5)
_STOP_TIMEOUT_SECONDS = 8.0


class GPMLoginIntegrationError(RuntimeError):
    """Safe, UI-facing integration failure with a stable machine code."""

    def __init__(self, code: str, message: str, profile_id: str | None = None) -> None:
        self.code = code
        self.profile_id = profile_id
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class GPMGroupInfo:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class GPMConnectionStatus:
    port: int
    sender: str | None
    groups: tuple[GPMGroupInfo, ...]


def _to_gpmlogin_raw_proxy(proxy: str | None) -> str | None:
    """Convert the app's proxy URL into GPMLogin's host:port:user:pass form."""
    if not proxy:
        return None
    if "://" not in proxy:
        return proxy

    parsed = urlsplit(proxy)
    if not parsed.hostname or parsed.port is None:
        raise GPMLoginIntegrationError(
            "invalid_proxy",
            "Proxy không đúng định dạng host:port:user:pass.",
        )

    raw_proxy = f"{parsed.hostname}:{parsed.port}"
    if parsed.username is not None:
        username = unquote(parsed.username)
        if (
            parsed.hostname.casefold() == "brd.superproxy.io"
            and "-session-" not in username
        ):
            username += f"-session-{secrets.token_hex(6)}"
        raw_proxy += f":{username}:{unquote(parsed.password or '')}"
    return raw_proxy


async def inspect_gpmlogin(
    port: int,
    group_id: str | None = None,
) -> GPMConnectionStatus:
    """Check the local service and return its groups without mutating profiles."""
    try:
        async with GPMLoginClient(port=port) as client:
            groups = [
                GPMGroupInfo(id=str(group.id), name=str(group.name))
                async for group in client.groups.iter_all()
            ]
            groups.sort(key=lambda item: (item.name.casefold(), item.id))
            if group_id is not None and all(group.id != group_id for group in groups):
                raise GPMLoginIntegrationError(
                    "group_not_found",
                    "Nhóm GPMLogin đã chọn không còn tồn tại.",
                )
            return GPMConnectionStatus(
                port=port,
                sender=getattr(client, "sender", None),
                groups=tuple(groups),
            )
    except GPMLoginIntegrationError:
        raise
    except (GPMLoginError, OSError, TimeoutError) as exc:
        raise GPMLoginIntegrationError(
            "connection_failed",
            "Không thể kết nối GPMLogin Local API.",
        ) from exc


async def _stop_profile(
    client: GPMLoginClient,
    profile_id: str,
    log: Callable[[str], None],
) -> None:
    cleanup_task = asyncio.create_task(
        asyncio.wait_for(client.profiles.stop(profile_id), timeout=_STOP_TIMEOUT_SECONDS)
    )
    try:
        await asyncio.shield(cleanup_task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(cleanup_task)
        except Exception as exc:
            log(f"[GPMLogin] Warning: could not stop profile {profile_id}: {type(exc).__name__}")
        raise
    except Exception as exc:
        log(f"[GPMLogin] Warning: could not stop profile {profile_id}: {type(exc).__name__}")


@asynccontextmanager
async def open_gpmlogin_signup_context(
    *,
    port: int,
    group_id: str,
    email: str,
    proxy: str | None,
    headless: bool,
    viewport: tuple[int, int],
    log: Callable[[str], None],
) -> AsyncIterator[tuple["BrowserContext", str]]:
    """Create/start/connect one retained profile and always stop its browser."""
    profile_id: str | None = None
    connect_manager = None
    connect_entered = False
    try:
        async with GPMLoginClient(port=port) as client:
            try:
                profile = await client.profiles.create(
                    ProfileCreate(
                        name=email,
                        group_id=group_id,
                        raw_proxy=_to_gpmlogin_raw_proxy(proxy),
                        browser_type=BrowserType.CHROME,
                        os_type=OSType.WINDOWS,
                        note="Created by GSH signup",
                    )
                )
                profile_id = str(profile.id)
            except GPMLoginError as exc:
                raise GPMLoginIntegrationError(
                    "profile_create_failed",
                    "GPMLogin không thể tạo profile cho job.",
                ) from exc

            try:
                try:
                    try:
                        start_result = await client.profiles.start(
                            profile_id,
                            StartProfileOptions(
                                window_size=f"{viewport[0]},{viewport[1]}",
                                addition_args="--headless=new" if headless else None,
                            ),
                        )
                    except GPMLoginAPIError as exc:
                        if "Object reference not set" not in str(exc):
                            raise
                        log(
                            "[GPMLogin] API beta rejected start options; "
                            "retrying with profile defaults"
                        )
                        start_result = await client.profiles.start(profile_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    raise GPMLoginIntegrationError(
                        "profile_start_failed",
                        "GPMLogin không thể khởi động profile.",
                        profile_id,
                    ) from exc

                browser = None
                last_connect_error: Exception | None = None
                for attempt in range(_CDP_CONNECT_ATTEMPTS):
                    candidate = client.playwright.connect(start_result)
                    try:
                        browser = await candidate.__aenter__()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        last_connect_error = exc
                        if attempt + 1 < _CDP_CONNECT_ATTEMPTS:
                            await asyncio.sleep(_CDP_CONNECT_BACKOFF[attempt])
                            continue
                        break
                    connect_manager = candidate
                    connect_entered = True
                    break

                if browser is None:
                    raise GPMLoginIntegrationError(
                        "cdp_connect_failed",
                        "Không thể kết nối Playwright vào profile GPMLogin.",
                        profile_id,
                    ) from last_connect_error
                if not browser.contexts:
                    raise GPMLoginIntegrationError(
                        "cdp_context_missing",
                        "Profile GPMLogin không có browser context.",
                        profile_id,
                    )

                try:
                    yield browser.contexts[0], profile_id
                except BaseException:
                    if connect_entered:
                        try:
                            await connect_manager.__aexit__(*sys.exc_info())
                        except Exception as exc:
                            log(f"[GPMLogin] Warning: CDP disconnect failed: {type(exc).__name__}")
                        connect_entered = False
                    raise
                else:
                    if connect_entered:
                        try:
                            await connect_manager.__aexit__(None, None, None)
                        except Exception as exc:
                            log(f"[GPMLogin] Warning: CDP disconnect failed: {type(exc).__name__}")
                        connect_entered = False
            finally:
                if connect_entered and connect_manager is not None:
                    try:
                        await connect_manager.__aexit__(None, None, None)
                    except Exception as exc:
                        log(f"[GPMLogin] Warning: CDP disconnect failed: {type(exc).__name__}")
                    connect_entered = False
                if profile_id is not None:
                    await _stop_profile(client, profile_id, log)
                    profile_id = None
    except asyncio.CancelledError:
        raise
    except GPMLoginIntegrationError:
        raise
    except (GPMLoginError, OSError, TimeoutError) as exc:
        raise GPMLoginIntegrationError(
            "connection_failed",
            "Không thể kết nối GPMLogin Local API.",
            profile_id,
        ) from exc
