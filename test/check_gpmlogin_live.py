"""Read-only verification of the saved GPMLogin Local API configuration."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db import get_engine, get_settings_repo
from gpmlogin_integration import inspect_gpmlogin


async def main() -> None:
    engine = get_engine()
    try:
        repo = get_settings_repo(engine)
        stored_port = repo.get("gpm.api_port")
        port = stored_port if isinstance(stored_port, int) and not isinstance(stored_port, bool) else 9495
        group_id = repo.get("gpm.group_id")
        if not isinstance(group_id, str) or not group_id.strip():
            raise SystemExit("GPMLOGIN_NOT_CONFIGURED: select a group in Settings")
        status = await inspect_gpmlogin(port, group_id.strip())
        selected = next(group for group in status.groups if group.id == group_id.strip())
        print(
            "GPMLOGIN_LIVE_OK "
            f"port={status.port} sender={status.sender or 'unknown'} "
            f"groups={len(status.groups)} selected={selected.name} ({selected.id})"
        )
    finally:
        engine.close()


if __name__ == "__main__":
    asyncio.run(main())
