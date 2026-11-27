"""Shared NextAuth bootstrap helpers for chatgpt.com auth flows."""
from __future__ import annotations

import asyncio
import re
from typing import Any


BOOTSTRAP_JS = r"""
async ({email, deviceId, loggingId, callbackUrl}) => {
    const sleep = (ms) => new Promise(r => setTimeout(r, ms));

    const buildParams = () => {
        const params = new URLSearchParams({
            'prompt': 'login',
            'ext-oai-did': deviceId,
            'ext-passkey-client-capabilities': '11111',
            'screen_hint': 'login_or_signup',
        });
        if (loggingId) params.set('auth_session_logging_id', loggingId);
        if (email) params.set('login_hint', email);
        return params;
    };

    let lastErr = '';
    // Retry up to 4 times — signin/openai 500 or transient 403/429 during CF settle
    for (let attempt = 1; attempt <= 4; attempt++) {
        try {
            const csrfRes = await fetch('/api/auth/csrf', {credentials: 'include'});
            if (!csrfRes.ok) throw new Error('csrf HTTP ' + csrfRes.status);
            const csrfData = await csrfRes.json();
            const csrfToken = csrfData.csrfToken;
            if (!csrfToken) throw new Error('csrf token missing');

            const body = new URLSearchParams({
                callbackUrl: callbackUrl || 'https://chatgpt.com/',
                csrfToken,
                json: 'true',
            }).toString();
            const signRes = await fetch('/api/auth/signin/openai?' + buildParams().toString(), {
                method: 'POST',
                credentials: 'include',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body,
            });
            if (signRes.status >= 500 || signRes.status === 403 || signRes.status === 429) {
                lastErr = 'signin HTTP ' + signRes.status;
                await sleep(attempt * 1500);
                continue;
            }
            if (!signRes.ok) throw new Error('signin HTTP ' + signRes.status);
            const signData = await signRes.json();
            if (!signData.url) {
                throw new Error('signin missing url: ' + JSON.stringify(signData));
            }
            return signData.url;
        } catch (e) {
            lastErr = String(e && e.message ? e.message : e);
            // Network/transient/CF 403 → retry; hard errors (missing token/url) → rethrow
            if (attempt < 4 && /HTTP (403|429|5\d\d)|Failed to fetch|NetworkError/.test(lastErr)) {
                await sleep(attempt * 1500);
                continue;
            }
            throw e;
        }
    }
    throw new Error('signin failed after retries: ' + lastErr);
}
"""

_RETRYABLE_BOOTSTRAP_RE = re.compile(
    r"HTTP (403|429|5\d\d)|Execution context was destroyed|navigation|Failed to fetch|NetworkError",
    re.IGNORECASE,
)


async def bootstrap_authorize_url(
    page: Any,
    *,
    device_id: str,
    email: str | None = None,
    logging_id: str | None = None,
    callback_url: str = "https://chatgpt.com/",
) -> str:
    """Return the auth.openai.com authorize URL bootstrapped from chatgpt.com."""
    payload = {
        "email": email or "",
        "deviceId": device_id,
        "loggingId": logging_id or "",
        "callbackUrl": callback_url,
    }
    last_exc: Exception | None = None
    for outer_attempt in range(1, 4):
        try:
            url = await page.evaluate(BOOTSTRAP_JS, payload)
            if not isinstance(url, str) or "auth.openai.com" not in url:
                raise ValueError(f"bootstrap returned bad URL: {url!r}")
            return url
        except Exception as exc:
            last_exc = exc
            if outer_attempt >= 3 or not _RETRYABLE_BOOTSTRAP_RE.search(str(exc)):
                raise
            await asyncio.sleep(2.5 * outer_attempt)
            if hasattr(page, "goto") and "403" in str(exc):
                try:
                    await page.goto("https://chatgpt.com/", wait_until="domcontentloaded", timeout=25_000)
                    await asyncio.sleep(1.5)
                except Exception:
                    pass
    assert last_exc is not None
    raise last_exc
