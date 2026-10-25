"""Dump SDK session-observer related functions (Nt / Et / se / Tt / ce)."""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sentinel_quickjs import SENTINEL_VERSION  # noqa: E402

sdk = Path(tempfile.gettempdir()) / "openai-sentinel-demo" / SENTINEL_VERSION / "sdk.js"
src = sdk.read_text(encoding="utf-8", errors="replace")
for name in ("Nt", "Et", "se", "ce", "qt", "Pt", "ie", "Tt"):
    for m in re.finditer(r"function %s\(" % name, src):
        print(f"\n=== {name} @ {m.start()}")
        print(src[m.start(): m.start() + 1100])
