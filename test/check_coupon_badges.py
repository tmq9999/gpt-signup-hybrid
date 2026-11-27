"""Functional verification for post-signup coupon & payment method badge detection."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coupon_check
from web.manager import Job, SessionJob


def test_build_coupon_badges_card_trial() -> None:
    """When Plus trial is 0đ with card/wallets/link, produces [trial_0d, apple_pay, gpay, card, link]."""
    init_payload = {
        "currency": "usd",
        "elements_options": {
            "amount": 0,
            "currency": "usd",
            "payment_method_types": ["card", "link"],
        },
        "invoice": {
            "total": 0,
            "amount_due": 0,
            "currency": "usd",
        },
    }
    details = coupon_check._extract_stripe_init_details(init_payload)
    assert details["amount_due"] == 0
    assert details["currency"] == "USD"
    assert "card" in details["methods"]
    assert "link" in details["methods"]
    assert "apple_pay" in details["methods"]
    assert "google_pay" in details["methods"]

    badges = coupon_check.build_coupon_badges(
        plus_eligible=True,
        amount_due=details["amount_due"],
        methods=details["methods"],
    )
    assert badges == ["trial_0d", "apple_pay", "gpay", "card", "link"], f"Unexpected badges: {badges}"
    print("[OK] TRIAL 0Đ + APPLE PAY + GPAY + CARD + LINK badge generation verified.")


def test_build_coupon_badges_momo_trial() -> None:
    """When Plus trial is 0đ with MoMo, produces [momo_trial]."""
    init_payload = {
        "currency": "vnd",
        "elements_options": {
            "amount": 0,
            "currency": "vnd",
            "payment_method_types": ["momo"],
        },
        "invoice": {
            "total": 0,
            "amount_due": 0,
            "currency": "vnd",
        },
    }
    details = coupon_check._extract_stripe_init_details(init_payload)
    assert details["amount_due"] == 0
    assert details["methods"] == ["momo"]

    badges = coupon_check.build_coupon_badges(
        plus_eligible=True,
        amount_due=details["amount_due"],
        methods=details["methods"],
    )
    assert badges == ["momo_trial"], f"Unexpected MoMo badges: {badges}"
    print("[OK] MOMO TRIAL 0Đ badge generation verified.")


def test_build_coupon_badges_ineligible() -> None:
    """When account is not eligible for any coupon, produces empty badge list."""
    badges = coupon_check.build_coupon_badges(plus_eligible=False, team_eligible=False)
    assert badges == []
    print("[OK] Ineligible account produces empty badge list.")


def test_build_coupon_badges_50_pct_off_never_trial_0d() -> None:
    """plus-1-month-50-pct-off (or discount.percentage=50) must produce plus_50_off, NEVER trial_0d."""
    acc_payload = {
        "accounts": {
            "default": {
                "account": {"account_id": "11111111-2222-3333-4444-555555555555", "plan_type": "free", "structure": "personal"},
                "entitlement": {"has_active_subscription": False},
                "eligible_promo_campaigns": {
                    "plus": {
                        "id": "plus-1-month-50-pct-off",
                        "metadata": {
                            "discount": {"percentage": 50},
                            "promotion_type": "discount",
                        },
                    }
                },
            }
        }
    }
    info = coupon_check._extract_accounts_info(acc_payload)
    assert info["plus_campaign_id"] == "plus-1-month-50-pct-off"
    assert info["plus_discount_pct"] == 50
    assert info["plus_promotion_type"] == "discount"

    badges_no_checkout = coupon_check.build_coupon_badges(
        plus_eligible=True,
        amount_due=None,
        methods=[],
        campaign_id="plus-1-month-50-pct-off",
        discount_pct=50,
    )
    assert badges_no_checkout == ["plus_50_off"], f"Expected ['plus_50_off'], got {badges_no_checkout}"

    badges_with_card = coupon_check.build_coupon_badges(
        plus_eligible=True,
        amount_due=1000,
        methods=["card", "link"],
        campaign_id="plus-1-month-50-pct-off",
    )
    assert badges_with_card == ["plus_50_off", "card", "link"], f"Unexpected: {badges_with_card}"

    # Legacy persisted record normalization in Job.to_dict()
    legacy_job = Job(
        id="legacy50",
        email="spink@outlook.com",
        combo="spink@outlook.com|pass",
        status="success",
        session_data={
            "coupon_info": {
                "ok": True,
                "eligible": True,
                "campaign_id": "plus-1-month-50-pct-off",
                "badges": ["trial_0d"],
            }
        },
    )
    assert legacy_job.to_dict()["coupon_badges"] == ["plus_50_off"]
    print("[OK] plus-1-month-50-pct-off -> plus_50_off (and legacy normalization) verified.")


def test_team_1_month_free_check_and_headers() -> None:
    """Verify team-1-month-free Codex Browser headers and in-page check_account_coupons logic."""
    hdrs = coupon_check._team_coupon_headers(
        "tok_abc",
        device_id="577b5cab-2dac-4771-a6e4-cbcb8fb722ab",
        account_id="37edb21e-5e66-4d37-87dc-7858a741f3e5",
    )
    assert hdrs["originator"] == "Codex Browser"
    assert hdrs["x-openai-codex-window-type"] == "browser"
    assert hdrs["x-openai-rate-limit-join-workspace"] == "1"
    assert hdrs["x-openai-rejoin-pro-cta"] == "1"
    assert hdrs["x-openai-web-frontend"] == "codex_webview"
    assert hdrs["oai-did"] == "577b5cab-2dac-4771-a6e4-cbcb8fb722ab"
    assert hdrs["oai-device-id"] == "577b5cab-2dac-4771-a6e4-cbcb8fb722ab"
    assert hdrs["chatgpt-account-id"] == "37edb21e-5e66-4d37-87dc-7858a741f3e5"
    assert hdrs["Referer"] == "https://chatgpt.com/"

    seen_calls: list[tuple[str, str, dict]] = []

    class _FakePage:
        url = "https://chatgpt.com/"

        async def evaluate(self, _js: str, arg: dict):
            path = arg["path"]
            seen_calls.append((arg["method"], path, arg["headers"]))
            if "accounts/check" in path:
                return {
                    "status": 200,
                    "text": '{"accounts":{"default":{"account":{"account_id":"37edb21e-5e66-4d37-87dc-7858a741f3e5","plan_type":"free","structure":"personal"},"eligible_promo_campaigns":{}}}}',
                }
            if "coupon=plus-1-month-free" in path:
                return {"status": 200, "text": '{"coupon":"plus-1-month-free","state":"not_eligible","redemption":{"redeemed":false}}'}
            if "coupon=team-1-month-free" in path:
                return {
                    "status": 200,
                    "text": '{"coupon":"team-1-month-free","state":"eligible","redemption":{"redeemed":false,"redeemed_by_user":false,"redeemed_by_workspace":false}}',
                }
            return {"status": 404, "text": "{}"}

    out = asyncio.run(
        coupon_check.check_account_coupons(
            "tok_abc",
            cookies=[{"name": "oai-did", "value": "577b5cab-2dac-4771-a6e4-cbcb8fb722ab", "domain": ".chatgpt.com"}],
            page=_FakePage(),
        )
    )
    assert out["ok"] is True
    assert out["plus_trial_eligible"] is False
    assert out["team_trial_eligible"] is True
    assert out["team_campaign_id"] == "team-1-month-free"
    assert out["team_coupon_state"] == "eligible"
    assert out["badges"] == ["team_trial"], f"Expected ['team_trial'], got {out['badges']}"
    team_call = next(c for c in seen_calls if "coupon=team-1-month-free" in c[1])
    assert team_call[2]["originator"] == "Codex Browser"
    assert team_call[2]["chatgpt-account-id"] == "37edb21e-5e66-4d37-87dc-7858a741f3e5"
    print("[OK] team-1-month-free check_account_coupons + Codex Browser headers verified.")


def test_job_to_dict_serializes_coupon_badges() -> None:
    """Job.to_dict() and SessionJob.to_dict() expose coupon_badges from session_data persistence."""
    job = Job(
        id="job123",
        email="user@gmail.com",
        combo="user@gmail.com|pass",
        status="success",
        session_data={
            "coupon_info": {
                "ok": True,
                "eligible": True,
                "badges": ["trial_0d", "apple_pay", "gpay", "card", "link"],
            }
        },
    )
    d = job.to_dict()
    assert d["coupon_badges"] == ["trial_0d", "apple_pay", "gpay", "card", "link"]
    assert d["coupon_info"]["eligible"] is True

    sjob = SessionJob(
        id="ses123",
        email="momo@gmail.com",
        password="pass",
        status="success",
        session_data={
            "account": {"planType": "free"},
            "coupon_info": {
                "ok": True,
                "eligible": True,
                "badges": ["momo_trial"],
            },
        },
    )
    sd = sjob.to_dict()
    assert sd["coupon_badges"] == ["momo_trial"]
    assert sd["plan_type"] == "free"
    print("[OK] Job.to_dict() & SessionJob.to_dict() coupon_badges serialization verified.")


def main() -> int:
    test_build_coupon_badges_card_trial()
    test_build_coupon_badges_momo_trial()
    test_build_coupon_badges_ineligible()
    test_build_coupon_badges_50_pct_off_never_trial_0d()
    test_team_1_month_free_check_and_headers()
    test_job_to_dict_serializes_coupon_badges()
    print("[ALL PASS] Coupon & payment method badge checks succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
