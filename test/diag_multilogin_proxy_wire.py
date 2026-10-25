"""Diag: body gửi tới /api/v3/profile/quick cho proxy tùy chỉnh (che username/password)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from multilogin_integration import build_profile_parameters, parse_custom_proxy  # noqa: E402

proxy = parse_custom_proxy("http://USER-NAME:PASS-WORD@host.example:5959")
req = QuickProfileV3Request(
    browser_type="mimic", os_type="windows", automation="playwright", is_headless=False,
    parameters=build_profile_parameters(proxy),
)
wire = req.to_wire()
p = wire["parameters"]["proxy"]
print("proxy wire:", {k: ("<%d chars>" % len(v) if k in ("username", "password") else v) for k, v in p.items()})
print("proxy_masking:", wire["parameters"]["flags"].get("proxy_masking"))
print("top-level keys:", sorted(wire))
print("param keys:", sorted(wire["parameters"]))