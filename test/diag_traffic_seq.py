"""Diag: liệt kê chuỗi request thật (đã che) R0028..R0100 từ capture index, bỏ rum/static.

Chạy: python test/diag_traffic_seq.py [from] [to]
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDX = ROOT / "Documents-Reverse-Engineer-OPENAI" / "documents" / "04_TRAFFIC_INDEX.csv"
lo = int(sys.argv[1]) if len(sys.argv) > 1 else 28
hi = int(sys.argv[2]) if len(sys.argv) > 2 else 100
skip = re.compile(r"/rum\?|\.(js|css|woff2?|svg|png|ico)(\?|$)|sdk\.js")
with IDX.open(encoding="utf-8") as f:
    for row in csv.DictReader(f):
        n = int(row["record"][1:])
        if n < lo or n > hi or skip.search(row["url_redacted"]):
            continue
        print(row["record"], row["method"], row["status"], row["time"][11:19], row["url_redacted"][:110])
