"""One sync run for one Remote: lock, run the engine, record what happened.

``SyncRunner.run`` is synchronous and is meant to run in a worker thread
(``asyncio.to_thread``). Peers and the local endpoint are injected, so tests need no gateway.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from memsync_backend.kiro_link import LinkError
from memsync_core import engine, log, parts, retention
from memsync_core.conflicts import ConflictStore
from memsync_core.deletions import CONFIRMED, DECLINED, DeletionStore
from memsync_core.kirocrew import KirocrewError
from memsync_core.state import LockBusy, State, SyncLock, atomic_write_bytes, atomic_write_json, read_json

OK, FAILED, BUSY, REFUSED = "ok", "failed", "busy", "refused"
RUNS_KEPT = 200
CHANGES_KEPT = 50  # items named per run in the activity log; the rest are counted


@dataclass
class RunResult:
    status: str
    message: str = ""
    run_id: str = ""
    peer_gid: str = ""
    counts: dict = field(default_factory=dict)
    conflicts_pending: int = 0
    waiting_deletes: int = 0
    held_back: int = 0
    in_sync: bool = False
    needs_confirm: bool = False  # refused only because it is large; the owner can say yes
    incompatible: bool = False  # the peer speaks another protocol version; one side needs an upgrade
    changes: list = field(default_factory=list)  # [identifier, action] pairs: what this run did
    changes_more: int = 0  # how many more were done than `changes` lists
    deleted: int = 0  # items deleted by this run, counted before `changes` is cut

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _plain_counts(report) -> dict:
    return {kind: dict(c) for kind, c in report.counts.items()}


class SyncRunner:
    def __init__(self, state: State, local, conflicts: ConflictStore, deletions: DeletionStore,
                 gid: str, make_peer: Callable[[str], object], clock: Callable[[], float] = time.time) -> None:
        self.state, self.local, self.conflicts, self.deletions = state, local, conflicts, deletions
        self.gid, self.make_peer, self.clock = gid, make_peer, clock
        self._mutex = threading.Lock()
        # Every instance a confirmed delete must reach before it counts as applied.
        self.expected_gids: Callable[[str], set] = lambda peer_gid: {self.gid, peer_gid}

    # -- one Remote's record: the gateway id it had the first time
    def _remotes(self) -> dict:
        return read_json(self.state.root / "remotes.json", {})

    def _remember(self, remote_id: str, peer_gid: str, name: str) -> None:
        data = self._remotes()
        data[remote_id] = {"gateway_id": peer_gid, "name": name}
        atomic_write_json(self.state.root / "remotes.json", data)

    def forget_remote(self, remote_id: str) -> None:
        """The user chose to start a new pair record for this Remote."""
        data = self._remotes()
        data.pop(remote_id, None)
        atomic_write_json(self.state.root / "remotes.json", data)

    def run(self, remote_id: str, name: str = "", trigger: str = "manual", dry_run: bool = False,
            confirm_large: bool = False) -> RunResult:
        """``confirm_large`` is the owner's yes to a first sync that changes many items."""
        run_id = parts.new_run_id()
        if not self._mutex.acquire(blocking=False):
            return RunResult(BUSY, "a sync is already running", run_id)
        try:
            with SyncLock(self.state.lock_path):
                return self._run(run_id, remote_id, name, trigger, dry_run, confirm_large)
        except LockBusy:
            return RunResult(BUSY, "a sync is already running", run_id)
        finally:
            self._mutex.release()

    def _run(self, run_id: str, remote_id: str, name: str, trigger: str, dry_run: bool,
             confirm_large: bool = False) -> RunResult:
        started = self.clock()
        peer = self.make_peer(remote_id)
        result = RunResult(FAILED, run_id=run_id)
        try:
            hello = peer.hello(self.gid)
            peer_gid = hello.get("gateway_id", "")
            result.peer_gid = peer_gid
            known = self._remotes().get(remote_id)
            if known and known["gateway_id"] != peer_gid:
                result.status = REFUSED
                result.message = ("this Remote is a different instance than last time; "
                                  "start a new pair record to sync with it")
                return result
            opts = engine.Options(
                peer_name=name or remote_id, run_id=run_id, dry_run=dry_run, yes=confirm_large,
                confirmed=set(self.deletions.idents(CONFIRMED)), declined=set(self.deletions.idents(DECLINED)),
            )
            report = engine.sync(self.local, peer, self.state, self.conflicts, self.gid, opts)
            if report.aborted:
                result.status, result.message = REFUSED, report.aborted
                result.needs_confirm = True
                return result
            self._after(report, peer_gid, dry_run)
            if not dry_run:
                self._remember(remote_id, peer_gid, name)
            result.status = OK
            result.counts = _plain_counts(report)
            result.deleted = len(report.deleted_locally) + len(report.deleted_remotely)
            ordered = sorted(report.changes)
            result.changes = [[i, a] for i, a in ordered[:CHANGES_KEPT]]
            result.changes_more = max(0, len(ordered) - CHANGES_KEPT)
            result.conflicts_pending = report.conflicts_pending
            result.waiting_deletes = len(set(report.waiting_local_deletions) | set(report.waiting_remote_deletions))
            result.held_back = len(self.state.held(peer_gid))
            result.in_sync = report.in_sync and not result.waiting_deletes
            if report.refused:
                result.message = f"{len(report.refused)} item(s) were refused by a receiving side"
            return result
        except engine.IncompatiblePeer as exc:
            result.status, result.message, result.incompatible = REFUSED, str(exc), True
        except engine.EngineError as exc:
            result.message = str(exc)
        except LinkError as exc:
            result.message = exc.message
            if exc.code == "protocol_mismatch":  # a spoke that checked the version on a later call
                result.status, result.incompatible = REFUSED, True
            if exc.code == "two_way":  # a setup choice to undo, not a failure to retry
                result.status = REFUSED
        except KirocrewError as exc:
            result.message = str(exc)
        except Exception as exc:  # a bug must not kill the scheduler; only its type is recorded
            result.message = f"unexpected error: {type(exc).__name__}"
        finally:
            end = getattr(peer, "end", None)
            if end is not None:
                end()  # frees the spoke's session lease when no commit did (dry run, guard, error)
            if not dry_run:
                self._record(result, remote_id, trigger, started)
                retention.prune_all(self.state)
        return result

    def _after(self, report, peer_gid: str, dry_run: bool) -> None:
        if dry_run:
            return
        for ident in sorted(set(report.waiting_local_deletions) | set(report.waiting_remote_deletions)):
            self.deletions.register(ident)
        expected = self.expected_gids(peer_gid)
        for gid, done in ((self.gid, report.deleted_locally), (peer_gid, report.deleted_remotely)):
            for ident in done:
                self.deletions.mark_applied(ident, gid, expected)
        # A confirmed delete whose item is already gone on both sides of this pair has
        # nothing left to do here: count it as done on both, or it waits forever.
        still_there = set(report.waiting_local_deletions) | set(report.waiting_remote_deletions)
        for ident in self.deletions.idents(CONFIRMED):
            if ident not in still_there:
                self.deletions.mark_applied(ident, self.gid, expected)
                self.deletions.mark_applied(ident, peer_gid, expected)
        for ident in report.applied:
            log.append(self.state.root / "audit.jsonl", {"applied": ident, "peer": peer_gid, "name": report.peer_name})

    def _record(self, result: RunResult, remote_id: str, trigger: str, started: float) -> None:
        path = self.state.root / "runs.jsonl"
        log.append(path, {"remote": remote_id, "trigger": trigger, "seconds": round(self.clock() - started, 2),
                          **result.to_dict()})
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        if len(lines) > RUNS_KEPT:
            atomic_write_bytes(path, ("\n".join(lines[-RUNS_KEPT:]) + "\n").encode("utf-8"))

    def history(self, limit: int = 20) -> list[dict]:
        try:
            lines = (self.state.root / "runs.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
            if len(out) >= limit:
                break
        return out
