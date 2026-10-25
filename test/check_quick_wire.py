"""In toàn bộ body POST /api/v3/profile/quick tool gửi (che username/password)."""
from __future__ import annotations
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from multilogin_integration import build_profile_parameters, parse_custom_proxy  # noqa: E402
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402

for label, proxy in (("http proxy có auth", parse_custom_proxy("http://USER:PASS@host.example:5959")), ("không proxy", None)):
    wire = QuickProfileV3Request(
        browser_type="mimic", os_type="windows", automation="playwright", is_headless=True,
        parameters=build_profile_parameters(proxy),
    ).to_wire()
    p = wire.get("parameters", {}).get("proxy")
    if p:
        for k in ("username", "password"):
            if k in p:
                p[k] = "***"
    print(f"--- {label}")
    print(json.dumps(wire, indent=2, ensure_ascii=False))
