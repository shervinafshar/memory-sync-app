"""Where Kiro Crew keeps the files the plugin reads."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path


class PathError(Exception):
    """A required Kiro Crew file is missing or malformed."""


_GATEWAY_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def crew_home(env: dict[str, str] | None = None) -> Path:
    """The Kiro Crew data home: KIROCREW_HOME, else ~/.kiro/crew."""
    env = os.environ if env is None else env
    explicit = env.get("KIROCREW_HOME")
    if explicit:
        return Path(explicit).expanduser()
    return Path(env.get("HOME", str(Path.home()))).expanduser() / ".kiro" / "crew"


def gateway_id(home: Path) -> str:
    """Read the Gateway ID. Never creates it."""
    path = home / "gateway_id"
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        raise PathError(
            f"{path} is missing. Start the Kiro Crew gateway once on this instance so it "
            "creates its Gateway ID, then run this command again."
        ) from None
    if not _GATEWAY_ID_RE.match(value):
        raise PathError(f"{path} does not hold a 32-character hex Gateway ID.")
    return value


def read_crew_config(home: Path) -> dict:
    """config.json of the Kiro Crew instance (read only). Empty when absent."""
    try:
        data = json.loads((home / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def workspace_memory_dir(home: Path) -> Path:
    """workspace/memory of the default workspace."""
    cfg = read_crew_config(home)
    ws = cfg.get("workspace_dir") or "workspace"
    ws_path = Path(str(ws)).expanduser()
    if not ws_path.is_absolute():
        ws_path = home / ws_path
    return ws_path / "memory"


def memory_stores(home: Path) -> tuple[list[str], list[str]]:
    """(syncable named stores, skipped private V2 stores) from config.json.

    The default store is always synced and is not listed here.
    """
    stores = read_crew_config(home).get("memory_stores") or {}
    syncable: list[str] = []
    skipped: list[str] = []
    if not isinstance(stores, dict):
        return syncable, skipped
    for name, record in sorted(stores.items()):
        if name == "default":
            continue
        record = record if isinstance(record, dict) else {}
        private = bool(record.get("owner_member") or record.get("owner_member_id"))
        if private or record.get("memory_version") == 2:
            skipped.append(name)
        else:
            syncable.append(name)
    return syncable, skipped
