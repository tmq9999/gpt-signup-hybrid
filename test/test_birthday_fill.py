"""Test _fill_birthday_mmddyyyy trên HTML cục bộ (Chromium của Playwright): text, masked, segments, và không có ô ngày sinh."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright  # noqa: E402

import browser_phase as bp  # noqa: E402

TEXT = '<form><input name="name"><input id="b" placeholder="MM/DD/YYYY"></form>'
MASKED = """<form><input id="b" placeholder="MM/DD/YYYY"></form>
<script>
const el = document.getElementById('b');
el.addEventListener('input', () => {
  const d = el.value.replace(/\\D/g, '').slice(0, 8);
  el.value = [d.slice(0, 2), d.slice(2, 4), d.slice(4)].filter(Boolean).join('/');
});
</script>"""
SEGMENTS = """<div role="group">
<span style="display:inline-block;min-width:40px;height:20px" role="spinbutton" tabindex="0" data-type="month" aria-valuenow="" id="m"></span>/
<span style="display:inline-block;min-width:40px;height:20px" role="spinbutton" tabindex="0" data-type="day" aria-valuenow="" id="d"></span>/
<span style="display:inline-block;min-width:40px;height:20px" role="spinbutton" tabindex="0" data-type="year" aria-valuenow="" id="y"></span></div>
<script>
const order = ['m', 'd', 'y'], limits = {m: 2, d: 2, y: 4};
let buf = '';
document.addEventListener('keydown', (e) => {
  if (!/^\\d$/.test(e.key)) return;
  const cur = document.activeElement;
  const i = order.indexOf(cur.id);
  if (i < 0) return;
  buf += e.key;
  cur.setAttribute('aria-valuenow', String(parseInt(buf, 10)));
  cur.textContent = buf;
  if (buf.length >= limits[cur.id] && i < 2) { buf = ''; document.getElementById(order[i + 1]).focus(); }
});
</script>"""
NONE = '<form><input name="age" type="number"></form>'


class BirthdayFillTest(unittest.TestCase):
    def run_case(self, html: str):
        logs: list[str] = []

        async def run():
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(channel="chrome")
                try:
                    page = await browser.new_page()
                    await page.set_content(html)
                    done = await bp._fill_birthday_mmddyyyy(page, "2001-02-14", log=logs.append)
                    value = await page.evaluate("document.getElementById('b') && document.getElementById('b').value")
                    return done, value
                finally:
                    await browser.close()
        return asyncio.run(run()), logs

    def test_plain_text(self) -> None:
        (done, value), _ = self.run_case(TEXT)
        self.assertTrue(done)
        self.assertEqual(value, "02/14/2001")

    def test_masked_text(self) -> None:
        (done, value), _ = self.run_case(MASKED)
        self.assertTrue(done)
        self.assertEqual(value, "02/14/2001")

    def test_segments(self) -> None:
        (done, _), logs = self.run_case(SEGMENTS)
        self.assertTrue(done)
        self.assertTrue(any("2/14/2001" in line for line in logs))

    def test_no_birthday_field(self) -> None:
        (done, _), _ = self.run_case(NONE)
        self.assertFalse(done)


if __name__ == "__main__":
    unittest.main(verbosity=2)

