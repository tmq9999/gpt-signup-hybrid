"""Unit & integration check cho _camoufox_compat + browser_phase logging/stealth."""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from _camoufox_compat import (
    _accepted_kwargs,
    _filter_kwargs,
    build_camoufox_stealth_kwargs,
    ensure_camoufox_compat,
)


def test_filter_kwargs_against_playwright_signature() -> None:
    from playwright.async_api import Browser, BrowserType

    persistent_allowed = _accepted_kwargs(BrowserType.launch_persistent_context)
    context_allowed = _accepted_kwargs(Browser.new_context)
    assert persistent_allowed is not None
    assert context_allowed is not None

    sample = {
        "user_data_dir": "/tmp/p",
        "headless": True,
        "color_scheme": "no-override",
        "reduced_motion": "no-override",
        "forced_colors": "no-override",
        "contrast": "no-override",
        "future_playwright_2_0_flag": True,
    }
    filtered = _filter_kwargs(sample, persistent_allowed)
    assert "future_playwright_2_0_flag" not in filtered
    if "contrast" not in inspect.signature(BrowserType.launch_persistent_context).parameters:
        assert "contrast" not in filtered
    assert filtered["color_scheme"] == "no-override"
    assert filtered["headless"] is True


def test_ensure_camoufox_compat_patches_all_bindings() -> None:
    ensure_camoufox_compat()

    import camoufox.async_api as cf_async
    import camoufox.sync_api as cf_sync
    import camoufox.utils as cf_utils
    from playwright.async_api import BrowserType

    persistent_sig = inspect.signature(BrowserType.launch_persistent_context).parameters
    if "contrast" not in persistent_sig:
        assert "contrast" not in cf_utils.STOCK_MEDIA_DEFAULTS

    opts = cf_async.persistent_context_options(
        {"user_data_dir": "/tmp/p", "headless": True, "contrast": "no-override"},
        True,
    )
    if "contrast" not in persistent_sig:
        assert "contrast" not in opts
    assert opts["no_viewport"] is True

    sync_opts = cf_sync.persistent_context_options(
        {"user_data_dir": "/tmp/p", "headless": True, "contrast": "no-override"},
        False,
    )
    if "contrast" not in persistent_sig:
        assert "contrast" not in sync_opts


def test_stealth_kwargs_no_fake_screen_override() -> None:
    kw_direct = build_camoufox_stealth_kwargs(
        headless=True,
        random_screen=False,
        viewport_width=1440,
        viewport_height=800,
        has_proxy=False,
    )
    assert kw_direct["humanize"] is True
    assert kw_direct["block_webrtc"] is True
    assert kw_direct["locale"] == "en-US"
    assert kw_direct["window"] == (1440, 885)
    assert "viewport" not in kw_direct
    if sys.platform == "win32":
        assert kw_direct.get("canvas_noise") is False

    kw_proxy = build_camoufox_stealth_kwargs(
        headless=True,
        random_screen=True,
        viewport_width=1440,
        viewport_height=800,
        has_proxy=True,
    )
    assert "locale" not in kw_proxy
    assert "window" not in kw_proxy


def test_no_noisy_net_request_failed_logger() -> None:
    browser_src = (ROOT_DIR / "browser_phase.py").read_text(encoding="utf-8")
    assert "[net] request failed" not in browser_src


def test_all_camoufox_callsites_invoke_compat() -> None:
    targets = (
        "browser_phase.py",
        "session_phase.py",
        "codex_auth/runner.py",
        "icloud_hme/session.py",
        "web_recorder.py",
    )
    for rel in targets:
        content = (ROOT_DIR / rel).read_text(encoding="utf-8")
        assert "ensure_camoufox_compat()" in content, f"{rel} thiếu ensure_camoufox_compat()"


if __name__ == "__main__":
    test_filter_kwargs_against_playwright_signature()
    test_ensure_camoufox_compat_patches_all_bindings()
    test_stealth_kwargs_no_fake_screen_override()
    test_no_noisy_net_request_failed_logger()
    test_all_camoufox_callsites_invoke_compat()
    print("[PASS] test_camoufox_compat: all checks passed")
