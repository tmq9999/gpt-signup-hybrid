"""Windows Chrome browser persona — single source of truth cho mọi flow reg/request.

Mục đích:
    Đồng bộ User-Agent + sec-ch-ua family + TLS fingerprint + browser persona
    giữa Phase 1 (browser_phase.py — Camoufox), Phase 2 (request_phase.py /
    session_phase.py — curl_cffi) và Sentinel (sentinel_vm.dll + QuickJS + PoW).

Quy tắc khi nâng version:
    UA đi THEO token TLS, không ngược lại (UA lệch TLS là tín hiệu bot).
    1. Nâng curl_cffi lên bản có token Chrome mới hơn.
    2. Chỉ sửa ``CURL_IMPERSONATE_PRIMARY`` (vd "chrome146" → "chrome150");
       ``CHROME_MAJOR`` và mọi giá trị dẫn xuất (UA, sec-ch-ua, sentinel) tự theo.
    3. KHÔNG hardcode ngoài file này. Tất cả module khác phải import.
"""
from __future__ import annotations

import hashlib
import random
import re
import time
import uuid
from typing import Any

# ─── Sentinel SDK Version (pinned across native VM, QuickJS & PoW) ────

SENTINEL_SDK_VERSION = "20260810913b"

# ─── Chrome version (single knob = TLS token) ─────────────────────────

CURL_IMPERSONATE_PRIMARY = "chrome146"
"""Token impersonate chính = Chrome mới nhất mà curl_cffi hiện hành có
(curl_cffi 0.15.0+: chrome146). Đây là NGUỒN DUY NHẤT của Chrome version: UA /
sec-ch-ua suy ra từ token này."""


def _chrome_major_from_token(token: str) -> str:
    match = re.fullmatch(r"chrome(\d+)", token)
    if match is None:
        raise ValueError(f"CURL_IMPERSONATE_PRIMARY phải có dạng 'chromeNNN', nhận {token!r}")
    return match.group(1)


CHROME_MAJOR = _chrome_major_from_token(CURL_IMPERSONATE_PRIMARY)
"""Chrome major version, suy ra từ ``CURL_IMPERSONATE_PRIMARY``."""
CHROME_FULL = f"{CHROME_MAJOR}.0.0.0"
"""Chrome full version theo format Mozilla UA."""


# ─── Per-impersonate UA & GREASE sec-ch-ua mapping ────────────────────

# Thứ tự brand + GREASE brand chuẩn theo từng bản Chrome của curl_cffi:
_CHROME_SEC_CH_UA_BY_MAJOR: dict[str, str] = {
    "146": '"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
    "145": '"Not:A-Brand";v="99", "Google Chrome";v="145", "Chromium";v="145"',
    "142": '"Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99"',
    "136": '"Chromium";v="136", "Google Chrome";v="136", "Not.A/Brand";v="99"',
}


def sec_ch_ua_for_impersonate(impersonate: str | None = None) -> str:
    """Trả về chuỗi ``sec-ch-ua`` khớp chính xác với token TLS ``impersonate``."""
    token = str(impersonate or CURL_IMPERSONATE_PRIMARY).strip().lower()
    if token.startswith("firefox") or token.startswith("safari"):
        return ""
    m = re.match(r"chrome(\d+)", token)
    major = m.group(1) if m else CHROME_MAJOR
    return _CHROME_SEC_CH_UA_BY_MAJOR.get(
        major,
        f'"Chromium";v="{major}", "Not-A.Brand";v="24", "Google Chrome";v="{major}"',
    )


def user_agent_for_impersonate(impersonate: str | None = None) -> str:
    """Trả về chuỗi ``User-Agent`` khớp chính xác với token TLS ``impersonate``."""
    token = str(impersonate or CURL_IMPERSONATE_PRIMARY).strip().lower()
    if token.startswith("firefox"):
        m = re.match(r"firefox(\d+)", token)
        ver = m.group(1) if m else "135"
        return f"Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:{ver}.0) Gecko/20100101 Firefox/{ver}.0"
    m = re.match(r"chrome(\d+)", token)
    major = m.group(1) if m else CHROME_MAJOR
    return (
        f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


# ─── HTTP User-Agent ──────────────────────────────────────────────────

WINDOWS_USER_AGENT = user_agent_for_impersonate(CURL_IMPERSONATE_PRIMARY)
"""User-Agent string Windows 10/11 desktop x64 Chrome stable."""


# ─── Client Hints (sec-ch-ua family) ──────────────────────────────────

SEC_CH_UA = sec_ch_ua_for_impersonate(CURL_IMPERSONATE_PRIMARY)
"""sec-ch-ua header — brand list theo GREASE spec của CURL_IMPERSONATE_PRIMARY."""

SEC_CH_UA_MOBILE = "?0"
"""Desktop, không phải mobile."""

SEC_CH_UA_PLATFORM = '"Windows"'
"""Platform name. Phải bọc trong dấu nháy kép theo spec sec-ch-ua."""

SEC_CH_UA_PLATFORM_VERSION = '"19.0.0"'
"""Platform version Windows 11 24H2+ (dùng trong JS navigator.userAgentData)."""

SEC_CH_UA_ARCH = '"x86"'
"""CPU architecture hint (sec-ch-ua-arch). Windows desktop x64 → ``"x86"``."""

SEC_CH_UA_BITNESS = '"64"'
"""CPU bitness hint (sec-ch-ua-bitness). Win64 → ``"64"``."""


def high_entropy_client_hints() -> dict[str, str]:
    """High-entropy Client Hints (giữ hàm cho backward-compatibility).

    LƯU Ý: Theo HAR 2026-10-28, chatgpt.com và auth.openai.com không gửi
    ``Accept-CH`` đòi high-entropy hints trên HTTP wire; Chrome chỉ cung cấp
    chúng qua JS ``navigator.userAgentData.getHighEntropyValues()``.
    """
    return {
        "sec-ch-ua-platform-version": SEC_CH_UA_PLATFORM_VERSION,
        "sec-ch-ua-arch": SEC_CH_UA_ARCH,
        "sec-ch-ua-bitness": SEC_CH_UA_BITNESS,
    }


def common_chrome_headers(
    *,
    referer: str = "https://chatgpt.com/",
    impersonate: str | None = None,
) -> dict[str, str]:
    """Header tối thiểu desktop browser gửi cho mọi same-origin request.

    Bao gồm UA + 3 sec-ch-ua headers low-entropy (khi là Chrome) đồng bộ với
    ``impersonate``.
    """
    ua = user_agent_for_impersonate(impersonate)
    ch_ua = sec_ch_ua_for_impersonate(impersonate)
    headers: dict[str, str] = {
        "User-Agent": ua,
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
    }
    if ch_ua:
        headers["sec-ch-ua"] = ch_ua
        headers["sec-ch-ua-mobile"] = SEC_CH_UA_MOBILE
        headers["sec-ch-ua-platform"] = SEC_CH_UA_PLATFORM
    return headers


# ─── curl_cffi TLS fallback chain ─────────────────────────────────────

CURL_IMPERSONATE_FALLBACK: tuple[str, ...] = ("chrome145", "chrome142", "chrome136", "firefox135")
"""Fallback chain khi TLS handshake error hoặc Cloudflare 403 challenge.

Ưu tiên xoay trong họ Chrome (146 → 145 → 142 → 136) và có ``firefox135`` ở
cuối chuỗi để vượt Cloudflare JA3/HTTP2 block trên Chrome."""

CURL_IMPERSONATE_CANDIDATES: tuple[str, ...] = (
    CURL_IMPERSONATE_PRIMARY,
    *CURL_IMPERSONATE_FALLBACK,
)
"""Full chain dùng cho TLS rotation: primary → fallback."""


# ─── Camoufox browser persona ─────────────────────────────────────────

CAMOUFOX_OS: tuple[str, ...] = ("windows",)
"""Pin Camoufox persona OS = Windows."""


# ─── Sentinel sdk.js emulated navigator & per-account anti-correlation ─

NAVIGATOR_LANGUAGE = "en-US"
NAVIGATOR_LANGUAGES: tuple[str, ...] = ("en-US", "en")
HARDWARE_CONCURRENCY = 12
DEVICE_MEMORY_GB = 8

_SCREEN_PROFILES: tuple[tuple[int, int, float], ...] = (
    (1920, 1080, 1.0),
    (1920, 1080, 1.25),
    (2560, 1440, 1.0),
    (2560, 1440, 1.25),
    (1536, 864, 1.25),
    (1440, 900, 1.0),
    (1366, 768, 1.0),
)

_HW_PROFILES: tuple[tuple[int, int, int], ...] = (
    # (hardware_concurrency, device_memory_gb, js_heap_size_limit)
    (8, 8, 4_294_705_152),
    (12, 8, 4_294_705_152),
    (12, 16, 4_294_967_296),
    (16, 16, 4_294_967_296),
    (8, 8, 2_172_649_472),
)

_PLATFORM_VERSIONS: tuple[str, ...] = (
    "15.0.0",
    "16.0.0",
    "19.0.0",
)


def _parse_brands_from_sec_ch_ua(value: str) -> list[dict[str, str]]:
    """Parse SEC_CH_UA string thành list ``[{"brand", "version"}]``."""
    out: list[dict[str, str]] = []
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            brand_part, ver_part = chunk.split(";", 1)
            brand = brand_part.strip().strip('"')
            ver = ver_part.split("=", 1)[1].strip().strip('"')
            out.append({"brand": brand, "version": ver})
        except (ValueError, IndexError):
            continue
    return out


def _full_version_list_from_brands(brands: list[dict[str, str]]) -> str:
    parts: list[str] = []
    for b in brands:
        brand = b.get("brand", "")
        ver = b.get("version", "")
        full_ver = f"{ver}.0.0.0" if ver and "." not in ver else ver
        parts.append(f'"{brand}";v="{full_ver}"')
    return ", ".join(parts)


def _seeded_rng(device_id: str | None) -> Any:
    seed_str = str(device_id or "").strip()
    if not seed_str:
        return random
    digest = int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:16], 16)
    return random.Random(digest)


def sentinel_navigator_payload(
    *,
    device_id: str | None = None,
    impersonate: str | None = None,
    page_url: str = "https://auth.openai.com/",
) -> dict[str, Any]:
    """Payload đầy đủ cho cả ``sentinel_vm.dll`` (Rust FFI) và ``openai_sentinel_quickjs.js``.

    Chống cluster correlation:
      - Các thông số phần cứng (screen, cores, memory, heap, DPR, platformVersion)
        được bốc nhất quán theo seed ``device_id`` (cùng 1 account giữ nguyên
        profile qua các bước authorize → register → otp → create_account, nhưng
        khác nhau giữa các account).
      - ``time_origin`` và ``performance_now`` thỏa mãn bất biến thời gian thực
        ``Date.now() ≈ performance.timeOrigin + performance.now()``.
    """
    active_imp = str(impersonate or CURL_IMPERSONATE_PRIMARY).strip().lower()
    is_firefox = active_imp.startswith("firefox")
    ua = user_agent_for_impersonate(active_imp)
    ch_ua = sec_ch_ua_for_impersonate(active_imp)
    brands = _parse_brands_from_sec_ch_ua(ch_ua) if ch_ua else []

    rng = _seeded_rng(device_id)
    screen_w, screen_h, dpr = rng.choice(_SCREEN_PROFILES)
    cores, mem_gb, heap_limit = rng.choice(_HW_PROFILES)
    plat_ver = rng.choice(_PLATFORM_VERSIONS)
    session_id = str(uuid.UUID(int=rng.getrandbits(128), version=4))

    # Bất biến thời gian thực: Date.now() == time_origin + performance_now
    now_ms = time.time() * 1000.0
    browsing_ms = round(random.uniform(25_000.0, 240_000.0), 2)
    time_origin = round(now_ms - browsing_ms, 1)

    m_ver = re.search(r"(?:Chrome|Firefox)/(\d+)", ua)
    major = m_ver.group(1) if m_ver else CHROME_MAJOR
    full_ver = f"{major}.0.0.0"
    script_src = f"https://sentinel.openai.com/sentinel/{SENTINEL_SDK_VERSION}/sdk.js"

    return {
        # Common fields cho cả Rust VM & Node QuickJS
        "user_agent": ua,
        "impersonate": active_imp,
        "browser_family": "firefox" if is_firefox else "chrome",
        "language": NAVIGATOR_LANGUAGE,
        "lang": NAVIGATOR_LANGUAGE,
        "lang_full": "en-US,en;q=0.9",
        "languages": list(NAVIGATOR_LANGUAGES),
        "navigator_platform": "Win32",
        "navigator_vendor": "" if is_firefox else "Google Inc.",
        "max_touch_points": 0,
        "hardware_concurrency": cores,
        "device_memory": mem_gb,
        "js_heap_size_limit": heap_limit,
        "device_pixel_ratio": dpr,
        "screen": f"{screen_w}x{screen_h}",
        "screen_width": screen_w,
        "screen_height": screen_h,
        "time_origin": time_origin,
        "performance_now": browsing_ms,
        "timezone": "UTC",
        "timezone_name": "Coordinated Universal Time",
        "timezone_offset_minutes": 0,
        "session_id": session_id,
        "page_url": page_url,
        "script_src": script_src,
        "chrome_major": major,
        "chrome_full_version": full_ver,
        # Client Hints
        "sec_ch_ua": ch_ua,
        "sec_ch_ua_brands": brands,
        "sec_ch_ua_full_version_list": _full_version_list_from_brands(brands),
        "sec_ch_ua_mobile": False,
        "sec_ch_ua_platform": "Windows",
        "sec_ch_ua_platform_version": plat_ver,
        "sec_ch_ua_arch": SEC_CH_UA_ARCH.strip('"'),
        "sec_ch_ua_bitness": SEC_CH_UA_BITNESS.strip('"'),
        "sec_ch_ua_model": "",
    }


__all__ = [
    "SENTINEL_SDK_VERSION",
    "CHROME_MAJOR",
    "CHROME_FULL",
    "WINDOWS_USER_AGENT",
    "SEC_CH_UA",
    "SEC_CH_UA_MOBILE",
    "SEC_CH_UA_PLATFORM",
    "SEC_CH_UA_PLATFORM_VERSION",
    "SEC_CH_UA_ARCH",
    "SEC_CH_UA_BITNESS",
    "sec_ch_ua_for_impersonate",
    "user_agent_for_impersonate",
    "high_entropy_client_hints",
    "common_chrome_headers",
    "CURL_IMPERSONATE_PRIMARY",
    "CURL_IMPERSONATE_FALLBACK",
    "CURL_IMPERSONATE_CANDIDATES",
    "CAMOUFOX_OS",
    "NAVIGATOR_LANGUAGE",
    "NAVIGATOR_LANGUAGES",
    "HARDWARE_CONCURRENCY",
    "DEVICE_MEMORY_GB",
    "sentinel_navigator_payload",
]
# >>> rust-anything: user-agent-profile-rs is on. `rust-anything disable ./rust/user-agent-profile-rs` removes this block.
def _rust_anything_user_agent_profile_rs():
    import importlib, os, sys
    mode = os.environ.get("RUST_ANYTHING_MODE")
    if mode == "old" or os.environ.get("RUST_ANYTHING_UNIT_USER_AGENT_PROFILE") == "original":
        return
    at = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "./rust/user-agent-profile-rs/python"))
    sys.path.insert(0, at)
    try:
        native = importlib.import_module("user_agent_profile_rs")
    except ImportError:
        if mode == "new":
            raise
        return
    finally:
        sys.path.remove(at)
    globals().update({name: getattr(native, name) for name in ["sec_ch_ua_for_impersonate", "user_agent_for_impersonate"]})


_rust_anything_user_agent_profile_rs()
del _rust_anything_user_agent_profile_rs
# <<< rust-anything: user-agent-profile-rs
