"""Pure-stdlib ctypes FFI bridge for the compiled Rust Sentinel VM (`sentinel_vm.dll`).

Provides in-process execution of OpenAI Sentinel PoW (`p`), Turnstile bytecode VM (`t`),
and Session Observer collector/snapshot VM (`_so`) without spawning Node.js subprocesses.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Mapping

NATIVE_LIB_ENV = "OPENAI_SENTINEL_NATIVE_LIB"
NATIVE_LIB_NAME = (
    "sentinel_vm.dll"
    if os.name == "nt"
    else ("libsentinel_vm.dylib" if sys.platform == "darwin" else "libsentinel_vm.so")
)
NATIVE_LIB_SHA256 = "ab970d5fdba670b1e24098fb34ddcda059fb55e2f165692f177721de516c592a"


class SentinelNativeError(RuntimeError):
    """Failure raised by the native Rust Sentinel VM FFI boundary."""


_LIB: ctypes.CDLL | None = None
_LIB_PATH: Path | None = None
_LIB_LOCK = threading.Lock()


def reset_cached_library() -> None:
    """Drop the cached CDLL handle."""
    global _LIB, _LIB_PATH
    with _LIB_LOCK:
        _LIB = None
        _LIB_PATH = None


def _candidate_paths() -> list[Path]:
    here = Path(__file__).resolve().parent
    return [
        here / NATIVE_LIB_NAME,
        here / "runtime" / NATIVE_LIB_NAME,
    ]


def native_library_path(*, verify_hash: bool = True) -> Path:
    """Resolve and validate the compiled Sentinel VM shared library path."""
    override = str(os.getenv(NATIVE_LIB_ENV) or "").strip()
    if override:
        candidate = Path(override).expanduser()
        if not candidate.is_file() or candidate.stat().st_size <= 0:
            raise SentinelNativeError(f"sentinel_runtime_missing:{candidate}")
        return candidate

    found: Path | None = None
    for cand in _candidate_paths():
        if cand.is_file() and cand.stat().st_size > 0:
            found = cand
            break
    if found is None:
        raise SentinelNativeError(f"sentinel_runtime_missing:{NATIVE_LIB_NAME}")

    if verify_hash and NATIVE_LIB_NAME == "sentinel_vm.dll":
        digest = hashlib.sha256(found.read_bytes()).hexdigest()
        if digest != NATIVE_LIB_SHA256:
            raise SentinelNativeError(f"sentinel_runtime_hash_mismatch:{found.name}")
    return found


def _bind_symbols(lib: ctypes.CDLL) -> ctypes.CDLL:
    # Always capture `*mut c_char` as `c_void_p` so we can free via `srs_free`.
    lib.srs_version.argtypes = []
    lib.srs_version.restype = ctypes.c_void_p

    lib.srs_free.argtypes = [ctypes.c_void_p]
    lib.srs_free.restype = None

    lib.srs_requirements_token.argtypes = [ctypes.c_char_p]
    lib.srs_requirements_token.restype = ctypes.c_void_p

    lib.srs_mint_t.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.srs_mint_t.restype = ctypes.c_void_p

    lib.srs_mint_so.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.srs_mint_so.restype = ctypes.c_void_p

    lib.srs_solve_challenge.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.srs_solve_challenge.restype = ctypes.c_void_p

    lib.srs_probe_env.argtypes = [ctypes.c_char_p]
    lib.srs_probe_env.restype = ctypes.c_void_p
    return lib


def _load_library(*, verify_hash: bool = True) -> ctypes.CDLL:
    global _LIB, _LIB_PATH
    path = native_library_path(verify_hash=verify_hash)
    with _LIB_LOCK:
        if _LIB is not None and _LIB_PATH == path:
            return _LIB
        try:
            loaded = ctypes.CDLL(str(path))
            _bind_symbols(loaded)
        except (OSError, AttributeError) as exc:
            raise SentinelNativeError(f"sentinel_native_load_failed:{type(exc).__name__}:{exc}") from exc
        _LIB = loaded
        _LIB_PATH = path
        return loaded


def _take_string(lib: ctypes.CDLL, ptr: int | None) -> str:
    if not ptr:
        raise SentinelNativeError("sentinel_native_null_return")
    try:
        raw = ctypes.string_at(ptr)
    finally:
        lib.srs_free(ptr)
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("ERR:"):
        detail = text[4:].strip()
        raise SentinelNativeError(detail or "sentinel_native_error")
    return text


def _encode_json(data: Mapping[str, Any] | None) -> bytes:
    if data is None:
        return b"null"
    return json.dumps(dict(data), ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def is_native_available(*, verify_hash: bool = True) -> bool:
    """Return True if sentinel_vm.dll can be loaded and reports a non-empty version."""
    if os.getenv("OPENAI_SENTINEL_DISABLE_NATIVE", "0").lower() in ("1", "true", "yes"):
        return False
    try:
        return bool(native_version(verify_hash=verify_hash).strip())
    except Exception:
        return False


def native_version(*, verify_hash: bool = True) -> str:
    """Return the compiled `sentinel_vm` crate version string."""
    lib = _load_library(verify_hash=verify_hash)
    return _take_string(lib, lib.srs_version())


def requirements_token(profile: Mapping[str, Any] | None = None, *, verify_hash: bool = True) -> str:
    """Generate a requirements PoW token (`gAAAAAC...~S`) in Rust."""
    lib = _load_library(verify_hash=verify_hash)
    return _take_string(lib, lib.srs_requirements_token(_encode_json(profile)))


def solve_challenge(
    challenge: Mapping[str, Any],
    opts: Mapping[str, Any],
    *,
    verify_hash: bool = True,
) -> str:
    """Solve one full Sentinel challenge (PoW + Turnstile + SO) in-process via Rust."""
    lib = _load_library(verify_hash=verify_hash)
    return _take_string(
        lib,
        lib.srs_solve_challenge(_encode_json(challenge), _encode_json(opts)),
    )


def probe_env(profile: Mapping[str, Any] | None = None, *, verify_hash: bool = True) -> dict[str, Any]:
    """Return the constructed Rust VM environment surface for consistency checks."""
    lib = _load_library(verify_hash=verify_hash)
    raw = _take_string(lib, lib.srs_probe_env(_encode_json(profile)))
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise SentinelNativeError("sentinel_native_invalid_probe")
    return parsed


__all__ = [
    "NATIVE_LIB_ENV",
    "NATIVE_LIB_NAME",
    "NATIVE_LIB_SHA256",
    "SentinelNativeError",
    "is_native_available",
    "native_library_path",
    "native_version",
    "probe_env",
    "requirements_token",
    "reset_cached_library",
    "solve_challenge",
]
