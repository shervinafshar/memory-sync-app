"""Where each delete stands: waiting, confirmed, applied or declined.

A delete made on the hub writes a tombstone. The tombstone itself never moves an item;
the user confirms once on the hub and that one answer covers every Remote (design D2).
"""

from __future__ import annotations

import time

from memsync_core.state import State, atomic_write_json, read_json

WAITING, CONFIRMED, APPLIED, DECLINED = "waiting", "confirmed", "applied", "declined"
STATES = (WAITING, CONFIRMED, APPLIED, DECLINED)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class DeletionStore:
    """``deletions.json``: ``{ident: {state, at, decided_at, applied_on: [gateway ids]}}``."""

    def __init__(self, state: State) -> None:
        self.state = state

    @property
    def _path(self):
        return self.state.root / "deletions.json"

    def _load(self) -> dict:
        data = read_json(self._path, {})
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        atomic_write_json(self._path, data)

    def register(self, ident: str) -> dict:
        """Record a new delete as waiting. A delete already known keeps its state."""
        data = self._load()
        if ident not in data:
            data[ident] = {"state": WAITING, "at": _now(), "decided_at": None, "applied_on": []}
            self._save(data)
        return data[ident]

    def get(self, ident: str) -> dict | None:
        return self._load().get(ident)

    def state_of(self, ident: str) -> str | None:
        rec = self.get(ident)
        return rec["state"] if rec else None

    def idents(self, state: str) -> list[str]:
        return sorted(i for i, rec in self._load().items() if rec["state"] == state)

    def _decide(self, ident: str, new_state: str) -> None:
        data = self._load()
        rec = data.get(ident)
        if rec is None:
            raise KeyError(ident)
        if rec["state"] in (APPLIED, DECLINED) and rec["state"] != new_state:
            raise ValueError(f"{ident} is already {rec['state']}")
        rec["state"] = new_state
        rec["decided_at"] = _now()
        self._save(data)

    def confirm(self, ident: str) -> None:
        """One yes on the hub covers every Remote."""
        self._decide(ident, CONFIRMED)

    def decline(self, ident: str) -> None:
        self._decide(ident, DECLINED)

    def mark_applied(self, ident: str, gateway_id: str, expected: set[str]) -> None:
        """Note one instance finished the delete. The state is ``applied`` once every
        instance in *expected* has; until then it stays ``confirmed``."""
        data = self._load()
        rec = data.get(ident)
        if rec is None:
            raise KeyError(ident)
        if gateway_id not in rec["applied_on"]:
            rec["applied_on"].append(gateway_id)
        if expected <= set(rec["applied_on"]):
            rec["state"] = APPLIED
        self._save(data)
