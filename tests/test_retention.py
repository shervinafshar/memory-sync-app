import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from memsync_core import retention
from memsync_core.adapters.knowledge import KnowledgeAdapter
from memsync_core.state import State
from tests.fake_gateway import FakeGateway


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


class PruneTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.TemporaryDirectory(prefix="msync-ret-")
        self.addCleanup(h.cleanup)
        self.state = State(Path(h.name) / "state")
        self.now = time.time()

    def write(self, path, recs):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in recs))
        os.chmod(path, 0o644)

    def test_sync_log_drops_old_and_excess_lines_and_keeps_mode(self):
        old = {"time": iso(self.now - 200 * retention.DAY), "n": 0}
        recent = [{"time": iso(self.now - i), "n": i} for i in range(1, 6)]
        self.write(self.state.log_path, [old] + recent)
        removed = retention.prune_jsonl(self.state.log_path, time_key="time", max_age=retention.LOG_MAX_AGE,
                                        max_lines=3, now=self.now)
        self.assertEqual(removed, 3)
        left = [json.loads(x) for x in self.state.log_path.read_text().splitlines()]
        self.assertEqual([r["n"] for r in left], [3, 4, 5])
        self.assertEqual(stat.S_IMODE(self.state.log_path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.state.root.glob("*.tmp")], [])

    def test_unreadable_lines_are_kept(self):
        self.state.log_path.write_text("not json\n")
        self.assertEqual(retention.prune_jsonl(self.state.log_path, time_key="time", max_age=1, max_lines=10), 0)
        self.assertEqual(self.state.log_path.read_text(), "not json\n")

    def test_archives_pruned_by_age_and_count(self):
        d = self.state.root / "kb-replaced"
        d.mkdir(mode=0o755)
        names = []
        for i in range(5):
            p = d / f"2026010{i}T000000-{i:016x}.json"
            p.write_text("{}")
            os.utime(p, (self.now - i * 10, self.now - i * 10))
            names.append(p.name)
        stale = d / "20200101T000000-ffffffffffffffff.json"
        stale.write_text("{}")
        os.utime(stale, (self.now - 400 * retention.DAY,) * 2)
        gone = retention.prune_files(d, "*.json", max_age=retention.ARCHIVE_MAX_AGE, max_files=3, now=self.now)
        self.assertEqual(sorted(gone), sorted([stale.name, names[3], names[4]]))
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)

    def test_prune_all_covers_the_three_places(self):
        self.write(self.state.log_path, [{"time": iso(self.now - 300 * retention.DAY)}])
        self.write(self.state.conflicts_dir / "log.jsonl", [{"logged": iso(self.now - 300 * retention.DAY)}])
        out = retention.prune_all(self.state, self.now)
        self.write(self.state.root / "audit.jsonl", [{"time": iso(self.now - 300 * retention.DAY)}])
        out = retention.prune_all(self.state, self.now)
        self.assertEqual((out["sync_log"], out["conflict_log"]), (0, 0))
        self.assertEqual(out["audit_log"], 1)


class RestoreTest(unittest.TestCase):
    def setUp(self):
        h = tempfile.TemporaryDirectory(prefix="msync-rest-")
        self.addCleanup(h.cleanup)
        d = Path(h.name)
        (d / "knowledge.db").write_text("x")
        self.gw = FakeGateway()
        self.ad = KnowledgeAdapter(self.gw, d / "knowledge.db", ask=lambda _p: "DELETE", say=lambda *a: None,
                                   archive_dir=d / "kb-replaced")
        self.gw.add_agent_doc("doc1", "old text")
        self.doc = self.ad.snapshot({"kb"})["kb:agent/doc1"]
        self.name = self.ad._archive("kb:agent/doc1", self.doc).split("/")[1]

    def test_list_then_restore_after_delete(self):
        rows = self.ad.list_archives()
        self.assertEqual([(r["name"], r["ident"], r["chunks"]) for r in rows], [(self.name, "kb:agent/doc1", 2)])
        self.assertTrue(self.ad.forget("agent/doc1"))
        self.assertNotIn("kb:agent/doc1", self.ad.snapshot({"kb"}))
        out = self.ad.restore_archive(self.name)
        self.assertTrue(out["ok"], out)
        self.assertIn("kb:agent/doc1", self.ad.snapshot({"kb"}))
        self.assertFalse((self.ad.archive_dir / self.name).exists())

    def test_bad_name_is_refused(self):
        self.assertFalse(self.ad.restore_archive("../x.json")["ok"])

    def test_failed_import_keeps_the_file(self):
        self.ad.forget("agent/doc1")
        self.gw.fail_imports = 1
        out = self.ad.restore_archive(self.name)
        self.assertFalse(out["ok"])
        self.assertTrue((self.ad.archive_dir / self.name).exists())


if __name__ == "__main__":
    unittest.main()
