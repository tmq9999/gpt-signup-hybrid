# Port map: gpt_signup_hybrid-3.0.0

10 of 41 units have a Rust port; no original changed since it was recorded.

## Ports

| Unit | Crate | In Rust | Kept in the original | Cases | Last diff | Original |
| --- | --- | --- | --- | ---: | ---: | --- |
| `codex_auth/oauth.py` | `rust/codex-oauth-rs` | `extract_account_id`, `build_auth_dot_json` | `build_authorize_url`, `exchange_code_for_tokens`, `obtain_api_key` | 447 | 447/447 | unchanged |
| `coupon_check.py` | `rust/coupon-check-rs` | `build_coupon_badges` | `check_account_coupons` | 211 | 211/211 | unchanged |
| `mail_providers.py` | `rust/mail-providers-rs` | `extract_otp`, `is_openai_sender` | `build_provider_worker`, `build_provider_outlook`, `build_provider_gmail_advanced`, `build_provider_gmail94`, `build_provider_dongvanfb`, `MailProvider`, `WorkerMailProvider`, `OutlookComboError`, `OutlookProviderUnavailable`, `OutlookCombo`, `OutlookMailProvider`, `DongVanFBOutlookProvider`, `GmailAdvancedParseError`, `GmailAdvancedProvider`, `OutlookCascadeProvider` | 479 | 479/479 | unchanged |
| `payment_link.py` | `rust/payment-link-rs` | `replace_stripe_host`, `extract_cs_session_id`, `is_midtrans_url`, `summarize_stripe_error` | `get_checkout_url`, `get_gopay_midtrans_url`, `get_gopay_url_from_access_token`, `PaymentLinkError`, `SessionExpiredError`, `CloudflareBlockedError`, `StripeInitError`, `GopayLinkError`, `CheckoutResponse`, `GopayCheckoutContext` | 844 | 844/844 | unchanged |
| `sentinel_pow.py` | `rust/sentinel-pow-rs` | `fnv1a_32`, `solve_pow`, `generate_requirements_token` | `get_sentinel_token` | 749 | 749/749 | unchanged |
| `session_store.py` | `rust/safe-email-slug-rs` | `safe_email_slug` | `has_session_token`, `session_token_from_cookies`, `now_iso`, `resolve_instance_id`, `SessionStore` | 218 | 218/218 | unchanged |
| `stripe_token.py` | `rust/stripe-token-rs` | `caesar_shift`, `stripe_encode`, `compute_js_checksum` | `extract_config`, `extract_config_from_paths`, `fetch_bundles_live`, `extract_config_live`, `compute_rv_timestamp`, `build_token_fields`, `StripeTokenConfig`, `StripeTokenExtractError` | 690 | 690/690 | unchanged |
| `totp_helper.py` | `rust/totp-helper-rs` | `normalize_secret`, `generate_code`, `time_remaining`, `provisioning_uri`, `verify_code` | `TotpError` | 991 | 991/991 | unchanged |
| `user_agent_profile.py` | `rust/user-agent-profile-rs` | `sec_ch_ua_for_impersonate`, `user_agent_for_impersonate`, `high_entropy_client_hints`, `common_chrome_headers`, `sentinel_navigator_payload` | - | 908 | 908/908 | unchanged |
| `web/proxy_format.py` | `rust/proxy-format-rs` | `sanitize_proxy_text`, `gen_sid`, `has_template`, `materialize_proxy`, `mask_proxy` | - | 905 | 905/905 | unchanged |

## Not ported yet

In the order `analyze` suggests.

| Unit | Status | Lines | Exports | Readiness |
| --- | --- | ---: | ---: | ---: |
| `_browser_retry.py` | ready | 108 | 5 | 93 |
| `random_profile.py` | ready | 157 | 6 | 95 |
| `sentinel_native.py` | ready | 152 | 8 | 91 |
| `config.py` | ready | 417 | 8 | 78 |
| `signup.py` | ready | 225 | 3 | 78 |
| `session_provider.py` | ready | 266 | 7 | 77 |
| `outlook_pool.py` | ready | 213 | 7 | 71 |
| `_nextauth_bootstrap.py` | ready | 83 | 1 | 91 |
| `_expire_check.py` | ready | 163 | 1 | 84 |
| `sentinel_quickjs.py` | ready | 638 | 5 | 68 |
| `models.py` | caution | 150 | 3 | 89 |
| `http_phase.py` | caution | 164 | 2 | 79 |
| `record_india.py` | caution | 101 | 1 | 100 |
| `gmail94_integration.py` | caution | 216 | 7 | 75 |
| `scripts/` | caution | 302 | 4 | 81 |
| `autoreg/` | caution | 436 | 6 | 60 |
| `gpt_signup_hybrid.py` | blocked | 17 | 0 | 99 |
| `__main__.py` | ready | 6 | 0 | 100 |
| `multilogin_integration.py` | ready | 487 | 14 | 51 |
| `GPT_Sheerid_Auto/` | ready | 798 | 23 | 54 |
| `cli.py` | blocked | 753 | 0 | 48 |
| `mfa_phase.py` | caution | 848 | 5 | 29 |
| `web_recorder.py` | caution | 654 | 5 | 36 |
| `record_pay_upi.py` | caution | 662 | 3 | 38 |
| `pay_upi_http.py` | caution | 1017 | 3 | 25 |
| `request_phase.py` | caution | 1493 | 2 | 12 |
| `icloud_hme/web/` | blocked | 744 | 0 | 34 |
| `browser_phase.py` | caution | 2028 | 3 | 0 |
| `session_phase.py` | blocked | 1274 | 0 | 0 |
| `db/` | caution | 3690 | 17 | 0 |
| `icloud_hme/` | caution | 8387 | 79 | 0 |

4 of these units have no port on purpose (4 blocked, 0 kept in the original), so 27 units are left to port:

- `gpt_signup_hybrid.py`: blocked, Uses dynamic code (eval, new Function or computed imports)
- `cli.py`: blocked, `uvicorn` has no Rust equivalent
- `icloud_hme/web/`: blocked, `fastapi` has no Rust equivalent
- `session_phase.py`: blocked, Uses dynamic code (eval, new Function or computed imports)

Regenerate with `rust-anything map --write`. Commit this file: when the original changes upstream, the next map marks every port whose recording it outdated.
