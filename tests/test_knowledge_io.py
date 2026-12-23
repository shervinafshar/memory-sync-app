import contextlib
import tempfile
import unittest
from pathlib import Path

from memsync_backend.knowledge_io import InProcessKnowledge, make_adapter
from memsync_core.adapters.knowledge import group_documents
from memsync_core.gateway import GatewayError
from tests.fake_gateway import FakeGateway


class FakeStore:
    """The Knowledge store's method names, backed by the route fake."""

    def __init__(self):
        self.fg = FakeGateway()
        self.calls = []
        self.in_flight = 0

    def export_all(self, namespace=None):
        self.calls.append("export_all")
        return self.fg.one("GET", "/api/knowledge/export")["body"]

    @contextlib.contextmanager
    def ingestion_in_flight(self):
        self.in_flight += 1
        try:
            yield
        finally:
            self.in_flight -= 1

    def import_bundle(self, bundle):
        assert self.in_flight == 1, "import must run inside ingestion_in_flight()"
        self.calls.append("import_bundle")
        return self.fg.one("POST", "/api/knowledge/import", bundle)["body"]

    def get_item(self, item_id):
        return self.fg.items.get(item_id)

    def delete_item(self, item_id):
        self.calls.append(f"delete_item:{item_id}")
        self.fg.one("DELETE", f"/api/knowledge/items/{item_id}")

    def delete_source_cascade(self, source_id):
        self.calls.append(f"delete_source:{source_id}")
        self.fg.one("DELETE", f"/api/knowledge/sources/{source_id}")


class ShimTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.k = InProcessKnowledge(self.store)

    def test_stats_export_and_unknown_paths(self):
        self.assertEqual(self.k.one("GET", "/api/knowledge/stats")["status"], 200)
        self.assertEqual(self.k.one("GET", "/api/knowledge/export")["status"], 200)
        self.assertEqual(self.k.one("GET", "/api/knowledge/sources")["status"], 404)
        self.assertEqual(self.k.one("DELETE", "/api/knowledge/items/../x")["status"], 404)

    def test_no_store_reads_as_no_library(self):
        self.assertEqual(InProcessKnowledge(None).one("GET", "/api/knowledge/stats")["status"], 404)

    def test_deleting_a_missing_item_is_404(self):
        self.assertEqual(self.k.one("DELETE", "/api/knowledge/items/nope")["status"], 404)

    def test_a_store_error_becomes_a_gateway_error_without_its_text(self):
        def boom(namespace=None):
            raise RuntimeError("/secret/path")

        self.store.export_all = boom
        with self.assertRaises(GatewayError) as cm:
            self.k.one("GET", "/api/knowledge/export")
        self.assertNotIn("secret", str(cm.exception))


class AdapterOnShimTest(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "knowledge.db"
        db.write_text("")
        self.adapter = make_adapter(self.store, db, tmp / "archive")

    def test_available_add_update_and_forget(self):
        self.assertEqual(self.adapter.available(), (True, None))
        self.store.fg.add_agent_doc("notes", "first")
        doc = group_documents(self.store.export_all())["kb:agent/notes"]
        other = FakeStore()
        tmp = Path(tempfile.mkdtemp())
        (tmp / "knowledge.db").write_text("")
        target = make_adapter(other, tmp / "knowledge.db", tmp / "archive")
        self.assertEqual(target.apply({"kb:agent/notes": {"value": doc["value"]}}), {"kb:agent/notes": "ok"})
        self.store.fg.agent_state.clear()
        self.store.fg.items.clear()
        self.store.fg.add_agent_doc("notes", "second")
        changed = group_documents(self.store.export_all())["kb:agent/notes"]
        self.assertEqual(target.apply({"kb:agent/notes": {"value": changed["value"]}}), {"kb:agent/notes": "ok"})
        deletes = [c for c in other.calls if c.startswith("delete_item")]
        self.assertTrue(deletes)
        self.assertLess(other.calls.index(deletes[0]), len(other.calls) - other.calls[::-1].index("import_bundle") - 1)
        self.assertTrue(target.forget("agent/notes"))
        self.assertNotIn("kb:agent/notes", group_documents(other.export_all()))


if __name__ == "__main__":
    unittest.main()
