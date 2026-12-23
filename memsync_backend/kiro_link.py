"""The only module that touches Kiro Crew's own internals for reaching other instances.

Kiro Crew has no public SDK for this (design section 1, Q1). The names used here are
internal, so they are all in this file and ``tests/test_kiro_link_contract.py`` fails
with a message naming each one when a Kiro Crew release moves it.

Internal names used:

* ``ctx.http_app["state"]``: the dashboard state (set for apps with a ``routes`` hook).
* ``state.instances_registry.list()``: the registered Remotes (``id``, ``name``).
* ``state.instances_manager.status(instance_id).state``: the tunnel state.
* ``state.instances_manager.proxy_request(instance_id, method, path, *, data, content_type)``:
  an async context manager yielding the peer's response.
* ``kiro_crew.instances.ssh_tunnel_manager.ProxyRequestError`` (``code``, ``message``,
  ``http_status``), matched by class name.
* ``kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request(request)``.
* ``kiro_crew.dashboard.handlers._shared_memory_stores.vector_memory_for_store(state, "")``
  and on its result ``get_semantic``, ``delete_semantic(key, source, expect_value_json=)``,
  ``set_semantic(key, value, confidence, source)`` (spikes S5 and S6).
* ``state.knowledge_store`` (spike S3, used by ``knowledge_io``).
* ``state.notification_bus`` (``is_registered``, ``register_channel``, ``push``) and
  ``kiro_crew.notifications.bus.NotificationPayload``, for bell notes (issue #23).

Kiro Crew modules are imported inside the functions that need them, so the rest of the
plugin and its tests run without Kiro Crew installed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

#: Largest peer reply the plugin reads. Anything bigger ends the call (design 3.1).
MAX_REPLY_BYTES = 8 * 1024 * 1024
CONNECTED = "connected"
APP_NAME = "memory-sync"


class LinkError(Exception):
    """A call to a Remote failed. ``code`` is machine-readable, ``message`` is plain words."""

    def __init__(self, code: str, message: str, http_status: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass(frozen=True)
class Remote:
    id: str
    name: str
    state: str  # the tunnel state: connected, connecting, disconnected, error, stopped, unknown


def is_owner(request) -> bool:
    """Kiro Crew's own owner check for a dashboard request."""
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    return bool(is_owner_dashboard_request(request))


def gateway_id(home: Path) -> str:
    """This instance's stable id: ``<home>/gateway_id`` (32 hex characters)."""
    text = (home / "gateway_id").read_text(encoding="utf-8").strip()
    if len(text) != 32:
        raise LinkError("bad_gateway_id", f"{home / 'gateway_id'} does not hold a 32-character id")
    return text


class KiroLink:
    """Reaches the Remotes through Kiro Crew's tunnel manager."""

    def __init__(self, state) -> None:
        self._state = state

    @classmethod
    def from_http_app(cls, http_app) -> "KiroLink":
        """Build from ``ctx.http_app``. Raises ``LinkError`` when the app has no state."""
        state = http_app.get("state") if http_app is not None else None
        if state is None:
            raise LinkError("no_state", "this app has no dashboard state; it needs a routes hook")
        return cls(state)

    def _manager(self):
        mgr = getattr(self._state, "instances_manager", None)
        if mgr is None:
            raise LinkError("manager_unavailable", "Remote Crew is switched off on this instance", 503)
        return mgr

    def remotes(self) -> list[Remote]:
        """Every registered Remote with its tunnel state."""
        registry = getattr(self._state, "instances_registry", None)
        if registry is None:
            return []
        manager = getattr(self._state, "instances_manager", None)
        out = []
        for inst in registry.list():
            out.append(Remote(id=inst.id, name=inst.name, state=self._tunnel_state(manager, inst.id)))
        return out

    @staticmethod
    def _tunnel_state(manager, instance_id: str) -> str:
        if manager is None:
            return "unknown"
        status = manager.status(instance_id)
        if status is None:
            return "disconnected"
        value = getattr(status.state, "value", status.state)
        return str(value)

    @property
    def knowledge_store(self):
        return getattr(self._state, "knowledge_store", None)

    # -- memory writes in process (spikes S5, S6). Called from a worker thread.
    def _memory_store(self, loop):
        import asyncio

        from kiro_crew.dashboard.handlers._shared_memory_stores import vector_memory_for_store

        return asyncio.run_coroutine_threadsafe(vector_memory_for_store(self._state, ""), loop).result(60)

    def delete_key(self, loop, key: str) -> bool:
        """Delete one key in the default store, compare-and-delete on the live value."""
        store = self._memory_store(loop)
        row = store.get_semantic(key)
        if row is None:
            return True
        return bool(store.delete_semantic(key, "user_explicit", expect_value_json=row["value_json"]))

    def restore_key(self, loop, key: str, value_json: str) -> bool:
        """Write a held-back value as the owner's choice. Kiro Crew accepts it over a deletion."""
        store = self._memory_store(loop)
        try:
            value = json.loads(value_json)
        except (TypeError, ValueError):
            value = value_json
        return store.set_semantic(key, value, 0.9, "user_explicit") is None

    def push_note(self, channel: str, title: str, body: str, *, url: str, group_key: str) -> None:
        """Post one note to Kiro Crew's bell on this app's declared channel. Call on the event loop.

        Mirrors ``POST /api/notifications/push`` (source ``app:<name>``, channel
        ``<name>.<id>``). The channel must also be declared in ``app.json``. Raises on failure.
        """
        from kiro_crew.notifications.bus import NotificationPayload

        bus = self._state.notification_bus
        full = f"{APP_NAME}.{channel}"
        if not bus.is_registered(full):
            bus.register_channel(full, "default")
        bus.push(NotificationPayload(source=f"app:{APP_NAME}", channel=full, title=title, body=body,
                                     url=url, group_key=group_key))

    def is_connected(self, instance_id: str) -> bool:
        return self._tunnel_state(getattr(self._state, "instances_manager", None), instance_id) == CONNECTED

    async def call(self, instance_id: str, path: str, body: dict) -> dict:
        """POST *body* as JSON to *path* on the Remote and return the decoded reply.

        Raises ``LinkError``. A 404 or 405 on the plugin's own route means the plugin is
        not installed on the peer and is reported as ``plugin_missing``.
        """
        mgr = self._manager()
        payload = json.dumps(body, sort_keys=True).encode("utf-8")
        try:
            async with mgr.proxy_request(
                instance_id, "POST", path, data=payload, content_type="application/json"
            ) as resp:
                raw = await _read_capped(resp, MAX_REPLY_BYTES)
                status = resp.status
        except LinkError:
            raise
        except Exception as exc:  # ProxyRequestError and transport errors
            if type(exc).__name__ == "ProxyRequestError":
                raise LinkError(exc.code, exc.message, getattr(exc, "http_status", 502)) from None
            raise LinkError("peer_call_failed", f"the call to the Remote failed: {type(exc).__name__}") from None
        if status in (404, 405):
            raise LinkError("plugin_missing", "the plugin is not installed on that Remote", status)
        if status in (401, 403):
            raise LinkError("credential_refused", "the Remote refused the hub's credential", status)
        if not 200 <= status < 300:
            code, message = "peer_error", f"the Remote answered {status}"
            try:
                said = json.loads(raw.decode("utf-8"))
                if isinstance(said, dict) and isinstance(said.get("error"), str):
                    message = _plain(said["error"])
                    if isinstance(said.get("code"), str) and said["code"].replace("_", "").isalnum():
                        code = said["code"][:60]
            except ValueError:
                pass
            raise LinkError(code, message, status)
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise LinkError("bad_reply", "the Remote sent a reply that is not JSON") from None
        if not isinstance(data, dict):
            raise LinkError("bad_reply", "the Remote sent a reply that is not a JSON object")
        return data


def _plain(text: str, limit: int = 300) -> str:
    """Peer text is data: strip control characters and clip it."""
    out = "".join(ch if ch.isprintable() else "?" for ch in text)
    return out if len(out) <= limit else out[: limit - 1] + "…"


async def _read_capped(resp, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.content.iter_chunked(65536):
        total += len(chunk)
        if total > limit:
            raise LinkError("reply_too_large", f"the Remote's reply is over {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)
