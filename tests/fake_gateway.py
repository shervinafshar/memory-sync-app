"""An in-memory stand-in for the gateway's Knowledge routes.

It follows what the real import code does, as read in
kiro_crew/knowledge/store_parts/bundle_transfer.py and bundle_ownership.py:
sources map by uri, items insert with INSERT OR IGNORE, only agent_item_state rows
are restored, and an import withholds a document the store already holds under the
same key. Every call is recorded so a test can check the order.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json

from memsync_core.gateway import GatewayError


class FakeGateway:
    def __init__(self) -> None:
        self.sources: dict[str, dict] = {}
        self.items: dict[str, dict] = {}
        self.entities: dict[str, dict] = {}
        self.relations: dict[str, dict] = {}
        self.mentions: list[dict] = []
        self.locations: dict[str, dict] = {}
        self.agent_state: dict[tuple, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.down = False
        self.status_override: dict[str, int] = {}
        self.fail_imports = 0
        self.skip_imports = 0
        self.last_import: dict | None = None

    # -- test helpers
    def add_agent_doc(self, slug: str, text: str, chunks: int = 2, hash_: str | None = None) -> None:
        sid = self._source("agent://", "Auto-added", "agent")
        ids = []
        for n in range(chunks):
            iid = f"{slug}-{hashlib.md5(text.encode()).hexdigest()[:6]}-i{n}"
            ids.append(iid)
            self.items[iid] = {"id": iid, "title": slug, "content": f"{text} part {n}", "item_type": "doc",
                               "source_id": sid, "chunk_index": n, "namespace": "default", "summary": None,
                               "tags": "[]", "embedding": base64.b64encode(b"x" * 16).decode(),
                               "embedding_sig": "sig", "status": "active", "created_at": "t", "updated_at": f"u{n}"}
            self.entities[f"{slug}-e{n}"] = {"id": f"{slug}-e{n}", "name": f"E{n}", "entity_type": "t",
                                             "description": None, "aliases": "[]", "created_at": "t", "updated_at": "t"}
            self.mentions.append({"item_id": iid, "entity_id": f"{slug}-e{n}", "context": None, "created_at": "t"})
            self.locations[f"{iid}-loc"] = {"id": f"{iid}-loc", "item_id": iid, "source_id": sid, "chunk_range": None,
                                            "section_title": None, "anchor": None, "created_at": "t"}
        self.agent_state[(sid, slug)] = {"source_id": sid, "slug": slug, "content_hash": hash_ or f"h-{slug}-{text}",
                                         "item_ids": json.dumps(ids), "updated_at": "t", "name": slug,
                                         "status": "active", "merged_into_source_id": None, "source_uri": None}

    def add_source_doc(self, uri: str, text: str, source_type: str = "local_file", chunks: int = 2) -> None:
        sid = self._source(uri, uri.rsplit("/", 1)[-1], source_type)
        for n in range(chunks):
            iid = f"{hashlib.md5(uri.encode()).hexdigest()[:6]}-{hashlib.md5(text.encode()).hexdigest()[:6]}-{n}"
            self.items[iid] = {"id": iid, "title": uri, "content": f"{text} part {n}", "item_type": "doc",
                               "source_id": sid, "chunk_index": n, "namespace": "default", "summary": None,
                               "tags": "[]", "embedding": None, "embedding_sig": None, "status": "active",
                               "created_at": "t", "updated_at": "t"}

    def add_artifact_doc(self) -> None:
        sid = self._source("artifact://", "Artifacts", "artifact")
        self.items["art-1"] = {"id": "art-1", "title": "art", "content": "artifact text", "item_type": "doc",
                               "source_id": sid, "chunk_index": 0, "namespace": "default", "summary": None,
                               "tags": "[]", "embedding": None, "embedding_sig": None, "status": "active",
                               "created_at": "t", "updated_at": "t"}

    def _source(self, uri: str, name: str, source_type: str) -> str:
        for sid, src in self.sources.items():
            if src["uri"] == uri:
                return sid
        sid = f"src-{len(self.sources)}-{abs(hash(uri)) % 10**5}"
        self.sources[sid] = {"id": sid, "name": name, "source_type": source_type, "uri": uri, "properties": "{}",
                             "sync_status": "synced", "created_at": "t", "updated_at": "t"}
        return sid

    # -- the helper protocol
    def call(self, requests: list[dict]) -> list[dict]:
        if self.down:
            raise GatewayError("the gateway is not running")
        return [self._one(r["method"], r["path"], r.get("body")) for r in requests]

    def one(self, method: str, path: str, body=None) -> dict:
        return self.call([{"method": method, "path": path, "body": body}])[0]

    def _one(self, method: str, path: str, body) -> dict:
        self.calls.append((method, path))
        if path in self.status_override:
            return {"status": self.status_override[path], "body": {}}
        if method == "GET" and path == "/api/knowledge/stats":
            return {"status": 200, "body": {"items": len(self.items)}}
        if method == "GET" and path == "/api/knowledge/export":
            return {"status": 200, "body": self._export()}
        if method == "POST" and path == "/api/knowledge/import":
            if self.fail_imports:  # the next N imports fail and write nothing
                self.fail_imports -= 1
                return {"status": 500, "body": {"error": "the import failed"}}
            if self.skip_imports:  # the next N imports answer 200 and write nothing
                self.skip_imports -= 1
                return {"status": 200, "body": {}}
            return {"status": 200, "body": self._import(copy.deepcopy(body))}
        if method == "DELETE" and path.startswith("/api/knowledge/items/"):
            self.items.pop(path.rsplit("/", 1)[1], None)
            return {"status": 200, "body": {"ok": True}}
        if method == "DELETE" and path.startswith("/api/knowledge/sources/"):
            sid = path.rsplit("/", 1)[1]
            self.sources.pop(sid, None)
            self.items = {k: v for k, v in self.items.items() if v["source_id"] != sid}
            return {"status": 200, "body": {"ok": True}}
        return {"status": 404, "body": {"error": "not found"}}

    def _export(self) -> dict:
        return copy.deepcopy({
            "items": list(self.items.values()), "entities": list(self.entities.values()),
            "relations": list(self.relations.values()), "sources": list(self.sources.values()),
            "source_locations": list(self.locations.values()), "mentions": self.mentions,
            "folder_file_state": [], "artifact_item_state": [], "agent_item_state": list(self.agent_state.values()),
        })

    def _import(self, bundle: dict) -> dict:
        self.last_import = bundle
        id_map = {}
        for src in bundle.get("sources", []):
            local = next((sid for sid, s in self.sources.items() if s["uri"] == src["uri"]), None)
            if local is None:
                local = src["id"] if src["id"] not in self.sources else f"{src['id']}-local"
                row = dict(src)
                row["id"] = local
                self.sources[local] = row
            id_map[src["id"]] = local
        # a document the store already holds under the same key is withheld
        held = {(id_map[r["source_id"]], r["slug"]) for r in bundle.get("agent_item_state", [])
                if (id_map[r["source_id"]], r["slug"]) in self.agent_state
                and any(i in self.items for i in json.loads(self.agent_state[(id_map[r["source_id"]], r["slug"])]["item_ids"]))}
        withheld_items = set()
        for key in held:
            for row in bundle["agent_item_state"]:
                if (id_map[row["source_id"]], row["slug"]) == key:
                    withheld_items.update(json.loads(row["item_ids"]))
        imported = 0
        for item in bundle.get("items", []):
            if item["id"] in withheld_items or item["id"] in self.items:
                continue
            item = dict(item)
            item["source_id"] = id_map[item["source_id"]]
            self.items[item["id"]] = item
            imported += 1
        for ent in bundle.get("entities", []):
            self.entities.setdefault(ent["id"], ent)
        for rel in bundle.get("relations", []):
            self.relations.setdefault(rel["id"], rel)
        for m in bundle.get("mentions", []):
            if m["item_id"] in self.items and m not in self.mentions:
                self.mentions.append(m)
        for loc in bundle.get("source_locations", []):
            if loc["item_id"] in self.items:
                loc = dict(loc)
                loc["source_id"] = id_map[loc["source_id"]]
                self.locations.setdefault(loc["id"], loc)
        for row in bundle.get("agent_item_state", []):
            key = (id_map[row["source_id"]], row["slug"])
            if key in held:
                continue
            row = dict(row)
            row["source_id"] = key[0]
            self.agent_state[key] = row
        out = {"items_imported": imported}
        if held:
            out["withheld"] = [{"key": k[1], "reason": "held"} for k in sorted(held)]
        return out
