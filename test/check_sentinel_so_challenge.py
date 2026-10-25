"""Live probe: does /sentinel/req return a `so` block for given flows?"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from curl_cffi import requests as cr  # noqa: E402

import sentinel_quickjs as sq  # noqa: E402

session = cr.Session(impersonate="chrome")
did = str(uuid.uuid4())
sdk = sq._ensure_sdk_file(session, 45000)
for flow in ("oauth_create_account", "username_password_create"):
    req = sq.get_sentinel_token_via_quickjs  # ensure import ok
    # get request_p via requirements action
    out = sq._run_quickjs_action(
        action="requirements", sdk_file=sdk, quickjs_script=sq._quickjs_script_path(),
        payload={"device_id": did, **sq._navigator_payload()}, timeout_ms=45000,
    )
    ch = sq._fetch_sentinel_challenge(
        session, device_id=did, flow=flow, request_p=out["request_p"], timeout_ms=45000,
    )
    so = ch.get("so")
    if so:
        res = sq._run_quickjs_action(
            action="so_token", sdk_file=sdk, quickjs_script=sq._quickjs_script_path(),
            payload={"device_id": did, "flow": flow, "challenge": ch,
                     "request_p": out["request_p"], **sq._navigator_payload()},
            timeout_ms=45000,
        )
        import base64, json
        tok = json.loads(res.get("so_token"))
        print("  so_token keys:", sorted(tok), "id:", tok.get("id"), "flow:", tok.get("flow"))
        print("  so decoded:", base64.b64decode(tok["so"] + "==")[:200])
    print(flow, "keys:", sorted(ch.keys()))
    if isinstance(so, dict):
        print("  so keys:", sorted(so.keys()), "required:", so.get("required"),
              "collector_dx len:", len(str(so.get("collector_dx", ""))),
              "snapshot_dx len:", len(str(so.get("snapshot_dx", ""))))
    else:
        print("  so:", so)
