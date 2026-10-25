"""Static contract check for Multilogin Settings and Reg Mode UI."""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "web" / "static"
html = (STATIC / "index.html").read_text(encoding="utf-8")
panel = (STATIC / "settings_panel.js").read_text(encoding="utf-8")
app = (STATIC / "app.js").read_text(encoding="utf-8")

for marker in (
    'data-settings-section="multilogin"',
    'id="settings-section-multilogin"',
    'data-settings-pane="multilogin"',
    'id="ml-token"',
    'id="ml-launcher-url"',
    'id="ml-proxy-mode"',
    'id="ml-country"',
    'id="ml-protocol"',
    'id="ml-session"',
    'id="ml-isp-id"',
    'id="ml-traffic"',
    'id="ml-test"',
    'id="ml-save"',
    'id="ml-status"',
    'id="ml-status-badge"',
    '<option value="multilogin">Multilogin (anti-detect)</option>',
    '<option value="custom">',
    '<option value="multilogin_residential">',
    '<option value="multilogin_isp">',
):
    assert marker in html, marker

token_input = re.search(r'<input[^>]*id="ml-token"[^>]*>', html).group(0)
assert 'type="password"' in token_input and "value=" not in token_input, token_input

for marker in (
    'api("/api/multilogin/config")',
    'api("/api/multilogin/test"',
    'api("/api/multilogin/config", {',
    'method: "POST"',
    "function loadMultilogin",
    "function testMultilogin",
    "function saveMultilogin",
):
    assert marker in panel, marker

start = panel.find("// ── Multilogin section")
end = panel.find("// ── Paste modal")
assert 0 < start < end
ml_block = panel[start:end]
assert "localStorage" not in ml_block and "sessionStorage" not in ml_block
assert 'dom.mlToken.value = ""' in ml_block, "token input must be cleared after save"

assert "['browser', 'multilogin', 'pure_request']" in app

for name, text in (("index.html", html), ("settings_panel.js", panel), ("app.js", app)):
    assert "gpm" not in text.lower(), f"gpm reference left in {name}"

print("[PASS] Multilogin frontend contract")