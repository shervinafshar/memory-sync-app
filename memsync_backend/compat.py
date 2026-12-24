"""Kiro Crew version bounds, read from app.json.

The plugin uses Kiro Crew internals that no public SDK covers (see
tests/test_kiro_link_contract.py). ``minKiroCrewVersion`` is the oldest release it was
written for. ``maxKiroCrewVersion`` is the newest release line CI has passed against, as
a prefix: ``0.17`` allows every ``0.17.x``. Outside the bounds the plugin refuses to
start and says which way to move.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

APP_JSON = Path(__file__).resolve().parent.parent / "app.json"


def parse(version: str) -> tuple[int, ...]:
    """``'0.16.1'`` -> ``(0, 16, 1)``. Ignores a pre-release or build suffix."""
    parts = []
    for piece in str(version).strip().split("."):
        m = re.match(r"\d+", piece)
        if not m:
            break
        parts.append(int(m.group()))
    return tuple(parts)


def bounds(app_json: Path = APP_JSON) -> tuple[str, str]:
    data = json.loads(app_json.read_text(encoding="utf-8"))
    return str(data.get("minKiroCrewVersion", "")), str(data.get("maxKiroCrewVersion", ""))


def check(installed: str | None, minimum: str, maximum: str) -> str | None:
    """None when *installed* is inside the bounds, else a message that says what to do."""
    if not installed or not parse(installed):
        return None  # Version unknown: the contract test is the guard, do not block.
    have = parse(installed)
    if minimum and have < parse(minimum):
        return (f"Memory Sync needs Kiro Crew {minimum} or later, and this is {installed}. "
                f"Upgrade Kiro Crew, then restart it.")
    if maximum:
        cap = parse(maximum)
        if have[:len(cap)] > cap:
            return (f"This Memory Sync release was tested up to Kiro Crew {maximum}.x, and this is "
                    f"{installed}. It uses Kiro Crew internals that may have moved. Update the "
                    f"Memory Sync app to a release that supports {installed}, or run Kiro Crew {maximum}.x.")
    return None


def installed_version() -> str | None:
    try:
        import kiro_crew
    except Exception:
        return None
    return getattr(kiro_crew, "__version__", None)


def problem() -> str | None:
    """The upgrade message for this gateway, or None when it is supported."""
    try:
        minimum, maximum = bounds()
    except (OSError, ValueError):
        return None
    return check(installed_version(), minimum, maximum)
