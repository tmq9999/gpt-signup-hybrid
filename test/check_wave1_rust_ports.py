"""End-to-end verification for Wave 1 Rust PyO3 extensions enabled in production modules."""
from __future__ import annotations

import base64
import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import coupon_check
import sentinel_pow
import stripe_token


def test_stripe_token_rust_active() -> None:
    assert "stripe_token_rs" in getattr(stripe_token.compute_js_checksum, "__module__", ""), (
        f"Expected Rust _native on compute_js_checksum, got {stripe_token.compute_js_checksum.__module__}"
    )
    chk_default = stripe_token.compute_js_checksum("ppage_123abc")
    chk_explicit = stripe_token.compute_js_checksum("ppage_123abc", shift=11)
    assert chk_default == chk_explicit and len(chk_default) > 10
    cfg = stripe_token.StripeTokenConfig(
        bundle_hash="0" * 64,
        shift=11,
        rv_ts="2024-01-01 00:00:00 -0000",
        rv="e5ebd5e1e6",
        sv="3c7ef39815",
    )
    fields = stripe_token.build_token_fields(ppage_id="ppage_123abc", config=cfg)
    assert fields["js_checksum"] == chk_default
    assert len(fields["rv_timestamp"]) > 20
    print("[OK] stripe_token_rs active & build_token_fields parity verified.")


def test_sentinel_pow_rust_active() -> None:
    assert "sentinel_pow_rs" in getattr(sentinel_pow.solve_pow, "__module__", ""), (
        f"Expected Rust _native on solve_pow, got {sentinel_pow.solve_pow.__module__}"
    )
    assert sentinel_pow.fnv1a_32("key_name-1ab") == sentinel_pow._fnv1a_32("key_name-1ab")
    did = str(uuid.uuid4())
    req = sentinel_pow.generate_requirements_token(did, sentinel_pow.DEFAULT_UA, "chrome146")
    assert req.startswith("gAAAAAC") and req.endswith("~S")
    arr = json.loads(base64.b64decode(req[len("gAAAAAC") : -len("~S")]).decode("utf-8"))
    assert isinstance(arr, list) and len(arr) == 25

    solved = sentinel_pow.solve_pow("0.54321", "00", did, sentinel_pow.DEFAULT_UA, "chrome146")
    assert solved.startswith("gAAAAAB") and solved.endswith("~S")
    b64_body = solved[len("gAAAAAB") : -len("~S")]
    digest = sentinel_pow._fnv1a_32("0.54321" + b64_body)
    assert digest[:2] <= "00", f"PoW digest {digest} failed difficulty '00'"
    print("[OK] sentinel_pow_rs active & difficulty='00' digest verified.")


def test_coupon_check_rust_active() -> None:
    assert "coupon_check_rs" in getattr(coupon_check.build_coupon_badges, "__module__", ""), (
        f"Expected Rust _native on build_coupon_badges, got {coupon_check.build_coupon_badges.__module__}"
    )
    badges = coupon_check.build_coupon_badges(
        plus_eligible=True,
        team_eligible=True,
        amount_due=0,
        methods=["card", "apple_pay", "google_pay", "link"],
    )
    assert badges == ["trial_0d", "apple_pay", "gpay", "card", "link", "team_trial"]
    print("[OK] coupon_check_rs active & badge priority order verified.")


def main() -> int:
    test_stripe_token_rust_active()
    test_sentinel_pow_rust_active()
    test_coupon_check_rust_active()
    print("[ALL PASS] Wave 1 Rust PyO3 crates verified end-to-end.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
