"""Diag offline: curl_cffi cookie jar API sau chuỗi 302 có Set-Cookie chunk.

Server cục bộ 127.0.0.1 (HTTP, không gọi OpenAI). In ra API nào của
``session.cookies`` lộ cookie và kiểu phần tử mà mỗi API trả về.
"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import curl_cffi
from curl_cffi import requests


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass

    def do_GET(self):  # noqa: N802
        if self.path == "/callback":
            self.send_response(302)
            self.send_header("Set-Cookie", "__Secure-next-auth.session-token.0=AAA; Path=/; Secure; HttpOnly; SameSite=Lax")
            self.send_header("Set-Cookie", "__Secure-next-auth.session-token.1=BBB; Path=/; Secure; HttpOnly; SameSite=Lax")
            self.send_header("Set-Cookie", "plain=1; Path=/")
            self.send_header("Location", "/final")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")


def _report(label: str, sess) -> None:
    c = sess.cookies
    print(f"--- {label}")
    it = list(c)
    print(f"iter(cookies) -> types={[type(x).__name__ for x in it]} values={it}")
    print(f"jar -> {[(k.name, k.domain, k.secure) for k in c.jar]}")
    print(f"items() -> {[k for k, _ in c.items()]}")
    print(f"get_dict() keys -> {list(c.get_dict())}")
    print(f"get('plain') -> {c.get('plain')!r}")


def main() -> None:
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    print("curl_cffi", curl_cffi.__version__)

    s1 = requests.Session(impersonate="chrome146")
    r = s1.get(base + "/callback", allow_redirects=False)
    print("hop1 status", r.status_code)
    _report("allow_redirects=False (hop1)", s1)
    s1.close()

    s2 = requests.Session(impersonate="chrome146")
    s2.get(base + "/callback", allow_redirects=True)
    _report("allow_redirects=True", s2)
    s2.close()
    srv.shutdown()


if __name__ == "__main__":
    main()
