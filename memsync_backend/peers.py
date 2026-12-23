"""The hub side: a Remote that looks like a local endpoint to the engine.

The engine is synchronous and runs in a worker thread. ``RemotePeer`` has the same methods
as ``LocalEndpoint`` and sends each call through ``KiroLink.call`` on the gateway's event
loop, waiting for the answer.
"""

from __future__ import annotations

import asyncio

from memsync_core import PROTOCOL_VERSION, parts
from memsync_backend.kiro_link import LinkError
from memsync_backend.peer_ops import PEER_PREFIX


class RemotePeer:
    def __init__(self, link, instance_id: str, loop: asyncio.AbstractEventLoop,
                 *, timeout: float = 300.0, part_limit: int = parts.MAX_PART_BYTES,
                 self_name: str = "", self_gid: str = "") -> None:
        self.self_gid = self_gid  # sent with every call, so the spoke knows whose session it is
        self.link = link
        self.instance_id = instance_id
        self.loop = loop
        self.timeout = timeout
        self.part_limit = part_limit
        self.self_name = self_name  # this machine's name, shown on the spoke's page

    def _call(self, op: str, **body) -> dict:
        body["protocol"] = PROTOCOL_VERSION
        if self.self_gid and body.get("peer_gid") is None:
            body["peer_gid"] = self.self_gid
        future = asyncio.run_coroutine_threadsafe(
            self.link.call(self.instance_id, PEER_PREFIX + op, body), self.loop
        )
        try:
            return future.result(self.timeout)
        except TimeoutError:
            future.cancel()
            raise LinkError("peer_timeout", f"the Remote did not answer `{op}` in {self.timeout:.0f} s") from None

    # -- the endpoint interface
    def hello(self, peer_gid: str | None = None) -> dict:
        return self._call("hello", peer_gid=peer_gid, peer_name=self.self_name)

    def manifest(self, types: list[str], stores: list) -> dict:
        return self._call("manifest", types=list(types), stores=list(stores))["manifest"]

    def fetch(self, idents: list[str]) -> dict:
        out: dict = {}
        for start in range(0, len(idents), 200):  # keeps every reply well under the cap
            out.update(self._call("fetch", idents=idents[start : start + 200])["values"])
        return out

    def backup(self) -> None:
        self._call("backup")

    def apply(self, changes: dict[str, dict]) -> dict[str, str]:
        """Send *changes* in numbered parts. The Remote applies them on the last part."""
        batches, too_large = parts.split_changes(changes, self.part_limit)
        results = {i: f"refused: too large to send in one part (over {self.part_limit} bytes)" for i in too_large}
        if not batches:
            return results
        run_id = parts.new_run_id()
        reply: dict = {}
        for number, batch in enumerate(batches, start=1):
            reply = self._call("apply_part", run_id=run_id, part=number, of=len(batches), changes=batch)
        if reply.get("status") != "done":
            raise LinkError("incomplete_apply", "the Remote did not finish applying the batch")
        results.update(reply["results"])
        return results

    def commit(self, peer_gid: str, baseline: dict) -> dict:
        reply = self._call("commit", peer_gid=peer_gid, baseline=baseline)
        self.committed = True
        return reply

    def end(self) -> None:
        """Close the session on the spoke when no commit did. Never raises."""
        if getattr(self, "committed", False):
            return
        try:
            self._call("end")
        except Exception:  # an older spoke, a dropped tunnel: its lease then times out
            pass

    def create_store(self, name: str) -> dict:
        return self._call("create_store", name=name)

    def add_tombstones(self, items: list[dict]) -> dict:
        return self._call("add_tombstones", items=items)

    def remove_tombstones(self, idents: list[str]) -> dict:
        return self._call("remove_tombstones", idents=idents)

    def forget_apply(self, run_id: str, idents: list[str]) -> dict[str, str]:
        return self._call("forget_apply", run_id=run_id, idents=idents)["results"]

    def restore_held(self, ident: str, value: dict) -> dict:
        return self._call("restore_held", ident=ident, value=value)

