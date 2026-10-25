"""Settings-store contracts for Multilogin configuration."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import RepositoryError, SettingsRepository

SECRET = "tok.en-abc123"


@pytest.fixture
def settings(tmp_path: Path):
    engine = DatabaseEngine(tmp_path / "settings.db")
    try:
        yield SettingsRepository(engine)
    finally:
        engine.close()


VALID = [
    ("multilogin.token", SECRET),
    ("multilogin.token", ""),
    ("multilogin.launcher_url", None),
    ("multilogin.launcher_url", "https://launcher.mlx.yt:45001"),
    ("multilogin.launcher_url", "https://launcher.mlx.yt:45001/api"),
    ("multilogin.launcher_url", "http://localhost:45000"),
    ("multilogin.launcher_url", "http://127.0.0.1:45000"),
    ("multilogin.proxy_mode", "custom"),
    ("multilogin.proxy_mode", "multilogin_residential"),
    ("multilogin.proxy_mode", "multilogin_isp"),
    ("multilogin.proxy_country", "vn"),
    ("multilogin.proxy_protocol", "socks5"),
    ("multilogin.proxy_protocol", "http"),
    ("multilogin.proxy_session", "sticky"),
    ("multilogin.proxy_session", "rotating"),
    ("multilogin.isp_proxy_id", None),
    ("multilogin.isp_proxy_id", "isp-1"),
    ("reg_mode.current", "multilogin"),
    ("reg_mode.current", "browser"),
    ("reg_mode.current", "pure_request"),
]

INVALID = [
    ("multilogin.token", None),
    ("multilogin.token", 123),
    ("multilogin.token", "a" * 4097),
    ("multilogin.token", " tok"),
    ("multilogin.token", "to\nken"),
    ("multilogin.launcher_url", ""),
    ("multilogin.launcher_url", 5),
    ("multilogin.launcher_url", "http://example.com"),
    ("multilogin.launcher_url", "ftp://localhost"),
    ("multilogin.launcher_url", "https://user:pw@launcher.mlx.yt"),
    ("multilogin.launcher_url", "https://user@launcher.mlx.yt"),
    ("multilogin.launcher_url", "https://launcher.mlx.yt/?a=1"),
    ("multilogin.launcher_url", "https://launcher.mlx.yt/#x"),
    ("multilogin.launcher_url", "https://"),
    ("multilogin.launcher_url", "https://host:notaport"),
    ("multilogin.proxy_mode", "gpm"),
    ("multilogin.proxy_mode", None),
    ("multilogin.proxy_country", "VN"),
    ("multilogin.proxy_country", "vnn"),
    ("multilogin.proxy_country", "v"),
    ("multilogin.proxy_country", "v1"),
    ("multilogin.proxy_country", None),
    ("multilogin.proxy_protocol", "https"),
    ("multilogin.proxy_session", "fixed"),
    ("multilogin.isp_proxy_id", ""),
    ("multilogin.isp_proxy_id", "  "),
    ("multilogin.isp_proxy_id", 7),
    ("reg_mode.current", "gpmlogin"),
    ("reg_mode.current", None),
]


@pytest.mark.parametrize("key,value", VALID)
def test_valid_values_roundtrip(settings: SettingsRepository, key: str, value: object) -> None:
    settings.set(key, value)
    assert settings.get(key) == value


@pytest.mark.parametrize("key,value", INVALID)
def test_invalid_values_rejected(settings: SettingsRepository, key: str, value: object) -> None:
    with pytest.raises(RepositoryError):
        settings.set(key, value)
    with pytest.raises(RepositoryError):
        settings.bulk_set({key: value})
    assert settings.get(key) is None


@pytest.mark.parametrize("key", ["gpm.api_port", "gpm.group_id"])
def test_gpm_keys_are_unknown(settings: SettingsRepository, key: str) -> None:
    with pytest.raises(RepositoryError, match="whitelist"):
        settings.set(key, 9495 if key.endswith("port") else "g")


def test_token_not_in_generic_listings(settings: SettingsRepository) -> None:
    settings.set("multilogin.token", SECRET)
    settings.set("multilogin.proxy_mode", "custom")

    for listing in (
        settings.list(),
        settings.list(prefix="multilogin"),
        settings.bulk_get(["multilogin.token", "multilogin.proxy_mode"]),
    ):
        assert "multilogin.token" not in listing
        assert SECRET not in repr(listing)
        assert listing.get("multilogin.proxy_mode") == "custom"
    # Backend vẫn đọc được qua get()
    assert settings.get("multilogin.token") == SECRET


def test_token_redacted_in_audit_log(settings: SettingsRepository) -> None:
    settings.set("multilogin.token", SECRET)
    rows = settings._engine.raw_connection().execute(
        "SELECT payload_json FROM icloud_audit_log"
    ).fetchall()
    assert rows and all(SECRET not in r["payload_json"] for r in rows)
