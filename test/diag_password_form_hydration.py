"""Diag: vì sao form mật khẩu click không gửi request và csrf/signin chậm (Multilogin + TEST_PROXY).

Không mua mail, KHÔNG bấm Continue. Đo:
  - thời gian từng request quan trọng (csrf, signin, authorize, script bundle) qua requestfinished/failed
  - trang /create-account/password: readyState, React đã hydrate nút submit chưa (theo thời gian)
Chạy N lần (env DIAG_RUNS, mặc định 2).
"""
from __future__ import annotations
import asyncio, os, sys, time, uuid
from pathlib import Path
from urllib.parse import urlparse
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from playwright.async_api import async_playwright  # noqa: E402
from browser_phase import _bootstrap_oauth_url, _goto_first_page  # noqa: E402
from db import get_engine, get_settings_repo  # noqa: E402
from multilogin_integration import _build_client, build_profile_parameters, load_multilogin_config, parse_custom_proxy  # noqa: E402
from multilogin_sdk.models.launcher import QuickProfileV3Request  # noqa: E402
from web.proxy_format import materialize_proxy  # noqa: E402

HYDRATION_JS = r"""() => {
  const btn = document.querySelector('button[type="submit"]');
  const keys = btn ? Object.keys(btn) : [];
  return {
    ready: document.readyState,
    btn: !!btn,
    hydrated: keys.some(k => k.startsWith('__reactProps') || k.startsWith('__reactFiber')),
    scripts: document.scripts.length,
    sentinel: typeof window.SentinelSDK,
  };
}"""


async def one_run(client, raw_proxy: str | None, run_no: int) -> None:
    proxy = parse_custom_proxy(materialize_proxy(raw_proxy)) if raw_proxy else None
    req = QuickProfileV3Request(browser_type="mimic", os_type="windows", automation="playwright",
                                is_headless=True, parameters=build_profile_parameters(proxy))
    conn = (await client.launcher.quick(req)).data
    t0 = time.monotonic()
    events: list[str] = []
    starts: dict[int, float] = {}

    def stamp() -> str:
        return f"+{time.monotonic() - t0:5.1f}s"

    def interesting(url: str) -> bool:
        p = urlparse(url)
        return (p.netloc in ("chatgpt.com", "auth.openai.com", "sentinel.openai.com", "auth-cdn.oaistatic.com", "cdn.oaistatic.com")
                and not any(s in p.path for s in ("/ces/", "/unauth-mweb/", "/rum", ".svg", ".png", ".woff", ".css")))

    try:
        async with async_playwright() as pw:
            br = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{conn.port}")
            ctx = br.contexts[0]

            def on_req(r):
                starts[id(r)] = time.monotonic()

            def on_done(r, failed=False):
                if not interesting(r.url):
                    return
                dur = time.monotonic() - starts.get(id(r), time.monotonic())
                if dur >= 1.5 or failed:
                    p = urlparse(r.url)
                    tag = f"FAILED {r.failure}" if failed else f"{dur:.1f}s"
                    events.append(f"{stamp()} slow {r.method} {p.netloc}{p.path[:60]} {tag}")

            ctx.on("request", on_req)
            ctx.on("requestfinished", lambda r: on_done(r))
            ctx.on("requestfailed", lambda r: on_done(r, True))

            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            logs: list[str] = []
            t = time.monotonic(); await _goto_first_page(page, "https://chatgpt.com/", log=logs.append)
            events.append(f"{stamp()} chatgpt.com loaded in {time.monotonic() - t:.1f}s {logs}")
            t = time.monotonic()
            url = await _bootstrap_oauth_url(page, email=f"diag{uuid.uuid4().hex[:8]}@example.com",
                                             device_id=str(uuid.uuid4()), logging_id=str(uuid.uuid4()), log=lambda m: None)
            events.append(f"{stamp()} csrf+signin in {time.monotonic() - t:.1f}s")
            p2 = await ctx.new_page()
            t = time.monotonic(); await p2.goto(url, wait_until="commit", timeout=60000)
            await asyncio.sleep(2)
            events.append(f"{stamp()} authorize commit+2s in {time.monotonic() - t:.1f}s -> {urlparse(p2.url).path}")
            t = time.monotonic()
            await p2.goto("https://auth.openai.com/create-account/password", wait_until="domcontentloaded", timeout=30000)
            events.append(f"{stamp()} password page domcontentloaded in {time.monotonic() - t:.1f}s")
            last = None
            hydrated_at = None
            for _ in range(60):
                s = await p2.evaluate(HYDRATION_JS)
                key = (s["ready"], s["btn"], s["hydrated"], s["sentinel"])
                if key != last:
                    events.append(f"{stamp()} password page state {s}")
                    last = key
                if s["hydrated"] and hydrated_at is None:
                    hydrated_at = time.monotonic() - t
                if s["hydrated"] and s["ready"] == "complete":
                    break
                await asyncio.sleep(0.5)
            events.append(f"{stamp()} hydrated after {hydrated_at if hydrated_at is None else round(hydrated_at, 1)}s from goto")
    except Exception as exc:
        events.append(f"{stamp()} EXC {type(exc).__name__}: {str(exc).splitlines()[0][:120]}")
    finally:
        await client.launcher.stop(str(conn.id))
    print(f"===== run {run_no} proxy={'none' if not raw_proxy else proxy.type}")
    for e in events:
        print("  " + e)


async def main() -> int:
    raw = os.environ.get("TEST_PROXY", "").strip() or None
    engine = get_engine()
    try:
        config = load_multilogin_config(get_settings_repo(engine))
    finally:
        engine.close()
    async with _build_client(config) as client:
        for i in range(1, int(os.environ.get("DIAG_RUNS", "2")) + 1):
            await one_run(client, raw, i)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
