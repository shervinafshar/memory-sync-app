"""Text from a peer is data. Strip terminal control characters before printing it."""

from __future__ import annotations

import re

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def safe(text: object, limit: int | None = None) -> str:
    out = _CONTROL.sub("?", str(text))
    if limit is not None and len(out) > limit:
        out = out[: limit - 1] + "…"
    return out
