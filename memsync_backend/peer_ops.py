"""The spoke side of a sync: one function per peer operation, with strict input checks.

``handle(endpoint, op, body)`` is what a peer route calls after it has checked that the
caller is the owner. Every value comes from another machine, so each is checked for type
and shape before the endpoint sees it. The endpoint and the adapters then check keys and
paths again where they write (``identity.valid_key``, ``markdown.valid_path``).
"""

from __future__ import annotations

import re

from memsync_core import PROTOCOL_VERSION, identity, incompatible_message
from memsync_core.endpoint import MAX_PARTS, EndpointError

PEER_PREFIX = "/api/apps/memory-sync/peer/"
OPS = (
    "hello", "manifest", "fetch", "backup", "apply_part", "commit",
    "create_store", "add_tombstones", "remove_tombstones", "forget_apply", "restore_held",
    "end",  # answered by Plugin.serve_peer itself: it closes the hub's session lease
)

MAX_IDENTS = 20000
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_GID = re.compile(r"^[0-9a-f]{32}$")


def valid_gid(value) -> bool:
    return isinstance(value, str) and bool(_GID.match(value))
_STORE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HASH = re.compile(r"^[0-9a-f]{16,128}$")


class PeerOpError(Exception):
    """The call is refused; nothing changed. ``code`` and ``status`` go back to the caller."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _need(body: dict, name: str, kind: type):
    value = body.get(name)
    if not isinstance(value, kind) or isinstance(value, bool) and kind is not bool:
        raise PeerOpError("bad_request", f"`{name}` must be {kind.__name__}")
    return value


def _ident(value) -> str:
    if not isinstance(value, str) or len(value) > 300 or "\x00" in value:
        raise PeerOpError("bad_request", "an item identifier is not valid")
    try:
        kind = identity.type_of(value)
        store, _k, rest = identity.split_ident(value)
    except Exception:
        raise PeerOpError("bad_request", "an item identifier is not valid") from None
    if kind not in identity.TYPES or not rest:
        raise PeerOpError("bad_request", "an item identifier is not valid")
    if store is not None and not _STORE.match(store):
        raise PeerOpError("bad_request", "an item identifier names a bad store")
    if kind in ("facts", "lessons") and not identity.valid_key(rest):
        raise PeerOpError("bad_request", "an item identifier holds a key that Kiro Crew would refuse")
    return value


def _idents(body: dict, name: str) -> list[str]:
    values = _need(body, name, list)
    if len(values) > MAX_IDENTS:
        raise PeerOpError("bad_request", f"`{name}` is too long")
    return [_ident(v) for v in values]


def _stores(body: dict) -> list:
    values = _need(body, "stores", list)
    out: list = []
    for v in values:
        if v is None or (isinstance(v, str) and _STORE.match(v)):
            out.append(v)
        else:
            raise PeerOpError("bad_request", "a store name is not valid")
    return out


def _run_id(body: dict) -> str:
    run_id = _need(body, "run_id", str)
    if not _RUN_ID.match(run_id):
        raise PeerOpError("bad_request", "`run_id` is not valid")
    return run_id


def handle(endpoint, op: str, body: dict) -> dict:
    """Run one operation on *endpoint* and return a JSON-ready reply."""
    if op not in OPS:
        raise PeerOpError("unknown_op", "there is no such operation", 404)
    if not isinstance(body, dict):
        raise PeerOpError("bad_request", "the body must be a JSON object")
    if op != "hello" and body.get("protocol") != PROTOCOL_VERSION:
        raise PeerOpError("protocol_mismatch", incompatible_message(body.get("protocol"), "the hub"), 409)
    try:
        return _run(endpoint, op, body)
    except EndpointError as exc:
        raise PeerOpError("refused", str(exc)) from None


def _run(endpoint, op: str, body: dict) -> dict:
    if op == "end":  # no endpoint state; the plugin's session lease is closed in serve_peer
        return {"ok": True}
    if op == "hello":
        gid = body.get("peer_gid")
        if gid is not None and not (isinstance(gid, str) and _GID.match(gid)):
            raise PeerOpError("bad_request", "`peer_gid` is not valid")
        return endpoint.hello(gid)
    if op == "manifest":
        types = _need(body, "types", list)
        if not all(t in identity.TYPES for t in types):
            raise PeerOpError("bad_request", "a type is not known")
        return {"manifest": endpoint.manifest(types, _stores(body))}
    if op == "fetch":
        return {"values": endpoint.fetch(_idents(body, "idents"))}
    if op == "backup":
        endpoint.backup()
        return {"ok": True}
    if op == "apply_part":
        part, of = _need(body, "part", int), _need(body, "of", int)
        if not (1 <= part <= of <= MAX_PARTS):
            raise PeerOpError("bad_request", "part numbers are not valid")
        changes = _need(body, "changes", dict)
        for ident, change in changes.items():
            _ident(ident)
            if not isinstance(change, dict) or not isinstance(change.get("value"), dict):
                raise PeerOpError("bad_request", "a change has no value")
        return endpoint.apply_part(_run_id(body), part, of, changes)
    if op == "commit":
        gid = _need(body, "peer_gid", str)
        if not _GID.match(gid):
            raise PeerOpError("bad_request", "`peer_gid` is not valid")
        baseline = _need(body, "baseline", dict)
        for ident, digest in baseline.items():
            _ident(ident)
            if not isinstance(digest, str) or not _HASH.match(digest):
                raise PeerOpError("bad_request", "a baseline hash is not valid")
        return endpoint.commit(gid, baseline)
    if op == "create_store":
        name = _need(body, "name", str)
        if not _STORE.match(name):
            raise PeerOpError("bad_request", "a store name is not valid")
        return endpoint.create_store(name)
    if op == "add_tombstones":
        items = _need(body, "items", list)
        clean = []
        for item in items:
            if not isinstance(item, dict):
                raise PeerOpError("bad_request", "a tombstone is not an object")
            clean.append({
                "ident": _ident(item.get("ident")),
                "at": str(item.get("at", ""))[:40],
                "instance": str(item.get("instance", ""))[:64],
            })
        return endpoint.add_tombstones(clean)
    if op == "remove_tombstones":
        return endpoint.remove_tombstones(_idents(body, "idents"))
    if op == "forget_apply":
        return {"results": endpoint.forget_apply(_run_id(body), _idents(body, "idents"))}
    if op == "restore_held":
        ident = _ident(body.get("ident"))
        return endpoint.restore_held(ident, _need(body, "value", dict))
    raise PeerOpError("unknown_op", "there is no such operation", 404)  # pragma: no cover
