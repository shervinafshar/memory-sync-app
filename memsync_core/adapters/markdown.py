"""The markdown layer: preferences.md, projects.md and history/<date>.md."""

from __future__ import annotations

import os
import re
from pathlib import Path

from memsync_core import identity
from memsync_core.state import atomic_write_bytes

_PATH_RE = re.compile(r"^(preferences\.md|projects\.md|history/\d{4}-\d{2}-\d{2}\.md)$")


def valid_path(rel: str) -> bool:
    return bool(_PATH_RE.match(rel))


class MarkdownAdapter:
    types = ("md",)

    def __init__(self, memory_dir: Path) -> None:
        self.dir = memory_dir

    def _files(self) -> list[str]:
        found: list[str] = []
        for name in ("preferences.md", "projects.md"):
            if (self.dir / name).is_file():
                found.append(name)
        hist = self.dir / "history"
        if hist.is_dir():
            for path in sorted(hist.glob("*.md")):
                rel = f"history/{path.name}"
                if valid_path(rel) and path.is_file():
                    found.append(rel)
        return found

    def snapshot(self, types: set[str], stores: list[str | None] | None = None) -> dict[str, dict]:
        if "md" not in types:
            return {}
        out: dict[str, dict] = {}
        for rel in self._files():
            path = self.dir / rel
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            out[f"md:{rel}"] = {
                "hash": identity.md_hash(text),
                "at": path.stat().st_mtime,
                "value": {"path": rel, "text": text},
            }
        return out

    def apply(self, changes: dict[str, dict]) -> dict[str, str]:
        results: dict[str, str] = {}
        for ident, change in changes.items():
            rel = identity.split_ident(ident)[2]
            if not valid_path(rel):
                results[ident] = "refused: not a memory markdown path"
                continue
            path = self.dir / rel
            expect = change.get("expect")
            current = None
            if path.is_file():
                try:
                    current = identity.md_hash(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError):
                    current = None
            if expect is not None and current != expect:
                results[ident] = "refused: the file changed while the sync ran"
                continue
            text = change["value"]["text"]
            mode = 0o600
            if path.exists():
                mode = path.stat().st_mode & 0o777
            try:
                atomic_write_bytes(path, text.encode("utf-8"), mode)
            except OSError as exc:
                results[ident] = f"refused: {exc}"
                continue
            results[ident] = "ok"
        return results
