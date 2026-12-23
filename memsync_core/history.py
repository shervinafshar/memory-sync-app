"""Merge two versions of an append-only daily history file.

A history file is a header (``# <date>``) followed by entries. An entry starts at
a line that begins with ``#### ``. Blank lines in front of a heading belong to
that heading's entry. Entry text is never changed.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

_HEADING_RE = re.compile(r"^#### (\d{1,2}):(\d{2})\s*(Z|[+-]\d{2}:?\d{2}|[A-Z]{2,5})(?![A-Za-z0-9])")
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")
# Offsets in minutes. IST is left out on purpose: India, Ireland and Israel all use it.
_ZONE_MINUTES = {
    "UTC": 0, "GMT": 0, "Z": 0,
    "PST": -480, "PDT": -420, "MST": -420, "MDT": -360, "CST": -360, "CDT": -300,
    "EST": -300, "EDT": -240, "AKST": -540, "AKDT": -480, "HST": -600,
    "BST": 60, "CET": 60, "CEST": 120, "EET": 120, "EEST": 180,
}


def _zone_minutes(zone: str) -> int | None:
    """The zone's offset from UTC in minutes, or None for a zone this does not know."""
    if zone in _ZONE_MINUTES:
        return _ZONE_MINUTES[zone]
    m = _OFFSET_RE.match(zone)
    if not m:
        return None
    hours, minutes = int(m.group(2)), int(m.group(3))
    if hours > 14 or minutes > 59:
        return None
    total = hours * 60 + minutes
    return -total if m.group(1) == "-" else total
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def parse(text: str) -> tuple[str, list[str]]:
    """Split into (header, entries). header + "".join(entries) == text."""
    header_lines: list[str] = []
    entries: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines(keepends=True):
        if line.startswith("#### "):
            target = current if current is not None else header_lines
            blanks: list[str] = []
            while target and target[-1].strip() == "":
                blanks.insert(0, target.pop())
            current = blanks + [line]
            entries.append(current)
        elif current is None:
            header_lines.append(line)
        else:
            current.append(line)
    return "".join(header_lines), ["".join(e) for e in entries]


def entry_key(entry: str) -> str:
    return hashlib.sha256(entry.strip().encode("utf-8")).hexdigest()


def _instant(entry: str, date: tuple[int, int, int] | None) -> int | None:
    if date is None:
        return None
    heading = entry.lstrip("\n").split("\n", 1)[0]
    m = _HEADING_RE.match(heading)
    if not m:
        return None
    hh, mm, zone = int(m.group(1)), int(m.group(2)), m.group(3)
    offset = _zone_minutes(zone)
    if hh > 23 or mm > 59 or offset is None:
        return None
    moment = datetime(date[0], date[1], date[2], hh, mm) - timedelta(minutes=offset)
    return int((moment - datetime(1970, 1, 1)).total_seconds() // 60)


def _date_of(name: str) -> tuple[int, int, int] | None:
    m = _DATE_RE.search(name)
    if not m:
        return None
    try:
        datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def merge(a_text: str, b_text: str, name: str = "") -> str:
    """Union of the entries of both files, ordered by UTC instant."""
    date = _date_of(name)
    a_header, a_entries = parse(a_text)
    b_header, b_entries = parse(b_text)
    seen: set[str] = set()
    ranked: list[tuple[tuple[int, int, int], str]] = []
    for side, entries in ((0, a_entries), (1, b_entries)):
        last = -(10**12)
        for idx, entry in enumerate(entries):
            key = entry_key(entry)
            instant = _instant(entry, date)
            if instant is None:
                instant = last
            else:
                last = instant
            if key in seen:
                continue
            seen.add(key)
            ranked.append(((instant, side, idx), entry))
    ranked.sort(key=lambda pair: pair[0])
    header = a_header if a_header.strip() else b_header
    pieces = [header] if header else []
    for _, entry in ranked:
        if pieces and not pieces[-1].endswith("\n"):
            pieces[-1] += "\n"
        pieces.append(entry)
    out = "".join(pieces)
    if out and not out.endswith("\n"):
        out += "\n"
    return out
