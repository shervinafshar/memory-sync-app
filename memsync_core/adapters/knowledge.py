"""Knowledge Library documents, in the shape of the gateway's `.knowledge` bundles.

The unit is a document. The adapter speaks five requests (stats, export, import, and
the two deletes); ``memsync_backend.knowledge_io`` answers them with the gateway's own
Knowledge store. A changed document is deleted before the new one is imported. This
module never opens knowledge.db. Embeddings never travel: each machine builds its own.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from memsync_core import identity
from memsync_core.gateway import GatewayError
from memsync_core.state import atomic_write_json

_ARCHIVE_NAME = re.compile(r"\d{8}T\d{6}-[0-9a-f]{16}\.json")
AGENT_URI = "agent://"
ARTIFACT_PREFIX = "artifact://"
DROP_ITEM_KEYS = ("embedding", "embedding_sig", "embedded_at")
MAX_ITEMS_PER_DOC = 5000
STATE_TABLES = ("agent_item_state",)  # the only state rows Kiro Crew's import restores


def _json_list(text) -> list:
    if isinstance(text, list):
        return text
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _item_digest(items: list[dict]) -> str:
    parts = []
    for item in sorted(items, key=lambda i: (i.get("chunk_index") or 0, str(i.get("id")))):
        # The text only. Kiro Crew's import does not carry an item's own content_hash
        # column, so the receiving instance would otherwise compute a different digest.
        h = hashlib.sha256(str(item.get("content", "")).encode("utf-8")).hexdigest()
        parts.append((item.get("chunk_index") or 0, h))
    return identity.digest(parts)


def _clean_item(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in DROP_ITEM_KEYS}


def group_documents(bundle: dict) -> dict[str, dict]:
    """Split an export bundle into documents keyed by identifier."""
    sources = {s["id"]: s for s in bundle.get("sources", []) if isinstance(s, dict) and "id" in s}
    items = {i["id"]: i for i in bundle.get("items", []) if isinstance(i, dict) and "id" in i}
    by_source: dict[str, list[str]] = {}
    for item_id, item in items.items():
        by_source.setdefault(item.get("source_id"), []).append(item_id)
    mentions = bundle.get("mentions", [])
    relations = bundle.get("relations", [])
    locations = bundle.get("source_locations", [])
    entities = {e["id"]: e for e in bundle.get("entities", []) if isinstance(e, dict) and "id" in e}
    agent_rows = {}
    for row in bundle.get("agent_item_state", []):
        agent_rows.setdefault(row.get("source_id"), []).append(row)

    docs: dict[str, dict] = {}

    def make(ident: str, kind: str, name: str, source: dict, item_ids: list[str], hash_: str | None,
             whole_source: bool, state: list[dict]) -> None:
        chosen = [items[i] for i in item_ids if i in items]
        if not chosen:
            return
        ids = {i["id"] for i in chosen}
        doc_mentions = [m for m in mentions if m.get("item_id") in ids]
        doc_relations = [r for r in relations if r.get("source_item_id") in ids]
        entity_ids = {m.get("entity_id") for m in doc_mentions}
        for rel in doc_relations:
            entity_ids.update((rel.get("source_id"), rel.get("target_id")))
        updated = max((str(i.get("updated_at") or "") for i in chosen), default="")
        docs[ident] = {
            "hash": hash_ or _item_digest(chosen),
            "at": updated,
            "value": {
                "kind": kind,
                "name": name,
                "whole_source": whole_source,
                "source": dict(source),
                "items": [_clean_item(i) for i in chosen],
                "entities": [entities[e] for e in sorted(x for x in entity_ids if x in entities)],
                "relations": doc_relations,
                "mentions": doc_mentions,
                "source_locations": [loc for loc in locations if loc.get("item_id") in ids],
                "state": state,
            },
        }

    for sid, source in sources.items():
        uri = str(source.get("uri") or "")
        if uri.startswith(ARTIFACT_PREFIX):
            continue  # each instance builds this one from its own artifacts
        if uri == AGENT_URI or source.get("source_type") == "agent":
            for row in agent_rows.get(sid, []):
                slug = str(row.get("slug"))
                make(f"kb:agent/{slug}", "agent", str(row.get("name") or slug), source,
                     [i for i in _json_list(row.get("item_ids")) if isinstance(i, str)],
                     row.get("content_hash"), False, [row])
            continue
        # An upload, web page, research file or synced folder is ONE document here. Kiro
        # Crew's import does not restore per-file folder state (the folder scan would
        # delete the arriving files), so the receiving instance cannot tell the files of
        # a folder apart. The whole source is the only unit both sides can see alike.
        ids = by_source.get(sid, [])
        if ids:
            try:
                props = json.loads(source.get("properties") or "{}")
            except ValueError:
                props = {}
            make(f"kb:uri/{uri}", "source", str(source.get("name") or uri), source, ids,
                 props.get("content_hash"), True, [])
    return docs


class KnowledgeAdapter:
    types = ("kb",)

    def __init__(self, gateway, db_path: Path, ask=input, say=print,
                 archive_dir: Path | None = None) -> None:
        self.gateway = gateway
        self.db_path = db_path
        self.archive_dir = archive_dir
        self.ask = ask
        self.say = say
        self._avail: tuple[float, tuple[bool, str | None]] | None = None

    # -- availability
    def available(self) -> tuple[bool, str | None]:
        now = time.time()
        if self._avail and now - self._avail[0] < 30:
            return self._avail[1]
        result: tuple[bool, str | None]
        if not self.db_path.exists():
            result = (False, "this instance has no Knowledge Library")
        else:
            try:
                resp = self.gateway.one("GET", "/api/knowledge/stats")
                if resp["status"] == 200:
                    result = (True, None)
                elif resp["status"] == 404:
                    result = (False, "this Kiro Crew has no Knowledge routes")
                else:
                    result = (False, f"the gateway answered {resp['status']} for the Knowledge Library")
            except GatewayError as exc:
                result = (False, f"the Knowledge Library is not available: {exc}")
        self._avail = (now, result)
        return result

    def _export(self) -> dict:
        resp = self.gateway.one("GET", "/api/knowledge/export")
        if resp["status"] != 200 or not isinstance(resp["body"], dict):
            raise GatewayError(f"the Knowledge export answered {resp['status']}")
        return resp["body"]

    # -- read
    def snapshot(self, types: set[str], stores=None) -> dict[str, dict]:
        if "kb" not in types:
            return {}
        return group_documents(self._export())

    # -- write
    def apply(self, changes: dict[str, dict]) -> dict[str, str]:
        results: dict[str, str] = {}
        valid: dict[str, dict] = {}
        for ident, change in changes.items():
            problem = self._check(ident, change.get("value"))
            if problem:
                results[ident] = f"refused: {problem}"
            else:
                valid[ident] = change["value"]
        if not valid:
            return results
        before = group_documents(self._export())
        stale_ids: list[str] = []
        replaced: dict[str, tuple[dict, str | None]] = {}  # ident -> (old document, saved file name)
        for ident, value in valid.items():
            old = before.get(ident)
            if old is not None and old["hash"] != _doc_hash(value):
                saved = self._archive(ident, old)  # `kirocrew memory backup` does not cover knowledge.db
                replaced[ident] = (old, saved)
                stale_ids += [i["id"] for i in old["value"]["items"]]
        if stale_ids:
            reqs = [{"method": "DELETE", "path": f"/api/knowledge/items/{i}", "body": None} for i in stale_ids]
            for resp in self.gateway.call(reqs):
                if resp["status"] not in (200, 204, 404):
                    raise GatewayError(f"deleting an old chunk answered {resp['status']}")
        bundle = _merge_bundle(valid.values())
        try:
            resp = self.gateway.one("POST", "/api/knowledge/import", bundle)
        except GatewayError as exc:
            if not replaced:
                raise
            resp = {"status": 0, "body": {"error": str(exc)}}
        summary = resp["body"] if isinstance(resp["body"], dict) else {}
        if resp["status"] != 200:
            why = summary.get("error") or f"the import answered {resp['status']}"
            notes = self._put_back(replaced)
            for ident in valid:
                results[ident] = f"refused: {why}{notes.get(ident, '')}"
            return results
        try:
            after = group_documents(self._export())
        except GatewayError:
            after = None  # cannot check: treat every document as not arrived
        withheld = summary.get("withheld") or []
        missed: dict[str, str] = {}
        for ident, value in valid.items():
            got = after.get(ident) if after is not None else None
            if got is not None and got["hash"] == _doc_hash(value):
                results[ident] = "ok"
            elif withheld:
                missed[ident] = "refused: Kiro Crew withheld it because it already holds a document under that key"
            else:
                missed[ident] = "refused: the document did not arrive (Kiro Crew's import skipped it)"
        # An import can answer 200 and still skip a document whose old chunks are already gone.
        notes = self._put_back({i: replaced[i] for i in missed if i in replaced})
        for ident, text in missed.items():
            results[ident] = text + notes.get(ident, "")
        return results

    def _archive(self, ident: str, doc: dict) -> str | None:
        """Keep the version about to be replaced or deleted, as a private file. Returns its name."""
        if self.archive_dir is None:
            return None
        name = hashlib.sha256(f"{ident}|{doc['hash']}".encode()).hexdigest()[:16]
        path = self.archive_dir / f"{time.strftime('%Y%m%dT%H%M%S')}-{name}.json"
        atomic_write_json(path, {"ident": ident, "hash": doc["hash"], "value": doc["value"]})
        return f"{self.archive_dir.name}/{path.name}"

    # -- recovery of saved documents
    def list_archives(self) -> list[dict]:
        """The documents saved in kb-replaced/, newest first: name, ident, title, chunks, saved time."""
        if self.archive_dir is None or not self.archive_dir.is_dir():
            return []
        out = []
        for path in self.archive_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                value = data["value"]
                out.append({"name": path.name, "ident": data["ident"], "title": str(value.get("name") or ""),
                            "chunks": len(value["items"]), "saved": path.stat().st_mtime})
            except (OSError, ValueError, KeyError, TypeError):
                continue
        out.sort(key=lambda r: (r["saved"], r["name"]), reverse=True)
        return out

    def restore_archive(self, name: str) -> dict:
        """Import a saved document again. Returns {"ok": bool, "message": str}.

        The saved file is removed only once the document is confirmed in the library. When
        the library already holds a different version under the same identifier, nothing is
        imported: Kiro Crew would withhold it, and the newer version must not be overwritten.
        """
        if self.archive_dir is None or not _ARCHIVE_NAME.fullmatch(name or ""):
            return {"ok": False, "message": "no such saved document"}
        path = self.archive_dir / name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            ident, value = data["ident"], data["value"]
        except (OSError, ValueError, KeyError, TypeError):
            return {"ok": False, "message": "no such saved document"}
        problem = self._check(ident, value)
        if problem:
            return {"ok": False, "message": f"the saved file is not usable: {problem}"}
        want = _doc_hash(value)
        try:
            present = group_documents(self._export()).get(ident)
            if present is not None and present["hash"] == want:
                path.unlink(missing_ok=True)
                return {"ok": True, "message": "the document is already in the Knowledge Library"}
            if present is not None:
                return {"ok": False, "message": "the Knowledge Library holds a different version under this key; "
                                                "delete that one first, then restore"}
            resp = self.gateway.one("POST", "/api/knowledge/import", _merge_bundle([value]))
            if resp["status"] != 200:
                return {"ok": False, "message": f"the import answered {resp['status']}; the saved file is kept"}
            after = group_documents(self._export()).get(ident)
        except GatewayError as exc:
            return {"ok": False, "message": f"the import failed ({exc}); the saved file is kept"}
        if after is None or after["hash"] != want:
            return {"ok": False, "message": "the document did not arrive; the saved file is kept"}
        path.unlink(missing_ok=True)
        return {"ok": True, "message": "the document was restored"}

    def _put_back(self, replaced: dict[str, tuple[dict, str | None]]) -> dict[str, str]:
        """After a failed import, import the old versions whose chunks were already deleted.

        Returns a note per document: put back, or where its saved copy is.
        """
        if not replaced:
            return {}
        try:
            resp = self.gateway.one("POST", "/api/knowledge/import", _merge_bundle(old["value"] for old, _ in replaced.values()))
            back = resp["status"] == 200
        except GatewayError:
            back = False
        back_ok: set[str] = set()
        if back:
            try:
                after = group_documents(self._export())
            except GatewayError:
                after = {}  # cannot confirm the put-back: report the saved files instead
            back_ok = {i for i, (old, _) in replaced.items() if (after.get(i) or {}).get("hash") == old["hash"]}
        notes = {}
        for ident, (_old, saved) in replaced.items():
            if ident in back_ok:
                notes[ident] = "; the old version was put back"
            else:
                where = f" is saved as {saved}" if saved else " could not be saved"
                notes[ident] = f"; the old version was removed and{where}"
        return notes

    @staticmethod
    def _check(ident: str, value) -> str | None:
        if not isinstance(value, dict) or not isinstance(value.get("items"), list) or not value["items"]:
            return "not a knowledge document"
        if len(value["items"]) > MAX_ITEMS_PER_DOC:
            return "document has too many chunks"
        source = value.get("source")
        if not isinstance(source, dict) or not isinstance(source.get("uri"), str) or not isinstance(source.get("id"), str):
            return "document has no source"
        if source["uri"].startswith(ARTIFACT_PREFIX):
            return "artifact-built documents are not synced"
        for item in value["items"]:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("id", "title", "content")):
                return "a chunk is malformed"
            if item.get("source_id") != source["id"]:
                return "a chunk names a different source"
        if value.get("kind") == "source" and ident != f"kb:uri/{source['uri']}":
            return "identifier does not match the document"
        if value.get("kind") == "agent" and not ident.startswith("kb:agent/"):
            return "identifier does not match the document"
        return None

    # -- forget
    def forget(self, rest: str) -> bool:
        ident = f"kb:{rest}"
        doc = group_documents(self._export()).get(ident)
        if doc is None:
            self.say(f"No such document: {ident}")
            return False
        self.say(f"Document {ident}: {doc['value']['name']} ({len(doc['value']['items'])} chunks)")
        if self.ask("Type DELETE to remove it from the Knowledge Library (this cannot be undone): ").strip() != "DELETE":
            self.say("Not confirmed; nothing was deleted.")
            return False
        self._archive(ident, doc)
        value = doc["value"]
        if value.get("whole_source"):
            resp = self.gateway.one("DELETE", f"/api/knowledge/sources/{value['source']['id']}")
            return resp["status"] in (200, 204)
        reqs = [{"method": "DELETE", "path": f"/api/knowledge/items/{i['id']}", "body": None} for i in value["items"]]
        return all(r["status"] in (200, 204, 404) for r in self.gateway.call(reqs))


def _doc_hash(value: dict) -> str:
    if value.get("kind") == "agent" and value.get("state"):
        h = value["state"][0].get("content_hash")
        if h:
            return h
    if value.get("whole_source"):
        try:
            props = json.loads(value["source"].get("properties") or "{}")
        except ValueError:
            props = {}
        if props.get("content_hash"):
            return props["content_hash"]
    return _item_digest(value["items"])


def _merge_bundle(values) -> dict:
    out = {"items": [], "entities": [], "relations": [], "sources": [], "source_locations": [],
           "mentions": [], "agent_item_state": []}
    seen: dict[str, set] = {k: set() for k in out}

    def add(table: str, row: dict, key) -> None:
        if key not in seen[table]:
            seen[table].add(key)
            out[table].append(row)

    for value in values:
        add("sources", value["source"], value["source"]["id"])
        for item in value["items"]:
            add("items", _clean_item(item), item["id"])
        for ent in value.get("entities", []):
            add("entities", ent, ent["id"])
        for rel in value.get("relations", []):
            add("relations", rel, rel["id"])
        for loc in value.get("source_locations", []):
            add("source_locations", loc, loc["id"])
        for m in value.get("mentions", []):
            add("mentions", m, (m.get("item_id"), m.get("entity_id")))
        for row in value.get("state", []):
            if value.get("kind") == "agent":
                add("agent_item_state", row, (row.get("source_id"), row.get("slug")))
    return out
