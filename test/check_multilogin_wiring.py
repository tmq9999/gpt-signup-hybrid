"""Kiểm tra nối Multilogin vào models / browser_phase / signup (không mở browser)."""
from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import ValidationError  # noqa: E402

import browser_phase  # noqa: E402
import models  # noqa: E402
import signup  # noqa: E402


def check_models() -> None:
    req = models.SignupRequest(email="a@b.c", reg_mode="multilogin")
    assert req.reg_mode == "multilogin"
    try:
        models.SignupRequest(email="a@b.c", reg_mode="gpmlogin")
    except ValidationError:
        pass
    else:
        raise AssertionError("reg_mode 'gpmlogin' phải bị từ chối")
    gpm_fields = [n for n in models.SignupRequest.model_fields if n.startswith("gpm_")]
    assert not gpm_fields, f"còn field gpm_*: {gpm_fields}"


def check_fail_fast() -> None:
    req = models.SignupRequest(email="a@b.c", reg_mode="multilogin")

    async def _run() -> None:
        # Fail-fast chạy trước mọi truy cập settings/mail_provider nên truyền None là đủ.
        await browser_phase.run_browser_phase(
            request=req,
            settings=None,
            mail_provider=None,
            otp_started_at=None,
            log=lambda *_: None,
            multilogin_config=None,
        )

    try:
        asyncio.run(_run())
    except browser_phase.BrowserPhaseError:
        return
    raise AssertionError("phải raise BrowserPhaseError khi thiếu multilogin_config")


def check_signup_signature() -> None:
    import inspect

    param = inspect.signature(signup.run_signup).parameters.get("multilogin_config")
    assert param is not None and param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is None


def check_no_gpm() -> None:
    for name in ("browser_phase.py", "signup.py", "models.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        hits = [
            f"{name}:{i}: {line.strip()}"
            for i, line in enumerate(text.splitlines(), 1)
            if re.search(r"gpm", line, re.IGNORECASE)
        ]
        assert not hits, "còn tham chiếu GPM:\n" + "\n".join(hits)


def main() -> None:
    for fn in (check_models, check_fail_fast, check_signup_signature, check_no_gpm):
        fn()
        print(f"[PASS] {fn.__name__}")
    print("MULTILOGIN_WIRING_OK")


if __name__ == "__main__":
    main()
