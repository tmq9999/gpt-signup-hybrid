"""Check exact Unicode General_Category / numeric equivalence for safe_email_slug."""
from __future__ import annotations

import unicodedata


def main() -> int:
    # Compare Python str.isalnum() against category L* or N*
    diff_cat_ln = []
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        ch = chr(cp)
        py_alnum = ch.isalnum()
        cat = unicodedata.category(ch)
        cat_ln = cat[0] in ("L", "N")
        if py_alnum != cat_ln:
            diff_cat_ln.append((cp, cat, py_alnum, cat_ln))

    print(f"Python Unicode version: {unicodedata.unidata_version}")
    print(f"Codepoints where str.isalnum() != (cat[0] in ('L','N')): {len(diff_cat_ln)}")
    # Group into contiguous ranges
    ranges = []
    for cp, cat, py_alnum, _ in diff_cat_ln:
        if ranges and ranges[-1][1] + 1 == cp and ranges[-1][2] == py_alnum:
            ranges[-1] = (ranges[-1][0], cp, py_alnum, cat)
        else:
            ranges.append((cp, cp, py_alnum, cat))
    print(f"Contiguous ranges vs L|N: {len(ranges)}")
    for start, end, py_alnum, cat in ranges[:30]:
        print(f"  U+{start:04X}..U+{end:04X} cat={cat} py_isalnum={py_alnum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
