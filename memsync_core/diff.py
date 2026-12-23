"""What the page shows for an item: its readable text, a change time, and a word diff.

Everything here is plain data. The browser decides how to draw it, and peer text is
never HTML.
"""

from __future__ import annotations

import difflib
import json
from datetime import datetime, timezone

from memsync_core.textutil import safe

_OPS = {"same": "same", "del": "removed", "add": "added"}


def plain_text(value: dict) -> str:
    """The text a person reads for one stored value."""
    if "value_json" in value:
        raw = str(value["value_json"])
        try:
            parsed = json.loads(raw)
        except ValueError:
            return safe(raw)
        if isinstance(parsed, str):
            return safe(parsed)
        return safe(json.dumps(parsed, ensure_ascii=False, sort_keys=True))
    return safe(str(value.get("text", "")))


def when(at) -> str:
    """A change time as ``YYYY-MM-DD HH:MM UTC``, or ``unknown time``.

    Memory rows carry ISO times; memory files carry a file time in epoch seconds.
    """
    if at in (None, ""):
        return "unknown time"
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        try:
            return datetime.fromtimestamp(float(at), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except (OverflowError, OSError, ValueError):
            return "unknown time"
    try:
        moment = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return safe(at, 20)
    if moment.tzinfo is not None:
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return moment.strftime("%Y-%m-%d %H:%M")


def diff_runs(old: str, new: str) -> list[tuple[str, list[str]]]:
    """Word runs tagged same, del (only in old) or add (only in new)."""
    a, b = old.split(), new.split()
    runs: list[tuple[str, list[str]]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            runs.append(("same", a[i1:i2]))
        else:
            if i2 > i1:
                runs.append(("del", a[i1:i2]))
            if j2 > j1:
                runs.append(("add", b[j1:j2]))
    return runs


def word_diff(old: str, new: str) -> list[dict]:
    """Spans of ``{"op": "same" | "removed" | "added", "text": str}``.

    ``removed`` words are only in *old*, ``added`` words only in *new*.
    """
    return [{"op": _OPS[tag], "text": " ".join(words)} for tag, words in diff_runs(old, new)]


def conflict_view(info: dict) -> dict:
    """One pending conflict as JSON-safe data: both texts, times, and the word diff.

    ``info`` is the record the engine builds for a conflict. Control characters are
    already stripped from every text by ``plain_text``.
    """
    mine = plain_text(info["local"])
    theirs = plain_text(info["remote"])
    return {
        "id": info["id"],
        "ident": info["ident"],
        "peer": info.get("peer", ""),
        "mine": mine,
        "theirs": theirs,
        "mine_at": when(info.get("local_at")),
        "theirs_at": when(info.get("remote_at")),
        "diff": word_diff(mine, theirs),
        "decision": info.get("decision"),
    }
