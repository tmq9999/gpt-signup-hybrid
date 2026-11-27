"""UPI hosted instructions parser and mandate payload validator."""
from __future__ import annotations

import base64
import html as html_lib
import json
import re
from typing import Any

PAYLOAD_META_RE = re.compile(
    r'<meta\b[^>]*\bid=["\']payload["\'][^>]*\bdata-message=["\']([^"\']+)',
    re.IGNORECASE,
)
PAYLOAD_META_RE_REVERSED = re.compile(
    r'<meta\b[^>]*\bdata-message=["\']([^"\']+)["\'][^>]*\bid=["\']payload["\']',
    re.IGNORECASE,
)
QR_IMG_RE = re.compile(r'<img\b[^>]*\bsrc=["\']([^"\']+)["\']', re.IGNORECASE)
FAM_RE = re.compile(r"[?&]fam=([^&]+)", re.IGNORECASE)

PASSING_STATES: tuple[str, ...] = ("requires_action", "processing")
NONZERO_CHARGE_FAM: tuple[str, ...] = ("1999.00", "1999")
INCONCLUSIVE_VERDICTS: frozenset[str] = frozenset(
    {"unreachable", "http_5xx", "no_payload", "empty_url"}
)

VERDICT_OK = "ok"
VERDICT_MANDATE_NOT_SIGNED = "mandate_not_signed"
VERDICT_PAYMENT_CHAIN = "payment_chain"
VERDICT_ALREADY_AUTHORIZED = "already_authorized"
VERDICT_NOT_AUTHORIZED = "not_authorized"


def is_instructions_url(url: str | None) -> bool:
    raw = str(url or "").strip().lower()
    return raw.startswith("https://payments.stripe.com/upi/instructions/")


def decode_base64url_json(raw: str) -> dict[str, Any] | None:
    text = html_lib.unescape(str(raw or "").strip())
    if not text:
        return None
    candidates = [text]
    alt = text.replace("-", "+").replace("_", "/")
    if alt != text:
        candidates.append(alt)
    for cand in candidates:
        padded = cand + ("=" * (-len(cand) % 4))
        for decoder in (base64.urlsafe_b64decode, base64.b64decode):
            try:
                parsed = json.loads(decoder(padded).decode("utf-8"))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                continue
    return None


def decode_instructions_html(html_text: str) -> dict[str, Any]:
    """Extract decoded payload dict, UPI URI, expiry, and QR image URLs from HTML."""
    text = str(html_text or "")
    out: dict[str, Any] = {
        "payload": None,
        "upi_uri": None,
        "expires_at": None,
        "qr_image_url_png": None,
        "qr_image_url_svg": None,
    }
    match = PAYLOAD_META_RE.search(text) or PAYLOAD_META_RE_REVERSED.search(text)
    if match:
        payload = decode_base64url_json(match.group(1))
        if isinstance(payload, dict):
            out["payload"] = payload
            uri = str(payload.get("mobile_auth_url") or payload.get("upi_uri") or "").strip()
            if uri.lower().startswith("upi://"):
                out["upi_uri"] = uri
            exp = payload.get("expires_at") or payload.get("expires_after_timestamp")
            if isinstance(exp, (int, float)) and not isinstance(exp, bool) and int(exp) > 0:
                out["expires_at"] = int(exp)

    for img_match in QR_IMG_RE.finditer(text):
        src = html_lib.unescape(img_match.group(1).strip())
        tag = img_match.group(0)
        if "qr.stripe.com" in src.lower() or "qrcode" in tag.lower():
            if src.lower().endswith(".svg") and not out["qr_image_url_svg"]:
                out["qr_image_url_svg"] = src
            elif not out["qr_image_url_png"]:
                out["qr_image_url_png"] = src
    return out


def classify_instructions_payload(payload: dict[str, Any] | None) -> tuple[bool, str, str]:
    """Return ``(ok, label, verdict_code)`` for a decoded UPI instructions payload."""
    if not isinstance(payload, dict):
        return False, "no_payload", "no_payload"
    state = str(payload.get("intent_state") or "").strip()
    uri = str(payload.get("mobile_auth_url") or payload.get("upi_uri") or "").strip()
    match = FAM_RE.search(uri)
    fam = match.group(1) if match else ""
    label = f"state={state or 'unknown'} fam={fam or '-'}"
    if state not in PASSING_STATES:
        if state == "requires_payment_method":
            return False, label, VERDICT_MANDATE_NOT_SIGNED
        if state == "succeeded":
            return False, label, VERDICT_ALREADY_AUTHORIZED
        return False, label, VERDICT_NOT_AUTHORIZED
    if fam in NONZERO_CHARGE_FAM:
        return False, label, VERDICT_PAYMENT_CHAIN
    return True, label, VERDICT_OK
