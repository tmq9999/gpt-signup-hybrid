"""Run all UPI regression check scripts (handling legacy gpt_signup_hybrid_new alias).

Run:
    .\\.venv\\Scripts\\python.exe test/check_all_upi_regressions.py
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _register_legacy_pkg_alias() -> None:
    """Alias gpt_signup_hybrid_new -> current package root so legacy tests run unmodified."""
    pkg = types.ModuleType("gpt_signup_hybrid_new")
    pkg.__path__ = [str(ROOT)]
    sys.modules["gpt_signup_hybrid_new"] = pkg


def _run_inproc(script_path: Path) -> int:
    _register_legacy_pkg_alias()
    spec = importlib.util.spec_from_file_location(f"_reg_{script_path.stem}", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
        if hasattr(mod, "main"):
            rc = mod.main()
            return int(rc or 0)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)


def main() -> int:
    scripts = [
        "syntax_check_upi_output.py",
        "syntax_check_upi_runner.py",
        "syntax_check_upi_runner_cf_warmup.py",
        "check_upi_runner_import.py",
        "check_upi_runner_consecutive_fix.py",
        "check_upi_proxy_advance.py",
        "check_upi_proxy_diagnostic.py",
        "check_upi_proxy_from_step_settings.py",
        "check_upi_restart_logic.py",
        "check_upi_restart_default_1.py",
        "check_upi_network_recovery.py",
        "check_upi_rotating_session.py",
        "check_upi_qr_overlay.py",
        "check_upi_clear_all.py",
        "check_upi_log_format.py",
        "check_telegram_upi_feature.py",
        "check_upi_plan_check.py",
        "smoke_upi_plus_cache.py",
        "smoke_upi_retry_expired_free.py",
    ]
    failed: list[str] = []
    for name in scripts:
        p = ROOT / "test" / name
        if not p.exists():
            continue
        print(f"\n>>> Running {name} ...", flush=True)
        rc = _run_inproc(p)
        if rc != 0:
            print(f"[SUITE FAIL] {name} exited with {rc}", flush=True)
            failed.append(name)
        else:
            print(f"[SUITE PASS] {name}", flush=True)

    # JS syntax check via node --check
    upi_js = ROOT / "web" / "static" / "upi.js"
    proc = subprocess.run(["node", "--check", str(upi_js)], capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"[SUITE FAIL] node --check upi.js :: {proc.stderr}", flush=True)
        failed.append("upi.js")
    else:
        print("[SUITE PASS] node --check web/static/upi.js", flush=True)

    print(f"\n=== Regression Summary: {len(scripts) + 1 - len(failed)}/{len(scripts) + 1} passed ===", flush=True)
    if failed:
        print(f"Failed: {failed}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
