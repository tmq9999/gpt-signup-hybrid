"""CPA (CLIProxyAPI) Codex OAuth PKCE generator, callback listener & JSON builder.

Implements the exact specification from CLIProxyAPI (`internal/auth/codex/`):
1. Authorize URL format:
   https://auth.openai.com/oauth/authorize
     ?client_id=app_EMoamEEZ73f0CkXaXp7hrann
     &code_challenge=<S256_base64url_nopad>
     &code_challenge_method=S256
     &codex_cli_simplified_flow=true
     &id_token_add_organizations=true
     &prompt=login
     &redirect_uri=http%3A%2F%2Flocalhost%3A1455%2Fauth%2Fcallback
     &response_type=code
     &scope=openid+email+profile+offline_access
     &state=<32_hex_chars>
2. Token exchange at `POST https://auth.openai.com/oauth/token`
3. JWT `id_token` claims parsing (`email`, `chatgpt_account_id`, `chatgpt_plan_type`)
4. CPA filename format: `codex-{sha256(account_id)[:8]}-{email}-{plan}.json`
5. CPA flat JSON schema (`CodexTokenStorage`):
   {
     "id_token": "...",
     "access_token": "...",
     "refresh_token": "...",
     "account_id": "...",
     "last_refresh": "2026-11-28T19:30:00+07:00",
     "email": "...",
     "type": "codex",
     "expired": "2026-12-08T19:30:00+07:00",
     "plan_type": "plus"
   }
6. Async callback server on `localhost:1455/auth/callback` + Pure-HTTP combo OAuth driver.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import random
import re
import secrets
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from .pkce import PKCECodes

_log = logging.getLogger(__name__)

# ── Constants matching CLIProxyAPI internal/auth/codex ─────────────────────

CPA_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CPA_AUTHORIZE_ENDPOINT = "https://auth.openai.com/oauth/authorize"
CPA_TOKEN_ENDPOINT = "https://auth.openai.com/oauth/token"
CPA_CALLBACK_PORT = 1455
CPA_CALLBACK_PATH = "/auth/callback"
CPA_REDIRECT_URI = f"http://localhost:{CPA_CALLBACK_PORT}{CPA_CALLBACK_PATH}"
CPA_SCOPE = "openid email profile offline_access"

DEFAULT_WINDOWS_CPA_AUTHS_DIR = r"D:\GeminiWorkspaceNew\API Proxy Project\CLIProxyAPI\auths"
DOCKER_MOUNT_CPA_AUTHS_DIR = "/cpa_auths"


class CpaCodexError(RuntimeError):
    """Raised when CPA Codex OAuth flow, callback, or token exchange fails."""


def resolve_default_cpa_auths_dir(configured_dir: str | None = None) -> Path:
    """Resolve effective CPA auths directory across Windows host and Docker container.

    In Docker Desktop, `D:/GeminiWorkspaceNew/API Proxy Project/CLIProxyAPI/auths`
    is bind-mounted at `/cpa_auths` (via `CPA_AUTHS_DIR=/cpa_auths`).
    If `configured_dir` is a Windows path (`D:\\...`) while running inside Linux Docker
    where `/cpa_auths` exists, map automatically to `/cpa_auths`.
    """
    env_dir = (os.environ.get("CPA_AUTHS_DIR") or "").strip()
    raw = (configured_dir or "").strip()

    # Running inside Linux container with /cpa_auths mounted:
    # if configured_dir is empty or a Windows drive path (e.g. D:\...), use /cpa_auths.
    if os.name != "nt":
        docker_path = Path(env_dir or DOCKER_MOUNT_CPA_AUTHS_DIR)
        if not raw or re.match(r"^[A-Za-z]:[\\/]", raw):
            return docker_path
        return Path(raw)

    if raw:
        return Path(raw)
    if env_dir:
        return Path(env_dir)
    return Path(DEFAULT_WINDOWS_CPA_AUTHS_DIR)


def display_cpa_auths_dir(configured_dir: str | None = None) -> str:
    """Return user-facing display path for CPA auths dir."""
    raw = (configured_dir or "").strip()
    if raw:
        return raw
    return os.environ.get("CPA_AUTHS_HOST_DIR") or DEFAULT_WINDOWS_CPA_AUTHS_DIR


# ── PKCE & Authorize URL (exact CPA alphabetical query order) ──────────────


def generate_cpa_pkce() -> PKCECodes:
    """Generate PKCE pair matching CLIProxyAPI `internal/auth/codex/pkce.go`:
    96 crypto-random bytes -> 128-char base64url-nopad `code_verifier`,
    SHA-256 -> 43-char base64url-nopad `code_challenge`.
    """
    raw = secrets.token_bytes(96)
    verifier = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return PKCECodes(code_verifier=verifier, code_challenge=challenge)


def generate_cpa_state() -> str:
    """Generate 32-char lowercase hex state (16 random bytes)."""
    return secrets.token_hex(16)


def build_cpa_authorize_url(
    pkce: PKCECodes,
    state: str,
    *,
    client_id: str = CPA_CLIENT_ID,
    redirect_uri: str = CPA_REDIRECT_URI,
    prompt: str | None = "login",
    login_hint: str | None = None,
) -> str:
    """Build exact CPA Codex OAuth authorize URL.

    Go's `url.Values.Encode()` sorts keys alphabetically and encodes spaces as `+`:
      client_id, code_challenge, code_challenge_method, codex_cli_simplified_flow,
      id_token_add_organizations, [login_hint], [prompt], redirect_uri,
      response_type, scope, state
    """
    params: dict[str, str] = {
        "client_id": client_id,
        "code_challenge": pkce.code_challenge,
        "code_challenge_method": "S256",
        "codex_cli_simplified_flow": "true",
        "id_token_add_organizations": "true",
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": CPA_SCOPE,
        "state": state,
    }
    if prompt and prompt.strip():
        params["prompt"] = prompt.strip()
    if login_hint and login_hint.strip():
        params["login_hint"] = login_hint.strip()
    sorted_items = sorted(params.items(), key=lambda kv: kv[0])
    return f"{CPA_AUTHORIZE_ENDPOINT}?{urlencode(sorted_items)}"


# ── JWT Claims & CPA Filename / Storage Schema ─────────────────────────────


def _b64url_decode_json(segment: str) -> dict[str, Any]:
    padded = segment + "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def looks_like_codex_refresh_token(token: Any) -> bool:
    """Validate OpenAI OAuth `refresh_token` (`rt.1....` or valid opaque RT >= 20 chars)."""
    if not isinstance(token, str):
        return False
    cleaned = token.strip()
    if len(cleaned) < 20:
        return False
    if any(ch.isspace() for ch in cleaned):
        return False
    return True


def _validate_cpa_tokens_or_raise(
    *,
    id_token: Any,
    access_token: Any,
    refresh_token: Any,
) -> tuple[str, str, str]:
    """Enforce real OpenAI OAuth `id_token` (signed JWT), `access_token`, and `refresh_token`."""
    rt = str(refresh_token or "").strip()
    at = str(access_token or "").strip()
    idt = str(id_token or "").strip()

    if not looks_like_codex_refresh_token(rt):
        raise CpaCodexError("Thiếu refresh_token chuẩn OAuth — từ chối tạo file CPA JSON lỗi")
    if not at:
        raise CpaCodexError("Thiếu access_token chuẩn OAuth — từ chối tạo file CPA JSON lỗi")

    parts = idt.split(".")
    if len(parts) != 3 or not parts[0] or not parts[1]:
        raise CpaCodexError("Thiếu id_token JWT 3 phần — từ chối tạo file CPA JSON lỗi")
    hdr = _b64url_decode_json(parts[0])
    alg = str(hdr.get("alg") or "").strip().lower()
    if alg == "none" or hdr.get("cpa_synthetic"):
        raise CpaCodexError("id_token không hợp lệ (alg=none / synthetic) — từ chối tạo file CPA JSON lỗi")

    return idt, at, rt


def parse_cpa_id_token_claims(
    id_token: str,
    *,
    fallback_email: str = "",
    fallback_plan: str = "",
    fallback_account_id: str = "",
) -> dict[str, str]:
    """Extract CPA metadata from `id_token` JWT matching `internal/auth/codex/jwt_parser.go`."""
    claims: dict[str, Any] = {}
    if isinstance(id_token, str):
        parts = id_token.split(".")
        if len(parts) == 3:
            claims = _b64url_decode_json(parts[1])

    auth_info = claims.get("https://api.openai.com/auth")
    if not isinstance(auth_info, dict):
        auth_info = {}

    email = str(claims.get("email") or fallback_email or "").strip()
    account_id = str(
        auth_info.get("chatgpt_account_id")
        or claims.get("chatgpt_account_id")
        or fallback_account_id
        or ""
    ).strip()
    plan_type = str(
        auth_info.get("chatgpt_plan_type")
        or claims.get("chatgpt_plan_type")
        or fallback_plan
        or "free"
    ).strip() or "free"

    hash_account_id = ""
    if account_id:
        hash_account_id = hashlib.sha256(account_id.encode("utf-8")).hexdigest()[:8]

    return {
        "email": email,
        "account_id": account_id,
        "plan_type": plan_type,
        "hash_account_id": hash_account_id,
    }


def normalize_cpa_plan_type(plan_type: str) -> str:
    """Match `normalizePlanType` in `internal/auth/codex/filename.go`."""
    cleaned = (plan_type or "").strip()
    if not cleaned:
        return ""
    parts = [p.lower() for p in re.split(r"[^0-9A-Za-z]+", cleaned) if p]
    return "-".join(parts)


def cpa_credential_filename(
    email: str,
    plan_type: str,
    hash_account_id: str = "",
    *,
    include_provider_prefix: bool = True,
) -> str:
    """Match `CredentialFileName` in `internal/auth/codex/filename.go`.

    Format when `hash_account_id` and `plan_type` are present:
      `codex-{hash8}-{email}-{plan}.json`
    """
    cleaned_email = (email or "").strip() or "unknown"
    # Sanitize filesystem-unsafe chars in email if any while preserving @ . - _ +
    cleaned_email = re.sub(r'[<>:"/\\|?*]', "_", cleaned_email)
    plan = normalize_cpa_plan_type(plan_type)
    prefix = "codex-" if include_provider_prefix else ""
    cleaned_hash = (hash_account_id or "").strip()

    if cleaned_hash:
        if not plan:
            return f"{prefix}{cleaned_hash}-{cleaned_email}.json"
        return f"{prefix}{cleaned_hash}-{cleaned_email}-{plan}.json"

    if not plan:
        return f"{prefix}{cleaned_email}.json"
    return f"{prefix}{cleaned_email}-{plan}.json"


def _rfc3339_utc(dt: datetime) -> str:
    """Format timezone-aware datetime as UTC RFC3339 (`YYYY-MM-DDTHH:MM:SSZ`) matching CLIProxyAPI."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_cpa_token_storage(
    tokens: dict[str, Any],
    *,
    fallback_email: str = "",
    fallback_plan: str = "",
    fallback_account_id: str = "",
    fallback_user_id: str = "",
) -> tuple[dict[str, Any], str]:
    """Build `(storage_dict, filename)` matching `CodexTokenStorage` in `internal/auth/codex/token.go`.

    Exact flat JSON structure expected by CLIProxyAPI:
      {
        "id_token": "...",
        "access_token": "...",
        "refresh_token": "...",
        "account_id": "...",
        "last_refresh": "2026-11-30T16:41:14Z",
        "email": "...",
        "type": "codex",
        "expired": "2026-12-10T16:41:14Z",
        "plan_type": "plus",
        "disabled": false
      }
    """
    _ = fallback_user_id
    id_token, access_token, refresh_token = _validate_cpa_tokens_or_raise(
        id_token=tokens.get("id_token"),
        access_token=tokens.get("access_token"),
        refresh_token=tokens.get("refresh_token"),
    )
    expires_in_raw = tokens.get("expires_in")

    # Extract raw JWT payload from access_token if present (for exp, profile, auth claims)
    at_raw_claims: dict[str, Any] = {}
    if access_token and len(access_token.split(".")) == 3:
        at_raw_claims = _b64url_decode_json(access_token.split(".")[1])

    now_epoch = int(time.time())
    at_exp = 0
    try:
        at_exp = int(at_raw_claims.get("exp") or 0)
    except (TypeError, ValueError):
        at_exp = 0

    try:
        if expires_in_raw is not None:
            expires_in = int(expires_in_raw)
        elif at_exp > now_epoch:
            expires_in = at_exp - now_epoch
        else:
            expires_in = 864000
    except (TypeError, ValueError):
        expires_in = 864000
    if expires_in <= 0:
        expires_in = 864000

    claims = parse_cpa_id_token_claims(
        id_token,
        fallback_email=fallback_email,
        fallback_plan=fallback_plan,
        fallback_account_id=fallback_account_id,
    )
    # Also check access_token JWT if account_id or email was missing in id_token
    if (not claims["account_id"] or not claims["email"]) and access_token:
        profile_claims = at_raw_claims.get("https://api.openai.com/profile")
        prof_email = str(profile_claims.get("email") or "").strip() if isinstance(profile_claims, dict) else ""
        at_claims = parse_cpa_id_token_claims(
            access_token,
            fallback_email=claims["email"] or prof_email,
            fallback_plan=claims["plan_type"],
            fallback_account_id=claims["account_id"],
        )
        if not claims["email"] and at_claims["email"]:
            claims["email"] = at_claims["email"]
        if not claims["account_id"] and at_claims["account_id"]:
            claims["account_id"] = at_claims["account_id"]
            claims["hash_account_id"] = at_claims["hash_account_id"]
        if claims["plan_type"] == "free" and at_claims["plan_type"] != "free":
            claims["plan_type"] = at_claims["plan_type"]

    now = datetime.now(timezone.utc)
    expired_dt = now + timedelta(seconds=expires_in)

    storage: dict[str, Any] = {
        "id_token": id_token,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "account_id": claims["account_id"],
        "last_refresh": _rfc3339_utc(now),
        "email": claims["email"],
        "type": "codex",
        "expired": _rfc3339_utc(expired_dt),
        "plan_type": claims["plan_type"],
        "disabled": False,
    }
    filename = cpa_credential_filename(
        email=claims["email"],
        plan_type=claims["plan_type"],
        hash_account_id=claims["hash_account_id"],
        include_provider_prefix=True,
    )
    return storage, filename


def save_cpa_auth_file(
    storage: dict[str, Any],
    *,
    filename: str | None = None,
    auths_dir: str | Path | None = None,
) -> Path:
    """Atomically write CPA credential JSON file into `auths_dir` (refuses incomplete tokens)."""
    _validate_cpa_tokens_or_raise(
        id_token=storage.get("id_token"),
        access_token=storage.get("access_token"),
        refresh_token=storage.get("refresh_token"),
    )

    target_dir = resolve_default_cpa_auths_dir(str(auths_dir) if auths_dir else None)
    target_dir.mkdir(parents=True, exist_ok=True)

    if not filename:
        email = str(storage.get("email") or "unknown")
        plan_type = str(storage.get("plan_type") or "free")
        account_id = str(storage.get("account_id") or "")
        hash8 = hashlib.sha256(account_id.encode("utf-8")).hexdigest()[:8] if account_id else ""
        filename = cpa_credential_filename(email, plan_type, hash8)

    dst = target_dir / filename
    payload = json.dumps(storage, ensure_ascii=False)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{filename}.tmp.",
        suffix=".part",
        dir=str(target_dir),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dst)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return dst


# ── Callback URL Parser & Token Exchange ───────────────────────────────────


def parse_cpa_callback_input(raw_input: str) -> tuple[str, str]:
    """Parse callback URL (`http://localhost:1455/auth/callback?code=...&state=...`),
    query string (`code=...&state=...`), or raw authorization code.

    Returns `(code, state)`. Raises `CpaCodexError` if invalid or OAuth error present.
    """
    text = (raw_input or "").strip()
    if not text:
        raise CpaCodexError("Callback URL hoặc code trống")

    if text.startswith("http://") or text.startswith("https://") or "?" in text or "code=" in text or "error=" in text:
        parsed = urlparse(text if "://" in text else f"http://localhost:1455/auth/callback?{text.lstrip('?')}")
        qs = parse_qs(parsed.query)
        err = (qs.get("error") or [""])[0].strip()
        if err:
            err_desc = (qs.get("error_description") or [""])[0].strip()
            raise CpaCodexError(f"OAuth callback error: {err} ({err_desc})" if err_desc else f"OAuth callback error: {err}")
        code = (qs.get("code") or [""])[0].strip()
        state = (qs.get("state") or [""])[0].strip()
        if not code:
            raise CpaCodexError("Không tìm thấy tham số `code=` trong callback URL")
        return code, state

    # Raw code only
    return text, ""


async def exchange_cpa_code_for_tokens(
    code: str,
    pkce: PKCECodes,
    *,
    redirect_uri: str = CPA_REDIRECT_URI,
    client_id: str = CPA_CLIENT_ID,
    proxy: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Exchange authorization `code` + `pkce.code_verifier` at `https://auth.openai.com/oauth/token`."""
    if not code or not code.strip():
        raise CpaCodexError("Authorization code trống")

    form_data = {
        "grant_type": "authorization_code",
        "client_id": client_id,
        "code": code.strip(),
        "redirect_uri": redirect_uri,
        "code_verifier": pkce.code_verifier,
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }

    from curl_cffi.requests import AsyncSession
    from user_agent_profile import CURL_IMPERSONATE_PRIMARY
    from web.proxy_format import normalize_curl_proxy

    norm_proxy = normalize_curl_proxy(proxy) if proxy else None
    proxies = {"http": norm_proxy, "https": norm_proxy} if norm_proxy else None

    resp = None
    last_exc: Exception | None = None
    for attempt in range(1, 4):
        async with AsyncSession(impersonate=CURL_IMPERSONATE_PRIMARY, proxies=proxies) as sess:
            try:
                resp = await sess.post(
                    CPA_TOKEN_ENDPOINT,
                    data=urlencode(form_data),
                    headers=headers,
                    timeout=timeout,
                )
            except Exception as exc:
                last_exc = exc
                if attempt < 3:
                    await asyncio.sleep(1.5)
                    continue
                raise CpaCodexError(f"Token exchange network error: {exc}") from exc

        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
            await asyncio.sleep(1.5)
            continue
        break

    if resp is None:
        raise CpaCodexError(f"Token exchange failed: {last_exc}")

    if resp.status_code != 200:
        snippet = (resp.text or "")[:300]
        raise CpaCodexError(f"Token exchange failed: HTTP {resp.status_code} — {snippet}")

    try:
        body = resp.json()
    except Exception as exc:
        raise CpaCodexError(f"Token response JSON invalid: {exc}") from exc

    if not isinstance(body, dict):
        raise CpaCodexError("Token response is not a JSON object")

    _validate_cpa_tokens_or_raise(
        id_token=body.get("id_token"),
        access_token=body.get("access_token"),
        refresh_token=body.get("refresh_token"),
    )
    return body


# ── Pure-HTTP Automated CPA Codex OAuth Login ──────────────────────────────


def _cpa_jar_cookie_value(session: Any, name: str, domain_substr: str = "") -> str:
    """Safely read cookie `name` from curl_cffi jar (avoids CookieConflict across domains)."""
    needle_dom = domain_substr.lower().lstrip(".")
    for ck in getattr(session.cookies, "jar", ()):
        if getattr(ck, "name", None) != name:
            continue
        val = getattr(ck, "value", None)
        if not val:
            continue
        if needle_dom:
            dom = (getattr(ck, "domain", "") or "").lower().lstrip(".")
            if dom != needle_dom and not dom.endswith("." + needle_dom):
                continue
        return str(val)
    return ""


def _clear_domain_cookies(session: Any, domain_substr: str) -> None:
    """Clear cookies for a given domain substring from curl_cffi jar without raising."""
    needle_dom = domain_substr.lower().lstrip(".")
    jar = getattr(session.cookies, "jar", None)
    if jar is None:
        return
    try:
        to_remove = []
        for ck in list(jar):
            dom = (getattr(ck, "domain", "") or "").lower().lstrip(".")
            if dom == needle_dom or dom.endswith("." + needle_dom):
                to_remove.append((getattr(ck, "domain", ""), getattr(ck, "path", "/"), getattr(ck, "name", "")))
        for dom, path, name in to_remove:
            try:
                jar.clear(dom, path, name)
            except Exception:
                pass
    except Exception:
        pass


def _attach_cpa_sentinel(
    headers: dict[str, str],
    session: Any,
    device_id: str,
    flow: str,
    page_url: str,
    log: Callable[[str], None],
) -> None:
    """Attach BOTH `openai-sentinel-token` and `openai-sentinel-so-token` from one `/sentinel/req`."""
    from request_phase import _get_sentinel_tokens_pair

    try:
        token, so_token = _get_sentinel_tokens_pair(
            session,
            device_id,
            flow,
            log,
            include_so=True,
            page_url=page_url,
        )
        if token:
            headers["openai-sentinel-token"] = token
        if so_token:
            headers["openai-sentinel-so-token"] = so_token
    except Exception as exc:
        log(f"[cpa-oauth] sentinel mint note ({flow}): {exc}")


def _read_auth_session_cookie_raw(session: Any) -> str:
    """Read `oai-client-auth-session` cookie from jar (handling chunked `.0`, `.1` if split)."""
    base_name = "oai-client-auth-session"
    prefix = base_name + "."
    base_val = ""
    chunks: dict[int, str] = {}
    for ck in getattr(session.cookies, "jar", ()):
        name = getattr(ck, "name", "") or ""
        val = getattr(ck, "value", "") or ""
        if not val:
            continue
        if name == base_name:
            base_val = str(val)
        elif name.startswith(prefix):
            try:
                idx = int(name[len(prefix):])
                chunks[idx] = str(val)
            except ValueError:
                continue
    if base_val:
        return base_val
    if chunks:
        return "".join(chunks[k] for k in sorted(chunks))
    return ""


def _extract_auth_cookie_json(session: Any, fallback_state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Decode `oai-client-auth-session` cookie segments (`parts[1]` or `parts[0]`) from `auth.openai.com`."""
    merged: dict[str, Any] = {}
    if isinstance(fallback_state, dict):
        merged.update(fallback_state)

    raw = _read_auth_session_cookie_raw(session)
    if raw:
        parts = raw.split(".")
        # Check segment 1 first (JWT-like), then segment 0 (signed cookie format), then any other segment
        order = (parts[1:2] + parts[:1] + parts[2:]) if len(parts) > 1 else parts
        for seg in order:
            data = _b64url_decode_json(seg)
            if isinstance(data, dict) and data:
                merged.update(data)
    return merged


def _extract_next_url(resp: Any, body: dict[str, Any] | None = None) -> str:
    """Extract `continue_url` or `page.payload.url` or `Location` header from an auth.openai.com response."""
    data = body
    if data is None and resp is not None:
        try:
            data = resp.json()
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}

    cont = str(data.get("continue_url") or "").strip()
    if cont:
        return cont

    page = data.get("page")
    if isinstance(page, dict):
        payload = page.get("payload")
        if isinstance(payload, dict):
            purl = str(payload.get("url") or "").strip()
            if purl:
                return purl

    if resp is not None:
        loc = str((getattr(resp, "headers", {}) or {}).get("Location") or "").strip()
        if loc:
            return loc
    return ""


def _extract_totp_factor_id(
    payload: dict[str, Any],
    continue_url: str,
    auth_cookie_data: dict[str, Any],
) -> str:
    """Extract TOTP `factor_id` from response JSON `oai-client-auth-session`, cookie, or `/mfa-challenge/<id>` URL."""
    sources: list[dict[str, Any]] = []
    raw_as = payload.get("oai-client-auth-session") if isinstance(payload, dict) else None
    if isinstance(raw_as, dict):
        sources.append(raw_as)
    if isinstance(auth_cookie_data, dict):
        sources.append(auth_cookie_data)

    for src in sources:
        for key in ("mfa_challenge_factors", "mfa_factors"):
            factors = src.get(key)
            if isinstance(factors, list):
                for item in factors:
                    if not isinstance(item, dict):
                        continue
                    ftype = str(item.get("factor_type") or item.get("type") or "").strip().lower()
                    fid = str(item.get("id") or "").strip()
                    if fid and (not ftype or ftype == "totp"):
                        return fid

    for candidate_url in (continue_url, _extract_next_url(None, payload)):
        if "/mfa-challenge/" in candidate_url:
            tail = candidate_url.split("/mfa-challenge/", 1)[1].split("?", 1)[0].split("/", 1)[0].strip()
            if tail:
                return tail
    return ""


def _resolve_codex_interstitial(
    session: Any,
    current_url: str,
    html_body: str,
    device_id: str,
    auth_state_hint: dict[str, Any],
    log: Callable[[str], None],
) -> str:
    """Resolve `/choose-an-account`, `/workspace`, `/consent`, `/sign-in-with-chatgpt/codex/consent`,
    `/organization`, or `/about-you` interstitial stops on `auth.openai.com` during Codex OAuth redirect chain.
    """
    from request_phase import _FIRST_NAMES, _LAST_NAMES, _auth_flow_headers, _common_headers

    path = urlparse(current_url).path.rstrip("/").lower()
    auth_cookie_data = _extract_auth_cookie_json(session, fallback_state=auth_state_hint)
    # Next.js RSC Flight scripts embed backslash-escaped JSON (`\"workspaces\":[{\"id\":\"...\"}]`)
    unescaped_html = (html_body or "").replace('\\"', '"').replace("\\/", "/")

    def _with_interstitial_headers(ref_url: str, sentinel_flow: str = "authorize_continue") -> dict[str, str]:
        hdrs = _common_headers(ref_url, session=session)
        hdrs["Content-Type"] = "application/json"
        hdrs.update(_auth_flow_headers(session))
        if device_id:
            hdrs["oai-device-id"] = device_id
        _attach_cpa_sentinel(hdrs, session, device_id, sentinel_flow, ref_url, log)
        return hdrs

    # 0. /about-you -> POST /api/accounts/create_account
    if path.endswith("/about-you"):
        full_name = f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"
        headers = _with_interstitial_headers(current_url, "oauth_create_account")
        try:
            resp = session.post(
                "https://auth.openai.com/api/accounts/create_account",
                headers=headers,
                json={"name": full_name, "birthdate": "1999-05-14"},
                timeout=30,
            )
            if resp.status_code == 200:
                cont = _extract_next_url(resp)
                if cont:
                    log(f"[cpa-oauth] resolved /about-you -> {cont.split('?')[0]!r}")
                    return cont
            else:
                log(f"[cpa-oauth] create_account HTTP {resp.status_code}: {(resp.text or '')[:160]}")
        except Exception as exc:
            log(f"[cpa-oauth] /about-you error: {exc}")

    # 1. /choose-an-account -> POST /api/accounts/session/select
    if path.endswith("/choose-an-account"):
        m = re.search(r'"(us_[A-Za-z0-9_-]{10,})"', unescaped_html)
        sid = m.group(1) if m else str(auth_cookie_data.get("session_id") or "").strip()
        if sid:
            headers = _with_interstitial_headers(current_url, "authorize_continue")
            try:
                resp = session.post(
                    "https://auth.openai.com/api/accounts/session/select",
                    headers=headers,
                    json={"session_id": sid},
                    timeout=20,
                )
                if resp.status_code == 200:
                    cont = _extract_next_url(resp)
                    if cont:
                        log(f"[cpa-oauth] resolved /choose-an-account ({sid[:12]}...)")
                        return cont
                else:
                    log(f"[cpa-oauth] session/select HTTP {resp.status_code}: {(resp.text or '')[:160]}")
            except Exception as exc:
                log(f"[cpa-oauth] /choose-an-account select error: {exc}")

    # 2. /workspace, /consent, /sign-in-with-chatgpt/codex/consent -> POST /api/accounts/workspace/select
    if any(seg in path for seg in ("/workspace", "/consent", "/codex")):
        ws_id = ""
        workspaces = auth_cookie_data.get("workspaces") or []
        if isinstance(workspaces, list) and workspaces:
            for item in workspaces:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or item.get("name") or "")
                if item.get("is_personal") or "personal" in title.lower():
                    ws_id = str(item.get("id") or "").strip()
                    if ws_id:
                        break
            if not ws_id and isinstance(workspaces[0], dict):
                ws_id = str(workspaces[0].get("id") or "").strip()

        if not ws_id:
            m_ws = re.search(r'"workspace_id"\s*:\s*"([^"]+)"', unescaped_html)
            if m_ws:
                ws_id = m_ws.group(1).strip()
        if not ws_id:
            m_ws2 = re.search(r'"workspaces"\s*:\s*\[\s*\{\s*"id"\s*:\s*"([^"]+)"', unescaped_html)
            if m_ws2:
                ws_id = m_ws2.group(1).strip()
        if not ws_id:
            m_ws3 = re.search(r'"(ws-[A-Za-z0-9_-]{8,})"', unescaped_html)
            if m_ws3:
                ws_id = m_ws3.group(1).strip()

        if not ws_id:
            log(f"[cpa-oauth] WARNING: không tìm thấy workspace_id tại {path} (cookie keys={list(auth_cookie_data.keys())})")
        else:
            headers = _with_interstitial_headers(current_url, "authorize_continue")
            try:
                resp = session.post(
                    "https://auth.openai.com/api/accounts/workspace/select",
                    headers=headers,
                    json={"workspace_id": ws_id},
                    timeout=20,
                )
                if resp.status_code == 200:
                    rdata = resp.json() or {}
                    if isinstance(rdata.get("oai-client-auth-session"), dict):
                        auth_state_hint.update(rdata["oai-client-auth-session"])
                    cont = _extract_next_url(resp, rdata)
                    page_type = str(((rdata.get("page") or {}).get("type") or "")).strip()
                    log(f"[cpa-oauth] workspace/select OK (ws={ws_id[:12]}...) -> page={page_type!r} cont={cont[:70]!r}")

                    # Check if server immediately asks for organization_select in JSON data
                    orgs = ((rdata.get("data") or {}).get("orgs") or []) if isinstance(rdata.get("data"), dict) else []
                    if (page_type == "organization_select" or "organization" in cont) and isinstance(orgs, list) and orgs:
                        first_org = orgs[0] if isinstance(orgs[0], dict) else {}
                        org_id = str(first_org.get("id") or "").strip()
                        projects = first_org.get("projects") or []
                        proj_id = ""
                        if isinstance(projects, list) and projects and isinstance(projects[0], dict):
                            proj_id = str(projects[0].get("id") or "").strip()
                        if org_id:
                            org_body: dict[str, str] = {"org_id": org_id}
                            if proj_id:
                                org_body["project_id"] = proj_id
                            org_headers = _with_interstitial_headers(current_url, "authorize_continue")
                            resp_org = session.post(
                                "https://auth.openai.com/api/accounts/organization/select",
                                headers=org_headers,
                                json=org_body,
                                timeout=20,
                            )
                            if resp_org.status_code == 200:
                                org_cont = _extract_next_url(resp_org)
                                if org_cont:
                                    log(f"[cpa-oauth] organization/select OK (org={org_id[:12]}...)")
                                    return org_cont
                            else:
                                log(f"[cpa-oauth] organization/select HTTP {resp_org.status_code}: {(resp_org.text or '')[:160]}")
                    if cont:
                        return cont
                else:
                    log(f"[cpa-oauth] workspace/select HTTP {resp.status_code}: {(resp.text or '')[:200]}")
            except Exception as exc:
                log(f"[cpa-oauth] workspace/select error: {exc}")

    # 3. /organization -> POST /api/accounts/organization/select
    if "/organization" in path:
        org_id = ""
        proj_id = ""
        orgs = auth_cookie_data.get("orgs") or []
        if isinstance(orgs, list) and orgs and isinstance(orgs[0], dict):
            org_id = str(orgs[0].get("id") or "").strip()
            projs = orgs[0].get("projects") or []
            if isinstance(projs, list) and projs and isinstance(projs[0], dict):
                proj_id = str(projs[0].get("id") or "").strip()
        if not org_id:
            m_org = re.search(r'"(org-[A-Za-z0-9_-]{10,})"', unescaped_html)
            if m_org:
                org_id = m_org.group(1)
        if not proj_id:
            m_proj = re.search(r'"(proj_[A-Za-z0-9_-]{10,})"', unescaped_html)
            if m_proj:
                proj_id = m_proj.group(1)
        if org_id:
            headers = _with_interstitial_headers(current_url, "authorize_continue")
            org_body = {"org_id": org_id}
            if proj_id:
                org_body["project_id"] = proj_id
            try:
                resp = session.post(
                    "https://auth.openai.com/api/accounts/organization/select",
                    headers=headers,
                    json=org_body,
                    timeout=20,
                )
                if resp.status_code == 200:
                    cont = _extract_next_url(resp)
                    if cont:
                        log(f"[cpa-oauth] resolved /organization ({org_id[:12]}...)")
                        return cont
                else:
                    log(f"[cpa-oauth] organization/select HTTP {resp.status_code}: {(resp.text or '')[:160]}")
            except Exception as exc:
                log(f"[cpa-oauth] /organization select error: {exc}")

    return ""


class _CpaPhoneGateError(CpaCodexError):
    """Account is permanently gated by `/add-phone` on Codex OAuth PKCE."""


class _CpaStepUpGate(CpaCodexError):
    """Stage 1 Direct Codex PKCE hit email OTP without auto-mailbox or no callback; triggers Stage 2 SSO handoff."""


def _resolve_cpa_auto_mail_provider(target_email: str, log: Callable[[str], None]) -> Any:
    """Resolve `OutlookCascadeProvider` or `WorkerMailProvider` from SQLite if `target_email` exists."""
    try:
        from config import load_settings
        from db import get_engine
        from db.repositories import ComboRepository
        from mail_providers import OutlookCascadeProvider, OutlookCombo, WorkerMailProvider

        eng = get_engine()
        combo_repo = ComboRepository(eng)
        row = combo_repo.get_by_email(target_email)
        if row is None:
            with eng.get_connection() as conn:
                r = conn.execute(
                    "SELECT email, password, refresh_token, client_id "
                    "FROM outlook_combos WHERE lower(email) = lower(?) LIMIT 1",
                    (target_email,),
                ).fetchone()
                if r is not None:
                    row = {
                        "email": r[0],
                        "password": r[1],
                        "refresh_token": r[2],
                        "client_id": r[3],
                    }
        settings = load_settings()
        if row and str(row.get("refresh_token") or "").startswith("M.C") and row.get("client_id"):
            combo_obj = OutlookCombo(
                email=str(row["email"]),
                password=str(row.get("password") or ""),
                refresh_token=str(row["refresh_token"]),
                client_id=str(row["client_id"]),
            )
            log("[cpa-oauth] auto-resolved OutlookCascadeProvider from SQLite")
            return OutlookCascadeProvider(
                combo=combo_obj,
                state_dir=settings.runtime_dir / "outlook_state",
                proxy=None,
                combo_repo=combo_repo,
            )
        if getattr(settings, "worker_logs_url", None):
            with eng.get_connection() as conn:
                ic = conn.execute(
                    "SELECT 1 FROM icloud_emails WHERE lower(email) = lower(?) LIMIT 1",
                    (target_email,),
                ).fetchone()
            if ic is not None:
                log("[cpa-oauth] auto-resolved WorkerMailProvider from SQLite")
                return WorkerMailProvider(
                    logs_url=settings.worker_logs_url,
                    api_key=getattr(settings, "worker_api_key", None),
                )
    except Exception as exc:
        log(f"[cpa-oauth] auto mail_provider lookup note: {exc}")
    return None


def _run_cpa_email_otp_verify(
    session: Any,
    email: str,
    device_id: str,
    auth_state_hint: dict[str, Any],
    log: Callable[[str], None],
) -> str:
    """Attempt post-auth email OTP verification (`email_otp_send` -> `/email-verification`)
    using an auto-resolved mail provider. Raises `_CpaStepUpGate` if no mail provider exists.
    """
    from request_phase import _auth_flow_headers, _common_headers, _step_verify_otp

    provider = _resolve_cpa_auto_mail_provider(email, log)
    if provider is None:
        raise _CpaStepUpGate(
            "Tài khoản yêu cầu mã OTP email phụ trên Codex OAuth nhưng không có hộp thư tự động"
        )

    log("[cpa-oauth] sending post-auth email OTP...")
    otp_send_headers = _common_headers("https://auth.openai.com/email-verification", session=session)
    otp_send_headers.update(_auth_flow_headers(session))
    if device_id:
        otp_send_headers["oai-device-id"] = device_id
    r_send = session.get(
        "https://auth.openai.com/api/accounts/email-otp/send",
        headers=otp_send_headers,
        timeout=30,
    )
    if r_send.status_code >= 400:
        pl_headers = _common_headers("https://auth.openai.com/email-verification", session=session)
        pl_headers["Content-Type"] = "application/json"
        pl_headers.update(_auth_flow_headers(session))
        session.post(
            "https://auth.openai.com/api/accounts/passwordless/send-otp",
            headers=pl_headers,
            json={},
            timeout=30,
        )
    started_at = datetime.now(timezone.utc)
    loop = asyncio.new_event_loop()
    try:
        otp_code = loop.run_until_complete(
            provider.poll_otp(
                recipient=email,
                started_at=started_at,
                timeout_seconds=90.0,
                poll_interval_seconds=3.0,
                log=log,
            )
        )
    finally:
        loop.close()

    if not otp_code:
        raise _CpaStepUpGate("post_auth_email_verification (không lấy được mã OTP từ hộp thư)")

    otp_data = _step_verify_otp(session, otp_code, device_id, log)
    if isinstance(otp_data, dict) and isinstance(otp_data.get("oai-client-auth-session"), dict):
        auth_state_hint.update(otp_data["oai-client-auth-session"])
    cont = _extract_next_url(None, otp_data if isinstance(otp_data, dict) else {})
    log(f"[cpa-oauth] email OTP verified -> cont={cont.split('?')[0]!r}")
    return cont


def _follow_cpa_redirect_chain(
    session: Any,
    start_url: str,
    device_id: str,
    auth_state_hint: dict[str, Any],
    log: Callable[[str], None],
    *,
    email: str = "",
) -> tuple[str, str]:
    """Follow `auth.openai.com` redirects (`allow_redirects=False`) until a Location
    pointing to `localhost:1455/auth/callback` (or containing `code=` & `state=`) is reached.

    Returns `(callback_url, final_url)`. Never connects to `localhost:1455`.
    """
    from request_phase import _session_ua_headers

    current = start_url
    for hop in range(1, 18):
        if ("localhost:1455" in current or CPA_CALLBACK_PATH in current) and (
            "code=" in current or "error=" in current
        ):
            return current, current

        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://auth.openai.com/",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
            **_session_ua_headers(session),
        }
        resp = session.get(current, headers=headers, timeout=30, allow_redirects=False)

        if resp.status_code in (301, 302, 303, 307, 308):
            location = (resp.headers.get("Location") or "").strip()
            if not location:
                log(f"[cpa-oauth] hop {hop}: HTTP {resp.status_code} without Location at {current.split('?')[0]}")
                break
            if location.startswith("/"):
                parsed = urlparse(current)
                location = f"{parsed.scheme}://{parsed.netloc}{location}"
            elif not location.startswith("http"):
                location = urljoin(current, location)
            if ("localhost:1455" in location or CPA_CALLBACK_PATH in location) and (
                "code=" in location or "error=" in location
            ):
                log(f"[cpa-oauth] hop {hop}: captured callback redirect!")
                return location, location
            log(f"[cpa-oauth] hop {hop}: {resp.status_code} -> {location.split('?')[0]}")
            current = location
            continue

        if resp.status_code == 200:
            path_only = current.split("?")[0]
            log(f"[cpa-oauth] hop {hop}: HTTP 200 at {path_only}")
            if "/add-phone" in path_only.lower() or "phone-verification" in path_only.lower():
                raise _CpaPhoneGateError(
                    "Tài khoản yêu cầu xác minh SĐT (/add-phone) trên Codex OAuth — không thể lấy refresh_token"
                )
            if "/email-verification" in path_only.lower() and email:
                otp_cont = _run_cpa_email_otp_verify(session, email, device_id, auth_state_hint, log)
                if otp_cont:
                    current = urljoin("https://auth.openai.com", otp_cont) if otp_cont.startswith("/") else otp_cont
                    continue
            next_url = _resolve_codex_interstitial(
                session,
                current,
                resp.text or "",
                device_id,
                auth_state_hint,
                log,
            )
            if next_url:
                if next_url.startswith("/"):
                    parsed = urlparse(current)
                    next_url = f"{parsed.scheme}://{parsed.netloc}{next_url}"
                elif not next_url.startswith("http"):
                    next_url = urljoin(current, next_url)
                current = next_url
                continue
            break

        log(f"[cpa-oauth] hop {hop}: unexpected HTTP {resp.status_code} at {current.split('?')[0]}")
        break

    return "", current


def _cpa_follow_initial_authorize(
    session: Any,
    authorize_url: str,
    nav_headers: dict[str, str],
) -> tuple[str, str]:
    """Follow initial authorize GET hop-by-hop so we never connect to localhost:1455 and catch Location early."""
    current = authorize_url
    last_body = ""
    for _ in range(10):
        resp = session.get(current, headers=nav_headers, timeout=30, allow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = (resp.headers.get("Location") or "").strip()
            if not loc:
                return "", current
            if loc.startswith("/"):
                parsed = urlparse(current)
                loc = f"{parsed.scheme}://{parsed.netloc}{loc}"
            elif not loc.startswith("http"):
                loc = urljoin(current, loc)
            if ("localhost:1455" in loc or CPA_CALLBACK_PATH in loc) and ("code=" in loc or "error=" in loc):
                return loc, loc
            current = loc
            continue
        last_body = resp.text or ""
        return "", current
    _ = last_body
    return "", current


async def acquire_cpa_codex_pure_request(
    *,
    email: str,
    password: str,
    secret: str | None = None,
    proxy: str | None = None,
    auths_dir: str | Path | None = None,
    fallback_plan: str = "",
    fallback_account_id: str = "",
    log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Execute Pure-HTTP CPA Codex OAuth PKCE flow for `email|password|secret`:
    - Stage 1 (Direct Codex OAuth PKCE, no `prompt=login`/`login_hint`): full Sentinel (`token` + `so_token`),
      409 `invalid_state` cookie-reset recovery, `/authorize/continue`, `/password/verify`, TOTP MFA,
      optional auto-mail OTP, and `/workspace/select` -> `localhost:1455/auth/callback?code=...`.
    - Stage 2 (ChatGPT Web SSO -> Codex OAuth PKCE Live-Session Handoff): when Stage 1 encounters a post-auth
      step-up gate (`email_otp_send` without auto-mailbox or no callback), logs in cleanly via `chatgpt.com`
      NextAuth on the same `curl_cffi` session and then navigates Codex `authorize_url` (`prompt=None`) to reuse
      the live `auth.openai.com` SSO session and mint a real `/oauth/token` `refresh_token`.
    - Never creates files without a real `refresh_token` (`rt.1....`), `access_token`, and signed JWT `id_token`.
    """
    from request_phase import (
        USER_AGENT,
        _IMPERSONATE_CANDIDATES,
        _auth_flow_headers,
        _common_headers,
        _consume_callback,
        _create_session,
        _is_rotatable_error,
        _step_csrf,
        _step_follow_redirects,
    )
    from totp_helper import generate_code as _generate_totp
    from user_agent_profile import (
        SEC_CH_UA as _SEC_CH_UA,
        SEC_CH_UA_MOBILE as _SEC_CH_UA_MOBILE,
        SEC_CH_UA_PLATFORM as _SEC_CH_UA_PLATFORM,
    )

    def _complete_mfa_if_needed(
        session: Any,
        device_id: str,
        page_type: str,
        continue_url: str,
        prev_data: dict[str, Any],
        auth_state_hint: dict[str, Any],
    ) -> tuple[str, str]:
        if "mfa" not in page_type.lower() and "mfa" not in continue_url.lower():
            return page_type, continue_url
        if not secret:
            raise CpaCodexError("Tài khoản yêu cầu 2FA nhưng thiếu TOTP secret")
        cookie_snapshot = _extract_auth_cookie_json(session, fallback_state=auth_state_hint)
        challenge_id = _extract_totp_factor_id(prev_data, continue_url, cookie_snapshot)
        if not challenge_id:
            raise CpaCodexError(f"Không tìm thấy MFA challenge_id trong {continue_url[:100]}")

        mfa_referer = (
            urljoin("https://auth.openai.com", continue_url)
            if continue_url
            else f"https://auth.openai.com/mfa-challenge/{challenge_id}"
        )
        mfa_headers = _common_headers(mfa_referer, session=session)
        mfa_headers["Content-Type"] = "application/json"
        mfa_headers.update(_auth_flow_headers(session))
        if device_id:
            mfa_headers["oai-device-id"] = device_id
        _attach_cpa_sentinel(mfa_headers, session, device_id, "authorize_continue", mfa_referer, log)

        issue_resp = session.post(
            "https://auth.openai.com/api/accounts/mfa/issue_challenge",
            headers=mfa_headers,
            json={"id": challenge_id, "type": "totp", "force_fresh_challenge": False},
            timeout=20,
        )
        if issue_resp.status_code not in (200, 201, 202, 204):
            log(f"[cpa-oauth] mfa/issue_challenge HTTP {issue_resp.status_code}: {(issue_resp.text or '')[:160]}")

        totp_code = _generate_totp(secret)
        mfa_verify_headers = _common_headers(mfa_referer, session=session)
        mfa_verify_headers["Content-Type"] = "application/json"
        mfa_verify_headers.update(_auth_flow_headers(session))
        if device_id:
            mfa_verify_headers["oai-device-id"] = device_id
        _attach_cpa_sentinel(mfa_verify_headers, session, device_id, "authorize_continue", mfa_referer, log)

        mfa_resp = session.post(
            "https://auth.openai.com/api/accounts/mfa/verify",
            headers=mfa_verify_headers,
            json={"id": challenge_id, "type": "totp", "code": totp_code},
            timeout=30,
        )
        if mfa_resp.status_code != 200:
            raise CpaCodexError(
                f"MFA verify failed: HTTP {mfa_resp.status_code} — {(mfa_resp.text or '')[:200]}"
            )
        mfa_data = mfa_resp.json() or {}
        if isinstance(mfa_data.get("oai-client-auth-session"), dict):
            auth_state_hint.update(mfa_data["oai-client-auth-session"])
        new_pt = str(((mfa_data.get("page") or {}).get("type") or "")).strip()
        new_cont = _extract_next_url(mfa_resp, mfa_data) or continue_url
        log(f"[cpa-oauth] MFA verified -> page={new_pt!r} cont={new_cont.split('?')[0]!r}")
        return new_pt, new_cont

    def _sync_stage1_direct_pkce() -> tuple[str, PKCECodes, str, str]:
        pkce = generate_cpa_pkce()
        state = generate_cpa_state()
        authorize_url = build_cpa_authorize_url(pkce, state, prompt=None, login_hint=None)
        log(f"[cpa-oauth] Stage 1 direct PKCE (state={state[:8]}...)")

        nav_headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "User-Agent": USER_AGENT,
            "sec-ch-ua": _SEC_CH_UA,
            "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
        }

        session = None
        device_id = str(uuid.uuid4())
        landing = ""
        last_exc: BaseException | None = None

        for idx, imp in enumerate(_IMPERSONATE_CANDIDATES):
            sess = _create_session(proxy=proxy, impersonate=imp)
            try:
                did = str(uuid.uuid4())
                try:
                    sess.cookies.set("oai-did", did, domain="auth.openai.com", path="/")
                except Exception:
                    pass
                cb_early, landing = _cpa_follow_initial_authorize(sess, authorize_url, nav_headers)
                if cb_early:
                    session = sess
                    return cb_early, pkce, state, authorize_url
                device_id = _cpa_jar_cookie_value(sess, "oai-did", "auth.openai.com") or did
                session = sess
                break
            except Exception as exc:
                last_exc = exc
                try:
                    sess.close()
                except Exception:
                    pass
                if _is_rotatable_error(exc) and idx < len(_IMPERSONATE_CANDIDATES) - 1:
                    continue
                raise CpaCodexError(f"CPA OAuth init failed: {exc}") from exc

        if session is None:
            raise CpaCodexError(f"CPA OAuth bootstrap failed: {last_exc}")

        try:
            log(f"[cpa-oauth] landing: {landing.split('?')[0]}")
            auth_state_hint: dict[str, Any] = {}

            try:
                session.get(
                    "https://sentinel.openai.com/backend-api/sentinel/sdk.js",
                    headers={"Referer": landing or "https://auth.openai.com/"},
                    timeout=15,
                )
            except Exception:
                pass

            # Submit email via authorize/continue (with 409 invalid_state clean cookie-reset retry)
            if "/log-in/password" not in landing and "/mfa-challenge" not in landing:
                ac_resp = None
                for ac_try in range(2):
                    ac_ref = landing or "https://auth.openai.com/log-in"
                    ac_headers = _common_headers(ac_ref, session=session)
                    ac_headers["Content-Type"] = "application/json"
                    ac_headers.update(_auth_flow_headers(session))
                    if device_id:
                        ac_headers["oai-device-id"] = device_id
                    _attach_cpa_sentinel(ac_headers, session, device_id, "authorize_continue", ac_ref, log)
                    ac_resp = session.post(
                        "https://auth.openai.com/api/accounts/authorize/continue",
                        headers=ac_headers,
                        json={"username": {"value": email, "kind": "email"}},
                        timeout=30,
                    )
                    if ac_resp.status_code == 409 and ac_try == 0:
                        log("[cpa-oauth] authorize/continue 409 invalid_state -> reset auth.openai.com cookies & retry...")
                        _clear_domain_cookies(session, "auth.openai.com")
                        pkce = generate_cpa_pkce()
                        state = generate_cpa_state()
                        authorize_url = build_cpa_authorize_url(pkce, state, prompt=None, login_hint=None)
                        did = str(uuid.uuid4())
                        try:
                            session.cookies.set("oai-did", did, domain="auth.openai.com", path="/")
                        except Exception:
                            pass
                        _, landing = _cpa_follow_initial_authorize(session, authorize_url, nav_headers)
                        device_id = _cpa_jar_cookie_value(session, "oai-did", "auth.openai.com") or did
                        continue
                    break

                if ac_resp is not None and ac_resp.status_code == 200:
                    ac_data = ac_resp.json() or {}
                    if isinstance(ac_data.get("oai-client-auth-session"), dict):
                        auth_state_hint.update(ac_data["oai-client-auth-session"])
                    cu = _extract_next_url(ac_resp, ac_data)
                    if cu and "/email-verification" in cu and password:
                        session.get(
                            "https://auth.openai.com/log-in/password",
                            headers={
                                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                "Referer": "https://auth.openai.com/email-verification",
                                "Upgrade-Insecure-Requests": "1",
                                "Sec-Fetch-Dest": "document",
                                "Sec-Fetch-Mode": "navigate",
                                "Sec-Fetch-Site": "same-origin",
                                "User-Agent": USER_AGENT,
                            },
                            timeout=20,
                            allow_redirects=True,
                        )
                elif ac_resp is not None:
                    log(
                        f"[cpa-oauth] authorize/continue HTTP {ac_resp.status_code}: "
                        f"{(ac_resp.text or '')[:140]}"
                    )

            pw_ref = "https://auth.openai.com/log-in/password"
            pw_headers = _common_headers(pw_ref, session=session)
            pw_headers["Content-Type"] = "application/json"
            pw_headers.update(_auth_flow_headers(session))
            if device_id:
                pw_headers["oai-device-id"] = device_id
            _attach_cpa_sentinel(pw_headers, session, device_id, "authorize_continue", pw_ref, log)

            pw_resp = session.post(
                "https://auth.openai.com/api/accounts/password/verify",
                headers=pw_headers,
                json={"password": password},
                timeout=30,
            )
            if pw_resp.status_code != 200:
                body = (pw_resp.text or "")[:250]
                raise CpaCodexError(f"password verify failed: HTTP {pw_resp.status_code} — {body}")

            pw_data = pw_resp.json() or {}
            if isinstance(pw_data.get("oai-client-auth-session"), dict):
                auth_state_hint.update(pw_data["oai-client-auth-session"])
            page_type = str(((pw_data.get("page") or {}).get("type") or "")).strip()
            continue_url = _extract_next_url(pw_resp, pw_data)
            log(f"[cpa-oauth] password OK -> page={page_type!r} cont={continue_url.split('?')[0]!r}")

            page_type, continue_url = _complete_mfa_if_needed(
                session, device_id, page_type, continue_url, pw_data, auth_state_hint,
            )

            if page_type == "add_phone" or "/add-phone" in continue_url.lower():
                raise _CpaPhoneGateError(
                    "Tài khoản yêu cầu xác minh SĐT (/add-phone) trên Codex OAuth — không thể lấy refresh_token"
                )
            if (
                page_type in ("email_otp_send", "email_otp_verification", "email_verification")
                or "/email-otp/send" in continue_url.lower()
                or "/email-verification" in continue_url.lower()
            ):
                continue_url = _run_cpa_email_otp_verify(session, email, device_id, auth_state_hint, log)

            if continue_url.startswith("/"):
                continue_url = urljoin("https://auth.openai.com", continue_url)
            if not continue_url:
                continue_url = build_cpa_authorize_url(pkce, state, prompt=None, login_hint=None)

            callback_url, final_url = _follow_cpa_redirect_chain(
                session,
                continue_url,
                device_id,
                auth_state_hint,
                log,
                email=email,
            )
            if not callback_url:
                reauth_url = build_cpa_authorize_url(pkce, state, prompt=None, login_hint=None)
                log("[cpa-oauth] re-checking authorize endpoint to capture callback...")
                cb2, final2 = _follow_cpa_redirect_chain(
                    session,
                    reauth_url,
                    device_id,
                    auth_state_hint,
                    log,
                    email=email,
                )
                if cb2:
                    callback_url = cb2
                    final_url = final2

            if not callback_url:
                raise _CpaStepUpGate(f"no_codex_callback (final_url={final_url[:100]})")
            return callback_url, pkce, state, authorize_url
        finally:
            try:
                session.close()
            except Exception:
                pass

    def _sync_stage2_sso_handoff_pkce() -> tuple[str, PKCECodes, str, str]:
        log("[cpa-oauth] Stage 2: SSO qua chatgpt.com -> nối phiên sang Codex OAuth PKCE...")
        session = None
        did = str(uuid.uuid4())
        landing = ""
        last_exc: BaseException | None = None

        ua_hdrs = {
            "User-Agent": USER_AGENT,
            "sec-ch-ua": _SEC_CH_UA,
            "sec-ch-ua-mobile": _SEC_CH_UA_MOBILE,
            "sec-ch-ua-platform": _SEC_CH_UA_PLATFORM,
            "Accept-Language": "en-US,en;q=0.9",
        }

        for idx, imp in enumerate(_IMPERSONATE_CANDIDATES):
            sess = _create_session(proxy=proxy, impersonate=imp)
            try:
                did = str(uuid.uuid4())
                try:
                    sess.cookies.set("oai-did", did, domain="chatgpt.com", path="/")
                except Exception:
                    pass
                sess.get(
                    "https://chatgpt.com/",
                    headers={
                        **ua_hdrs,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Sec-Fetch-Mode": "navigate",
                        "Sec-Fetch-Dest": "document",
                        "Upgrade-Insecure-Requests": "1",
                    },
                    timeout=20,
                    allow_redirects=True,
                )
                did = _cpa_jar_cookie_value(sess, "oai-did", "chatgpt.com") or did
                csrf = _step_csrf(sess, log)
                au_params = {
                    "prompt": "login",
                    "ext-passkey-client-capabilities": "11111",
                    "ext-oai-did": did,
                    "auth_session_logging_id": str(uuid.uuid4()),
                    "screen_hint": "login_or_signup",
                    "login_hint": email,
                }
                au_headers = _common_headers("https://chatgpt.com/auth/login", session=sess)
                au_headers["Content-Type"] = "application/x-www-form-urlencoded"
                au_resp = sess.post(
                    "https://chatgpt.com/api/auth/signin/openai?" + urlencode(au_params),
                    headers=au_headers,
                    data={
                        "csrfToken": csrf,
                        "callbackUrl": "https://chatgpt.com/",
                        "json": "true",
                    },
                    timeout=30,
                )
                if au_resp.status_code != 200:
                    raise CpaCodexError(f"Stage 2 signin/openai HTTP {au_resp.status_code}")
                au_url = (au_resp.json() or {}).get("url", "")
                if not au_url:
                    raise CpaCodexError("Stage 2 signin/openai không trả URL")
                nav_res = sess.get(
                    au_url,
                    headers={
                        **ua_hdrs,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Referer": "https://chatgpt.com/",
                        "Sec-Fetch-Dest": "document",
                        "Sec-Fetch-Mode": "navigate",
                        "Sec-Fetch-Site": "cross-site",
                        "Sec-Fetch-User": "?1",
                        "Upgrade-Insecure-Requests": "1",
                    },
                    timeout=30,
                    allow_redirects=True,
                )
                landing = str(getattr(nav_res, "url", "") or au_url)
                did = _cpa_jar_cookie_value(sess, "oai-did", "auth.openai.com") or did
                session = sess
                break
            except Exception as exc:
                last_exc = exc
                try:
                    sess.close()
                except Exception:
                    pass
                if _is_rotatable_error(exc) and idx < len(_IMPERSONATE_CANDIDATES) - 1:
                    continue
                raise CpaCodexError(f"Stage 2 bootstrap failed: {exc}") from exc

        if session is None:
            raise CpaCodexError(f"Stage 2 bootstrap failed: {last_exc}")

        try:
            auth_state_hint: dict[str, Any] = {}
            log(f"[cpa-oauth] Stage 2 landing: {landing.split('?')[0]}")
            if "/email-verification" in landing and password:
                session.get(
                    "https://auth.openai.com/log-in/password",
                    headers={
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Referer": "https://auth.openai.com/email-verification",
                        "Upgrade-Insecure-Requests": "1",
                        "Sec-Fetch-Dest": "document",
                        "Sec-Fetch-Mode": "navigate",
                        "Sec-Fetch-Site": "same-origin",
                        "User-Agent": USER_AGENT,
                    },
                    timeout=20,
                    allow_redirects=True,
                )
            elif "/log-in/password" not in landing and "/mfa-challenge" not in landing:
                ac_headers = _common_headers(landing or "https://auth.openai.com/log-in", session=session)
                ac_headers["Content-Type"] = "application/json"
                ac_headers.update(_auth_flow_headers(session))
                if did:
                    ac_headers["oai-device-id"] = did
                _attach_cpa_sentinel(
                    ac_headers, session, did, "authorize_continue",
                    landing or "https://auth.openai.com/log-in", log,
                )
                ac_resp = session.post(
                    "https://auth.openai.com/api/accounts/authorize/continue",
                    headers=ac_headers,
                    json={"username": {"value": email, "kind": "email"}},
                    timeout=30,
                )
                if ac_resp.status_code == 200:
                    cu = _extract_next_url(ac_resp)
                    if cu and "/email-verification" in cu and password:
                        session.get(
                            "https://auth.openai.com/log-in/password",
                            headers={
                                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                "Referer": "https://auth.openai.com/email-verification",
                                "Upgrade-Insecure-Requests": "1",
                                "Sec-Fetch-Dest": "document",
                                "Sec-Fetch-Mode": "navigate",
                                "Sec-Fetch-Site": "same-origin",
                                "User-Agent": USER_AGENT,
                            },
                            timeout=20,
                            allow_redirects=True,
                        )

            try:
                session.get(
                    "https://sentinel.openai.com/backend-api/sentinel/sdk.js",
                    headers={"Referer": "https://auth.openai.com/log-in/password"},
                    timeout=15,
                )
            except Exception:
                pass

            pw_ref = "https://auth.openai.com/log-in/password"
            pw_headers = _common_headers(pw_ref, session=session)
            pw_headers["Content-Type"] = "application/json"
            pw_headers.update(_auth_flow_headers(session))
            if did:
                pw_headers["oai-device-id"] = did
            _attach_cpa_sentinel(pw_headers, session, did, "password_verify", pw_ref, log)
            pw_resp = session.post(
                "https://auth.openai.com/api/accounts/password/verify",
                headers=pw_headers,
                json={"password": password},
                timeout=30,
            )
            if pw_resp.status_code != 200:
                raise CpaCodexError(
                    f"password verify failed: HTTP {pw_resp.status_code} — {(pw_resp.text or '')[:250]}"
                )
            pw_data = pw_resp.json() or {}
            if isinstance(pw_data.get("oai-client-auth-session"), dict):
                auth_state_hint.update(pw_data["oai-client-auth-session"])
            page_type = str(((pw_data.get("page") or {}).get("type") or "")).strip()
            continue_url = _extract_next_url(pw_resp, pw_data)
            log(f"[cpa-oauth] Stage 2 password OK -> page={page_type!r}")

            page_type, continue_url = _complete_mfa_if_needed(
                session, did, page_type, continue_url, pw_data, auth_state_hint,
            )
            if page_type == "add_phone" or "/add-phone" in continue_url.lower():
                raise _CpaPhoneGateError(
                    "Tài khoản yêu cầu xác minh SĐT (/add-phone) trên Codex OAuth — không thể lấy refresh_token"
                )
            if (
                page_type in ("email_otp_send", "email_otp_verification", "email_verification")
                or "/email-otp/send" in continue_url.lower()
                or "/email-verification" in continue_url.lower()
            ):
                continue_url = _run_cpa_email_otp_verify(session, email, did, auth_state_hint, log)

            if continue_url:
                if continue_url.startswith("/"):
                    continue_url = urljoin("https://auth.openai.com", continue_url)
                web_cb, _ = _step_follow_redirects(session, continue_url, log)
                if web_cb:
                    _consume_callback(session, web_cb, log)

            # Reuse live auth.openai.com SSO session to authorize Codex PKCE without prompt=login
            pkce2 = generate_cpa_pkce()
            state2 = generate_cpa_state()
            auth_url2 = build_cpa_authorize_url(pkce2, state2, prompt=None, login_hint=None)
            log(f"[cpa-oauth] Stage 2 handoff -> Codex authorize (state={state2[:8]}...)")
            callback_url, final_url = _follow_cpa_redirect_chain(
                session,
                auth_url2,
                did,
                auth_state_hint,
                log,
                email=email,
            )
            if not callback_url:
                raise CpaCodexError(
                    "Codex OAuth không trả callback localhost:1455 kể cả sau SSO "
                    f"(final_url={final_url[:100]}) — từ chối tạo JSON thiếu refresh_token"
                )
            return callback_url, pkce2, state2, auth_url2
        finally:
            try:
                session.close()
            except Exception:
                pass

    try:
        callback_url, used_pkce, used_state, used_authorize_url = await asyncio.to_thread(_sync_stage1_direct_pkce)
    except _CpaPhoneGateError:
        raise
    except _CpaStepUpGate as step_exc:
        log(f"[cpa-oauth] {step_exc} -> chuyển Stage 2 SSO handoff...")
        callback_url, used_pkce, used_state, used_authorize_url = await asyncio.to_thread(
            _sync_stage2_sso_handoff_pkce
        )

    code, returned_state = parse_cpa_callback_input(callback_url)
    if returned_state and returned_state != used_state:
        raise CpaCodexError(f"OAuth state mismatch: expected {used_state}, got {returned_state}")

    log("[cpa-oauth] callback code captured, exchanging for tokens...")
    tokens = await exchange_cpa_code_for_tokens(code, used_pkce, proxy=proxy)
    storage, filename = build_cpa_token_storage(
        tokens,
        fallback_email=email,
        fallback_plan=fallback_plan,
        fallback_account_id=fallback_account_id,
    )
    saved_path = await asyncio.to_thread(
        save_cpa_auth_file,
        storage,
        filename=filename,
        auths_dir=auths_dir,
    )
    log(f"[cpa-oauth] ✓ saved CPA JSON (RT len={len(storage['refresh_token'])}): {filename}")
    return {
        "ok": True,
        "mode": "oauth_pkce",
        "file_name": filename,
        "saved_path": str(saved_path),
        "display_dir": display_cpa_auths_dir(str(auths_dir) if auths_dir else None),
        "authorize_url": used_authorize_url,
        "callback_url": callback_url,
        "email": storage["email"],
        "plan_type": storage["plan_type"],
        "account_id": storage["account_id"],
        "storage": storage,
    }


# ── Pending OAuth Link Registry & Port 1455 Async Callback Server ──────────


@dataclass
class PendingCpaSession:
    state: str
    pkce: PKCECodes
    authorize_url: str
    redirect_uri: str = CPA_REDIRECT_URI
    proxy: str | None = None
    auths_dir: str | None = None
    created_at: float = field(default_factory=time.time)
    completed: bool = False
    result: dict[str, Any] | None = None
    error: str | None = None


class CpaOAuthLinkManager:
    """Manages interactive CPA Codex OAuth links (`localhost:1455/auth/callback`)
    and automatically exchanges callbacks into CPA `.json` files in `auths_dir`.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, PendingCpaSession] = {}
        self._latest_state: str | None = None
        self._server: asyncio.AbstractServer | None = None
        self._server_port: int = CPA_CALLBACK_PORT
        self._server_error: str | None = None
        self._lock = asyncio.Lock()
        self._on_saved_callbacks: list[Callable[[dict[str, Any]], None]] = []

    def add_on_saved_listener(self, cb: Callable[[dict[str, Any]], None]) -> None:
        if cb not in self._on_saved_callbacks:
            self._on_saved_callbacks.append(cb)

    def _notify_saved(self, payload: dict[str, Any]) -> None:
        for cb in list(self._on_saved_callbacks):
            try:
                cb(payload)
            except Exception as exc:
                _log.warning("CPA on_saved listener error: %s", exc)

    def _prune_expired(self, ttl_seconds: float = 1800.0) -> None:
        now = time.time()
        expired = [st for st, s in self._sessions.items() if now - s.created_at > ttl_seconds]
        for st in expired:
            self._sessions.pop(st, None)

    async def ensure_listener_started(self, port: int = CPA_CALLBACK_PORT) -> tuple[bool, str | None]:
        """Ensure async HTTP server on `0.0.0.0:1455` is listening for `/auth/callback`."""
        async with self._lock:
            if self._server is not None and self._server.is_serving():
                return True, None
            try:
                self._server = await asyncio.start_server(
                    self._handle_client,
                    host="0.0.0.0",
                    port=port,
                )
                self._server_port = port
                self._server_error = None
                _log.info("CPA Codex OAuth callback listener started on 0.0.0.0:%d", port)
                return True, None
            except OSError as exc:
                self._server_error = str(exc)
                _log.warning("CPA callback port %d bind failed (use manual paste fallback): %s", port, exc)
                return False, str(exc)

    async def stop_listener(self) -> None:
        async with self._lock:
            if self._server is not None:
                self._server.close()
                try:
                    await self._server.wait_closed()
                except Exception:
                    pass
                self._server = None

    async def create_oauth_link(
        self,
        *,
        proxy: str | None = None,
        auths_dir: str | None = None,
        login_hint: str | None = None,
    ) -> dict[str, Any]:
        """Generate a new CPA Codex OAuth URL, register its PKCE verifier, and start listener on 1455."""
        self._prune_expired()
        pkce = generate_cpa_pkce()
        state = generate_cpa_state()
        url = build_cpa_authorize_url(pkce, state, login_hint=login_hint)

        sess = PendingCpaSession(
            state=state,
            pkce=pkce,
            authorize_url=url,
            redirect_uri=CPA_REDIRECT_URI,
            proxy=proxy,
            auths_dir=auths_dir,
        )
        self._sessions[state] = sess
        self._latest_state = state

        listening, bind_err = await self.ensure_listener_started(CPA_CALLBACK_PORT)
        effective_dir = resolve_default_cpa_auths_dir(auths_dir)

        return {
            "url": url,
            "state": state,
            "client_id": CPA_CLIENT_ID,
            "redirect_uri": CPA_REDIRECT_URI,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
            "listener_active": listening,
            "listener_port": self._server_port,
            "listener_error": bind_err,
            "auths_dir": display_cpa_auths_dir(auths_dir),
            "resolved_auths_dir": str(effective_dir),
        }

    def get_session_status(self, state: str | None = None) -> dict[str, Any]:
        target_state = (state or self._latest_state or "").strip()
        sess = self._sessions.get(target_state) if target_state else None
        listening = bool(self._server is not None and self._server.is_serving())
        if sess is None:
            return {
                "found": False,
                "listener_active": listening,
                "listener_port": self._server_port,
            }
        return {
            "found": True,
            "state": sess.state,
            "authorize_url": sess.authorize_url,
            "completed": sess.completed,
            "result": sess.result,
            "error": sess.error,
            "listener_active": listening,
            "listener_port": self._server_port,
        }

    async def complete_callback(
        self,
        *,
        callback_url_or_code: str,
        state: str | None = None,
        auths_dir: str | None = None,
        proxy: str | None = None,
    ) -> dict[str, Any]:
        """Complete a pending CPA OAuth session from callback URL or `(code, state)`."""
        code, parsed_state = parse_cpa_callback_input(callback_url_or_code)
        eff_state = (parsed_state or state or self._latest_state or "").strip()
        if not eff_state:
            raise CpaCodexError("Không xác định được `state` của phiên OAuth — hãy bấm Tạo Link OAuth trước")

        sess = self._sessions.get(eff_state)
        if sess is None:
            # Fallback to latest pending session if user pasted a raw code without state
            if not parsed_state and self._latest_state and self._latest_state in self._sessions:
                sess = self._sessions[self._latest_state]
            else:
                raise CpaCodexError(
                    f"Không tìm thấy phiên PKCE cho state={eff_state[:12]}... "
                    "(link đã hết hạn hoặc được tạo từ tool khác — cần tạo link từ GSH để có code_verifier khớp)"
                )

        if sess.completed and sess.result:
            return sess.result

        eff_proxy = proxy if proxy is not None else sess.proxy
        eff_dir = auths_dir if auths_dir is not None else sess.auths_dir

        try:
            tokens = await exchange_cpa_code_for_tokens(
                code,
                sess.pkce,
                redirect_uri=sess.redirect_uri,
                proxy=eff_proxy,
            )
            storage, filename = build_cpa_token_storage(tokens)
            saved_path = await asyncio.to_thread(
                save_cpa_auth_file,
                storage,
                filename=filename,
                auths_dir=eff_dir,
            )
            result = {
                "ok": True,
                "state": sess.state,
                "file_name": filename,
                "saved_path": str(saved_path),
                "display_dir": display_cpa_auths_dir(eff_dir),
                "email": storage["email"],
                "plan_type": storage["plan_type"],
                "account_id": storage["account_id"],
                "storage": storage,
            }
            sess.completed = True
            sess.result = result
            sess.error = None
            self._notify_saved(result)
            return result
        except Exception as exc:
            sess.error = str(exc)
            raise

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not request_line:
                return
            # Drain HTTP headers
            while True:
                hdr = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break

            parts = request_line.decode("latin-1", errors="replace").strip().split(" ")
            if len(parts) < 2:
                await self._write_http(writer, 400, "<h1>400 Bad Request</h1>")
                return

            raw_target = parts[1]
            parsed = urlparse(raw_target)
            if parsed.path != CPA_CALLBACK_PATH:
                await self._write_http(writer, 404, "<h1>404 Not Found</h1>")
                return

            full_cb = f"http://localhost:{self._server_port}{raw_target}"
            try:
                res = await self.complete_callback(callback_url_or_code=full_cb)
                fname = html.escape(str(res.get("file_name") or ""))
                email = html.escape(str(res.get("email") or ""))
                plan = html.escape(str(res.get("plan_type") or "").upper())
                acc_id = html.escape(str(res.get("account_id") or ""))
                disp_dir = html.escape(str(res.get("display_dir") or ""))
                page = (
                    "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                    "<title>CPA Codex Auth Saved</title>"
                    "<style>body{font-family:system-ui,-apple-system,sans-serif;background:#0d1117;color:#e6edf3;"
                    "display:flex;align-items:center;justify-content:center;min-height:92vh;margin:0}"
                    ".box{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:28px 32px;"
                    "max-width:580px;box-shadow:0 12px 32px rgba(0,0,0,.45)}"
                    "h1{color:#3fb950;font-size:20px;margin:0 0 14px}"
                    ".row{margin:8px 0;font-size:14px;color:#8b949e}"
                    "code{background:#0d1117;color:#79c0ff;padding:3px 7px;border-radius:6px;font-size:13px;"
                    "word-break:break-all;border:1px solid #21262d}</style></head><body>"
                    "<div class='box'>"
                    "<h1>✓ Đã lưu file CPA Codex JSON thành công!</h1>"
                    f"<div class='row'>File: <code>{fname}</code></div>"
                    f"<div class='row'>Thư mục: <code>{disp_dir}</code></div>"
                    f"<div class='row'>Email: <code>{email}</code> · Gói: <code>{plan}</code></div>"
                    f"<div class='row'>Account ID: <code>{acc_id}</code></div>"
                    "<div class='row' style='margin-top:16px;color:#58a6ff'>"
                    "Bạn có thể đóng tab này và quay lại GSH Tool.</div>"
                    "</div><script>setTimeout(()=>{try{window.close()}catch(e){}},3500);</script></body></html>"
                )
                await self._write_http(writer, 200, page)
            except Exception as exc:
                err_txt = html.escape(str(exc))
                page = (
                    "<!DOCTYPE html><html><head><meta charset='utf-8'><title>CPA Callback Error</title>"
                    "<style>body{font-family:system-ui,sans-serif;background:#0d1117;color:#e6edf3;padding:40px}"
                    ".box{background:#161b22;border:1px solid #f85149;border-radius:10px;padding:24px;max-width:600px}"
                    "h1{color:#f85149;font-size:18px;margin-top:0}code{color:#ffa657;word-break:break-all}</style></head>"
                    f"<body><div class='box'><h1>✗ Lỗi xử lý CPA OAuth Callback</h1><p><code>{err_txt}</code></p></div></body></html>"
                )
                await self._write_http(writer, 400, page)
        except Exception as exc:
            _log.debug("CPA callback client handler error: %s", exc)
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    @staticmethod
    async def _write_http(writer: asyncio.StreamWriter, status: int, html_body: str) -> None:
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found"}.get(status, "OK")
        body_bytes = html_body.encode("utf-8")
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(body_bytes)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + body_bytes)
        await writer.drain()


_cpa_link_manager: CpaOAuthLinkManager | None = None


def get_cpa_link_manager() -> CpaOAuthLinkManager:
    global _cpa_link_manager
    if _cpa_link_manager is None:
        _cpa_link_manager = CpaOAuthLinkManager()
    return _cpa_link_manager
