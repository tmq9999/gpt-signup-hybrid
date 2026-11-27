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
    test_job_to_dict_serializes_coupon_badges()
    print("[ALL PASS] Coupon & payment method badge checks succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
