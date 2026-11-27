"""End-to-end verification for Wave 2 Rust PyO3 extensions in mail_providers, payment_link, and codex_auth."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import codex_auth
from codex_auth import oauth as codex_oauth
import mail_providers
import payment_link


def _b64url_nopad(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def test_mail_providers_rust() -> None:
    assert "mail_providers_rs" in getattr(mail_providers.extract_otp, "__module__", ""), (
        f"Expected mail_providers_rs on extract_otp, got {mail_providers.extract_otp.__module__}"
    )
    html_body = (
        '<html><body><a href="https://chatgpt.com/verify/999999">Ignore URL digits</a>'
        "<p>Your ChatGPT verification code is: <b>739184</b></p></body></html>"
    )
    assert mail_providers.extract_otp("Sign in to OpenAI", html_body) == "739184"
    assert mail_providers.is_openai_sender("OpenAI <noreply@tm.openai.com>") is True
    assert mail_providers.is_openai_sender("phishing@evil-domain.org") is False
    print("[OK] mail_providers_rs extract_otp & is_openai_sender verified.")


def test_payment_link_rust() -> None:
    assert "payment_link_rs" in getattr(payment_link.replace_stripe_host, "__module__", ""), (
        f"Expected payment_link_rs on replace_stripe_host, got {payment_link.replace_stripe_host.__module__}"
    )
    rewritten = payment_link.replace_stripe_host(
        "https://checkout.stripe.com/c/pay/cs_live_a1B2c3D4?locale=en#frag"
    )
    assert rewritten == "https://pay.openai.com/c/pay/cs_live_a1B2c3D4?locale=en#frag"
    assert payment_link.extract_cs_session_id(rewritten) == "cs_live_a1B2c3D4"
    assert payment_link.is_midtrans_url("https://app.midtrans.com/snap/v4/redirection/tok123") is True
    assert payment_link.is_midtrans_url("http://app.midtrans.com/snap/v4/redirection/tok123") is False

    stripe_err = json.dumps({
        "error": {
            "type": "card_error",
            "code": "card_declined",
            "decline_code": "insufficient_funds",
            "message": "Your card has insufficient funds.",
        }
    })
    summary = payment_link.summarize_stripe_error(stripe_err)
    assert "code=card_declined" in summary and "decline_code=insufficient_funds" in summary
    print("[OK] payment_link_rs URL rewrite, session ID, Midtrans check & Stripe error summary verified.")


def test_codex_oauth_rust() -> None:
    payload = _b64url_nopad(
        json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": "acct_codex_42"}}).encode("utf-8")
    )
    jwt = f"eyJhbGciOiJSUzI1NiJ9.{payload}.signature"
    assert codex_oauth.extract_account_id(jwt) == "acct_codex_42"

    auth_doc = codex_oauth.build_auth_dot_json(
        {"id_token": jwt, "access_token": "at_live", "refresh_token": "rt_live"},
        api_key="sk-live-test",
    )
    assert auth_doc["OPENAI_API_KEY"] == "sk-live-test"
    assert auth_doc["tokens"]["account_id"] == "acct_codex_42"
    assert str(auth_doc["last_refresh"]).endswith("Z")
    print("[OK] codex_oauth extract_account_id & build_auth_dot_json verified.")


def main() -> int:
    test_mail_providers_rust()
    test_payment_link_rust()
    test_codex_oauth_rust()
    print("[ALL PASS] Wave 2 Rust PyO3 crates verified end-to-end.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
