"""run_browser_phase ở reg_mode=multilogin không được tạo/xóa profile Camoufox/Chromium cục bộ."""
from __future__ import annotations

import asyncio
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_phase  # noqa: E402
from config import load_settings  # noqa: E402


class _StopFlow(Exception):
    pass


class MultiloginNoLocalProfileTest(unittest.TestCase):
    def test_multilogin_does_not_prepare_local_profile(self) -> None:
        prepared: list = []
        removed: list = []
        reached: list = []

        @asynccontextmanager
        async def fake_open(**_kwargs):
            reached.append(True)
            raise _StopFlow("dừng sau khi qua bước chuẩn bị profile")
            yield  # pragma: no cover

        request = SimpleNamespace(
            reg_mode="multilogin", tls_insecure=False, har_capture=False, profile_template=False,
            proxy=None, headless=True, keep_browser_open=False, mfa_inline=False,
            viewport_width=1280, viewport_height=800, email="x@example.com",
        )
        with (
            patch.object(browser_phase, "prepare_profile_dir", lambda **kw: prepared.append(kw)),
            patch.object(browser_phase.shutil, "rmtree", lambda p, **kw: removed.append(p)),
            patch.object(browser_phase, "open_multilogin_signup_context", fake_open),
        ):
            with self.assertRaises(Exception) as cm:
                asyncio.run(browser_phase.run_browser_phase(
                    request=request, settings=load_settings(), mail_provider=object(),
                    otp_started_at=None, log=lambda _m: None, multilogin_config=object(),
                ))
        chain, exc = [], cm.exception
        while exc is not None:
            chain.append(type(exc).__name__)
            exc = exc.__cause__ or exc.__context__
        self.assertTrue(reached, f"không tới bước mở Multilogin: {chain}")
        self.assertIn("_StopFlow", chain)
        self.assertEqual(prepared, [])
        self.assertEqual(removed, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
