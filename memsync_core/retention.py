"""Bounded disk use for the files that otherwise grow for ever.

sync.log, audit.jsonl and conflicts/log.jsonl are cut by age and by line count; kb-replaced/*.json by
age and by file count. A log is rewritten as a temp file and renamed over the original
(mode 0600); directories are kept at 0700. Callers hold the sync lock, because the log
writers append without one.
"""

from __future__ import annotations

import calendar
import json
import os
import time
from pathlib import Path

from memsync_core.state import State, atomic_write_bytes

DAY = 24 * 3600
LOG_MAX_AGE = 90 * DAY
SYNC_LOG_MAX_LINES = 5000
CONFLICT_LOG_MAX_LINES = 1000
ARCHIVE_MAX_AGE = 180 * DAY  # a saved Knowledge document is a last copy: keep it longer
ARCHIVE_MAX_FILES = 100


def _stamp(record: dict, key: str) -> float | None:
    """The record's ISO time (``%Y-%m-%dT%H:%M:%S%z``) as epoch seconds, or None."""
    text = record.get(key)
    if not isinstance(text, str):
        return None
    try:
        base = time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    offset = 0
    tail = text[19:]
    if len(tail) == 5 and tail[0] in "+-" and tail[1:].isdigit():
        offset = (int(tail[1:3]) * 3600 + int(tail[3:5]) * 60) * (1 if tail[0] == "+" else -1)
        return calendar.timegm(base) - offset
    return time.mktime(base)


def prune_jsonl(path: Path, *, time_key: str, max_age: float, max_lines: int, now: float | None = None) -> int:
    """Drop lines older than *max_age* and all but the newest *max_lines*. Returns lines removed.

    A line with no readable time is kept (counted only against *max_lines*).
    """
    now = time.time() if now is None else now
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    kept = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            kept.append(line)
            continue
        at = _stamp(rec, time_key) if isinstance(rec, dict) else None
        if at is None or now - at <= max_age:
            kept.append(line)
    kept = kept[-max_lines:] if max_lines > 0 else []
    removed = len(lines) - len(kept)
    if removed > 0:
        atomic_write_bytes(path, ("\n".join(kept) + "\n").encode("utf-8") if kept else b"", 0o600)
    else:
        _tighten(path, 0o600)
    return max(removed, 0)


def prune_files(directory: Path, pattern: str, *, max_age: float, max_files: int, now: float | None = None,
                keep: set[str] | None = None) -> list[str]:
    """Delete files older than *max_age*, then the oldest beyond *max_files*. Returns names removed.

    Files named in *keep* are never removed and do not count toward *max_files*.
    """
    now = time.time() if now is None else now
    keep = keep or set()
    try:
        entries = [(p, p.stat().st_mtime) for p in directory.glob(pattern) if p.is_file() and p.name not in keep]
    except OSError:
        return []
    entries.sort(key=lambda e: (e[1], e[0].name))
    doomed = [p for p, m in entries if now - m > max_age]
    rest = [p for p, m in entries if now - m <= max_age]
    if max_files >= 0 and len(rest) > max_files:
        doomed += rest[: len(rest) - max_files]
    removed = []
    for p in doomed:
        try:
            p.unlink()
            removed.append(p.name)
        except OSError:
            pass
    _tighten(directory, 0o700)
    return removed


def _tighten(path: Path, mode: int) -> None:
    try:
        if path.exists() and (path.stat().st_mode & 0o777) != mode:
            os.chmod(path, mode)
    except OSError:
        pass


def prune_all(state: State, now: float | None = None) -> dict:
    """Prune sync.log, audit.jsonl, conflicts/log.jsonl and kb-replaced/. Never raises."""
    out = {"sync_log": 0, "conflict_log": 0, "audit_log": 0, "kb_replaced": 0}
    try:
        out["sync_log"] = prune_jsonl(state.log_path, time_key="time", max_age=LOG_MAX_AGE,
                                      max_lines=SYNC_LOG_MAX_LINES, now=now)
        out["conflict_log"] = prune_jsonl(state.conflicts_dir / "log.jsonl", time_key="logged",
                                          max_age=LOG_MAX_AGE, max_lines=CONFLICT_LOG_MAX_LINES, now=now)
        out["audit_log"] = prune_jsonl(state.root / "audit.jsonl", time_key="time", max_age=LOG_MAX_AGE,
                                       max_lines=SYNC_LOG_MAX_LINES, now=now)
        archive = state.root / "kb-replaced"
        if archive.is_dir():
            out["kb_replaced"] = len(prune_files(archive, "*.json", max_age=ARCHIVE_MAX_AGE,
                                                 max_files=ARCHIVE_MAX_FILES, now=now))
    except Exception:
        pass
    return out
