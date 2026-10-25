"""_browser_proxy_kwargs: multilogin bỏ qua parse proxy Playwright và GeoIP cache."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import browser_phase  # noqa: E402
from models import SignupRequest  # noqa: E402

SOCKS_AUTH = "socks5://user:pass@h.example:1080"


class BrowserProxyKwargsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.geoip_calls: list[object] = []
        self._orig = browser_phase._ensure_geoip_cache
        browser_phase._ensure_geoip_cache = (
            lambda runtime_dir, *, log: self.geoip_calls.append(runtime_dir)
        )
        self.settings = SimpleNamespace(runtime_dir=Path("rt"))

    def tearDown(self) -> None:
        browser_phase._ensure_geoip_cache = self._orig

    def _req(self, reg_mode: str, proxy: str | None) -> SignupRequest:
        return SignupRequest(email="a@b.c", reg_mode=reg_mode, proxy=proxy)

    def test_multilogin_skips_parse_and_geoip(self) -> None:
        req = self._req("multilogin", SOCKS_AUTH)
        self.assertEqual(
            browser_phase._browser_proxy_kwargs(req, self.settings, lambda *_: None), {}
        )
        self.assertEqual(self.geoip_calls, [])

    def test_browser_authenticated_socks_still_rejected(self) -> None:
        req = self._req("browser", SOCKS_AUTH)
        with self.assertRaises(ValueError):
            browser_phase._browser_proxy_kwargs(req, self.settings, lambda *_: None)

    def test_browser_http_proxy_parsed_and_geoip_called(self) -> None:
        req = self._req("browser", "http://user:pass@h.example:8080")
        kwargs = browser_phase._browser_proxy_kwargs(req, self.settings, lambda *_: None)
        self.assertEqual(kwargs["proxy"]["server"], "http://h.example:8080")
        self.assertEqual(len(self.geoip_calls), 1)

    def test_no_proxy(self) -> None:
        req = self._req("browser", None)
        self.assertEqual(
            browser_phase._browser_proxy_kwargs(req, self.settings, lambda *_: None), {}
        )
        self.assertEqual(self.geoip_calls, [])


if __name__ == "__main__":
    unittest.main()
