"""Compatibility & stealth launch helpers cho Camoufox (0.4.x / 0.5.x+) + Playwright (1.49.x+).

Giải quyết 2 vấn đề thực tế:
1. Tương thích Playwright version:
   Camoufox >= 0.5.x truyền ``contrast='no-override'`` (Playwright >= 1.51) vào
   ``launch_persistent_context()`` / ``new_context()`` / ``new_page()``, gây
   ``TypeError`` trên ``playwright==1.49.1``. Module này introspect chữ ký thật
   của Playwright đang cài (idempotent) và lọc bỏ mọi kwarg chưa hỗ trợ.
2. Cấu hình cửa sổ & chống lộ fingerprint trên Camoufox 0.5.x:
   - Không ghi đè thủ công ``screen.width/height = w/(h+85)`` (độ phân giải giả
     như ``1440x885`` không tồn tại ngoài đời thực, làm lộ bot trước Sentinel).
   - Dùng tham số gốc ``window=(w, h)`` + ``Screen`` của Camoufox (tự căn vào
     màn hình thực ``1920x1080`` / ``1536x864`` có taskbar chuẩn).
   - Trên Windows host thật (``sys.platform == 'win32'``), tắt ``canvas_noise``
     để giữ nguyên hành vi canvas chuẩn của stock Firefox (tránh bị nhận diện
     như Tor/LibreWolf ``privacy.resistFingerprinting``).
"""

from __future__ import annotations

import inspect
import sys
from functools import wraps
from typing import Any

_PATCHED = False


def _accepted_kwargs(callable_obj: Any) -> frozenset[str] | None:
    """Trả về tập tên keyword args hợp lệ, hoặc ``None`` nếu hàm nhận ``**kwargs``."""
    sig = inspect.signature(callable_obj)
    names: set[str] = set()
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return None
        if param.name == "self":
            continue
        if param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            names.add(param.name)
    return frozenset(names)


def _filter_kwargs(opts: dict[str, Any], allowed: frozenset[str] | None) -> dict[str, Any]:
    if allowed is None:
        return opts
    if all(k in allowed for k in opts):
        return opts
    return {k: v for k, v in opts.items() if k in allowed}


def ensure_camoufox_compat() -> None:
    """Đồng bộ runtime options của Camoufox với phiên bản Playwright đang cài."""
    global _PATCHED
    if _PATCHED:
        return

    try:
        import camoufox.utils as cf_utils
        from playwright.async_api import Browser, BrowserType
    except ImportError:
        return

    persistent_allowed = _accepted_kwargs(BrowserType.launch_persistent_context)
    context_allowed = _accepted_kwargs(Browser.new_context)
    page_allowed = _accepted_kwargs(Browser.new_page)

    media_defaults = getattr(cf_utils, "STOCK_MEDIA_DEFAULTS", None)
    if isinstance(media_defaults, dict):
        for allowed in (persistent_allowed, context_allowed, page_allowed):
            if allowed is not None:
                for key in list(media_defaults.keys()):
                    if key not in allowed:
                        media_defaults.pop(key, None)

    orig_persistent_opts = getattr(cf_utils, "persistent_context_options", None)
    if callable(orig_persistent_opts) and not getattr(orig_persistent_opts, "_gsh_compat", False):

        @wraps(orig_persistent_opts)
        def _compat_persistent_context_options(*args: Any, **kwargs: Any) -> dict[str, Any]:
            opts = orig_persistent_opts(*args, **kwargs)
            return _filter_kwargs(opts, persistent_allowed)

        _compat_persistent_context_options._gsh_compat = True  # type: ignore[attr-defined]
        cf_utils.persistent_context_options = _compat_persistent_context_options

        for mod_name in ("camoufox.async_api", "camoufox.sync_api"):
            try:
                mod = __import__(mod_name, fromlist=["persistent_context_options"])
                if hasattr(mod, "persistent_context_options"):
                    setattr(mod, "persistent_context_options", _compat_persistent_context_options)
            except ImportError:
                pass

    orig_new_context_opts = getattr(cf_utils, "new_context_options", None)
    if callable(orig_new_context_opts) and not getattr(orig_new_context_opts, "_gsh_compat", False):

        @wraps(orig_new_context_options := orig_new_context_opts)
        def _compat_new_context_options(*args: Any, **kwargs: Any) -> dict[str, Any]:
            opts = orig_new_context_options(*args, **kwargs)
            return _filter_kwargs(opts, context_allowed)

        _compat_new_context_options._gsh_compat = True  # type: ignore[attr-defined]
        cf_utils.new_context_options = _compat_new_context_options

        for mod_name in ("camoufox.async_api", "camoufox.sync_api"):
            try:
                mod = __import__(mod_name, fromlist=["new_context_options"])
                if hasattr(mod, "new_context_options"):
                    setattr(mod, "new_context_options", _compat_new_context_options)
            except ImportError:
                pass

    _PATCHED = True


def build_camoufox_stealth_kwargs(
    *,
    headless: bool,
    random_screen: bool,
    viewport_width: int,
    viewport_height: int,
    has_proxy: bool,
) -> dict[str, Any]:
    """Tạo bộ tham số khởi tạo Camoufox tự nhiên, nhất quán với Sentinel/Turnstile."""
    ensure_camoufox_compat()
    kwargs: dict[str, Any] = {
        "humanize": True,
        "block_webrtc": True,
    }

    # Khi có proxy + geoip=True, để Camoufox tự khớp locale/timezone theo IP exit;
    # chỉ ghim en-US khi chạy direct (không có proxy).
    if not has_proxy:
        kwargs["locale"] = "en-US"

    # Trên Windows host thật (persona os=['windows']), tắt canvas_noise để giữ
    # stock Firefox Direct2D/ANGLE canvas thay vì nhiễu kiểu Tor/LibreWolf.
    try:
        import camoufox.utils as cf_utils

        launch_sig = inspect.signature(cf_utils.launch_options).parameters
        if "canvas_noise" in launch_sig and sys.platform == "win32":
            kwargs["canvas_noise"] = False
    except Exception:
        pass

    if not random_screen:
        chrome_h = 85
        outer_w = max(1024, int(viewport_width))
        outer_h = max(720, int(viewport_height) + chrome_h)
        max_w = max(outer_w, 1920)
        max_h = max(outer_h, 1080)

        if not headless:
            try:
                from camoufox.display import largest_display

                disp = largest_display()
                if disp is not None and disp.width and disp.height:
                    outer_w = min(outer_w, int(disp.width))
                    outer_h = min(outer_h, int(disp.height))
                    max_w = int(disp.width)
                    max_h = int(disp.height)
            except Exception:
                pass

        try:
            from camoufox.utils import Screen as _Screen

            kwargs["screen"] = _Screen(max_width=max_w, max_height=max_h)
        except Exception:
            pass
        kwargs["window"] = (outer_w, outer_h)

    return kwargs
