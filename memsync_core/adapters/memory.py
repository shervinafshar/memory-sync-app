"""Facts, lessons and episodes, through `kirocrew memory export` and `import`."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from memsync_core import identity
from memsync_core.kirocrew import Kirocrew, KirocrewError

TYPES = ("facts", "lessons", "episodes")


class MemoryAdapter:
    types = TYPES

    def __init__(self, kirocrew: Kirocrew, tmp_dir: Path) -> None:
        self.kirocrew = kirocrew
        self.tmp_dir = tmp_dir

    # -- read
    def snapshot(self, types: set[str], stores: list[str | None]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        wanted = set(TYPES) & set(types)
        if not wanted:
            return out
        for store in stores:
            data = self.kirocrew.export(store=store)
            for row in data.get("semantic") or []:
                key = row.get("key")
                if not isinstance(key, str) or row.get("is_deleted"):
                    continue
                kind = identity.fact_type(key)
                if kind not in wanted:
                    continue
                ident = identity.fact_ident(key, store)
                out[ident] = {
                    "hash": identity.fact_hash(row.get("value_json")),
                    "at": row.get("updated_at"),
                    "value": {
                        "key": key,
                        "value_json": row.get("value_json"),
                        "confidence": row.get("confidence"),
                        "source": row.get("source"),
                    },
                }
            if "episodes" in wanted:
                for row in data.get("episodic") or []:
                    text = row.get("text")
                    if not isinstance(text, str) or not text.strip():
                        continue
                    h = identity.episode_hash(text)
                    ident = identity.qualify(store, f"episodes:{h}")
                    if ident in out:
                        continue
                    out[ident] = {
                        "hash": h,
                        "at": row.get("created_at"),
                        "value": {
                            "text": text,
                            "tags": row.get("tags"),
                            "importance": row.get("importance"),
                            "source": "memory-sync",
                        },
                    }
        return out

    # -- write
    def apply(self, changes: dict[str, dict]) -> dict[str, str]:
        """Write items through `kirocrew memory import`, then verify each one landed."""
        results: dict[str, str] = {}
        by_store: dict[str | None, dict[str, dict]] = {}
        for ident, change in changes.items():
            store, _kind, _rest = identity.split_ident(ident)
            by_store.setdefault(store, {})[ident] = change["value"]
        for store, items in by_store.items():
            payload = {"semantic": [], "episodic": []}
            expected: dict[str, str] = {}
            for ident, value in items.items():
                kind = identity.type_of(ident)
                rest = identity.split_ident(ident)[2]
                if kind in ("facts", "lessons") and (
                    not isinstance(value.get("key"), str)
                    or value["key"] != rest
                    or not isinstance(value.get("value_json"), str)
                ):
                    results[ident] = "refused: the item does not match its identifier"
                    continue
                if kind == "episodes" and (
                    not isinstance(value.get("text"), str) or identity.episode_hash(value["text"]) != rest
                ):
                    results[ident] = "refused: the item does not match its identifier"
                    continue
                if kind in ("facts", "lessons"):
                    row = {"key": value["key"], "value_json": value["value_json"]}
                    if value.get("confidence") is not None:
                        row["confidence"] = value["confidence"]
                    if value.get("source"):
                        row["source"] = value["source"]
                    payload["semantic"].append(row)
                    expected[ident] = identity.fact_hash(value["value_json"])
                elif kind == "episodes":
                    ep = {"text": value["text"]}
                    for field in ("tags", "importance", "source"):
                        if value.get(field) is not None:
                            ep[field] = value[field]
                    payload["episodic"].append(ep)
                    expected[ident] = identity.episode_hash(value["text"])
                else:
                    results[ident] = f"refused: {kind} is not a memory type"
            if not expected:
                continue  # every item failed its own check: nothing to import into this store
            counts = self._import(payload, store)
            landed = self.snapshot({"facts", "lessons", "episodes"}, [store])
            for ident, want in expected.items():
                got = landed.get(ident)
                if got is not None and got["hash"] == want:
                    results[ident] = "ok"
                else:
                    key = identity.split_ident(ident)[2]
                    why = counts["rejections"].get(key) or "the receiving instance skipped it"
                    # Kiro Crew keeps a key it holds as deleted, and saves the incoming value as a
                    # review proposal (vector_memory_semantic_write.py). That is a decision, not an error.
                    status = "held" if "saved for review" in why else "refused"
                    results[ident] = f"{status}: {why}"
            # `kirocrew memory import` exits 1 when it wrote nothing. If it says it skipped rows,
            # the receiver's own rules refused every one (for example text that matches its
            # blocked-content patterns): report them as refused and carry on. Any other
            # failure stops the sync.
            # The check is per store: another store's success must not hide this one's failure.
            if counts["returncode"] != 0 and counts["skipped"] == 0 and not any(results.get(i) == "ok" for i in expected):
                raise KirocrewError(f"kirocrew memory import failed: {counts['detail'][-300:]}")
        return results

    def _import(self, payload: dict, store: str | None) -> dict:
        self.tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, name = tempfile.mkstemp(prefix="import-", suffix=".json", dir=str(self.tmp_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.chmod(name, 0o600)
            return self.kirocrew.import_file(Path(name), store=store)
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass
