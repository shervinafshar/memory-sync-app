"""The sync: three-way classification, conflicts, apply on both sides, commit.

The engine talks to two endpoints through the same
interface: the local instance (LocalEndpoint) and the peer (a remote client).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from memsync_core import PROTOCOL_VERSION, history, identity, incompatible_message
from memsync_core.conflicts import ConflictStore, conflict_id
from memsync_core.state import State

_PROPOSAL_RE = re.compile(r"proposal (\d+)")
FIRST_SYNC_LIMIT = 100
KNOWLEDGE_ADD_LIMIT = 20
ALL_TYPES = ("facts", "lessons", "episodes", "md", "kb")


class EngineError(Exception):
    """The sync stopped before changing anything (or says what it changed)."""


class IncompatiblePeer(EngineError):
    """The peer speaks another protocol version; the owner has to upgrade one side."""


def classify(local: str | None, remote: str | None, base: str | None, tombstoned: bool) -> str:
    """The three-way table. Returns same, pull, push, conflict or skip."""
    if tombstoned:
        return "skip"
    if local is None and remote is None:
        return "skip"
    if local is None:
        return "pull"
    if remote is None:
        return "push"
    if local == remote:
        return "same"
    if base is not None:
        if base == local:
            return "pull"
        if base == remote:
            return "push"
    return "conflict"


@dataclass
class Options:
    types: set[str] = field(default_factory=lambda: set(ALL_TYPES))
    store: str | None = None
    create_stores: bool = False
    dry_run: bool = False
    yes: bool = False  # the owner's yes to a large first sync
    peer_name: str = "peer"
    run_id: str = "run"  # names the forget_apply call, so a repeated call changes nothing
    confirmed: set = field(default_factory=set)  # deletes the user confirmed on the hub
    declined: set = field(default_factory=set)  # deletes the user declined on the hub


@dataclass
class Report:
    peer_name: str = ""
    peer_gid: str = ""
    dry_run: bool = False
    counts: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(int)))
    plan: dict = field(default_factory=dict)
    refused: list = field(default_factory=list)
    conflicts_pending: int = 0
    waiting_local_deletions: list = field(default_factory=list)
    waiting_remote_deletions: list = field(default_factory=list)
    deleted_locally: list = field(default_factory=list)
    deleted_remotely: list = field(default_factory=list)
    delete_refused: list = field(default_factory=list)  # (identifier, "here" | "peer", reason)
    skipped_stores: list = field(default_factory=list)
    skipped_types: dict = field(default_factory=dict)
    missing_since_last: list = field(default_factory=list)
    machine_specific: list = field(default_factory=list)
    applied: list = field(default_factory=list)
    logged: list = field(default_factory=list)
    held_new: list = field(default_factory=list)  # (identifier, "here" | "peer") held back this time
    held_known: int = 0  # held back at an earlier sync and still unchanged, so not sent  # (identifier, log id) of versions not chosen
    aborted: str | None = None
    # What this run did, one (identifier, action) pair per item, for the activity log. Names only,
    # never memory text. Actions: got_new, got_update, sent_new, sent_update, deleted_here,
    # deleted_there, held, refused.
    changes: list = field(default_factory=list)

    @property
    def changed(self) -> int:
        total = 0
        for c in self.counts.values():
            total += sum(c.get(k, 0) for k in ("pulled_new", "pulled_updated", "pushed_new", "pushed_updated"))
        return total

    @property
    def in_sync(self) -> bool:
        return not self.aborted and self.changed == 0 and self.conflicts_pending == 0 and not self.refused


def value_text(value: dict) -> str:
    if "value_json" in value:
        return str(value["value_json"])
    return str(value.get("text", ""))


def _in_scope(ident: str, types: list[str], stores: list) -> bool:
    """True when this run's manifests cover *ident*. Markdown and Knowledge have no store."""
    store, kind, _ = identity.split_ident(ident)
    if kind not in types:
        return False
    return kind in ("md", "kb") or store in stores


def sync(local, remote, state: State, conflicts: ConflictStore, local_gid: str, opts: Options) -> Report:
    report = Report(peer_name=opts.peer_name, dry_run=opts.dry_run)
    rh = remote.hello(local_gid)
    if rh.get("protocol") != PROTOCOL_VERSION:
        raise IncompatiblePeer(
            incompatible_message(rh.get("protocol"), opts.peer_name or "the peer", rh.get("tool_version"))
        )
    rgid = rh["gateway_id"]
    report.peer_gid = rgid
    if rgid == local_gid:
        raise EngineError("both instances report the same Gateway ID, so they cannot sync with each other")
    lh = local.hello(rgid)

    # types and stores both sides can do
    types = [t for t in ALL_TYPES if t in opts.types and t in lh["types"] and t in rh["types"]]
    for t in opts.types:
        if t not in types:
            note = None
            if t == "kb":
                note = lh.get("knowledge_note") or rh.get("knowledge_note")
            report.skipped_types[t] = note or "not available on both instances"
    common = sorted(set(lh["stores"]) & set(rh["stores"]))
    report.skipped_stores = sorted(
        set(lh["stores"]) ^ set(rh["stores"]) | set(lh["skipped_stores"]) | set(rh["skipped_stores"])
    )
    if opts.store:
        if opts.store == "default":
            stores: list[str | None] = [None]
        elif opts.store in common:
            stores = [opts.store]
        else:
            raise EngineError(f"store {opts.store!r} is not a syncable store on both instances")
    else:
        stores = [None, *common]
    if opts.create_stores and not opts.dry_run:
        for name in common:
            for side in (local, remote):
                try:
                    side.create_store(name)
                except Exception:  # an existing store refuses; that is fine
                    pass

    # tombstones: each side takes the other's, so neither adds a deleted item back
    tomb_local = {t["ident"] for t in lh.get("tombstones", [])}
    tomb_remote = {t["ident"] for t in rh.get("tombstones", [])}
    # a declined delete is no delete: drop its tombstone so the item syncs as a difference
    declined = opts.declined & (tomb_local | tomb_remote)
    if declined and not opts.dry_run:
        local.remove_tombstones(sorted(declined))
        remote.remove_tombstones(sorted(declined))
    tomb_local -= declined
    tomb_remote -= declined
    tombstones = tomb_local | tomb_remote
    if not opts.dry_run:
        extra_local = [t for t in rh.get("tombstones", []) if t["ident"] not in tomb_local and t["ident"] not in declined]
        extra_remote = [t for t in lh.get("tombstones", []) if t["ident"] not in tomb_remote and t["ident"] not in declined]
        if extra_local:
            local.add_tombstones(extra_local)
        if extra_remote:
            remote.add_tombstones(extra_remote)

    lm = local.manifest(types, stores)
    rm = remote.manifest(types, stores)
    base = None
    if lh.get("baseline_digest") and lh.get("baseline_digest") == rh.get("baseline_digest"):
        base = state.baseline(rgid)

    report.waiting_local_deletions = sorted(i for i in tombstones if i in lm)
    report.waiting_remote_deletions = sorted(i for i in tombstones if i in rm)

    same: dict[str, str] = {}
    pulls: list[str] = []
    pushes: list[str] = []
    conflict_idents: list[str] = []
    merges: list[str] = []
    for ident in sorted(set(lm) | set(rm)):
        l = lm.get(ident, {}).get("hash")
        r = rm.get(ident, {}).get("hash")
        b = base.get(ident) if base else None
        is_history = ident.startswith("md:history/")
        kind = classify(l, r, b, ident in tombstones)
        if kind == "conflict" and is_history:
            merges.append(ident)
        elif kind == "same":
            same[ident] = l
            report.counts[identity.type_of(ident)]["unchanged"] += 1
        elif kind == "pull":
            pulls.append(ident)
            if l is None and b is not None:
                report.missing_since_last.append(ident)
        elif kind == "push":
            pushes.append(ident)
            if r is None and b is not None:
                report.missing_since_last.append(ident)
        elif kind == "conflict":
            conflict_idents.append(ident)

    # Items the receiving side keeps deleted (Kiro Crew saved them for review) are not
    # sent again while the sending side's version is the same as when it was held back.
    held_prev = state.held(rgid)
    kept_held: dict[str, dict] = {}

    def _still_held(ident: str, side: str, value_hash: str) -> bool:
        rec = held_prev.get(ident)
        if rec and rec.get("side") == side and rec.get("hash") == value_hash:
            kept_held[ident] = rec
            return True
        return False

    pulls = [i for i in pulls if not _still_held(i, "here", rm[i]["hash"])]
    pushes = [i for i in pushes if not _still_held(i, "peer", lm[i]["hash"])]
    report.held_known = len(kept_held)
    report.missing_since_last = [i for i in report.missing_since_last if i not in kept_held]

    # A held-back record without its text (an older record kept only a hash) gets the text
    # from the side that sends it, so the page can show it and offer Restore.
    need_remote = {i for i, rec in kept_held.items() if rec.get("value") is None and rec.get("side") == "here"}
    need_local = {i for i, rec in kept_held.items() if rec.get("value") is None and rec.get("side") == "peer"}

    # values needed to show conflicts, merge history, and move items
    want_remote = set(pulls) | set(conflict_idents) | set(merges) | need_remote
    want_local = set(pushes) | set(conflict_idents) | set(merges) | need_local
    remote_values = remote.fetch(sorted(want_remote)) if want_remote else {}
    local_values = local.fetch(sorted(want_local)) if want_local else {}
    for ident in need_remote:
        if ident in remote_values:
            kept_held[ident] = {**kept_held[ident], "value": remote_values[ident]}
    for ident in need_local:
        if ident in local_values:
            kept_held[ident] = {**kept_held[ident], "value": local_values[ident]}

    # history files: union of entries, never a conflict
    merged_text: dict[str, str] = {}
    for ident in merges:
        name = identity.split_ident(ident)[2]
        merged_text[ident] = history.merge(local_values[ident]["text"], remote_values[ident]["text"], name)

    # conflicts
    resolved_push: list[str] = []
    resolved_pull: list[str] = []
    both_alt: list[tuple[str, str, dict]] = []  # (original ident, alt ident, remote value for the alt key)
    pending: list[dict] = []
    unchosen: list[tuple[str, str, dict, str]] = []  # ident, side, value, hash
    for ident in conflict_idents:
        l = lm[ident]
        r = rm[ident]
        info = {
            "ident": ident,
            "id": conflict_id(ident, l["hash"], r["hash"]),
            "local_hash": l["hash"],
            "remote_hash": r["hash"],
            "local": local_values[ident],
            "remote": remote_values[ident],
            "local_at": l.get("at"),
            "remote_at": r.get("at"),
            "peer": opts.peer_name,
            "decision": None,
        }
        # The owner's answer, recorded on the page; it applies only while both sides
        # still hold the versions it was given for (ConflictStore.decision_for).
        decided = conflicts.decision_for(rgid, ident, l["hash"], r["hash"])
        choice = {"local": "l", "peer": "p", "both": "b"}.get(decided) if decided else None
        kind = identity.type_of(ident)
        if choice == "b" and (kind != "facts" or identity.keep_both_key(identity.split_ident(ident)[2], opts.peer_name) is None):
            choice = None  # keep-both is offered for facts whose new key is valid
        if choice == "l":
            resolved_push.append(ident)
            unchosen.append((ident, "peer", remote_values[ident], r["hash"]))
        elif choice == "p":
            resolved_pull.append(ident)
            unchosen.append((ident, "local", local_values[ident], l["hash"]))
        elif choice == "b":
            store, _k, key = identity.split_ident(ident)
            alt_key = identity.keep_both_key(key, opts.peer_name)
            alt_ident = identity.fact_ident(alt_key, store)
            alt_value = dict(remote_values[ident])
            alt_value["key"] = alt_key
            resolved_push.append(ident)
            both_alt.append((ident, alt_ident, alt_value))
        else:
            pending.append(info)

    report.conflicts_pending = len(pending)
    for ident in conflict_idents:
        report.counts[identity.type_of(ident)]["conflicts"] += 1

    # the plan
    all_pull = pulls + resolved_pull
    all_push = pushes + resolved_push
    report.plan = {
        "pull": all_pull,
        "push": all_push,
        "history_merge": merges,
        "conflicts": [c["ident"] for c in pending],
        "unchanged": len(same),
    }
    for ident in all_pull + all_push:
        value = remote_values.get(ident) if ident in all_pull else local_values.get(ident)
        if value is not None and identity.machine_specific(value_text(value)):
            report.machine_specific.append(ident)
    if opts.dry_run:
        for ident in all_pull:
            report.counts[identity.type_of(ident)]["pulled_new" if ident not in lm else "pulled_updated"] += 1
        for ident in all_push:
            report.counts[identity.type_of(ident)]["pushed_new" if ident not in rm else "pushed_updated"] += 1
        return report

    # guards before any write
    total = len(all_pull) + len(all_push) + len(merges) + len(both_alt)
    kb_adds = sum(1 for i in all_pull if i.startswith("kb:") and i not in lm) + sum(
        1 for i in all_push if i.startswith("kb:") and i not in rm
    )
    if base is None and total > FIRST_SYNC_LIMIT:
        _need_yes(opts, report, f"this first sync would change {total} items")
    if not report.aborted and kb_adds > KNOWLEDGE_ADD_LIMIT:
        _need_yes(opts, report, f"this sync would add {kb_adds} knowledge documents")
    if report.aborted:
        return report

    # build the changes
    to_local: dict[str, dict] = {}
    to_remote: dict[str, dict] = {}
    for ident in all_pull:
        to_local[ident] = {"value": remote_values[ident], "expect": lm.get(ident, {}).get("hash")}
    for ident in all_push:
        to_remote[ident] = {"value": local_values[ident], "expect": rm.get(ident, {}).get("hash")}
    new_hash: dict[str, str] = {}
    for ident in merges:
        text = merged_text[ident]
        mh = identity.md_hash(text)
        value = {"path": identity.split_ident(ident)[2], "text": text}
        if mh != lm[ident]["hash"]:
            to_local[ident] = {"value": value, "expect": lm[ident]["hash"]}
        if mh != rm[ident]["hash"]:
            to_remote[ident] = {"value": value, "expect": rm[ident]["hash"]}
        new_hash[ident] = mh
    for ident, alt_ident, alt_value in both_alt:
        to_local[alt_ident] = {"value": alt_value, "expect": None}
        to_remote[alt_ident] = {"value": alt_value, "expect": None}
        new_hash[alt_ident] = identity.fact_hash(alt_value["value_json"])


    # backups first, on every side that will change; any failure stops before a write
    if to_local:
        local.backup()
    if to_remote:
        remote.backup()
    res_local = local.apply(to_local) if to_local else {}
    res_remote = remote.apply(to_remote) if to_remote else {}

    refused: list[tuple[str, str]] = []
    new_held: dict[str, dict] = {}
    for side, results, sent in (("here", res_local, rm), ("peer", res_remote, lm)):
        for ident, status in results.items():
            if status == "ok":
                continue
            if status.startswith("held:"):
                value_hash = new_hash.get(ident) or sent.get(ident, {}).get("hash")
                reason = status[5:].strip()[:200]
                found = _PROPOSAL_RE.search(reason)
                sent_value = (to_local if side == "here" else to_remote).get(ident, {}).get("value")
                new_held[ident] = {
                    "side": side,
                    "hash": value_hash,
                    "reason": reason,
                    "proposal": int(found.group(1)) if found else None,
                    "value": sent_value,  # the text the page shows next to the current state (R7.2)
                }
                report.held_new.append((ident, side))
                report.counts[identity.type_of(ident)]["held"] += 1
            else:
                refused.append((ident, f"{'here' if side == 'here' else 'on the peer'}: {status}"))
    report.refused = refused
    out_of_scope_held = {i: rec for i, rec in held_prev.items() if not _in_scope(i, types, stores)}
    state.save_held(rgid, {**out_of_scope_held, **kept_held, **new_held})
    # the version that was not chosen is saved only for a choice that took effect, and once
    failed_now = {i for i, _ in refused} | set(new_held)
    for ident, side, value, vhash in unchosen:
        if ident not in failed_now:
            gid = rgid if side == "peer" else local_gid
            report.logged.append((ident, conflicts.log_unchosen(ident, side, value, vhash, gid)))
    report.applied = sorted({i for r in (res_local, res_remote) for i, s in r.items() if s == "ok"})
    bad = {i for i, _ in refused} | set(new_held)
    held_now = set(new_held)

    baseline: dict[str, str] = dict(same)
    for ident in all_pull:
        if ident not in bad:
            baseline[ident] = rm[ident]["hash"]
            report.counts[identity.type_of(ident)]["pulled_new" if ident not in lm else "pulled_updated"] += 1
            report.changes.append((ident, "got_new" if ident not in lm else "got_update"))
        elif ident not in held_now:
            report.counts[identity.type_of(ident)]["refused"] += 1
    for ident in all_push:
        if ident not in bad:
            baseline[ident] = lm[ident]["hash"]
            report.counts[identity.type_of(ident)]["pushed_new" if ident not in rm else "pushed_updated"] += 1
            report.changes.append((ident, "sent_new" if ident not in rm else "sent_update"))
        elif ident not in held_now:
            report.counts[identity.type_of(ident)]["refused"] += 1
    for ident, mh in new_hash.items():
        if ident not in bad:
            baseline[ident] = mh
            if ident in to_local:
                report.changes.append((ident, "got_new" if ident not in lm else "got_update"))
            if ident in to_remote:
                report.changes.append((ident, "sent_new" if ident not in rm else "sent_update"))
            if ident.startswith("md:history/"):
                if ident in to_local:
                    report.counts["md"]["pulled_updated"] += 1
                if ident in to_remote:
                    report.counts["md"]["pushed_updated"] += 1
        elif ident not in held_now:  # a held alt key is already counted as held
            report.counts[identity.type_of(ident)]["refused"] += 1

    # Items this run did not cover (a type not available on both sides, a store left
    # out) keep their baseline, held and pending records; only the covered part is replaced.
    if base:
        for ident, h in base.items():
            if not _in_scope(ident, types, stores):
                baseline.setdefault(ident, h)
    for ident, rec in conflicts.all_pending().get(rgid, {}).get("items", {}).items():
        if not _in_scope(ident, types, stores):
            pending.append(rec)

    # confirmed deletes: one yes on the hub covers both sides
    sides = (
        ("here", local, report.waiting_local_deletions, report.deleted_locally),
        ("peer", remote, report.waiting_remote_deletions, report.deleted_remotely),
    )
    for side, endpoint, waiting, done in sides:
        todo = sorted(i for i in waiting if i in opts.confirmed)
        if not todo:
            continue
        results = endpoint.forget_apply(f"{opts.run_id}-{side}", todo)
        for ident in todo:
            status = results.get(ident, "refused: no answer")
            if status in ("ok", "absent"):
                done.append(ident)
                baseline.pop(ident, None)
            else:
                report.delete_refused.append((ident, side, status))
        waiting[:] = [i for i in waiting if i not in done]

    conflicts.replace_for_peer(rgid, opts.peer_name, pending)
    local.commit(rgid, baseline)
    remote.commit(local_gid, baseline)
    report.changes += [(i, "deleted_here") for i in report.deleted_locally]
    report.changes += [(i, "deleted_there") for i in report.deleted_remotely]
    report.changes += [(i, "held") for i, _side in report.held_new]
    report.changes += [(i, "refused") for i, _why in report.refused]
    return report


def _need_yes(opts: Options, report: Report, message: str) -> None:
    if opts.yes:
        return
    report.aborted = f"{message}. Nothing was changed; confirm to go ahead."
