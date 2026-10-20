"""Static frontend contract check for Gmail94 controls."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
html = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
app = (ROOT / "web/static/app.js").read_text(encoding="utf-8")
settings = (ROOT / "web/static/settings_panel.js").read_text(encoding="utf-8")

for dom_id in (
    "gmail94-count-wrap", "gmail94-count", "settings-section-gmail94",
    "gmail94-api-key", "gmail94-save", "gmail94-test", "gmail94-status",
    "gmail94-status-badge",
):
    assert f'id="{dom_id}"' in html, dom_id

assert re.search(r'<input[^>]+type="number"[^>]+id="gmail94-count"[^>]+min="1"[^>]+max="200"[^>]+step="1"', html)
assert re.search(r'<input[^>]+type="text"[^>]+id="gmail94-api-key"', html)
for fn in ("applyMailInputKind", "readGmail94Count"):
    assert f"function {fn}" in app, fn
for fn in ("loadGmail94", "saveGmail94", "testGmail94"):
    assert f"function {fn}" in settings, fn
for endpoint in ("/api/gmail94/config", "/api/gmail94/test"):
    assert endpoint in settings, endpoint
assert "payload.gmail94_count" in app
assert "state.currentMailMode === 'gmail94'" in app
assert not re.search(r"localStorage[^\n]*gmail94|gmail94[^\n]*localStorage", app + settings, re.I)

print("[PASS] Gmail94 frontend contracts")
