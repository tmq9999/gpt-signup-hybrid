"""Static contract check for GPMLogin Settings and Reg Mode UI."""
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
panel = (ROOT / "web" / "static" / "settings_panel.js").read_text(encoding="utf-8")
app = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")

for marker in (
    'data-settings-section="gpmlogin"',
    'id="settings-section-gpmlogin"',
    'data-settings-pane="gpmlogin"',
    'id="gpm-api-port"',
    'id="gpm-group-id"',
    'id="gpm-test"',
    'id="gpm-save"',
    'id="gpm-status"',
    '<option value="gpmlogin">GPMLogin (anti-detect)</option>',
):
    assert marker in html, marker

for marker in (
    'api("/api/gpmlogin/config")',
    'api("/api/gpmlogin/test"',
    'method: "POST"',
    'gpmGroupId',
    'gpmApiPort',
):
    assert marker in panel, marker

assert "localStorage" not in panel[panel.find("function loadGPMLogin"):panel.find("function saveGPMLogin")]
assert "['browser', 'gpmlogin', 'pure_request']" in app

print("[PASS] GPMLogin frontend contract")
