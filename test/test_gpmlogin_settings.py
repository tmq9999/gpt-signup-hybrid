"""Settings-store contracts for GPMLogin configuration."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import RepositoryError, SettingsRepository


@pytest.fixture
def settings(tmp_path: Path):
    engine = DatabaseEngine(tmp_path / "settings.db")
    try:
        yield SettingsRepository(engine)
    finally:
        engine.close()


def test_gpm_settings_accept_valid_port_and_group(settings: SettingsRepository) -> None:
    settings.bulk_set({"gpm.api_port": 9495, "gpm.group_id": "group-123"})
    assert settings.get("gpm.api_port") == 9495
    assert settings.get("gpm.group_id") == "group-123"


@pytest.mark.parametrize("value", [True, False, 0, 65536, "9495", 9495.0])
def test_gpm_port_rejects_bool_and_out_of_range(
    settings: SettingsRepository, value: object
) -> None:
    with pytest.raises(RepositoryError):
        settings.set("gpm.api_port", value)


@pytest.mark.parametrize("value", [None, "group-123", "  group-123  "])
def test_gpm_group_accepts_none_or_non_empty_string(
    settings: SettingsRepository, value: str | None
) -> None:
    settings.set("gpm.group_id", value)
    assert settings.get("gpm.group_id") == value


@pytest.mark.parametrize("value", ["", "   ", 123, False])
def test_gpm_group_rejects_empty_string(
    settings: SettingsRepository, value: object
) -> None:
    with pytest.raises(RepositoryError):
        settings.set("gpm.group_id", value)
