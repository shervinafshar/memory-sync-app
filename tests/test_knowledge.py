import tempfile
import unittest
from pathlib import Path

from memsync_core import engine
from memsync_core.adapters.knowledge import KnowledgeAdapter, group_documents
from memsync_core.gateway import GatewayError
from memsync_core.conflicts import ConflictStore
from memsync_core.endpoint import LocalEndpoint
from memsync_core.state import State
from tests.fake_gateway import FakeGateway
from tests.helpers import FakeInstance


_DIRS = []


def tearDownModule():
    for d in _DIRS:
        d.cleanup()


def adapter_for(gateway, with_db=True):
    holder = tempfile.TemporaryDirectory(prefix="msync-kb-")
    _DIRS.append(holder)
    d = Path(holder.name)
    db = d / "knowledge.db"
    if with_db:
        db.write_text("x")
    answers = []
    ad = KnowledgeAdapter(gateway, db, ask=lambda prompt: answers.pop(0) if answers else "", say=lambda *a: None)
    ad.answers = answers
    return ad


class SnapshotTest(unittest.TestCase):
    def test_documents_are_grouped_and_artifacts_skipped(self):
        gw = FakeGateway()
        gw.add_agent_doc("notes-a", "alpha text")
        gw.add_source_doc("/home/x/findings.md", "research text")
        gw.add_artifact_doc()
        snap = adapter_for(gw).snapshot({"kb"})
        self.assertEqual(set(snap), {"kb:agent/notes-a", "kb:uri//home/x/findings.md"})
        agent = snap["kb:agent/notes-a"]
        self.assertEqual(agent["hash"], "h-notes-a-alpha text")
        self.assertEqual(len(agent["value"]["items"]), 2)
        self.assertEqual(len(agent["value"]["entities"]), 2)
        self.assertEqual(len(agent["value"]["mentions"]), 2)
        for doc in snap.values():
            for item in doc["value"]["items"]:
                self.assertNotIn("embedding", item)
                self.assertNotIn("embedding_sig", item)

    def test_nothing_without_kb_type(self):
        gw = FakeGateway()
        gw.add_agent_doc("a", "t")
        self.assertEqual(adapter_for(gw).snapshot({"facts"}), {})

    def test_same_hash_on_both_sides_after_import(self):
        a, b = FakeGateway(), FakeGateway()
        a.add_source_doc("/x/y.md", "same text")
        value = adapter_for(a).snapshot({"kb"})["kb:uri//x/y.md"]
        res = adapter_for(b).apply({"kb:uri//x/y.md": {"value": value["value"]}})
        self.assertEqual(res, {"kb:uri//x/y.md": "ok"})
        again = adapter_for(b).snapshot({"kb"})["kb:uri//x/y.md"]
        self.assertEqual(again["hash"], value["hash"])


class ApplyTest(unittest.TestCase):
    def test_add_agent_document(self):
        a, b = FakeGateway(), FakeGateway()
        a.add_agent_doc("doc1", "first text")
        snap = adapter_for(a).snapshot({"kb"})
        res = adapter_for(b).apply({i: {"value": d["value"]} for i, d in snap.items()})
        self.assertEqual(res, {"kb:agent/doc1": "ok"})
        self.assertEqual(len(b.items), 2)
        self.assertEqual(len(b.entities), 2)
        for item in b.last_import["items"]:
            self.assertNotIn("embedding", item)

    def test_update_deletes_old_chunks_before_importing(self):
        a, b = FakeGateway(), FakeGateway()
        a.add_agent_doc("doc1", "old text")
        snap = adapter_for(a).snapshot({"kb"})
        adapter_for(b).apply({i: {"value": d["value"]} for i, d in snap.items()})
        # the sender changes the document
        a2 = FakeGateway()
        a2.add_agent_doc("doc1", "new text")
        new = adapter_for(a2).snapshot({"kb"})
        b.calls.clear()
        res = adapter_for(b).apply({i: {"value": d["value"]} for i, d in new.items()})
        self.assertEqual(res, {"kb:agent/doc1": "ok"})
        order = [c for c in b.calls if c[0] in ("DELETE", "POST")]
        self.assertTrue(order[0][0] == "DELETE" and order[-1] == ("POST", "/api/knowledge/import"), order)
        texts = " ".join(i["content"] for i in b.items.values())
        self.assertIn("new text", texts)
        self.assertNotIn("old text", texts)

    def test_withheld_when_old_chunks_could_not_be_removed(self):
        a, b = FakeGateway(), FakeGateway()
        a.add_agent_doc("doc1", "old text")
        adapter_for(b).apply({i: {"value": d["value"]} for i, d in adapter_for(a).snapshot({"kb"}).items()})
        a2 = FakeGateway()
        a2.add_agent_doc("doc1", "new text")
        # the delete route does nothing here, so the store still holds the document
        original = b._one

        def no_delete(method, path, body):
            if method == "DELETE":
                return {"status": 200, "body": {}}
            return original(method, path, body)

        b._one = no_delete
        res = adapter_for(b).apply({i: {"value": d["value"]} for i, d in adapter_for(a2).snapshot({"kb"}).items()})
        self.assertTrue(res["kb:agent/doc1"].startswith("refused"))
        self.assertIn("withheld", res["kb:agent/doc1"])

    def test_bad_values_are_refused(self):
        ad = adapter_for(FakeGateway())
        res = ad.apply({
            "kb:agent/x": {"value": {"items": []}},
            "kb:uri/a": {"value": {"kind": "source", "items": [{"id": "1", "title": "t", "content": "c", "source_id": "s"}],
                                   "source": {"id": "s", "uri": "artifact://"}}},
            "kb:uri/other": {"value": {"kind": "source", "items": [{"id": "1", "title": "t", "content": "c", "source_id": "s"}],
                                       "source": {"id": "s", "uri": "/real/uri"}}},
        })
        self.assertTrue(all(v.startswith("refused") for v in res.values()), res)

    def test_import_error_status_is_reported(self):
        a, b = FakeGateway(), FakeGateway()
        a.add_source_doc("/u.md", "text")
        snap = adapter_for(a).snapshot({"kb"})
        b.status_override["/api/knowledge/import"] = 400
        res = adapter_for(b).apply({i: {"value": d["value"]} for i, d in snap.items()})
        self.assertTrue(res["kb:uri//u.md"].startswith("refused"))


class ArchiveTest(unittest.TestCase):
    def test_replaced_and_forgotten_documents_are_kept_as_private_files(self):
        import json
        import stat

        a, b = FakeGateway(), FakeGateway()
        a.add_agent_doc("doc1", "old text")
        ad = adapter_for(b)
        holder = tempfile.TemporaryDirectory(prefix="msync-arch-")
        self.addCleanup(holder.cleanup)
        ad.archive_dir = Path(holder.name) / "kb-replaced"
        ad.apply({i: {"value": d["value"]} for i, d in adapter_for(a).snapshot({"kb"}).items()})
        self.assertFalse(ad.archive_dir.exists())  # a first add replaces nothing
        a2 = FakeGateway()
        a2.add_agent_doc("doc1", "new text")
        ad.apply({i: {"value": d["value"]} for i, d in adapter_for(a2).snapshot({"kb"}).items()})
        files = list(ad.archive_dir.glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(stat.S_IMODE(files[0].stat().st_mode), 0o600)
        saved = json.loads(files[0].read_text())
        self.assertEqual(saved["ident"], "kb:agent/doc1")
        self.assertIn("old text", saved["value"]["items"][0]["content"])
        ad.answers.append("DELETE")
        self.assertTrue(ad.forget("agent/doc1"))
        self.assertEqual(len(list(ad.archive_dir.glob("*.json"))), 2)


class FailedUpdateTest(unittest.TestCase):
    """An update deletes the old chunks first; a failed import must not lose the document."""

    def setUp(self):
        a, self.b = FakeGateway(), FakeGateway()
        a.add_agent_doc("doc1", "old text")
        self.ad = adapter_for(self.b)
        holder = tempfile.TemporaryDirectory(prefix="msync-arch-")
        self.addCleanup(holder.cleanup)
        self.ad.archive_dir = Path(holder.name) / "kb-replaced"
        self.ad.apply({i: {"value": d["value"]} for i, d in adapter_for(a).snapshot({"kb"}).items()})
        a2 = FakeGateway()
        a2.add_agent_doc("doc1", "new text")
        self.new = {i: {"value": d["value"]} for i, d in adapter_for(a2).snapshot({"kb"}).items()}

    def texts(self):
        return " ".join(i["content"] for i in self.b.items.values())

    def test_a_failed_import_puts_the_old_version_back(self):
        self.b.fail_imports = 1
        res = self.ad.apply(self.new)
        self.assertEqual(res["kb:agent/doc1"], "refused: the import failed; the old version was put back")
        self.assertIn("old text", self.texts())
        self.assertNotIn("new text", self.texts())

    def test_when_putting_back_fails_too_the_message_names_the_saved_file(self):
        self.b.fail_imports = 2
        res = self.ad.apply(self.new)
        saved = list(self.ad.archive_dir.glob("*.json"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(res["kb:agent/doc1"], "refused: the import failed; the old version was removed and "
                                               f"is saved as kb-replaced/{saved[0].name}")
        self.assertNotIn("/home/", res["kb:agent/doc1"])

    def test_an_import_that_answers_200_but_skips_it_puts_the_old_version_back(self):
        self.b.skip_imports = 1
        res = self.ad.apply(self.new)
        self.assertEqual(res["kb:agent/doc1"], "refused: the document did not arrive (Kiro Crew's import "
                                               "skipped it); the old version was put back")
        self.assertIn("old text", self.texts())

    def test_a_failed_check_after_putting_back_names_the_saved_file(self):
        self.b.fail_imports = 1
        real, calls = self.ad._export, []

        def export():
            calls.append(1)
            if len(calls) > 1:  # the check after the put-back fails
                raise GatewayError("the export failed")
            return real()

        self.ad._export = export
        res = self.ad.apply(self.new)
        saved = list(self.ad.archive_dir.glob("*.json"))
        self.assertEqual(res["kb:agent/doc1"], "refused: the import failed; the old version was removed and "
                                               f"is saved as kb-replaced/{saved[0].name}")


class AvailabilityTest(unittest.TestCase):
    def test_no_database(self):
        ok, why = adapter_for(FakeGateway(), with_db=False).available()
        self.assertFalse(ok)
        self.assertIn("no Knowledge Library", why)

    def test_gateway_down(self):
        gw = FakeGateway()
        gw.down = True
        ok, why = adapter_for(gw).available()
        self.assertFalse(ok)
        self.assertIn("not available", why)

    def test_routes_missing(self):
        gw = FakeGateway()
        gw.status_override["/api/knowledge/stats"] = 404
        ok, why = adapter_for(gw).available()
        self.assertFalse(ok)
        self.assertIn("no Knowledge routes", why)

    def test_a_store_error_gives_a_plain_reason(self):
        from memsync_core.gateway import GatewayError

        gw = FakeGateway()

        def refuse(requests):
            raise GatewayError("the Knowledge store refused GET /api/knowledge/stats: RuntimeError")

        gw.call = refuse
        ok, why = adapter_for(gw).available()
        self.assertFalse(ok)
        self.assertIn("not available", why)

    def test_ok(self):
        self.assertEqual(adapter_for(FakeGateway()).available(), (True, None))


class ForgetTest(unittest.TestCase):
    def test_needs_typed_delete(self):
        gw = FakeGateway()
        gw.add_source_doc("/gone.md", "text")
        ad = adapter_for(gw)
        ad.answers.append("no")
        self.assertFalse(ad.forget("uri//gone.md"))
        self.assertTrue(gw.items)
        ad.answers.append("DELETE")
        self.assertTrue(ad.forget("uri//gone.md"))
        self.assertFalse(gw.items)

    def test_unknown_document(self):
        self.assertFalse(adapter_for(FakeGateway()).forget("agent/nope"))


class KnowledgeSyncTest(unittest.TestCase):
    def setUp(self):
        self.a = FakeInstance("a" * 32)
        self.b = FakeInstance("b" * 32)
        self.addCleanup(self.a.cleanup)
        self.addCleanup(self.b.cleanup)
        self.ga, self.gb = FakeGateway(), FakeGateway()
        self.sa = State(self.a.tool_home / self.a.gid)
        self.sb = State(self.b.tool_home / self.b.gid)
        self.ea = LocalEndpoint(self.a.gid, self.a.home, self.sa, self.a.kirocrew, knowledge=adapter_for(self.ga))
        self.eb = LocalEndpoint(self.b.gid, self.b.home, self.sb, self.b.kirocrew, knowledge=adapter_for(self.gb))

    def sync(self, **kw):
        return engine.sync(self.ea, self.eb, self.sa, ConflictStore(self.sa), self.a.gid,
                           engine.Options(peer_name="srv", **kw))

    def test_documents_move_both_ways(self):
        self.ga.add_agent_doc("from-a", "a text")
        self.gb.add_source_doc("/b/doc.md", "b text")
        report = self.sync()
        self.assertEqual(report.counts["kb"]["pushed_new"], 1)
        self.assertEqual(report.counts["kb"]["pulled_new"], 1)
        self.assertTrue(self.sync().in_sync)
        self.assertEqual(len(self.gb.agent_state), 1)
        self.assertEqual(len([s for s in self.ga.sources.values() if s["uri"] == "/b/doc.md"]), 1)

    def test_changed_document_replaces_the_old_one_on_the_peer(self):
        self.ga.add_agent_doc("d", "v1")
        self.sync()
        self.ga.items.clear()
        self.ga.agent_state.clear()
        self.ga.mentions.clear()
        self.ga.add_agent_doc("d", "v2")
        report = self.sync()
        self.assertEqual(report.counts["kb"]["pushed_updated"], 1)
        self.assertIn("v2", " ".join(i["content"] for i in self.gb.items.values()))
        self.assertNotIn("v1", " ".join(i["content"] for i in self.gb.items.values()))

    def test_more_than_20_new_documents_needs_yes(self):
        for n in range(21):
            self.ga.add_agent_doc(f"doc{n}", f"text {n}")
        report = self.sync(types={"kb"})
        self.assertIn("21 knowledge documents", report.aborted)
        self.assertEqual(len(self.gb.agent_state), 0)
        report = self.sync(types={"kb"}, yes=True)
        self.assertIsNone(report.aborted)
        self.assertEqual(len(self.gb.agent_state), 21)

    def test_unavailable_knowledge_is_skipped_and_the_rest_syncs(self):
        self.gb.down = True
        self.ga.add_agent_doc("x", "t")
        self.a.add_fact("pref.a", "v")
        report = self.sync()
        self.assertIn("kb", report.skipped_types)
        self.assertIn("not available", report.skipped_types["kb"])
        self.assertEqual(self.b.facts()["pref.a"], "v")

    def test_a_document_missing_on_one_side_is_never_deleted(self):
        self.ga.add_agent_doc("keep", "t")
        self.sync()
        self.gb.items.clear()
        self.gb.agent_state.clear()
        report = self.sync()
        self.assertEqual(report.counts["kb"]["pushed_new"], 1)
        self.assertTrue(self.ga.items)


if __name__ == "__main__":
    unittest.main()
