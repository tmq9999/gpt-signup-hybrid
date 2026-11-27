"""App hot-path workload: session cache lookup/slugging & per-request TLS headers.

Simulates high-throughput batch account lookup across SessionStore and TLS persona
header resolution during multi-worker signup, relogin, and coupon eligibility checks.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from session_store import safe_email_slug
from totp_helper import normalize_secret
from user_agent_profile import (
    CURL_IMPERSONATE_CANDIDATES,
    sec_ch_ua_for_impersonate,
    user_agent_for_impersonate,
)

_EMAILS = (
    "nancy.campbell+050@gmail.com",
    "dorothy.lewis+o288@outlook.com",
    "betty-jones+f505@icloud.com",
    "helen.carter/t090@hotmail.com",
    "user+alias.tag#2026@sub.domain.org",
    "   ",
    "",
)

_SECRETS = (
    "B2P3 OQCC XINL HGPU DIS5 5DHQ DW5M ENK5",
    "jbsw-y3dp-ehpk-3pxp-q234-567a-bcde-f234",
    "MFRGGZDFMZTWQ2LKNNWG23TPOBYXE43U",
)


def run_workload(rounds: int = 40_000) -> int:
    checksum = 0
    for i in range(rounds):
        slug = safe_email_slug(_EMAILS[i % len(_EMAILS)])
        imp = CURL_IMPERSONATE_CANDIDATES[i % len(CURL_IMPERSONATE_CANDIDATES)]
        ua = user_agent_for_impersonate(imp)
        ch = sec_ch_ua_for_impersonate(imp)
        sec = normalize_secret(_SECRETS[i % len(_SECRETS)])
        checksum += len(slug) + len(ua) + len(ch) + len(sec)
    return checksum


if __name__ == "__main__":
    total = run_workload()
    print(f"workload completed: checksum={total}")
