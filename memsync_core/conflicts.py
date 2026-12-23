"""Pending conflicts, the choices made on them, and the log of versions not chosen."""

from __future__ import annotations

import hashlib
import json
import os
import time

from memsync_core.state import State


def conflict_id(ident: str, local_hash: str, remote_hash: str) -> str:
    return hashlib.sha256(f"{ident}|{local_hash}|{remote_hash}".encode()).hexdigest()[:8]


class ConflictStore:
    def __init__(self, state: State) -> None:
        self.state = state

    # -- pending
    def all_pending(self) -> dict:
        return self.state.pending()

    def pending_count(self, peer_gid: str | None = None) -> int:
        data = self.state.pending()
        if peer_gid is not None:
            return len(data.get(peer_gid, {}).get("items", {}))
        return sum(len(v.get("items", {})) for v in data.values())

    def replace_for_peer(self, peer_gid: str, peer_name: str, records: list[dict]) -> None:
        """Make *records* the full pending set for this peer. Keeps no stale entries."""
        data = self.state.pending()
        items = {}
        for rec in records:
            items[rec["ident"]] = rec
        if items:
            data[peer_gid] = {"peer": peer_name, "items": items}
        else:
            data.pop(peer_gid, None)
        self.state.save_pending(data)

    def decision_for(self, peer_gid: str, ident: str, local_hash: str, remote_hash: str) -> str | None:
        rec = self.state.pending().get(peer_gid, {}).get("items", {}).get(ident)
        if not rec or not rec.get("decision"):
            return None
        if rec.get("local_hash") != local_hash or rec.get("remote_hash") != remote_hash:
            return None  # either side changed again: ask again
        return rec["decision"]

    def decide(self, peer_gid: str, ident: str, choice: str) -> None:
        data = self.state.pending()
        rec = data.get(peer_gid, {}).get("items", {}).get(ident)
        if rec is None:
            raise KeyError(ident)
        rec["decision"] = choice
        self.state.save_pending(data)

    # -- log of versions not chosen
    @property
    def _log_path(self):
        return self.state.conflicts_dir / "log.jsonl"

    def log_unchosen(self, ident: str, side: str, value: dict, value_hash: str, instance: str) -> str:
        entry_id = hashlib.sha256(f"{ident}|{value_hash}|{side}".encode()).hexdigest()[:8]
        if self.find_logged(entry_id) is not None:
            return entry_id  # the same version is already saved
        entry = {"id": entry_id, "ident": ident, "side": side, "instance": instance,
                 "hash": value_hash, "value": value, "logged": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        fd = os.open(self._log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (json.dumps(entry, sort_keys=True) + "\n").encode())
        finally:
            os.close(fd)
        return entry_id

    def log_entries(self) -> list[dict]:
        try:
            lines = self._log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def find_logged(self, entry_id: str) -> dict | None:
        for entry in reversed(self.log_entries()):
            if entry["id"] == entry_id:
                return entry
        return None
