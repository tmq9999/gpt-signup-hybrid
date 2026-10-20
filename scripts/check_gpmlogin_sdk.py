"""Fail-fast check for the local gpmlogin-async dependency."""
from __future__ import annotations

try:
    from gpmlogin import (
        BrowserType,
        GPMLoginClient,
        OSType,
        ProfileCreate,
        StartProfileOptions,
    )
except ImportError as exc:
    raise SystemExit(
        "GPMLogin SDK is unavailable. Run setup.bat or install GPMLoginAPI[playwright]."
    ) from exc


if not all((GPMLoginClient, ProfileCreate, StartProfileOptions, BrowserType, OSType)):
    raise SystemExit("GPMLogin SDK is missing required exports.")

print("GPMLOGIN_SDK_OK")
