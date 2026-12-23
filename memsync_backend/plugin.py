"""Everything one instance of the plugin holds, wired together.

``Plugin`` is built once per gateway process by ``hooks.on_startup`` (or by the first
request when the startup hook has not run yet). Routes and the scheduler call its methods.
Blocking work (the engine, the CLI, the stores) runs in worker threads.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import threading
import time
from pathlib import Path

from memsync_backend import knowledge_io, peer_ops
from memsync_backend.attention import Attention
from memsync_backend.kiro_link import KiroLink, LinkError
from memsync_backend.peers import RemotePeer
from memsync_backend.runner import BUSY, OK, SyncRunner
from memsync_backend.scheduler import Schedule
from memsync_core import identity, paths, resolve
from memsync_core.conflicts import ConflictStore
from memsync_core.deletions import CONFIRMED, DECLINED, WAITING, DeletionStore
from memsync_core.endpoint import EndpointError, LocalEndpoint
from memsync_core.kirocrew import Kirocrew
from memsync_core.state import LockBusy, State, SyncLock, atomic_write_json, read_json


class PluginError(Exception):
    """A user action is refused; ``code`` is machine-readable, the message is plain words."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def find_kirocrew(home: Path) -> str:
    found = shutil.which("kirocrew")
    if found:
        return found
    return str(home / "kirocrew-bin" / "kirocrew")


NAME_MAX = 64
# How long a hub's open session keeps other syncs out after its last call. A live session
# never pauses longer than one call's timeout (300 s in peers.py), so twice that is safe;
# a hub that died mid-session blocks others for at most this long.
LEASE_IDLE_S = 600


def clean_name(value) -> str:
    """A machine name from another side is data: printable, trimmed and short, or empty."""
    if not isinstance(value, str):
        return ""
    text = "".join(ch for ch in value if ch.isprintable()).strip()
    return text[:NAME_MAX]


def machine_name() -> str:
    """This machine's short host name, sent to the spokes so their page can name the hub."""
    try:
        return clean_name(socket.gethostname().split(".", 1)[0])
    except OSError:
        return ""


class Plugin:
    def __init__(self, data_dir: Path, link: KiroLink, loop: asyncio.AbstractEventLoop, *,
                 home: Path | None = None, kirocrew: Kirocrew | None = None, audit=None,
                 clock=time.time, name: str | None = None) -> None:
        self.home = home or paths.crew_home()
        self.gid = paths.gateway_id(self.home)
        self.name = machine_name() if name is None else clean_name(name)
        self._hello_names: dict[str, str] = {}  # hub gid -> the name its last hello sent
        self._lease: tuple[str, float] | None = None  # (hub gid, expiry) of the open session here
        self.link, self.loop, self.clock = link, loop, clock
        self.audit = audit
        self.state = State(Path(data_dir) / "state")
        self.kirocrew = kirocrew or Kirocrew(home=self.home, exe=find_kirocrew(self.home))
        kb_db = paths.workspace_memory_dir(self.home).parent / "knowledge" / "knowledge.db"
        knowledge = knowledge_io.make_adapter(link.knowledge_store, kb_db, self.state.root / "kb-replaced")
        self.local = LocalEndpoint(
            self.gid, self.home, self.state, self.kirocrew, knowledge,
            deleter=self._delete_here, restorer=self._restore_here,
        )
        self.conflicts = ConflictStore(self.state)
        self.deletions = DeletionStore(self.state)
        self.schedule = Schedule(self.state.config, self.state.save_config)
        self.attention = Attention(self.state.root / "attention.json")
        self.runner = SyncRunner(self.state, self.local, self.conflicts, self.deletions, self.gid,
                                 self._peer, clock=clock)
        self.runner.expected_gids = self._expected_gids
        # One peer call at a time, and never during a local run on this instance.
        self.peer_lock = threading.Lock()

    # -- wiring
    def _peer(self, remote_id: str) -> RemotePeer:
        return RemotePeer(self.link, remote_id, self.loop, self_name=self.name, self_gid=self.gid)

    def _delete_here(self, ident: str) -> bool:
        return self.link.delete_key(self.loop, identity.split_ident(ident)[2])

    def _restore_here(self, key: str, value_json: str) -> bool:
        return self.link.restore_key(self.loop, key, value_json)

    def _expected_gids(self, peer_gid: str) -> set[str]:
        """Every instance a confirmed delete must reach: this one and each chosen Remote."""
        known = read_json(self.state.root / "remotes.json", {})
        chosen = self.schedule.config()["remotes"]
        return {self.gid, peer_gid} | {rec["gateway_id"] for rid, rec in known.items() if rid in chosen}

    def _record(self, operation: str, outcome: str, resources: str = "", error: str = "") -> None:
        if self.audit is not None:
            try:
                self.audit.record(operation, outcome, resources=resources, error=error)
            except Exception:
                pass

    # -- the spoke side
    def serve_peer(self, op: str, body: dict) -> dict:
        """One peer operation for a hub. Blocking: call it from a worker thread."""
        if not self.peer_lock.acquire(timeout=60):
            raise peer_ops.PeerOpError("busy", "this instance is busy with another sync", 409)
        try:
            raw = body.get("peer_gid") if isinstance(body, dict) else None
            hub_gid = raw if peer_ops.valid_gid(raw) else None
            if op == "end":  # the hub's session ended without a commit (dry run, guard, error)
                if hub_gid and self._lease and self._lease[0] == hub_gid:
                    self._lease = None
                return {"ok": True}
            if self._lease_held_by_other(hub_gid):
                raise peer_ops.PeerOpError("busy", "another machine is syncing with this one; try again later", 409)
            if op == "hello" and hub_gid:
                if hub_gid in self._chosen_gids():
                    raise peer_ops.PeerOpError("two_way", self.two_way_message(self.name), 409)
                self._hello_names[hub_gid] = clean_name(body.get("peer_name"))
            reply = peer_ops.handle(self.local, op, body)
            if hub_gid and op == "commit":
                self._note_synced_by(hub_gid)
                self._lease = None  # the session is over
            elif hub_gid and (op == "hello" or (self._lease and self._lease[0] == hub_gid)):
                # Only hello opens a session; a lone call (a Restore from the hub's page) does not.
                self._lease = (hub_gid, self.clock() + LEASE_IDLE_S)
            return reply
        finally:
            self.peer_lock.release()

    # -- the spoke's session lease: one hub's sync at a time, from hello to commit
    def _lease_held_by_other(self, caller: str | None) -> bool:
        """True while another hub's session is open here. A caller with no ID is "other"."""
        if self._lease is None:
            return False
        holder, expires = self._lease
        if self.clock() >= expires:
            self._lease = None
            return False
        return caller != holder

    # -- roles: which machines sync into this one
    @staticmethod
    def two_way_message(name: str) -> str:
        who = name or "That Remote"
        return f"{who} already syncs with this machine as its hub. A pair syncs from one side only."

    def _chosen_gids(self) -> set[str]:
        """Gateway IDs of the Remotes this machine syncs to, as far as it has met them."""
        known = read_json(self.state.root / "remotes.json", {})
        chosen = self.schedule.config()["remotes"]
        return {rec["gateway_id"] for rid, rec in known.items() if rid in chosen and rec.get("gateway_id")}

    def _note_synced_by(self, hub_gid: str) -> None:
        path = self.state.root / "synced_by.json"
        seen = read_json(path, {})
        name = self._hello_names.get(hub_gid) or seen.get(hub_gid, {}).get("name", "")
        seen[hub_gid] = {"name": name, "last_sync": self.clock()}
        atomic_write_json(path, seen)

    def synced_by(self) -> list[dict]:
        seen = read_json(self.state.root / "synced_by.json", {})
        rows = [{"gateway_id": gid, "name": rec.get("name", ""), "last_sync": rec.get("last_sync")}
                for gid, rec in seen.items() if isinstance(rec, dict)]
        return sorted(rows, key=lambda r: -(r["last_sync"] or 0))

    # -- runs
    def _chosen(self, remote_id: str) -> str:
        rec = self.schedule.config()["remotes"].get(remote_id)
        if rec is None:
            raise PluginError("unknown_remote", "that Remote is not chosen for sync", 404)
        return rec.get("name", remote_id)

    def run(self, remote_id: str, trigger: str = "manual", dry_run: bool = False, confirm_large: bool = False) -> dict:
        """One sync with one Remote. Blocking.

        A large first sync is refused until the owner confirms it (``confirm_large``);
        a scheduled run never confirms on the owner's behalf.
        """
        name = self._chosen(remote_id)
        if not self.peer_lock.acquire(blocking=False):
            return {"status": BUSY, "message": "a sync is already running"}
        if self._lease_held_by_other(None):
            self.peer_lock.release()
            return {"status": BUSY, "message": "another machine is syncing with this one; try again later"}
        try:
            result = self.runner.run(remote_id, name, trigger=trigger, dry_run=dry_run,
                                     confirm_large=confirm_large and trigger == "manual")
        finally:
            self.peer_lock.release()
        self._record("memory_sync.run", "success" if result.status == OK else "failure",
                     resources=remote_id, error="" if result.status == OK else result.message[:200])
        return result.to_dict()

    async def scheduled_run(self, remote_id: str, name: str):
        """For the scheduler: True ok, False failed, None busy or waiting on the user."""
        try:
            out = await asyncio.to_thread(self.run, remote_id, "schedule")
        except PluginError:
            return None
        if out["status"] == BUSY:
            return None
        if out.get("needs_confirm"):
            # A large first sync waits for the owner's yes on the page; not a failure.
            self.schedule.postpone(remote_id, self.clock())
            return None
        return out["status"] == OK

    def attention_due(self) -> list:
        """Bell notes due now for persistent failures and long-waiting items (issue #23). Blocking."""
        return self.attention.check(self.status(), self.clock())

    # -- status for the page
    def status(self) -> dict:
        cfg = self.schedule.config()
        tunnel = {r.id: r.state for r in self.link.remotes()}
        known = read_json(self.state.root / "remotes.json", {})
        history = self.runner.history(200)
        remotes = []
        for rid, rec in sorted(cfg["remotes"].items()):
            gid = known.get(rid, {}).get("gateway_id")
            last = next((h for h in history if h.get("remote") == rid), None)
            pending = self.conflicts.all_pending().get(gid, {}).get("items", {}) if gid else {}
            remotes.append({
                "id": rid, "name": rec.get("name", rid), "tunnel": tunnel.get(rid, "unknown"),
                "gateway_id": gid, "last_run": last, "last_ok": cfg["last_ok"].get(rid),
                "next_run": cfg["next_run"].get(rid), "failures": cfg["failures"].get(rid, 0),
                "conflicts": len(pending), "held": len(self._held_items(gid)) if gid else 0,
            })
        return {
            "gateway_id": self.gid, "interval_min": cfg["interval_min"], "paused": cfg["paused"],
            "running": self.peer_lock.locked(), "remotes": remotes, "synced_by": self.synced_by(),
            "waiting_deletes": len(self.deletions.idents(WAITING)),
            "history": history[:20],
        }

    def available_remotes(self) -> list[dict]:
        return [{"id": r.id, "name": r.name, "tunnel": r.state} for r in self.link.remotes()]

    def set_config(self, body: dict) -> dict:
        if "remotes" in body:
            ids = body["remotes"]
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise PluginError("bad_request", "remotes must be a list of Remote ids")
            names = {r.id: r.name for r in self.link.remotes()}
            unknown = [i for i in ids if i not in names]
            if unknown:
                raise PluginError("unknown_remote", "a chosen Remote is not registered in Remote Crew")
            self.schedule.set_remotes({i: names[i] for i in ids}, self.clock())
        if "interval_min" in body:
            try:
                self.schedule.set_interval(body["interval_min"])
            except ValueError as exc:
                raise PluginError("bad_interval", str(exc)) from None
        if "paused" in body:
            self.schedule.set_paused(bool(body["paused"]))
        return self.status()

    # -- conflicts
    def _gid_for(self, remote_id: str) -> str:
        self._chosen(remote_id)
        gid = read_json(self.state.root / "remotes.json", {}).get(remote_id, {}).get("gateway_id")
        if not gid:
            raise PluginError("never_synced", "this Remote has not synced yet", 409)
        return gid

    def conflict_views(self, remote_id: str) -> list[dict]:
        return resolve.pending_views(self.conflicts, self._gid_for(remote_id))

    def resolve_conflict(self, remote_id: str, ident: str, choice: str) -> dict:
        try:
            outcome = resolve.record_choice(self.conflicts, self._gid_for(remote_id), ident, choice)
        except resolve.ResolveError as exc:
            raise PluginError("refused", str(exc), 409) from None
        self._record("memory_sync.conflict", "success", resources=f"{remote_id}:{ident}:{choice}")
        return {"outcome": outcome, "applies": "at the next sync" if outcome == "recorded" else "never"}

    # -- deletes (design 4.4)
    def delete(self, ident: str) -> dict:
        """The user deletes one item on the hub. Blocking."""
        try:
            ident = peer_ops._ident(ident)
        except peer_ops.PeerOpError as exc:
            raise PluginError("bad_request", exc.message) from None
        kind = identity.type_of(ident)
        store = identity.split_ident(ident)[0]
        if kind not in ("facts", "lessons", "kb") or store is not None:
            raise PluginError("not_deletable", "only facts, lessons and Knowledge documents in the default store can be deleted here")
        if not self.peer_lock.acquire(timeout=60):
            raise PluginError("busy", "a sync is running; try again in a minute", 409)
        try:
            if self._lease_held_by_other(None):
                raise PluginError("busy", "another machine is syncing with this one; try again in a minute", 409)
            self.local.add_tombstones([{"ident": ident, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                        "instance": self.gid}])
            result = self.local.forget_apply(f"user-{int(self.clock() * 1000)}", [ident])[ident]
        finally:
            self.peer_lock.release()
        if result not in ("ok", "absent"):
            self.local.remove_tombstones([ident])
            raise PluginError("not_deleted", f"the item was not deleted: {result}", 409)
        self.deletions.register(ident)
        self._record("memory_sync.delete", "success", resources=ident)
        return {"ident": ident, "state": self.deletions.state_of(ident)}

    def delete_list(self) -> list[dict]:
        data = read_json(self.state.root / "deletions.json", {})
        return [{"ident": i, **rec} for i, rec in sorted(data.items())]

    def decide_delete(self, ident: str, decision: str) -> dict:
        try:
            if decision == "confirm":
                self.deletions.confirm(ident)
            elif decision == "decline":
                self.deletions.decline(ident)
            else:
                raise PluginError("bad_request", "decision must be confirm or decline")
        except KeyError:
            raise PluginError("unknown_delete", "there is no such delete", 404) from None
        except ValueError as exc:
            raise PluginError("refused", str(exc), 409) from None
        self._record("memory_sync.delete_decision", "success", resources=f"{ident}:{decision}")
        return {"ident": ident, "state": self.deletions.state_of(ident),
                "applies": "at the next sync with each Remote"}

    # -- held-back items (design 4.5)
    def _dismissed(self) -> dict:
        return read_json(self.state.root / "held_dismissed.json", {})

    def _held_items(self, gid: str) -> dict:
        dismissed = self._dismissed().get(gid, {})
        return {i: rec for i, rec in self.state.held(gid).items() if dismissed.get(i) != rec.get("hash")}

    def held_list(self, remote_id: str) -> list[dict]:
        gid = self._gid_for(remote_id)
        out = []
        for ident, rec in sorted(self._held_items(gid).items()):
            out.append({
                "ident": ident, "side": rec.get("side"), "reason": rec.get("reason"),
                "proposal": rec.get("proposal"), "incoming": _plain_value(rec.get("value")),
                "where": "here" if rec.get("side") == "here" else "on the Remote",
            })
        return out

    def decide_held(self, remote_id: str, ident: str, decision: str) -> dict:
        """``keep`` stops listing it; ``restore`` writes the incoming value as the owner's choice."""
        gid = self._gid_for(remote_id)
        rec = self._held_items(gid).get(ident)
        if rec is None:
            raise PluginError("unknown_item", "that item is not held back", 404)
        if decision == "keep":
            data = self._dismissed()
            data.setdefault(gid, {})[ident] = rec.get("hash")
            atomic_write_json(self.state.root / "held_dismissed.json", data)
        elif decision == "restore":
            value = rec.get("value")
            if not isinstance(value, dict):
                raise PluginError("no_value", "the held-back text was not kept; it is restored at the next change", 409)
            try:
                if rec.get("side") == "here":
                    self.local.restore_held(ident, value)
                else:
                    self._peer(remote_id).restore_held(ident, value)
            except (EndpointError, LinkError) as exc:
                raise PluginError("not_restored", getattr(exc, "message", str(exc)), 409) from None
            held = self.state.held(gid)
            held.pop(ident, None)
            self.state.save_held(gid, held)
        elif decision == "delete_everywhere":
            # The owner agrees with the deletion: make the other machine delete it too.
            # This is the owner's yes, so the delete is confirmed at once and the next
            # sync carries it out (design 4.4).
            if rec.get("side") == "here":
                self.local.add_tombstones([{"ident": ident, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                            "instance": self.gid}])
                self.deletions.register(ident)
            else:
                self.delete(ident)
            self.deletions.confirm(ident)
            held = self.state.held(gid)
            held.pop(ident, None)
            self.state.save_held(gid, held)
        else:
            raise PluginError("bad_request", "decision must be keep, restore or delete_everywhere")
        self._record("memory_sync.held", "success", resources=f"{remote_id}:{ident}:{decision}")
        return {"ident": ident, "decision": decision,
                "proposal_note": "Kiro Crew's own review proposal stays open; it no longer applies after a restore"
                if decision == "restore" else ""}

    # -- saved Knowledge documents (kb-replaced/)
    def _kb(self):
        kb = self.local.knowledge
        if kb is None or not hasattr(kb, "list_archives"):
            raise PluginError("no_knowledge", "this instance has no Knowledge Library", 409)
        return kb

    def kb_archive_list(self) -> list[dict]:
        return self._kb().list_archives()

    def kb_archive_restore(self, name: str) -> dict:
        kb = self._kb()
        if not self.peer_lock.acquire(timeout=60):
            raise PluginError("busy", "a sync is running; try again in a minute", 409)
        try:
            if self._lease_held_by_other(None):
                raise PluginError("busy", "another machine is syncing with this one; try again in a minute", 409)
            try:
                with SyncLock(self.state.lock_path):
                    out = kb.restore_archive(name)
            except LockBusy:
                raise PluginError("busy", "a sync is running; try again when it ends", 409) from None
        finally:
            self.peer_lock.release()
        self._record("memory_sync.kb_restore", "success" if out["ok"] else "failure", resources=name)
        if not out["ok"]:
            raise PluginError("not_restored", out["message"], 409)
        return out


def _plain_value(value) -> str:
    if not isinstance(value, dict):
        return ""
    import json

    from memsync_core.diff import plain_text
    from memsync_core.textutil import safe

    # A lesson's value is an object; a person reads its rule (and what not to do).
    if str(value.get("key", "")).startswith("lesson."):
        try:
            lesson = json.loads(value.get("value_json") or "")
        except (TypeError, ValueError):
            lesson = None
        if isinstance(lesson, dict) and isinstance(lesson.get("rule"), str):
            text = lesson["rule"]
            if isinstance(lesson.get("negative"), str) and lesson["negative"]:
                text += " — NOT: " + lesson["negative"]
            return safe(text)
    return plain_text(value)
