"""Proxy line parsing + {SID} placeholder materialization.

Pool lưu **raw line/template**; mọi consumer feed cho curl_cffi/httpx/browser PHẢI
gọi ``materialize_proxy`` trước. Module pure-sync, no I/O, no network.

Format hỗ trợ:
  - ``host:port``                 → ``http://host:port`` (no-auth)
  - ``host:port:user:pass``       → ``http://user:pass@host:port``
  - ``host:port:user``            → ``http://user@host:port`` (pass rỗng)
  - ``scheme://user:pass@host:port`` → giữ nguyên (URL form, backward-compat)

Placeholder ``{SID}`` (hoặc ``{sid}`` — case-insensitive) ở user và/hoặc pass được
thay bằng **cùng 1 SID** ngẫu nhiên mỗi lần ``materialize_proxy`` (1 base line =
vô hạn sticky session → IP khác nhau).

Đây cũng là nơi đặt **canonical** ``mask_proxy`` (gộp 2 impl cũ ở manager + upi_runner)
để DRY và hết circular import.
"""
from __future__ import annotations

import random
import re
import string
from urllib.parse import quote

# Match cả {SID} lẫn {sid} (user import thường viết chữ thường: user-{sid}:pass).
_SID_RE = re.compile(r"\{sid\}", re.IGNORECASE)

# Strip credential khỏi proxy URL nhúng trong text bất kỳ (exception message,
# detail…) trước khi đưa ra log/SSE/UI. Phủ cả URL materialized (random SID) mà
# masker theo-string không biết trước để replace.
_PROXY_CRED_RE = re.compile(r"//[^/@\s]+@")


def sanitize_proxy_text(text: str) -> str:
    """Thay ``//user:pass@`` → ``//***@`` trong text bất kỳ (chống leak creds)."""
    return _PROXY_CRED_RE.sub("//***@", text)

_SID_ALPHABET = string.ascii_lowercase + string.digits


def gen_sid(length: int = 8) -> str:
    """Random sticky-session id ``[a-z0-9]{length}``."""
    return "".join(random.choice(_SID_ALPHABET) for _ in range(length))


def has_template(line: str) -> bool:
    """True nếu line chứa placeholder ``{SID}``/``{sid}`` hoặc là dòng xoay ``kiotproxy://``."""
    if not line:
        return False
    low = line.strip().lower()
    if low.startswith("kiotproxy://") or low.startswith("kiot:"):
        return True
    return _SID_RE.search(line) is not None


def _canonicalize_at_order(rest: str) -> str:
    """Swap `host:port@user:pass` -> `user:pass@host:port` when left side has numeric port."""
    if "@" not in rest:
        return rest
    at_pos = rest.rfind("@")
    before_at = rest[:at_pos]
    after_at = rest[at_pos + 1:]
    c_after = after_at.rfind(":")
    if c_after > 0 and after_at[:c_after] and after_at[c_after + 1:].isdigit():
        return rest  # standard user:pass@host:port
    c_before = before_at.rfind(":")
    if c_before > 0 and before_at[:c_before] and before_at[c_before + 1:].isdigit():
        return f"{after_at}@{before_at}"  # swapped host:port@user:pass -> user:pass@host:port
    return rest


_NOVPROXY_REGION_NO_SID_RE = re.compile(
    r"(-region-[A-Za-z]{2})(?!-sid-)(?=[:@])",
    re.IGNORECASE,
)


def _ensure_novproxy_sticky_sid(url: str, *, sid_len: int = 8) -> str:
    """Inject `-sid-<sid>-t-5` into NovProxy `-region-XX` usernames that omit `-sid-`.

    Without `-sid-<id>-t-5`, NovProxy rotates exit IP on every TCP connection,
    causing OpenAI/Stripe to see different IPs between checkout, confirm, and approve.
    """
    if ".novproxy.io" not in url.lower() or "-sid-" in url.lower():
        return url
    sid = gen_sid(sid_len)
    return _NOVPROXY_REGION_NO_SID_RE.sub(rf"\1-sid-{sid}-t-5", url, count=1)


def materialize_proxy(line: str, *, sid_len: int = 8) -> str:
    """Line/template → concrete proxy URL ``http://user:pass@host:port``."""
    line = (line or "").strip()
    if not line:
        raise ValueError("empty proxy line")

    low_line = line.lower()
    if low_line.startswith("kiotproxy://") or low_line.startswith("kiot:"):
        from .kiotproxy import get_kiotproxy_rotator

        return get_kiotproxy_rotator().materialize_key_sync(line)

    if has_template(line):
        sid = gen_sid(sid_len)
        line = _SID_RE.sub(sid, line)

    if "://" in line:
        scheme, _, rest = line.partition("://")
        return _ensure_novproxy_sticky_sid(
            f"{scheme}://{_canonicalize_at_order(rest)}",
            sid_len=sid_len,
        )

    if "@" in line:
        canon = _canonicalize_at_order(line)
        at_pos = canon.rfind("@")
        after_at = canon[at_pos + 1:]
        colon_pos = after_at.rfind(":")
        if colon_pos > 0:
            host = after_at[:colon_pos]
            port = after_at[colon_pos + 1:]
            if host and port and port.isdigit():
                return _ensure_novproxy_sticky_sid(f"http://{canon}", sid_len=sid_len)

    parts = line.split(":", 3)  # maxsplit=3 → pass giữ được dấu ':'
    n = len(parts)
    if n == 2:
        host, port = parts
        return f"http://{host}:{port}"
    if n == 3:
        host, port, user = parts
        return _ensure_novproxy_sticky_sid(
            f"http://{quote(user, safe='')}@{host}:{port}",
            sid_len=sid_len,
        )
    if n == 4:
        host, port, user, pwd = parts
        return _ensure_novproxy_sticky_sid(
            f"http://{quote(user, safe='')}:{quote(pwd, safe='')}@{host}:{port}",
            sid_len=sid_len,
        )
    raise ValueError(f"invalid proxy format (need host:port[:user[:pass]]): {line!r}")


def mask_proxy(url: str | None) -> str:
    """Mask credential cho log/UI. None/rỗng → ``'direct'``.

    Xử cả 2 shape (pool lưu raw line colon-form, log dùng URL materialized):
      - URL form  ``scheme://user:pass@host:port`` → ``scheme://***@host:port``
      - colon raw ``host:port:user:pass``          → ``***@host:port``
      - no-auth (``host:port`` hoặc ``scheme://host:port``) → trả nguyên (không creds).
    """
    if not url:
        return "direct"
    low_url = url.strip().lower()
    if low_url.startswith("kiotproxy://") or low_url.startswith("kiot:"):
        from .kiotproxy import mask_kiotproxy_key

        return f"kiotproxy://{mask_kiotproxy_key(url)}"
    scheme, sep, rest = url.partition("://")
    if sep:  # URL form (có scheme)
        rest = _canonicalize_at_order(rest)
        if "@" not in rest:
            return url  # no-auth URL
        host_part = rest.rsplit("@", 1)[-1]
        return f"{scheme}://***@{host_part}"
    if "@" in url:  # "user:pass@host:port" or "host:port@user:pass"
        canon = _canonicalize_at_order(url)
        return f"***@{canon.rsplit('@', 1)[-1]}"
    # colon-form raw line: host:port[:user[:pass]]
    parts = url.split(":", 3)
    if len(parts) >= 3:  # có credential → ẩn
        return f"***@{parts[0]}:{parts[1]}"
    return url  # host:port / host-only — không creds


def normalize_curl_proxy(url: str | None) -> str | None:
    """Normalize proxy URL for curl_cffi (remote DNS + NovProxy port 1000 HTTP upgrade).

    - NovProxy SOCKS5 on port 443 (`socks5[h]://user:pass@*.novproxy.io:443`) drops ~50% of
      BoringSSL handshakes in curl_cffi (`curl: (35) invalid library`), whereas NovProxy's
      HTTP port 1000 on the same host & credentials has 0% TLS drops.
    - Other `socks5://` URLs are upgraded to `socks5h://` so DNS resolves via the proxy.
    """
    if not url:
        return url
    s = url.strip()
    if "://" in s:
        sch, _, rst = s.partition("://")
        s = f"{sch}://{_canonicalize_at_order(rst)}"
    lower = s.lower()
    if (lower.startswith("socks5://") or lower.startswith("socks5h://")) and ".novproxy.io:443" in lower:
        _, _, rest = s.partition("://")
        host_rewritten = re.sub(r"(?i)(\.novproxy\.io):443\b", r"\1:1000", rest)
        return f"http://{host_rewritten}"
    if lower.startswith("socks5://"):
        return "socks5h://" + s[len("socks5://"):]
    return s


__all__ = [
    "gen_sid",
    "has_template",
    "materialize_proxy",
    "mask_proxy",
    "normalize_curl_proxy",
    "sanitize_proxy_text",
]
