"""KiotProxy API Key Pool & Dynamic IP Rotator (`https://api.kiotproxy.com`).

Implements the official KiotProxy OpenAPI v3 specification (`/v3/api-docs/public`):
- `GET https://api.kiotproxy.com/api/v1/proxies/new?key=<KEY>[&region=bac|trung|nam][&authMode=ip|password]`
- `GET https://api.kiotproxy.com/api/v1/proxies/current?key=<KEY>[&authMode=ip|password]`
- `GET https://api.kiotproxy.com/api/v1/proxies/out?key=<KEY>`

Integration architecture:
1. Settings Store keys (`kiotproxy.*`):
   - `kiotproxy.enabled` (bool)
   - `kiotproxy.keys` (list[str])
   - `kiotproxy.region` ("" | "random" | "bac" | "trung" | "nam")
   - `kiotproxy.protocol` ("http" | "socks5")
   - `kiotproxy.auth_mode` ("ip" | "password")
   - `kiotproxy.rotation_policy` ("new_then_current" | "current_then_new")
2. Virtual proxy line representation: `kiotproxy://<KEY>` (or `kiot:<KEY>`).
   - Syncs active KiotProxy keys into `ProxyPool` so all 5 tabs (`Reg`, `Get Session`,
     `CPA Auth`, `UPI QR`, `Get Link`) + `AutoReg` automatically lease and rotate across
     the KiotProxy API keys.
   - `materialize_proxy("kiotproxy://<KEY>")` and `_resolve_job_proxy` dynamically resolve
     each key into a concrete `http://...` or `socks5://...` proxy URL via KiotProxy API,
     with automatic `/new` -> `/current` fallback when a key is within its `ttc` cooldown.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote

import httpx

_log = logging.getLogger(__name__)

KIOTPROXY_API_BASE = "https://api.kiotproxy.com"
KIOTPROXY_NEW_ENDPOINT = f"{KIOTPROXY_API_BASE}/api/v1/proxies/new"
KIOTPROXY_CURRENT_ENDPOINT = f"{KIOTPROXY_API_BASE}/api/v1/proxies/current"
KIOTPROXY_OUT_ENDPOINT = f"{KIOTPROXY_API_BASE}/api/v1/proxies/out"

KIOTPROXY_SCHEME_PREFIX = "kiotproxy://"
VALID_KIOT_REGIONS: tuple[str, ...] = ("", "random", "bac", "trung", "nam")
VALID_KIOT_PROTOCOLS: tuple[str, ...] = ("http", "socks5")
VALID_KIOT_AUTH_MODES: tuple[str, ...] = ("ip", "password")
VALID_KIOT_POLICIES: tuple[str, ...] = ("new_then_current", "current_then_new")


class KiotProxyError(RuntimeError):
    """Base error for KiotProxy API failures."""


class KiotProxyKeyDeadError(KiotProxyError):
    """Raised when a KiotProxy API key does not exist, is expired, or is permanently disabled."""


def is_kiotproxy_line(line: str | None) -> bool:
    """Return True if a proxy pool line represents a KiotProxy API key (`kiotproxy://<KEY>` or `kiot:<KEY>`)."""
    if not line or not isinstance(line, str):
        return False
    low = line.strip().lower()
    return low.startswith("kiotproxy://") or low.startswith("kiot:")


def extract_kiotproxy_key(line: str | None) -> str:
    """Extract raw KiotProxy API key from `kiotproxy://<KEY>`, `kiot:<KEY>`, or raw key string."""
    s = (line or "").strip()
    low = s.lower()
    if low.startswith("kiotproxy://"):
        s = s[len("kiotproxy://"):].strip()
    elif low.startswith("kiot:"):
        s = s[len("kiot:"):].strip()
    return s.strip("/")


def to_kiotproxy_line(key: str) -> str:
    """Format a raw KiotProxy API key as a virtual pool line `kiotproxy://<KEY>`."""
    cleaned = extract_kiotproxy_key(key)
    if not cleaned:
        raise ValueError("empty KiotProxy API key")
    return f"{KIOTPROXY_SCHEME_PREFIX}{cleaned}"


def mask_kiotproxy_key(key_or_line: str | None) -> str:
    """Mask a KiotProxy API key for safe display in logs and UI."""
    key = extract_kiotproxy_key(key_or_line)
    if not key:
        return "kiotproxy://***"
    if len(key) >= 10:
        return f"{key[:4]}...{key[-4:]}"
    if len(key) >= 5:
        return f"{key[:2]}...{key[-2:]}"
    return "***"


def normalize_kiotproxy_keys(raw_keys: list[str] | str | None) -> list[str]:
    """Normalize, strip prefixes, validate, and deduplicate KiotProxy API keys preserving order."""
    if not raw_keys:
        return []
    if isinstance(raw_keys, str):
        items = re.split(r"[\r\n,;]+", raw_keys)
    elif isinstance(raw_keys, list):
        items = []
        for entry in raw_keys:
            if isinstance(entry, str):
                items.extend(re.split(r"[\r\n,;]+", entry))
    else:
        return []

    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = extract_kiotproxy_key(item)
        if not key or re.search(r"\s", key):
            continue
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _is_fatal_kiot_key_error(code: int | None, error_tag: str, message: str) -> bool:
    """Detect whether KiotProxy response indicates the API key itself is invalid/expired."""
    if code == 40400006:
        return True
    err_up = (error_tag or "").upper()
    msg_low = (message or "").lower()
    if any(k in err_up for k in ("KEY_NOT_FOUND", "KEY_EXPIRED", "KEY_INACTIVE", "KEY_DELETED", "KEY_LOCKED")):
        return True
    if any(
        k in msg_low
        for k in (
            "không tìm thấy key",
            "key không tồn tại",
            "key đã hết hạn",
            "hết hạn sử dụng",
            "key expired",
            "key not found",
            "key bị khóa",
        )
    ):
        return True
    return False


def _build_proxy_url_from_kiot_data(data: dict[str, Any], protocol: str = "http") -> tuple[str, str]:
    """Convert KiotProxy `ProxyPublicResponse` (`data`) into `(concrete_proxy_url, raw_proxy_str)`.

    Supports both `authMode=ip` (`host:port`) and `authMode=password` (`host:port:user:pass`
    or separate `proxyUser`/`proxyPass` fields), and both `http` and `socks5` protocols.
    """
    proto = "socks5" if (protocol or "").lower() == "socks5" else "http"
    if proto == "socks5":
        raw = str(data.get("socks5") or data.get("socks5StaticProxy") or "").strip()
        if not raw and data.get("host") and data.get("socks5Port"):
            raw = f"{data['host']}:{data['socks5Port']}"
        if not raw:
            raw = str(data.get("http") or data.get("httpStaticProxy") or "").strip()
    else:
        raw = str(data.get("http") or data.get("httpStaticProxy") or "").strip()
        if not raw and data.get("host") and data.get("httpPort"):
            raw = f"{data['host']}:{data['httpPort']}"
        if not raw:
            raw = str(data.get("socks5") or data.get("socks5StaticProxy") or "").strip()

    if not raw:
        raise KiotProxyError("KiotProxy response không chứa trường `http`/`socks5` hoặc `host:port`")

    # Strip existing scheme if present
    if "://" in raw:
        _, _, raw = raw.partition("://")

    p_user = str(data.get("proxyUser") or "").strip()
    p_pass = str(data.get("proxyPass") or "").strip()

    if "@" in raw:
        # user:pass@host:port
        return f"{proto}://{raw}", raw

    parts = raw.split(":", 3)
    if len(parts) == 2:
        host, port = parts[0].strip(), parts[1].strip()
        if p_user and p_pass:
            raw_with_auth = f"{host}:{port}:{p_user}:{p_pass}"
            url = f"{proto}://{quote(p_user, safe='')}:{quote(p_pass, safe='')}@{host}:{port}"
            return url, raw_with_auth
        return f"{proto}://{host}:{port}", f"{host}:{port}"
    if len(parts) == 3:
        host, port, user = parts[0].strip(), parts[1].strip(), parts[2].strip()
        return f"{proto}://{quote(user, safe='')}@{host}:{port}", raw
    if len(parts) == 4:
        host, port, user, pwd = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
        return f"{proto}://{quote(user, safe='')}:{quote(pwd, safe='')}@{host}:{port}", raw

    raise KiotProxyError(f"Định dạng proxy từ KiotProxy không hợp lệ: {raw!r}")


@dataclass
class KiotKeyState:
    key: str
    proxy_url: str | None = None
    raw_proxy: str | None = None
    real_ip: str | None = None
    location: str | None = None
    region: str | None = None
    ttc: int = 0
    ttl: int = 0
    next_request_at: str | None = None
    expiration_at: str | None = None
    next_rotate_mono: float = 0.0
    expires_mono: float = 0.0
    status: str = "idle"  # idle | live | dead | error
    last_action: str | None = None  # new | current
    last_error: str | None = None
    updated_at: float = 0.0

    def remaining_ttc(self) -> int:
        if self.next_rotate_mono <= 0:
            return 0
        rem = int(round(self.next_rotate_mono - time.monotonic()))
        return max(0, rem)

    def remaining_ttl(self) -> int:
        if self.expires_mono <= 0:
            return 0
        rem = int(round(self.expires_mono - time.monotonic()))
        return max(0, rem)

    def to_dict(self) -> dict[str, Any]:
        from .proxy_format import mask_proxy

        return {
            "key": self.key,
            "masked_key": mask_kiotproxy_key(self.key),
            "status": self.status,
            "proxy_url": self.proxy_url,
            "masked_proxy": mask_proxy(self.proxy_url) if self.proxy_url else None,
            "raw_proxy": self.raw_proxy,
            "real_ip": self.real_ip,
            "location": self.location,
            "region": self.region,
            "ttc": self.remaining_ttc() if self.status == "live" else self.ttc,
            "ttl": self.remaining_ttl() if self.status == "live" else self.ttl,
            "next_request_at": self.next_request_at,
            "expiration_at": self.expiration_at,
            "last_action": self.last_action,
            "last_error": self.last_error,
            "updated_at": self.updated_at,
        }


class KiotProxyRotator:
    """Manages a list of KiotProxy API keys and rotates IPs across keys via `api.kiotproxy.com`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled: bool = False
        self._keys: list[str] = []
        self._region: str = ""
        self._protocol: str = "http"
        self._auth_mode: str = "ip"
        self._rotation_policy: str = "new_then_current"
        self._states: dict[str, KiotKeyState] = {}
        self._cursor: int = 0

    # ── Configuration ───────────────────────────────────────────────────

    def configure(
        self,
        *,
        enabled: bool | None = None,
        keys: list[str] | str | None = None,
        region: str | None = None,
        protocol: str | None = None,
        auth_mode: str | None = None,
        rotation_policy: str | None = None,
        sync_pool: bool = True,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
            if region is not None:
                reg_clean = region.strip().lower()
                if reg_clean in VALID_KIOT_REGIONS:
                    self._region = "" if reg_clean == "random" else reg_clean
            if protocol is not None and protocol.strip().lower() in VALID_KIOT_PROTOCOLS:
                self._protocol = protocol.strip().lower()
            if auth_mode is not None and auth_mode.strip().lower() in VALID_KIOT_AUTH_MODES:
                self._auth_mode = auth_mode.strip().lower()
            if rotation_policy is not None and rotation_policy.strip().lower() in VALID_KIOT_POLICIES:
                self._rotation_policy = rotation_policy.strip().lower()
            if keys is not None:
                norm_keys = normalize_kiotproxy_keys(keys)
                self._keys = norm_keys
                present = set(norm_keys)
                self._states = {
                    k: self._states.get(k, KiotKeyState(key=k))
                    for k in norm_keys
                }
                # Reset dead status on re-save so user can retry fixed/extended keys
                for st in self._states.values():
                    if st.status == "dead":
                        st.status = "idle"
                        st.last_error = None
                if self._cursor >= len(norm_keys):
                    self._cursor = 0

            keys_snapshot = list(self._keys)
            enabled_snapshot = self._enabled

        if sync_pool:
            from .proxy_pool import get_proxy_pool

            get_proxy_pool().configure_kiotproxy(keys_snapshot, enabled=enabled_snapshot)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def keys(self) -> list[str]:
        with self._lock:
            return list(self._keys)

    @property
    def region(self) -> str:
        return self._region

    @property
    def protocol(self) -> str:
        return self._protocol

    @property
    def auth_mode(self) -> str:
        return self._auth_mode

    @property
    def rotation_policy(self) -> str:
        return self._rotation_policy

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            states_list = [
                self._states.get(k, KiotKeyState(key=k)).to_dict()
                for k in self._keys
            ]
            live_count = sum(1 for s in states_list if s["status"] == "live")
            dead_count = sum(1 for s in states_list if s["status"] == "dead")
            return {
                "enabled": self._enabled,
                "keys": list(self._keys),
                "region": self._region,
                "protocol": self._protocol,
                "auth_mode": self._auth_mode,
                "rotation_policy": self._rotation_policy,
                "total": len(self._keys),
                "live": live_count,
                "dead": dead_count,
                "states": states_list,
            }

    def pick_key(self) -> str | None:
        """Pick next non-dead KiotProxy API key in round-robin order."""
        with self._lock:
            live_keys = [
                k for k in self._keys
                if self._states.get(k, KiotKeyState(key=k)).status != "dead"
            ]
            if not live_keys:
                return None
            key = live_keys[self._cursor % len(live_keys)]
            self._cursor += 1
            return key

    # ── Internal state update ───────────────────────────────────────────

    def _build_query_params(self, key: str, *, is_new: bool) -> dict[str, str]:
        params: dict[str, str] = {"key": key}
        if is_new and self._region in ("bac", "trung", "nam"):
            params["region"] = self._region
        if self._auth_mode == "password":
            params["authMode"] = "password"
        return params

    def _apply_api_success(self, key: str, action: str, data: dict[str, Any]) -> str:
        proxy_url, raw_proxy = _build_proxy_url_from_kiot_data(data, protocol=self._protocol)
        now_mono = time.monotonic()
        try:
            ttc = max(0, int(data.get("ttc") or 0))
        except (TypeError, ValueError):
            ttc = 0
        try:
            ttl = max(0, int(data.get("ttl") or 0))
        except (TypeError, ValueError):
            ttl = 0

        real_ip = str(data.get("realIpAddress") or data.get("ip") or data.get("host") or "").strip() or None
        location = str(data.get("location") or "").strip() or None
        region = str(data.get("region") or "").strip() or None
        next_req = str(data.get("nextRequestAt") or "").strip() or None
        exp_at = str(data.get("expirationAt") or "").strip() or None

        with self._lock:
            st = self._states.setdefault(key, KiotKeyState(key=key))
            st.proxy_url = proxy_url
            st.raw_proxy = raw_proxy
            st.real_ip = real_ip
            st.location = location
            st.region = region
            st.ttc = ttc
            st.ttl = ttl
            st.next_request_at = next_req
            st.expiration_at = exp_at
            st.next_rotate_mono = (now_mono + ttc) if ttc > 0 else 0.0
            st.expires_mono = (now_mono + ttl) if ttl > 0 else (now_mono + 600.0)
            st.status = "live"
            st.last_action = action
            st.last_error = None
            st.updated_at = time.time()

        try:
            from .proxy_pool import get_proxy_pool
            get_proxy_pool().mark_alive(to_kiotproxy_line(key))
        except Exception:
            pass
        return proxy_url

    def _apply_api_error(self, key: str, msg: str, *, is_dead: bool) -> None:
        with self._lock:
            st = self._states.setdefault(key, KiotKeyState(key=key))
            st.status = "dead" if is_dead else ("live" if st.proxy_url else "error")
            st.last_error = msg
            st.updated_at = time.time()

        if is_dead:
            try:
                from .proxy_pool import get_proxy_pool
                get_proxy_pool().mark_dead(to_kiotproxy_line(key))
            except Exception:
                pass

    # ── Single endpoint call (Async & Sync) ─────────────────────────────

    async def _call_kiot_endpoint_async(
        self,
        client: httpx.AsyncClient,
        key: str,
        *,
        is_new: bool,
    ) -> tuple[bool, dict[str, Any] | None, str, bool]:
        """Call `/api/v1/proxies/new` or `/api/v1/proxies/current`.
        Returns `(ok, data_dict, error_message, is_fatal_key_dead)`.
        """
        endpoint = KIOTPROXY_NEW_ENDPOINT if is_new else KIOTPROXY_CURRENT_ENDPOINT
        params = self._build_query_params(key, is_new=is_new)
        try:
            resp = await client.get(endpoint, params=params, headers={"Accept": "application/json"})
            body = resp.json() if resp.text else {}
        except Exception as exc:
            return False, None, f"Lỗi kết nối KiotProxy API: {exc}", False

        if not isinstance(body, dict):
            return False, None, f"KiotProxy trả về dữ liệu không hợp lệ (HTTP {resp.status_code})", False

        success = bool(body.get("success"))
        code = body.get("code")
        message = str(body.get("message") or body.get("error") or f"HTTP {resp.status_code}").strip()
        error_tag = str(body.get("error") or "").strip()
        data = body.get("data")

        if success and isinstance(data, dict) and (data.get("http") or data.get("socks5") or data.get("host")):
            return True, data, "", False

        fatal_dead = _is_fatal_kiot_key_error(code if isinstance(code, int) else None, error_tag, message)
        return False, None, f"{message} (code={code})", fatal_dead

    def _call_kiot_endpoint_sync(
        self,
        client: httpx.Client,
        key: str,
        *,
        is_new: bool,
    ) -> tuple[bool, dict[str, Any] | None, str, bool]:
        endpoint = KIOTPROXY_NEW_ENDPOINT if is_new else KIOTPROXY_CURRENT_ENDPOINT
        params = self._build_query_params(key, is_new=is_new)
        try:
            resp = client.get(endpoint, params=params, headers={"Accept": "application/json"})
            body = resp.json() if resp.text else {}
        except Exception as exc:
            return False, None, f"Lỗi kết nối KiotProxy API: {exc}", False

        if not isinstance(body, dict):
            return False, None, f"KiotProxy trả về dữ liệu không hợp lệ (HTTP {resp.status_code})", False

        success = bool(body.get("success"))
        code = body.get("code")
        message = str(body.get("message") or body.get("error") or f"HTTP {resp.status_code}").strip()
        error_tag = str(body.get("error") or "").strip()
        data = body.get("data")

        if success and isinstance(data, dict) and (data.get("http") or data.get("socks5") or data.get("host")):
            return True, data, "", False

        fatal_dead = _is_fatal_kiot_key_error(code if isinstance(code, int) else None, error_tag, message)
        return False, None, f"{message} (code={code})", fatal_dead

    # ── High-level Key Resolution (/new <-> /current cascade) ───────────

    async def resolve_key_async(
        self,
        key_or_line: str,
        *,
        force_new: bool | None = None,
        log: Callable[[str], None] | None = None,
    ) -> str:
        """Resolve a KiotProxy API key into a concrete proxy URL (`http://...` or `socks5://...`).

        - If `force_new=True` or (`force_new=None` and `rotation_policy == "new_then_current"`):
          Calls `/api/v1/proxies/new` first to rotate IP; if key is in cooldown (`ttc > 0`),
          automatically falls back to `/api/v1/proxies/current` so the job still gets the active proxy.
        - If `force_new=False` or (`force_new=None` and `rotation_policy == "current_then_new"`):
          Calls `/api/v1/proxies/current` first; if no current proxy is active, falls back to `/new`.
        """
        key = extract_kiotproxy_key(key_or_line)
        if not key:
            raise KiotProxyError("KiotProxy API key trống")

        masked = mask_kiotproxy_key(key)
        want_new_first = (
            force_new
            if force_new is not None
            else (self._rotation_policy == "new_then_current")
        )
        order = (True, False) if want_new_first else (False, True)

        timeout = httpx.Timeout(connect=8.0, read=12.0, write=8.0, pool=8.0)
        last_err = ""
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            for idx, is_new in enumerate(order):
                action_name = "new" if is_new else "current"
                ok, data, err_msg, fatal_dead = await self._call_kiot_endpoint_async(
                    client, key, is_new=is_new
                )
                if ok and data is not None:
                    proxy_url = self._apply_api_success(key, action_name, data)
                    st = self._states.get(key)
                    if log:
                        ip_txt = st.real_ip if st and st.real_ip else proxy_url
                        reg_txt = f" region={st.region}" if st and st.region else ""
                        ttc_txt = f" ttc={st.ttc}s" if st else ""
                        log(f"[kiotproxy] key={masked} ({action_name}) -> IP {ip_txt}{reg_txt}{ttc_txt}")
                    return proxy_url

                last_err = err_msg
                if fatal_dead:
                    self._apply_api_error(key, err_msg, is_dead=True)
                    if log:
                        log(f"[kiotproxy] key={masked} dead: {err_msg}")
                    raise KiotProxyKeyDeadError(f"KiotProxy key {masked}: {err_msg}")

                if idx == 0 and log:
                    fallback_name = "current" if is_new else "new"
                    log(f"[kiotproxy] key={masked} /{action_name} ({err_msg}) -> chuyển sang /{fallback_name}...")

        # If both /new and /current failed with non-fatal error (e.g. transient API hiccup),
        # check if we still have a valid cached proxy_url before failing.
        with self._lock:
            st = self._states.get(key)
            if st and st.proxy_url and st.remaining_ttl() > 0:
                if log:
                    log(f"[kiotproxy] key={masked} dùng proxy cache ({st.real_ip or 'cached'})")
                return st.proxy_url

        self._apply_api_error(key, last_err, is_dead=False)
        raise KiotProxyError(f"KiotProxy key {masked} lỗi: {last_err}")

    def materialize_key_sync(
        self,
        key_or_line: str,
        *,
        force_new: bool | None = None,
        log: Callable[[str], None] | None = None,
    ) -> str:
        """Synchronous resolution for `materialize_proxy('kiotproxy://<KEY>')`."""
        key = extract_kiotproxy_key(key_or_line)
        if not key:
            raise ValueError("KiotProxy API key trống")

        # If resolved very recently (< 1.5s ago) and force_new is not explicitly requested,
        # reuse the fresh proxy_url to avoid hammering KiotProxy within the same second.
        if force_new is not True:
            with self._lock:
                st = self._states.get(key)
                if st and st.proxy_url and (time.time() - st.updated_at) < 1.5:
                    return st.proxy_url

        masked = mask_kiotproxy_key(key)
        want_new_first = (
            force_new
            if force_new is not None
            else (self._rotation_policy == "new_then_current")
        )
        order = (True, False) if want_new_first else (False, True)

        timeout = httpx.Timeout(connect=8.0, read=12.0, write=8.0, pool=8.0)
        last_err = ""
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            for is_new in order:
                action_name = "new" if is_new else "current"
                ok, data, err_msg, fatal_dead = self._call_kiot_endpoint_sync(
                    client, key, is_new=is_new
                )
                if ok and data is not None:
                    proxy_url = self._apply_api_success(key, action_name, data)
                    if log:
                        st = self._states.get(key)
                        ip_txt = st.real_ip if st and st.real_ip else proxy_url
                        log(f"[kiotproxy] key={masked} ({action_name}) -> IP {ip_txt}")
                    return proxy_url

                last_err = err_msg
                if fatal_dead:
                    self._apply_api_error(key, err_msg, is_dead=True)
                    raise ValueError(f"KiotProxy key {masked} dead: {err_msg}")

        with self._lock:
            st = self._states.get(key)
            if st and st.proxy_url and st.remaining_ttl() > 0:
                return st.proxy_url

        self._apply_api_error(key, last_err, is_dead=False)
        raise ValueError(f"KiotProxy key {masked} lỗi: {last_err}")

    # ── Batch Operations for UI (Rotate All / Check Current / Out) ──────

    async def rotate_keys_batch_async(
        self,
        keys: list[str] | None = None,
        *,
        force_new: bool = True,
    ) -> dict[str, Any]:
        """Rotate (`force_new=True`) or check current (`force_new=False`) for multiple keys in parallel."""
        targets = normalize_kiotproxy_keys(keys) if keys is not None else self.keys
        if not targets:
            return {"results": [], "live": 0, "dead": 0, "total": 0}

        sem = asyncio.Semaphore(10)

        async def _one(k: str) -> dict[str, Any]:
            async with sem:
                try:
                    await self.resolve_key_async(k, force_new=force_new)
                except Exception:
                    pass
                with self._lock:
                    st = self._states.get(k, KiotKeyState(key=k))
                    return st.to_dict()

        results = list(await asyncio.gather(*[_one(k) for k in targets]))
        live = sum(1 for r in results if r.get("status") == "live")
        dead = sum(1 for r in results if r.get("status") == "dead")
        return {
            "results": results,
            "live": live,
            "dead": dead,
            "error": len(results) - live - dead,
            "total": len(results),
        }

    async def release_keys_batch_async(self, keys: list[str] | None = None) -> dict[str, Any]:
        """Call `GET /api/v1/proxies/out?key=<KEY>` for the given keys."""
        targets = normalize_kiotproxy_keys(keys) if keys is not None else self.keys
        if not targets:
            return {"released": 0, "total": 0, "results": []}

        timeout = httpx.Timeout(connect=8.0, read=12.0, write=8.0, pool=8.0)
        results: list[dict[str, Any]] = []
        released = 0
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            for k in targets:
                try:
                    resp = await client.get(KIOTPROXY_OUT_ENDPOINT, params={"key": k})
                    body = resp.json() if resp.text else {}
                    ok = bool(isinstance(body, dict) and body.get("success"))
                    msg = str(body.get("message") or "") if isinstance(body, dict) else ""
                except Exception as exc:
                    ok = False
                    msg = str(exc)
                if ok:
                    released += 1
                    with self._lock:
                        st = self._states.get(k)
                        if st:
                            st.proxy_url = None
                            st.raw_proxy = None
                            st.real_ip = None
                            st.status = "idle"
                            st.last_action = "out"
                            st.updated_at = time.time()
                results.append({
                    "key": k,
                    "masked_key": mask_kiotproxy_key(k),
                    "ok": ok,
                    "message": msg,
                })
        return {"released": released, "total": len(targets), "results": results}


_KIOT_ROTATOR: KiotProxyRotator | None = None


def get_kiotproxy_rotator() -> KiotProxyRotator:
    """Return process-global KiotProxyRotator singleton."""
    global _KIOT_ROTATOR  # noqa: PLW0603
    if _KIOT_ROTATOR is None:
        _KIOT_ROTATOR = KiotProxyRotator()
    return _KIOT_ROTATOR


__all__ = [
    "KIOTPROXY_API_BASE",
    "KIOTPROXY_CURRENT_ENDPOINT",
    "KIOTPROXY_NEW_ENDPOINT",
    "KIOTPROXY_OUT_ENDPOINT",
    "KIOTPROXY_SCHEME_PREFIX",
    "KiotKeyState",
    "KiotProxyError",
    "KiotProxyKeyDeadError",
    "KiotProxyRotator",
    "VALID_KIOT_AUTH_MODES",
    "VALID_KIOT_POLICIES",
    "VALID_KIOT_PROTOCOLS",
    "VALID_KIOT_REGIONS",
    "extract_kiotproxy_key",
    "get_kiotproxy_rotator",
    "is_kiotproxy_line",
    "mask_kiotproxy_key",
    "normalize_kiotproxy_keys",
    "to_kiotproxy_line",
]
