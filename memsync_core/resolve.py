"""The user's answer to a pending conflict.

The page records a choice here. The next run applies it: the engine reads the stored
decision, writes the chosen version to the other side, and saves the version not chosen.
If either side changed again since the conflict was recorded, the stored decision no
longer matches both hashes and the engine asks again (``ConflictStore.decision_for``).
"""

from __future__ import annotations

from memsync_core import identity
from memsync_core.conflicts import ConflictStore
from memsync_core.diff import conflict_view

#: page word -> decision word the engine stores. ``mine`` is this instance (the hub).
CHOICES = {"mine": "local", "theirs": "peer", "both": "both"}


class ResolveError(Exception):
    """The choice cannot be recorded; nothing changed."""


def pending_views(conflicts: ConflictStore, peer_gid: str) -> list[dict]:
    """Every pending conflict for one peer as page data, in a stable order."""
    items = conflicts.all_pending().get(peer_gid, {}).get("items", {})
    views = []
    for ident in sorted(items):
        view = conflict_view(items[ident])
        view["can_keep_both"] = can_keep_both(ident, items[ident].get("peer", ""))
        views.append(view)
    return views


def can_keep_both(ident: str, peer_name: str) -> bool:
    """Keep-both is offered for facts whose second key is a valid key."""
    if identity.type_of(ident) != "facts":
        return False
    key = identity.split_ident(ident)[2]
    return identity.keep_both_key(key, peer_name) is not None


def record_choice(conflicts: ConflictStore, peer_gid: str, ident: str, choice: str) -> str:
    """Record *choice* (``mine``, ``theirs``, ``both`` or ``skip``) for one conflict.

    Returns ``"recorded"`` or ``"skipped"``. ``skip`` clears nothing: the conflict stays
    open and both sides stay as they are.
    """
    if choice == "skip":
        return "skipped"
    if choice not in CHOICES:
        raise ResolveError(f"unknown choice {choice!r}")
    rec = conflicts.all_pending().get(peer_gid, {}).get("items", {}).get(ident)
    if rec is None:
        raise ResolveError("that conflict is not open")
    if choice == "both" and not can_keep_both(ident, rec.get("peer", "")):
        raise ResolveError("keep both is only offered for facts")
    conflicts.decide(peer_gid, ident, CHOICES[choice])
    return "recorded"
