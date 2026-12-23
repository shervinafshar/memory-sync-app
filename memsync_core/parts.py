"""Split one apply batch into numbered parts that each fit a request body limit."""

from __future__ import annotations

import json
import uuid

#: Upper bound from the design. Spike S1 may lower it to what the app route really accepts.
MAX_PART_BYTES = 512 * 1024


class ItemTooLarge(Exception):
    """One item alone is bigger than a part. The caller reports it as refused."""

    def __init__(self, ident: str, size: int, limit: int) -> None:
        super().__init__(f"{ident} is {size} bytes; one part holds at most {limit}")
        self.ident = ident


def new_run_id() -> str:
    return uuid.uuid4().hex


def _size(ident: str, change: dict) -> int:
    return len(json.dumps({ident: change}, sort_keys=True).encode("utf-8"))


def split_changes(changes: dict[str, dict], limit: int = MAX_PART_BYTES) -> tuple[list[dict], list[str]]:
    """Return ``(parts, too_large)``.

    Items keep their order. A part is closed when the next item would pass *limit*.
    An item that is over *limit* on its own is left out of every part and named in
    ``too_large``. An empty batch gives no parts.
    """
    parts: list[dict] = []
    too_large: list[str] = []
    current: dict[str, dict] = {}
    used = 0
    for ident, change in changes.items():
        size = _size(ident, change)
        if size > limit:
            too_large.append(ident)
            continue
        if current and used + size > limit:
            parts.append(current)
            current, used = {}, 0
        current[ident] = change
        used += size
    if current:
        parts.append(current)
    return parts, too_large
