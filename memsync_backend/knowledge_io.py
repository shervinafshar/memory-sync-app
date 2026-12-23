"""Knowledge Library access from inside the gateway (spike S3).

``KnowledgeAdapter`` speaks the gateway's ``.knowledge`` route shapes through a client
with ``one(method, path, body)`` and ``call(requests)``. Inside the gateway the plugin has
no credential for those routes, so this module answers the same five requests by calling
the Knowledge store the route handlers call.

Internal names used (checked by ``tests/test_kiro_link_contract.py``):
``state.knowledge_store`` with ``export_all(namespace=None)``, ``import_bundle(bundle)``
inside ``ingestion_in_flight()``, ``get_item(id)``, ``delete_item(id)`` and
``delete_source_cascade(source_id)``.

Every method is blocking. It is called from the engine's worker thread, never the loop.
"""

from __future__ import annotations

import re
from pathlib import Path

from memsync_core.adapters.knowledge import KnowledgeAdapter
from memsync_core.gateway import GatewayError

_ITEM = re.compile(r"^/api/knowledge/items/([A-Za-z0-9._:-]{1,200})$")
_SOURCE = re.compile(r"^/api/knowledge/sources/([A-Za-z0-9._:-]{1,200})$")


class InProcessKnowledge:
    """Answers the adapter's requests with the gateway's own Knowledge store."""

    def __init__(self, store) -> None:
        self.store = store

    def one(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            return self._one(method, path, body)
        except GatewayError:
            raise
        except Exception as exc:  # the store's own error; its text stays in the gateway log
            raise GatewayError(f"the Knowledge store refused {method} {path}: {type(exc).__name__}") from None

    def call(self, requests: list[dict]) -> list[dict]:
        return [self.one(r["method"], r["path"], r.get("body")) for r in requests]

    def _one(self, method: str, path: str, body: dict | None) -> dict:
        if self.store is None:
            return {"status": 404, "body": {"error": "no Knowledge Library"}}
        if method == "GET" and path == "/api/knowledge/stats":
            return {"status": 200, "body": {}}
        if method == "GET" and path == "/api/knowledge/export":
            return {"status": 200, "body": self.store.export_all(namespace=None)}
        if method == "POST" and path == "/api/knowledge/import":
            if not isinstance(body, dict):
                return {"status": 400, "body": {"error": "bundle must be an object"}}
            with self.store.ingestion_in_flight():
                result = self.store.import_bundle(body)
            return {"status": 200, "body": result if isinstance(result, dict) else {}}
        if method == "DELETE":
            m = _ITEM.match(path)
            if m:
                if self.store.get_item(m.group(1)) is None:
                    return {"status": 404, "body": {"error": "not found"}}
                self.store.delete_item(m.group(1))
                return {"status": 200, "body": {"ok": True}}
            m = _SOURCE.match(path)
            if m:
                self.store.delete_source_cascade(m.group(1))
                return {"status": 200, "body": {"ok": True}}
        return {"status": 404, "body": {"error": "no such Knowledge request"}}


def make_adapter(store, db_path: Path, archive_dir: Path) -> KnowledgeAdapter:
    """The Knowledge adapter on the in-process store.

    A delete reaches this adapter only after the owner confirmed it on the hub page, so
    its own typed confirmation answers yes, and it prints nothing.
    """
    return KnowledgeAdapter(
        InProcessKnowledge(store), db_path, ask=lambda _prompt: "DELETE", say=lambda *_a: None,
        archive_dir=archive_dir,
    )
