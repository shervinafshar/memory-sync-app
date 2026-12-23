"""The operations one instance offers a sync, in-process.

The peer routes expose exactly these to a hub. The engine uses the same interface
for the local instance and for a remote one, so one code path serves both.
"""

from __future__ import annotations

from memsync_core import PROTOCOL_VERSION, __version__, identity, log, paths
from memsync_core.adapters.markdown import MarkdownAdapter
from memsync_core.adapters.memory import MemoryAdapter
from memsync_core.kirocrew import Kirocrew
from memsync_core.state import State

MAX_PARTS = 200
_APPLY_ORDER = {"md": 0, "facts": 1, "lessons": 1, "episodes": 2, "kb": 3}


class EndpointError(Exception):
    """An operation was refused; nothing was changed."""


class LocalEndpoint:
    def __init__(
        self,
        gid: str,
        home,
        state: State,
        kirocrew: Kirocrew,
        knowledge=None,
        deleter=None,
        restorer=None,
    ) -> None:
        self.gid = gid
        self.home = home
        self.state = state
        self.kirocrew = kirocrew
        self.memory = MemoryAdapter(kirocrew, state.root / "tmp")
        self.markdown = MarkdownAdapter(paths.workspace_memory_dir(home))
        self.knowledge = knowledge
        # deleter(ident) -> bool: delete one item without a terminal. The plugin supplies it.
        self.deleter = deleter
        # restorer(key, value_json) -> bool: write one held-back value as the owner's choice.
        self.restorer = restorer
        self._cache: dict | None = None

    # -- helpers
    def _adapter_for(self, kind: str):
        if kind in ("facts", "lessons", "episodes"):
            return self.memory
        if kind == "md":
            return self.markdown
        if kind == "kb" and self.knowledge is not None:
            return self.knowledge
        return None

    def _snapshot(self, types: set[str], stores: list[str | None]) -> dict[str, dict]:
        snap: dict[str, dict] = {}
        if types & {"facts", "lessons", "episodes"}:
            snap.update(self.memory.snapshot(types, stores))
        if "md" in types:
            snap.update(self.markdown.snapshot(types))
        if "kb" in types and self.knowledge is not None:
            snap.update(self.knowledge.snapshot(types))
        patterns = self.state.excludes()
        snap = {i: e for i, e in snap.items() if not identity.excluded(i, patterns)}
        self._cache = {"snap": snap}
        return snap

    # -- operations
    def hello(self, peer_gid: str | None = None) -> dict:
        self._cache = None  # hello opens a sync: never serve values from an earlier one
        self.state.purge_old_parts()
        syncable, skipped = paths.memory_stores(self.home)
        types = ["facts", "lessons", "episodes", "md"]
        kb_note = None
        if self.knowledge is not None:
            ok, kb_note = self.knowledge.available()
            if ok:
                types.append("kb")
        return {
            "gateway_id": self.gid,
            "tool_version": __version__,
            "protocol": PROTOCOL_VERSION,
            "types": types,
            "knowledge_note": kb_note,
            "stores": syncable,
            "skipped_stores": skipped,
            "baseline_digest": self.state.baseline_digest(peer_gid) if peer_gid else None,
            "tombstones": self.state.tombstones(),
        }

    def manifest(self, types: list[str], stores: list[str | None]) -> dict[str, dict]:
        snap = self._snapshot(set(types), list(stores))
        return {i: {"hash": e["hash"], "at": e.get("at")} for i, e in snap.items()}

    def fetch(self, idents: list[str]) -> dict[str, dict]:
        if self._cache is None:
            raise EndpointError("fetch needs a manifest first")
        snap = self._cache["snap"]
        return {i: snap[i]["value"] for i in idents if i in snap}

    def backup(self) -> None:
        self.kirocrew.backup()

    def apply(self, changes: dict[str, dict]) -> dict[str, str]:
        """changes: ident -> {value, expect?}. Returns ident -> "ok" or "refused: why"."""
        patterns = self.state.excludes()
        results: dict[str, str] = {}
        groups: dict[str, dict[str, dict]] = {}
        tomb = {t["ident"] for t in self.state.tombstones()}
        for ident, change in changes.items():
            if identity.excluded(ident, patterns):
                results[ident] = "refused: excluded on this instance"
                continue
            if ident in tomb:
                results[ident] = "refused: deleted on this instance"
                continue
            kind = identity.type_of(ident)
            if self._adapter_for(kind) is None:
                results[ident] = f"refused: {kind} is not available on this instance"
                continue
            groups.setdefault(kind, {})[ident] = change
        for kind in sorted(groups, key=lambda k: _APPLY_ORDER.get(k, 9)):
            adapter = self._adapter_for(kind)
            results.update(adapter.apply(groups[kind]))
        self._cache = None
        self._audit_applied([i for i, s in results.items() if s == "ok"])
        return results

    def _audit_applied(self, applied: list[str]) -> None:
        """Record Kiro Crew audit findings that name an item this call wrote, as
        identifiers in sync.log."""
        if not any(identity.type_of(i) in ("facts", "lessons", "episodes", "md") for i in applied):
            return
        try:
            findings = self.kirocrew.audit()
        except Exception:
            return
        keys = {identity.split_ident(i)[2]: i for i in applied}
        hits = sorted({ident for _code, text in findings for key, ident in keys.items() if key and key in text})
        if hits:
            log.append(self.state.log_path, {"audit_findings_on_applied_items": hits})

    def commit(self, peer_gid: str, baseline: dict[str, str]) -> dict:
        self.state.save_baseline(peer_gid, baseline)
        return {"ok": True}

    def create_store(self, name: str) -> dict:
        self.kirocrew.create_store(name)
        return {"ok": True}

    def add_tombstones(self, items: list[dict]) -> dict:
        known = {t["ident"] for t in self.state.tombstones()}
        merged = list(self.state.tombstones())
        for item in items:
            if item["ident"] not in known:
                merged.append(item)
                known.add(item["ident"])
        self.state.save_tombstones(merged)
        return {"ok": True}

    def remove_tombstones(self, idents: list[str]) -> dict:
        """Drop tombstones the user declined, so the item syncs as an ordinary difference."""
        drop = set(idents)
        kept = [t for t in self.state.tombstones() if t["ident"] not in drop]
        self.state.save_tombstones(kept)
        return {"ok": True}

    # -- confirmed deletes (design 4.4)
    def forget_apply(self, run_id: str, idents: list[str]) -> dict[str, str]:
        """Delete confirmed items. Returns ident -> "ok", "absent" or "refused: why".

        Repeating a call with the same run id changes nothing and returns the first answer.
        """
        done = self.state.run_record("forget_runs", run_id)
        if done is not None:
            return done
        results: dict[str, str] = {}
        tomb = {t["ident"] for t in self.state.tombstones()}
        for ident in idents:
            if ident not in tomb:
                results[ident] = "refused: no tombstone for this item"
                continue
            kind = identity.type_of(ident)
            if kind == "kb" and self.knowledge is not None and hasattr(self.knowledge, "forget"):
                rest = identity.split_ident(ident)[2]
                results[ident] = "ok" if self.knowledge.forget(rest) else "refused: not deleted"
            elif kind in ("facts", "lessons") and self.deleter is not None:
                present = self.manifest([kind], [identity.split_ident(ident)[0]])
                if ident not in present:
                    results[ident] = "absent"
                else:
                    results[ident] = "ok" if self.deleter(ident) else "refused: not deleted"
            else:
                results[ident] = f"refused: a {kind} item cannot be deleted from here"
        self._cache = None
        self.state.save_run_record("forget_runs", run_id, results)
        return results

    # -- an apply sent in numbered parts (design 3.1)
    def apply_part(self, run_id: str, part: int, of: int, changes: dict[str, dict]) -> dict:
        """Receive part *part* of *of*. The batch is applied when the last part arrives.

        Returns ``{"status": "received", "have": n}`` until then, and ``{"status": "done",
        "results": {...}}`` once applied. A repeated part changes nothing; a part sent after
        the batch was applied gets the stored results back.
        """
        if not (isinstance(part, int) and isinstance(of, int) and 1 <= part <= of <= MAX_PARTS):
            raise EndpointError("bad part numbers")
        done = self.state.run_record("apply_runs", run_id)
        if done is not None:
            return {"status": "done", "results": done}
        self.state.save_part(run_id, part, changes)
        have = self.state.parts(run_id)
        if len(have) < of or set(have) != set(range(1, of + 1)):
            return {"status": "received", "have": len(have)}
        merged: dict[str, dict] = {}
        for n in range(1, of + 1):
            merged.update(have[n])
        results = self.apply(merged)
        self.state.save_run_record("apply_runs", run_id, results)
        self.state.drop_parts(run_id)
        return {"status": "done", "results": results}

    # -- held-back items (design 4.5)
    def restore_held(self, ident: str, value: dict) -> dict:
        """Write a held-back fact or lesson as the owner's own choice."""
        kind = identity.type_of(ident)
        store, _k, key = identity.split_ident(ident)
        if kind not in ("facts", "lessons") or store is not None:
            raise EndpointError("only facts and lessons in the default store can be restored")
        if self.restorer is None:
            raise EndpointError("restoring is not available on this instance")
        if not isinstance(value, dict) or value.get("key") != key or "value_json" not in value:
            raise EndpointError("the value does not match the item")
        ok = self.restorer(key, value["value_json"])
        self._cache = None
        return {"ok": bool(ok)}
