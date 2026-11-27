"""Sentinel token generator — Hybrid In-Process Rust VM (`sentinel_vm.dll`) + Node QuickJS fallback.

Primary engine:
  `sentinel_native.py` (`sentinel_vm.dll` Rust cdylib via ctypes) — ~1–3ms in-process,
  solves PoW (`p`), Turnstile bytecode VM (`t`), and Session Observer (`_so` with
  synthetic behavioral events) from a SINGLE `/backend-api/sentinel/req` challenge.

Fallback engine:
  Node QuickJS (`openai_sentinel_quickjs.js` running OpenAI's `sdk.js`) — used
  automatically when `sentinel_vm.dll` is unavailable or fails, also unified to
  issue only ONE `/backend-api/sentinel/req` challenge per flow so `c` matches
  across `Openai-Sentinel-Token` and `Openai-Sentinel-So-Token`.

Public API:
    get_sentinel_tokens(session, device_id, *, flow, include_so=False, ...) -> tuple[str | None, str | None]
    get_sentinel_token_via_quickjs(session, device_id, *, flow, ...) -> str | None
    get_session_observer_token_via_quickjs(session, device_id, *, flow, ...) -> str | None
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from user_agent_profile import (
    SENTINEL_SDK_VERSION,
    sec_ch_ua_for_impersonate,
    sentinel_navigator_payload as _navigator_payload,
    user_agent_for_impersonate,
)

logger = logging.getLogger(__name__)

SENTINEL_VERSION = SENTINEL_SDK_VERSION
SENTINEL_SDK_URL = f"https://sentinel.openai.com/sentinel/{SENTINEL_VERSION}/sdk.js"
SENTINEL_REQ_URL = "https://sentinel.openai.com/backend-api/sentinel/req"

_TLS_RETRY_MAX = 2

# Cache last solved (device_id, flow) -> so_token so legacy callers invoking
# get_sentinel_token_via_quickjs() followed by get_session_observer_token_via_quickjs()
# reuse the exact same challenge `c` without a second /sentinel/req call.
_SO_TOKEN_CACHE: dict[tuple[str, str], tuple[float, Optional[str]]] = {}
_SO_CACHE_LOCK = threading.Lock()
_SO_CACHE_TTL_S = 30.0


def _cache_so_token(device_id: str, flow: str, so_token: Optional[str]) -> None:
    with _SO_CACHE_LOCK:
        _SO_TOKEN_CACHE[(device_id, flow)] = (time.monotonic(), so_token)


def _pop_cached_so_token(device_id: str, flow: str) -> tuple[bool, Optional[str]]:
    with _SO_CACHE_LOCK:
        entry = _SO_TOKEN_CACHE.pop((device_id, flow), None)
    if entry is None:
        return False, None
    ts, val = entry
    if time.monotonic() - ts > _SO_CACHE_TTL_S:
        return False, None
    return True, val


def _is_tls_library_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    markers = (
        "invalid library", "openssl_internal", "tls connect error",
        "curl: (35)", "curl: (56)", "curl: (7)", "sslerror", "handshake",
    )
    return any(m in msg for m in markers)


def _make_fresh_session(template_session: Any, impersonate: str | None = None) -> Any:
    """Session curl_cffi tươi (clear corrupt BoringSSL), copy proxy từ session gốc."""
    from curl_cffi import requests as _curl_requests
    from user_agent_profile import CURL_IMPERSONATE_PRIMARY as _IMPERSONATE

    imp = impersonate or getattr(template_session, "_impersonate_token", None) or _IMPERSONATE
    fresh = _curl_requests.Session(impersonate=imp)
    fresh.trust_env = False
    try:
        proxies = getattr(template_session, "proxies", None)
        if proxies:
            from web.proxy_format import normalize_curl_proxy

            norm_proxies = {}
            for pk, pv in dict(proxies).items():
                if isinstance(pv, str) and pv:
                    pv = normalize_curl_proxy(pv) or pv
                norm_proxies[pk] = pv
            fresh.proxies = norm_proxies
        if hasattr(template_session, "cookies"):
            fresh.cookies.update(template_session.cookies)
    except Exception:  # noqa: BLE001
        pass
    return fresh


def _resolve_node_binary() -> str:
    return (os.getenv("OPENAI_SENTINEL_NODE_PATH", "") or "").strip() or "node"


def _quickjs_script_path() -> Path:
    return Path(__file__).resolve().parent / "openai_sentinel_quickjs.js"


def _ensure_sdk_file(session: Any, timeout_ms: int, impersonate: str | None = None) -> Path:
    """Download OpenAI's sdk.js to temp cache (one-shot per version)."""
    cache_dir = Path(tempfile.gettempdir()) / "openai-sentinel-demo" / SENTINEL_VERSION
    cache_dir.mkdir(parents=True, exist_ok=True)
    sdk_file = cache_dir / "sdk.js"
    if sdk_file.exists() and sdk_file.stat().st_size > 0:
        return sdk_file

    from user_agent_profile import SEC_CH_UA_MOBILE, SEC_CH_UA_PLATFORM

    ua = user_agent_for_impersonate(impersonate)
    ch_ua = sec_ch_ua_for_impersonate(impersonate)
    headers = {
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "referer": "https://auth.openai.com/",
        "user-agent": ua,
        "sec-fetch-dest": "script",
        "sec-fetch-mode": "no-cors",
        "sec-fetch-site": "same-site",
    }
    if ch_ua:
        headers["sec-ch-ua"] = ch_ua
        headers["sec-ch-ua-mobile"] = SEC_CH_UA_MOBILE
        headers["sec-ch-ua-platform"] = SEC_CH_UA_PLATFORM

    resp = session.get(
        SENTINEL_SDK_URL,
        headers=headers,
        timeout=max(10, int(timeout_ms / 1000)),
    )
    if getattr(resp, "status_code", 0) != 200:
        raise RuntimeError(f"Download sdk.js failed: HTTP {resp.status_code}")
    content = getattr(resp, "content", b"") or (resp.text or "").encode()
    if not content:
        raise RuntimeError("Download sdk.js failed: empty response")
    sdk_file.write_bytes(content)
    return sdk_file


_WRAPPER_JS = """
const fs = require('fs');
const timeoutMs = Number(process.env.OPENAI_SENTINEL_VM_TIMEOUT_MS || '10000');
const sdkFile = process.env.OPENAI_SENTINEL_SDK_FILE;
const scriptFile = process.env.OPENAI_SENTINEL_QUICKJS_SCRIPT;

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; });
process.stdin.on('end', async () => {
  try {
    const payload = JSON.parse(input || '{}');
    globalThis.__payload_json = JSON.stringify(payload);
    globalThis.__sdk_source = fs.readFileSync(sdkFile, 'utf8');
    globalThis.__vm_done = false;
    globalThis.__vm_output_json = '';
    globalThis.__vm_error = '';
    const script = fs.readFileSync(scriptFile, 'utf8');
    eval(script);

    const started = Date.now();
    while (!globalThis.__vm_done) {
      if ((Date.now() - started) > timeoutMs) {
        throw new Error('QuickJS script timeout');
      }
      await new Promise((resolve) => setTimeout(resolve, 1));
    }

    if (String(globalThis.__vm_error || '').trim()) {
      throw new Error(String(globalThis.__vm_error));
    }

    process.stdout.write(String(globalThis.__vm_output_json || ''));
  } catch (err) {
    const msg = err && err.stack ? String(err.stack) : String(err);
    process.stderr.write(msg);
    process.exit(1);
  }
});
""".strip()


_WORKER_BOOTSTRAP_JS = r"""
const fs = require('fs');
const readline = require('readline');

const _origSetTimeout = setTimeout;
const _sdkCache = new Map();
function _loadSdk(file) {
  if (_sdkCache.has(file)) return _sdkCache.get(file);
  const src = fs.readFileSync(file, 'utf8');
  _sdkCache.set(file, src);
  return src;
}

const _toErr = (...a) => { try { process.stderr.write(a.map(String).join(' ') + '\n'); } catch (e) {} };
console.log = _toErr; console.info = _toErr; console.warn = _toErr;
console.error = _toErr; console.debug = _toErr;

const rl = readline.createInterface({ input: process.stdin });

rl.on('line', async (line) => {
  const trimmed = (line || '').trim();
  if (!trimmed) return;
  let job;
  try { job = JSON.parse(trimmed); } catch (e) { return; }
  const id = job.id;
  const timeoutMs = Number(job.timeout_ms || 10000);
  try {
    const sdkSource = _loadSdk(job.sdk_file);
    const scriptSource = fs.readFileSync(job.script_file, 'utf8');
    const payload = job.payload || {};
    payload.action = job.action;

    globalThis.__payload_json = JSON.stringify(payload);
    globalThis.__sdk_source = sdkSource;
    globalThis.__vm_done = false;
    globalThis.__vm_output_json = '';
    globalThis.__vm_error = '';

    eval(scriptSource);

    const started = Date.now();
    while (!globalThis.__vm_done) {
      if ((Date.now() - started) > timeoutMs) throw new Error('QuickJS script timeout');
      await new Promise((resolve) => _origSetTimeout(resolve, 1));
    }
    if (String(globalThis.__vm_error || '').trim()) {
      throw new Error(String(globalThis.__vm_error));
    }
    process.stdout.write(JSON.stringify({ id: id, ok: true, output: String(globalThis.__vm_output_json || '') }) + '\n');
  } catch (err) {
    const msg = err && err.stack ? String(err.stack) : String(err);
    process.stdout.write(JSON.stringify({ id: id, ok: false, error: msg }) + '\n');
  }
});
""".strip()


class SentinelNodeWorker:
    """Persistent Node process cho sentinel fallback — tái dùng qua nhiều action."""

    def __init__(self, *, node_path: str, script_file: Path, log: Callable[[str], None]) -> None:
        self._node = node_path
        self._script = str(script_file)
        self._log = log
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._counter = 0

    def _ensure_proc(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [self._node, "-e", _WORKER_BOOTSTRAP_JS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            env={**os.environ},
        )

    def run_action(
        self,
        *,
        action: str,
        sdk_file: Path,
        payload: dict,
        timeout_ms: int,
    ) -> dict:
        with self._lock:
            self._ensure_proc()
            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None

            self._counter += 1
            req_id = self._counter
            job = {
                "id": req_id,
                "action": action,
                "sdk_file": str(sdk_file),
                "script_file": self._script,
                "payload": dict(payload),
                "timeout_ms": min(timeout_ms, 30000),
            }
            try:
                proc.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, ValueError) as exc:
                raise RuntimeError(f"sentinel worker stdin write failed: {exc}") from exc

            deadline = time.monotonic() + max(10.0, timeout_ms / 1000 + 5)
            while time.monotonic() < deadline:
                out = proc.stdout.readline()
                if not out:
                    raise RuntimeError("sentinel worker stdout closed (process died)")
                out = out.strip()
                if not out:
                    continue
                try:
                    resp = json.loads(out)
                except Exception:
                    continue
                if not isinstance(resp, dict) or resp.get("id") != req_id:
                    continue
                if not resp.get("ok"):
                    raise RuntimeError(
                        f"sentinel worker action={action} failed: "
                        f"{str(resp.get('error'))[:300]}"
                    )
                data = json.loads(resp.get("output") or "{}")
                if not isinstance(data, dict):
                    raise RuntimeError("sentinel worker output is not a JSON object")
                return data
            raise RuntimeError(f"sentinel worker timeout (action={action})")

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def create_worker(log: Optional[Callable[[str], None]] = None) -> Optional["SentinelNodeWorker"]:
    """Tạo persistent Node worker khi cần fallback (nếu native Rust VM sẵn sàng thì không spawn process cho tới khi gọi run_action)."""
    log = log or (lambda m: logger.info(m))
    script = _quickjs_script_path()
    if not script.exists():
        return None
    return SentinelNodeWorker(
        node_path=_resolve_node_binary(),
        script_file=script,
        log=log,
    )


def _run_quickjs_action(
    *,
    action: str,
    sdk_file: Path,
    quickjs_script: Path,
    payload: dict,
    timeout_ms: int,
) -> dict:
    body = dict(payload)
    body["action"] = action
    proc = subprocess.run(
        [_resolve_node_binary(), "-e", _WRAPPER_JS],
        input=json.dumps(body, ensure_ascii=False),
        text=True,
        capture_output=True,
        timeout=max(10, int(timeout_ms / 1000) + 5),
        env={
            **os.environ,
            "OPENAI_SENTINEL_SDK_FILE": str(sdk_file),
            "OPENAI_SENTINEL_QUICKJS_SCRIPT": str(quickjs_script),
            "OPENAI_SENTINEL_VM_TIMEOUT_MS": str(min(timeout_ms, 30000)),
        },
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"QuickJS failed: {(proc.stderr or proc.stdout or 'unknown').strip()[:300]}"
        )
    out = (proc.stdout or "").strip()
    if not out:
        raise RuntimeError("QuickJS returned empty output")
    data = json.loads(out)
    if not isinstance(data, dict):
        raise RuntimeError("QuickJS output is not a JSON object")
    return data


def _fetch_sentinel_challenge(
    session: Any,
    *,
    device_id: str,
    flow: str,
    request_p: str,
    timeout_ms: int,
    impersonate: str | None = None,
) -> dict:
    from user_agent_profile import SEC_CH_UA_MOBILE, SEC_CH_UA_PLATFORM

    imp = impersonate or getattr(session, "_impersonate_token", None)
    ua = user_agent_for_impersonate(imp)
    ch_ua = sec_ch_ua_for_impersonate(imp)

    body = {"p": request_p, "id": device_id, "flow": flow}
    _headers: dict[str, str] = {
        "origin": "https://sentinel.openai.com",
        "referer": (
            f"https://sentinel.openai.com/backend-api/sentinel/frame.html"
            f"?sv={SENTINEL_VERSION}"
        ),
        "content-type": "text/plain;charset=UTF-8",
        "accept": "*/*",
        "accept-encoding": "gzip, deflate, br, zstd",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": ua,
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    }
    if ch_ua:
        _headers["sec-ch-ua"] = ch_ua
        _headers["sec-ch-ua-mobile"] = SEC_CH_UA_MOBILE
        _headers["sec-ch-ua-platform"] = SEC_CH_UA_PLATFORM

    _data = json.dumps(body, separators=(",", ":"))
    _timeout = max(10, int(timeout_ms / 1000))

    resp = None
    for attempt in range(_TLS_RETRY_MAX + 1):
        active = session if attempt == 0 else _make_fresh_session(session)
        try:
            resp = active.post(SENTINEL_REQ_URL, data=_data, headers=_headers, timeout=_timeout)
            break
        except Exception as exc:  # noqa: BLE001
            if not _is_tls_library_error(exc) or attempt >= _TLS_RETRY_MAX:
                raise
            logger.warning(
                "Sentinel /sentinel/req TLS-library error (retry %d/%d) → fresh session: %s",
                attempt + 1, _TLS_RETRY_MAX, exc,
            )
        finally:
            if attempt > 0 and active is not session:
                try:
                    active.close()
                except Exception:  # noqa: BLE001
                    pass
    if getattr(resp, "status_code", 0) != 200:
        raise RuntimeError(f"/sentinel/req HTTP {resp.status_code}")
    payload = resp.json()
    if not isinstance(payload, dict):
        raise RuntimeError("Sentinel challenge response is not a JSON object")
    return payload


def _solve_via_native_vm(
    session: Any,
    did: str,
    *,
    flow: str,
    nav_payload: dict[str, Any],
    timeout_ms: int,
    impersonate: str | None,
    log: Callable[[str], None],
) -> tuple[Optional[str], Optional[str]]:
    """Chạy in-process Rust VM (`sentinel_vm.dll`) trả về `(token, so_token)` từ 1 challenge duy nhất."""
    from sentinel_native import is_native_available, requirements_token, solve_challenge

    if not is_native_available():
        return None, None

    request_p = requirements_token(nav_payload).strip()
    if not request_p:
        raise RuntimeError("native requirements_token returned empty")

    challenge = _fetch_sentinel_challenge(
        session,
        device_id=did,
        flow=flow,
        request_p=request_p,
        timeout_ms=timeout_ms,
        impersonate=impersonate,
    )
    c_value = str(challenge.get("token") or "").strip()
    if not c_value:
        raise RuntimeError("Sentinel challenge token is empty")

    opts = {
        **nav_payload,
        "flow": flow,
        "device_id": did,
        "challenge_proof": request_p,
        "cookie": f"oai-did={did}",
    }
    raw_out = solve_challenge(challenge, opts)
    parsed = json.loads(raw_out)
    if not isinstance(parsed, dict):
        raise RuntimeError("native solve_challenge returned non-dict")

    so_raw = parsed.pop("_so", None) or parsed.pop("so", None) or ""
    token = json.dumps(parsed, separators=(",", ":"), ensure_ascii=False)
    so_token: Optional[str] = None
    if so_raw:
        so_value = (
            so_raw
            if isinstance(so_raw, str)
            else json.dumps(so_raw, separators=(",", ":"), ensure_ascii=False)
        )
        so_token = json.dumps(
            {
                "so": so_value,
                "c": str(parsed.get("c") or c_value),
                "id": did,
                "flow": flow,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
    log(
        f"[sentinel] Native VM OK (flow={flow} len={len(token)}"
        f"{f' so_len={len(so_token)}' if so_token else ''})"
    )
    return token, so_token


def _solve_via_node_quickjs(
    session: Any,
    did: str,
    *,
    flow: str,
    include_so: bool,
    nav_payload: dict[str, Any],
    timeout_ms: int,
    impersonate: str | None,
    log: Callable[[str], None],
    worker: Optional["SentinelNodeWorker"],
) -> tuple[Optional[str], Optional[str]]:
    """Fallback Node QuickJS — cũng chỉ gọi `/sentinel/req` 1 lần duy nhất cho cả `token` và `so_token`."""
    quickjs_script = _quickjs_script_path()
    if not quickjs_script.exists():
        log(f"[sentinel] QuickJS script not found: {quickjs_script}")
        return None, None

    sdk_file = _ensure_sdk_file(session, timeout_ms, impersonate=impersonate)

    def _action(action: str, payload: dict) -> dict:
        if worker is not None:
            return worker.run_action(
                action=action,
                sdk_file=sdk_file,
                payload=payload,
                timeout_ms=timeout_ms,
            )
        return _run_quickjs_action(
            action=action,
            sdk_file=sdk_file,
            quickjs_script=quickjs_script,
            payload=payload,
            timeout_ms=timeout_ms,
        )

    requirements = _action("requirements", {"device_id": did, **nav_payload})
    request_p = str(requirements.get("request_p") or "").strip()
    if not request_p:
        log("[sentinel] QuickJS requirements did not return request_p")
        return None, None

    challenge = _fetch_sentinel_challenge(
        session,
        device_id=did,
        flow=flow,
        request_p=request_p,
        timeout_ms=timeout_ms,
        impersonate=impersonate,
    )
    c_value = str(challenge.get("token") or "").strip()
    if not c_value:
        log("[sentinel] Challenge token is empty")
        return None, None

    solved = _action(
        "solve",
        {
            "device_id": did,
            "flow": flow,
            "include_so": bool(include_so),
            "request_p": request_p,
            "challenge": challenge,
            **nav_payload,
        },
    )
    final_p = str(solved.get("final_p") or solved.get("p") or "").strip()
    if not final_p:
        log("[sentinel] QuickJS solve did not return final_p")
        return None, None

    t_raw = solved.get("t")
    t_value = "" if t_raw is None else str(t_raw).strip()
    if not t_value:
        log("[sentinel] QuickJS solve did not return valid t")
        return None, None

    token = json.dumps(
        {"p": final_p, "t": t_value, "c": c_value, "id": did, "flow": flow},
        separators=(",", ":"),
        ensure_ascii=False,
    )
    so_raw = solved.get("so_token")
    so_token = str(so_raw).strip() if so_raw else None
    if not so_token:
        so_token = None

    log(
        f"[sentinel] QuickJS OK (flow={flow} p={len(final_p)} t={len(t_value)} c={len(c_value)}"
        f"{f' so={len(so_token)}' if so_token else ''})"
    )
    return token, so_token


def get_sentinel_tokens(
    session: Any,
    device_id: str,
    *,
    flow: str = "authorize_continue",
    include_so: bool = False,
    page_url: str = "https://auth.openai.com/",
    impersonate: str | None = None,
    timeout_ms: int = 45000,
    log: Optional[Callable[[str], None]] = None,
    worker: Optional["SentinelNodeWorker"] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Lấy `(sentinel_token, so_token)` trong **1 lần gọi `/sentinel/req` duy nhất**.

    Thứ tự ưu tiên:
      1. `sentinel_vm.dll` (Rust FFI in-process) — nhanh (~2ms), có synthetic biometrics cho `_so`.
      2. `Node QuickJS` (`openai_sentinel_quickjs.js`) — fallback tự động nếu DLL lỗi/tắt.
    """
    log = log or (lambda m: logger.info(m))
    did = str(device_id or uuid.uuid4())
    imp = impersonate or getattr(session, "_impersonate_token", None)
    nav_payload = _navigator_payload(device_id=did, impersonate=imp, page_url=page_url)

    # 1. Primary: Native Rust VM (`sentinel_vm.dll`)
    try:
        token, so_token = _solve_via_native_vm(
            session,
            did,
            flow=flow,
            nav_payload=nav_payload,
            timeout_ms=timeout_ms,
            impersonate=imp,
            log=log,
        )
        if token:
            _cache_so_token(did, flow, so_token)
            return token, (so_token if include_so else None)
    except Exception as exc:
        log(f"[sentinel] Native VM error, falling back to QuickJS: {exc}")

    # 2. Fallback: Node QuickJS
    try:
        token, so_token = _solve_via_node_quickjs(
            session,
            did,
            flow=flow,
            include_so=True,
            nav_payload=nav_payload,
            timeout_ms=timeout_ms,
            impersonate=imp,
            log=log,
            worker=worker,
        )
        if token:
            _cache_so_token(did, flow, so_token)
            return token, (so_token if include_so else None)
    except Exception as exc:
        log(f"[sentinel] QuickJS error: {exc}")

    return None, None


def get_sentinel_token_via_quickjs(
    session: Any,
    device_id: str,
    *,
    flow: str = "authorize_continue",
    timeout_ms: int = 45000,
    log: Optional[Callable[[str], None]] = None,
    worker: Optional["SentinelNodeWorker"] = None,
) -> Optional[str]:
    """Backward-compatible wrapper: trả `sentinel_token` (và cache sẵn `so_token` cùng `c`)."""
    token, _ = get_sentinel_tokens(
        session,
        device_id,
        flow=flow,
        include_so=True,
        timeout_ms=timeout_ms,
        log=log,
        worker=worker,
    )
    return token


def get_session_observer_token_via_quickjs(
    session: Any,
    device_id: str,
    *,
    flow: str,
    timeout_ms: int = 45000,
    log: Optional[Callable[[str], None]] = None,
    worker: Optional["SentinelNodeWorker"] = None,
) -> Optional[str]:
    """Backward-compatible wrapper: trả `so_token` đã sinh cùng challenge với `get_sentinel_token_via_quickjs`."""
    did = str(device_id or "")
    if did:
        found, cached_so = _pop_cached_so_token(did, flow)
        if found:
            return cached_so

    _, so_token = get_sentinel_tokens(
        session,
        device_id,
        flow=flow,
        include_so=True,
        timeout_ms=timeout_ms,
        log=log,
        worker=worker,
    )
    return so_token
