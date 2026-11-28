"""Browser-based checkout helpers for optional passive verification and session approval."""
from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import functools
import http.server
import json
import os
import socketserver
import tempfile
import threading
import time
import uuid
from typing import Any, Callable
from urllib.parse import quote, urlparse

from _camoufox_compat import ensure_camoufox_compat
from user_agent_profile import WINDOWS_USER_AGENT

_STRIPE_ASSET_VERSION = "v37.5"
_PW_TLS = threading.local()
_PW_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="upi-pw-warm"
)


def _shutdown_pw_executor() -> None:
    try:
        _PW_EXECUTOR.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass


atexit.register(_shutdown_pw_executor)


def _acquire_warm_browser(*, use_proxy: bool) -> Any:
    """Acquire a thread-local warm Chromium browser (proxied per-context or direct)."""
    from playwright.sync_api import sync_playwright

    pw = getattr(_PW_TLS, "pw", None)
    if pw is None:
        pw = sync_playwright().start()
        _PW_TLS.pw = pw

    attr_name = "browser_proxied" if use_proxy else "browser_direct"
    browser = getattr(_PW_TLS, attr_name, None)
    if browser is not None:
        try:
            if browser.is_connected():
                return browser
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass

    launch_opts: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
    }
    if use_proxy:
        launch_opts["proxy"] = {"server": "http://per-context"}
    browser = _launch_chromium_with_fallback(pw, launch_opts)
    setattr(_PW_TLS, attr_name, browser)
    return browser


def _launch_chromium_with_fallback(pw: Any, launch_opts: dict[str, Any]) -> Any:
    """Launch Playwright Chromium, falling back to system Chrome / Edge if headless_shell is absent."""
    last_exc: Exception | None = None
    for channel in (None, "chrome", "msedge"):
        opts = dict(launch_opts)
        if channel:
            opts["channel"] = channel
        try:
            return pw.chromium.launch(**opts)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Failed to launch Chromium")


def _to_playwright_proxy(proxy_url: str | None) -> dict[str, str] | None:
    raw = (proxy_url or "").strip()
    if not raw:
        return None
    try:
        from web.proxy_format import normalize_curl_proxy

        raw = normalize_curl_proxy(raw) or raw
        parsed = urlparse(raw)
        host = parsed.hostname or ""
        if not host:
            return None
        scheme = (parsed.scheme or "http").replace("socks5h", "socks5")
        port = parsed.port
        # Chromium does not support authenticated SOCKS5 directly; upgrade novproxy:443 to HTTP:1000
        if scheme == "socks5" and parsed.username:
            if "novproxy.io" in host.lower() and port in (443, None):
                scheme = "http"
                port = 1000
            else:
                return None
        server = f"{scheme}://{host}"
        if port:
            server += f":{port}"
        cfg: dict[str, str] = {"server": server, "bypass": "<-loopback>,127.0.0.1,localhost"}
        if parsed.username:
            cfg["username"] = parsed.username
        if parsed.password:
            cfg["password"] = parsed.password
        return cfg
    except Exception:
        return None


def _build_stripe_verification_html(
    *,
    frame_id: str,
    wrapper_url: str,
    site_key: str,
    rqdata: str,
    locale: str,
) -> str:
    init_msg = {"tag": "INITIALIZE_HCAPTCHA_INVISIBLE", "message": {"sitekey": site_key}}
    exec_msg = {
        "tag": "EXECUTE_HCAPTCHA_INVISIBLE",
        "message": {
            "sitekey": site_key,
            "rqdata": rqdata,
            "data": {
                "merchant_id": "",
                "locale": locale or "en-IN",
                "flow": "passive_captcha",
                "captcha_vendor": "hcaptcha",
            },
        },
    }
    signals = [
        {
            "tag": "SEND_FRAUD_SIGNALS_HCAPTCHA_INVISIBLE",
            "message": {"type": "mouse", "eventName": "mousemove", "coordinates": {"x": 168, "y": 132}},
        },
        {
            "tag": "SEND_FRAUD_SIGNALS_HCAPTCHA_INVISIBLE",
            "message": {"type": "pointer", "eventName": "pointermove", "coordinates": {"x": 214, "y": 176}},
        },
        {
            "tag": "SEND_FRAUD_SIGNALS_HCAPTCHA_INVISIBLE",
            "message": {"type": "keyboard", "eventName": "keydown"},
        },
    ]
    return f"""<!doctype html>
<html>
  <head><meta charset="utf-8"><title>Stripe Verification</title></head>
  <body>
    <iframe id="verifyFrame" src="{wrapper_url}" style="width:420px;height:720px;border:0"></iframe>
    <script>
      const frameID = {json.dumps(frame_id)};
      const initPayload = {json.dumps(init_msg)};
      const executePayload = {json.dumps(exec_msg)};
      const signalPayloads = {json.dumps(signals)};
      let initialized = false;
      let executed = false;
      function sendLocal(path, body) {{
        fetch(path, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify(body || {{}}),
          keepalive: true,
        }}).catch(() => {{}});
      }}
      function postChild(source, origin, payload) {{
        source.postMessage({{
          type: "stripe-third-party-parent-to-child",
          frameID,
          payload,
        }}, origin);
      }}
      window.addEventListener("message", (event) => {{
        const data = event.data || {{}};
        if (data.type === "stripe-third-party-frame-ready" && data.frameID === frameID) {{
          if (!initialized) {{
            initialized = true;
            postChild(event.source, event.origin, initPayload);
          }}
          return;
        }}
        if (data.type !== "stripe-third-party-child-to-parent" || data.frameID !== frameID) return;
        const payload = data.payload || {{}};
        if (payload.tag === "LOAD_HCAPTCHA_INVISIBLE" && !executed) {{
          executed = true;
          signalPayloads.forEach((p, i) => setTimeout(() => postChild(event.source, event.origin, p), 50 * i));
          setTimeout(() => postChild(event.source, event.origin, executePayload), 180);
          return;
        }}
        if (payload.tag === "RESPONSE_HCAPTCHA_INVISIBLE") {{
          const val = payload.value || {{}};
          sendLocal("/result", {{token: val.response || "", ekey: val.key || ""}});
          return;
        }}
        if (payload.tag === "ERROR_HCAPTCHA_INVISIBLE") {{
          sendLocal("/error", {{error: (payload.value || {{}}).error || "verification_failed"}});
        }}
      }});
    </script>
  </body>
</html>"""


def _run_passive_verification_sync(
    *,
    site_key: str,
    rqdata: str,
    proxy: str | None,
    locale: str,
    timeout_ms: int,
) -> dict[str, str]:
    ensure_camoufox_compat()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {}

    with tempfile.TemporaryDirectory(prefix="stripe-verify-") as tmpdir:
        state: dict[str, Any] = {"result": None, "error": None}
        done_evt = threading.Event()

        class _Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, directory=tmpdir, **kwargs)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
                except Exception:
                    data = {}
                if self.path == "/result":
                    state["result"] = data
                    done_evt.set()
                elif self.path == "/error":
                    state["error"] = data
                    done_evt.set()
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
            allow_reuse_address = True
            daemon_threads = True

        httpd = _Server(("127.0.0.1", 0), _Handler)
        port = httpd.server_address[1]
        origin = f"http://127.0.0.1:{port}"
        frame_id = str(uuid.uuid4())
        wrapper_url = (
            f"https://b.stripecdn.com/stripethirdparty-srv/assets/{_STRIPE_ASSET_VERSION}"
            f"/HCaptchaInvisible.html?id={frame_id}&origin={quote(origin, safe='')}"
        )
        html_doc = _build_stripe_verification_html(
            frame_id=frame_id,
            wrapper_url=wrapper_url,
            site_key=site_key,
            rqdata=rqdata,
            locale=locale,
        )
        with open(os.path.join(tmpdir, "index.html"), "w", encoding="utf-8") as fp:
            fp.write(html_doc)

        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()

        context = None
        try:
            pw_proxy = _to_playwright_proxy(proxy)
            browser = _acquire_warm_browser(use_proxy=bool(pw_proxy))
            ctx_opts: dict[str, Any] = {
                "viewport": {"width": 1280, "height": 960},
                "user_agent": WINDOWS_USER_AGENT,
                "locale": locale or "en-IN",
                "timezone_id": "Asia/Kolkata",
                "extra_http_headers": {"Accept-Language": "en-IN,en;q=0.9"},
            }
            if pw_proxy:
                ctx_opts["proxy"] = pw_proxy
            context = browser.new_context(**ctx_opts)
            page = context.new_page()
            page.goto(f"{origin}/index.html", wait_until="domcontentloaded", timeout=45000)
            deadline = time.monotonic() + max(10.0, timeout_ms / 1000.0)
            while time.monotonic() < deadline and not done_evt.is_set():
                page.wait_for_timeout(200)
            res = state.get("result") or {}
            token = str(res.get("token") or "").strip()
            ekey = str(res.get("ekey") or "").strip()
            if not token:
                return {}
            out = {"passive_captcha_token": token, "passive_captcha_ekey": ekey}
            return out
        except Exception:
            return {}
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass


async def resolve_stripe_passive_verification(
    init_payload: dict[str, Any],
    *,
    proxy: str | None,
    locale: str = "en-IN",
    timeout_ms: int = 60000,
    log: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Extract passive verification site_key/rqdata from init payload and resolve if present."""
    if not isinstance(init_payload, dict):
        return {}
    site_key = str(init_payload.get("site_key") or "").strip()
    rqdata = str(init_payload.get("rqdata") or "").strip()
    nested = init_payload.get("passive_captcha")
    if isinstance(nested, dict):
        site_key = str(nested.get("site_key") or site_key).strip()
        rqdata = str(nested.get("rqdata") or rqdata).strip()
    if not site_key:
        return {}
    if log:
        log(f"[upi] stripe passive verification requested (site_key={site_key[:12]}...)")
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(
        _PW_EXECUTOR,
        functools.partial(
            _run_passive_verification_sync,
            site_key=site_key,
            rqdata=rqdata,
            proxy=proxy,
            locale=locale,
            timeout_ms=timeout_ms,
        ),
    )
    if not res and proxy:
        res = await loop.run_in_executor(
            _PW_EXECUTOR,
            functools.partial(
                _run_passive_verification_sync,
                site_key=site_key,
                rqdata=rqdata,
                proxy=None,
                locale=locale,
                timeout_ms=timeout_ms,
            ),
        )
    return res


def _run_browser_approve_sync(
    *,
    access_token: str,
    session_cookies: list[dict[str, Any]] | None,
    device_id: str,
    proxy: str | None,
    processor_entity: str,
    cs_id: str,
    timeout_ms: int,
) -> dict[str, Any]:
    ensure_camoufox_compat()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"ok": False, "result": None, "error": "playwright_unavailable"}

    page_url = f"https://chatgpt.com/checkout/{processor_entity}/{cs_id}"
    observed: dict[str, str] = {"observation": "", "attestation": ""}
    context = None
    try:
        pw_proxy = _to_playwright_proxy(proxy)
        browser = _acquire_warm_browser(use_proxy=bool(pw_proxy))
        ctx_opts: dict[str, Any] = {
            "user_agent": WINDOWS_USER_AGENT,
            "locale": "en-IN",
            "timezone_id": "Asia/Kolkata",
            "ignore_https_errors": True,
        }
        if pw_proxy:
            ctx_opts["proxy"] = pw_proxy
        context = browser.new_context(**ctx_opts)
        cookies_to_set: list[dict[str, Any]] = [
            {"name": "oai-did", "value": device_id, "url": "https://chatgpt.com"},
        ]
        for ck in session_cookies or []:
            if isinstance(ck, dict) and ck.get("name") and ck.get("value"):
                cookies_to_set.append(
                    {
                        "name": str(ck["name"]),
                        "value": str(ck["value"]),
                        "url": "https://chatgpt.com",
                    }
                )
        context.add_cookies(cookies_to_set)

        def _on_request(req: Any) -> None:
            try:
                hdrs = {str(k).lower(): str(v) for k, v in (req.all_headers() or {}).items()}
                if hdrs.get("x-oai-is-client-observation"):
                    observed["observation"] = hdrs["x-oai-is-client-observation"]
                if hdrs.get("oai-web-deployment-attestation"):
                    observed["attestation"] = hdrs["oai-web-deployment-attestation"]
            except Exception:
                pass

        def _on_route(route: Any) -> None:
            req = route.request
            if "chatgpt.com/backend-api/" in str(req.url or "").lower():
                try:
                    hdrs = dict(req.all_headers() or {})
                except Exception:
                    hdrs = {}
                hdrs["authorization"] = f"Bearer {access_token}"
                hdrs["oai-device-id"] = device_id
                if observed["observation"]:
                    hdrs["x-oai-is-client-observation"] = observed["observation"]
                if observed["attestation"]:
                    hdrs["oai-web-deployment-attestation"] = observed["attestation"]
                route.continue_(headers=hdrs)
            else:
                route.continue_()

        page = context.new_page()
        context.on("request", _on_request)
        page.route("**/*", _on_route)
        page.goto(page_url, wait_until="domcontentloaded", timeout=min(timeout_ms, 45000))
        page.wait_for_timeout(2000)
        if not observed["observation"]:
            try:
                page.evaluate(
                    "() => fetch('/backend-api/models?history_and_training_disabled=false', {credentials:'include'}).then(r => r.text()).catch(() => '')"
                )
                page.wait_for_timeout(1200)
            except Exception:
                pass

        resp_obj = page.evaluate(
            """async ({csId, processor, did}) => {
              const r = await fetch('/backend-api/payments/checkout/approve', {
                method: 'POST',
                credentials: 'include',
                headers: {
                  'content-type': 'application/json',
                  'accept': 'application/json',
                  'oai-device-id': did,
                  'x-openai-target-path': '/backend-api/payments/checkout/approve',
                  'x-openai-target-route': '/backend-api/payments/checkout/approve',
                },
                body: JSON.stringify({checkout_session_id: csId, processor_entity: processor}),
              });
              const text = await r.text();
              return {status: r.status, body: text.slice(0, 2000)};
            }""",
            {"csId": cs_id, "processor": processor_entity, "did": device_id},
        )
        status = int((resp_obj or {}).get("status") or 0)
        raw_body = str((resp_obj or {}).get("body") or "{}")
        try:
            parsed = json.loads(raw_body)
        except Exception:
            parsed = {}
        result_val = str((parsed or {}).get("result") or "").strip().lower() or None
        return {
            "ok": status == 200 and result_val == "approved",
            "http_status": status,
            "result": result_val,
            "observation": bool(observed["observation"]),
            "attestation": observed["attestation"],
            "data": parsed if isinstance(parsed, dict) else None,
            "error": None if (status == 200 and result_val == "approved") else f"http={status} result={result_val}",
        }
    except Exception as exc:
        return {"ok": False, "http_status": None, "result": None, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass


async def browser_approve_checkout_fallback(
    *,
    access_token: str,
    session_cookies: list[dict[str, Any]] | None,
    device_id: str,
    proxy: str | None,
    processor_entity: str,
    cs_id: str,
    timeout_ms: int = 45000,
) -> dict[str, Any]:
    """Run same-session browser approval fallback when HTTP approval returns blocked."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _PW_EXECUTOR,
        functools.partial(
            _run_browser_approve_sync,
            access_token=access_token,
            session_cookies=session_cookies,
            device_id=device_id,
            proxy=proxy,
            processor_entity=processor_entity,
            cs_id=cs_id,
            timeout_ms=timeout_ms,
        ),
    )
