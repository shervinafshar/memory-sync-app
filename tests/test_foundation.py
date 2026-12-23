import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from memsync_core import history, identity, log, paths
from memsync_core.adapters.markdown import MarkdownAdapter
from memsync_core.adapters.memory import MemoryAdapter
from memsync_core.kirocrew import ExportTruncated, KirocrewError
from memsync_core.state import LockBusy, State, SyncLock, atomic_write_bytes
from tests.helpers import FakeInstance


class PathsTest(unittest.TestCase):
    def test_gateway_id_missing_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(paths.PathError):
                paths.gateway_id(Path(d))
            self.assertFalse((Path(d) / "gateway_id").exists())

    def test_gateway_id_read(self):
        inst = FakeInstance("b" * 32)
        self.addCleanup(inst.cleanup)
        self.assertEqual(paths.gateway_id(inst.home), "b" * 32)

    def test_home_override(self):
        self.assertEqual(paths.crew_home({"KIROCREW_HOME": "/x/y"}), Path("/x/y"))

    def test_private_stores_are_skipped(self):
        inst = FakeInstance()
        self.addCleanup(inst.cleanup)
        (inst.home / "config.json").write_text(json.dumps({"memory_stores": {
            "default": {}, "notes": {"memory_version": 1},
            "member-x": {"owner_member": "x", "memory_version": 2}}}))
        self.assertEqual(paths.memory_stores(inst.home), (["notes"], ["member-x"]))


class StateTest(unittest.TestCase):
    def test_a_bad_gateway_id_never_becomes_a_file_path(self):
        with tempfile.TemporaryDirectory() as d:
            st = State(Path(d) / "state")
            for bad in ("../x", "A" * 32, "a" * 31, "", "a" * 31 + "/"):
                with self.assertRaises(ValueError):
                    st.save_baseline(bad, {})
                with self.assertRaises(ValueError):
                    st.baseline(bad)
            st.save_baseline("a" * 32, {"facts:pref.a": "h"})
            self.assertEqual(st.baseline("a" * 32), {"facts:pref.a": "h"})
            self.assertEqual(sorted(p.name for p in (Path(d) / "state").rglob("*.json")), ["a" * 32 + ".json"])

    def test_atomic_write_keeps_old_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "f.json"
            atomic_write_bytes(target, b"old")

            class Boom:
                def __bytes__(self):
                    raise RuntimeError

            with self.assertRaises(Exception):
                atomic_write_bytes(target, Boom())  # type: ignore[arg-type]
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual([p.name for p in Path(d).iterdir()], ["f.json"])

    def test_modes(self):
        with tempfile.TemporaryDirectory() as d:
            st = State(Path(d) / "s")
            st.save_config({"x": 1})
            self.assertEqual(stat.S_IMODE((st.root / "config.json").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(st.root.stat().st_mode), 0o700)

    def test_existing_directory_mode_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d) / "history"
            sub.mkdir()
            os.chmod(sub, 0o755)
            atomic_write_bytes(sub / "a.md", b"x", 0o644)
            self.assertEqual(stat.S_IMODE(sub.stat().st_mode), 0o755)

    def test_lock_busy(self):
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / "sync.lock"
            with SyncLock(lock):
                with self.assertRaises(LockBusy):
                    with SyncLock(lock):
                        pass
            with SyncLock(lock):
                pass

    def test_baseline_digest_changes(self):
        with tempfile.TemporaryDirectory() as d:
            st = State(Path(d))
            self.assertIsNone(st.baseline_digest("d" * 32))
            st.save_baseline("d" * 32, {"facts:a": "1"})
            first = st.baseline_digest("d" * 32)
            st.save_baseline("d" * 32, {"facts:a": "2"})
            self.assertNotEqual(first, st.baseline_digest("d" * 32))


class KirocrewTest(unittest.TestCase):
    def setUp(self):
        self.inst = FakeInstance()
        self.addCleanup(self.inst.cleanup)

    def test_events_warning_is_ignored(self):
        db = self.inst.db()
        db["export_warning"] = "warning: exported 1000 of 4576 events; 3576 omitted"
        self.inst.set_db(db)
        self.assertEqual(self.inst.kirocrew.export()["semantic"], [])

    def test_semantic_warning_is_an_error(self):
        db = self.inst.db()
        db["export_warning"] = "warning: exported 10000 of 12000 episodic; 2000 omitted"
        self.inst.set_db(db)
        with self.assertRaises(ExportTruncated):
            self.inst.kirocrew.export()

    def test_backup_failure_raises(self):
        db = self.inst.db()
        db["fail_backup"] = True
        self.inst.set_db(db)
        with self.assertRaises(KirocrewError):
            self.inst.kirocrew.backup()

    def test_audit_findings(self):
        db = self.inst.db()
        db["audit"] = [["bad", "facts:pref.x"]]
        self.inst.set_db(db)
        self.assertEqual(self.inst.kirocrew.audit(), [("bad", "facts:pref.x")])


class LogTest(unittest.TestCase):
    def test_values_never_logged_by_contract(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sync.log"
            log.append(path, {"peer": "p", "counts": {"facts": {"added": 1}}})
            text = path.read_text()
            self.assertIn('"peer": "p"', text)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class IdentityTest(unittest.TestCase):
    def test_idents(self):
        self.assertEqual(identity.fact_ident("pref.a"), "facts:pref.a")
        self.assertEqual(identity.fact_ident("lesson.abc123abc123"), "lessons:lesson.abc123abc123")
        self.assertEqual(identity.fact_ident("pref.a", "notes"), "store/notes/facts:pref.a")
        self.assertEqual(identity.split_ident("store/notes/facts:pref.a"), ("notes", "facts", "pref.a"))
        self.assertEqual(identity.split_ident("md:history/2026-01-01.md"), (None, "md", "history/2026-01-01.md"))

    def test_fact_hash_ignores_json_spacing(self):
        self.assertEqual(identity.fact_hash('{"a": 1, "b": 2}'), identity.fact_hash('{"b":2,"a":1}'))
        self.assertNotEqual(identity.fact_hash('"x"'), identity.fact_hash('"y"'))

    def test_episode_hash_line_endings(self):
        self.assertEqual(identity.episode_hash("a\r\nb "), identity.episode_hash("a\nb"))

    def test_lesson_hash_includes_repo_scope(self):
        a = identity.fact_hash(json.dumps({"rule": "r", "repo_scope": None}))
        b = identity.fact_hash(json.dumps({"rule": "r", "repo_scope": "/x"}))
        self.assertNotEqual(a, b)

    def test_golden_digest(self):
        self.assertEqual(identity.digest({"b": 1, "a": [1, 2]}),
                         "94a786c3662bc7beeb598efa7d8cb58d7bea25d6c275ea9785a0230ff1f8c2ba")

    def test_machine_specific(self):
        self.assertTrue(identity.machine_specific('"see /home/bob/x"'))
        self.assertTrue(identity.machine_specific('{"rule": "r", "repo_scope": "example"}'))
        self.assertFalse(identity.machine_specific('"plain text"'))

    def test_keep_both_key_follows_kiro_crew_key_rules(self):
        self.assertEqual(identity.keep_both_key("pref.c", "spoke"), "pref.c.from_spoke")
        self.assertEqual(identity.keep_both_key("pref.c", "My-Mac.local"), "pref.c.from_my_mac_local")
        self.assertTrue(identity.valid_key(identity.keep_both_key("pref." + "a" * 80, "a-long-peer-name")))
        self.assertIsNone(identity.keep_both_key("pref." + "a" * 100, "x"))
        self.assertFalse(identity.valid_key("pref.c@spoke"))

    def test_exclude(self):
        self.assertTrue(identity.excluded("facts:pref.secret.a", ["facts:pref.secret.*"]))
        self.assertFalse(identity.excluded("facts:pref.a", ["facts:pref.secret.*"]))


class MemoryAdapterTest(unittest.TestCase):
    def setUp(self):
        self.inst = FakeInstance()
        self.addCleanup(self.inst.cleanup)
        self.adapter = MemoryAdapter(self.inst.kirocrew, self.inst.root / "tmp")

    def test_snapshot_splits_lessons_and_facts(self):
        self.inst.add_fact("pref.a", "x")
        self.inst.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        self.inst.add_episode("hello world")
        snap = self.adapter.snapshot({"facts", "lessons", "episodes"}, [None])
        self.assertIn("facts:pref.a", snap)
        self.assertIn("lessons:lesson.0123456789ab", snap)
        eps = [k for k in snap if k.startswith("episodes:")]
        self.assertEqual(len(eps), 1)
        only = self.adapter.snapshot({"lessons"}, [None])
        self.assertEqual(list(only), ["lessons:lesson.0123456789ab"])

    def _notes_store(self):
        (self.inst.home / "config.json").write_text(json.dumps({"memory_stores": {
            "default": {}, "notes": {"memory_version": 1}}}))

    def test_a_failed_import_in_one_store_is_not_hidden_by_another(self):
        self._notes_store()
        db = self.inst.db()
        db["import_exit"] = 1
        db["import_exit_stores"] = ["notes"]  # the default store imports fine, notes crashes
        self.inst.set_db(db)
        changes = {
            "facts:pref.a": {"value": {"key": "pref.a", "value_json": '"x"'}},
            "store/notes/facts:pref.n": {"value": {"key": "pref.n", "value_json": '"y"'}},
        }
        with self.assertRaises(KirocrewError):
            self.adapter.apply(changes)

    def test_a_store_with_only_invalid_items_is_not_imported(self):
        changes = {"facts:pref.a": {"value": {"key": "pref.other", "value_json": '"x"'}}}
        res = self.adapter.apply(changes)
        self.assertTrue(res["facts:pref.a"].startswith("refused: the item does not match"))
        self.assertEqual(self.inst.db().get("import_calls", []), [])

    def test_apply_add_update_and_refused(self):
        self.inst.add_fact("pref.a", "old")
        src = FakeInstance("c" * 32)
        self.addCleanup(src.cleanup)
        src.add_fact("pref.a", "new")
        src.add_fact("pref.b", "b")
        src.add_fact("bad.key", "z")
        snap = MemoryAdapter(src.kirocrew, src.root / "tmp").snapshot({"facts"}, [None])
        changes = {i: {"value": e["value"]} for i, e in snap.items()}
        res = self.adapter.apply(changes)
        self.assertEqual(res["facts:pref.a"], "ok")
        self.assertEqual(res["facts:pref.b"], "ok")
        self.assertTrue(res["facts:bad.key"].startswith("refused"))
        self.assertEqual(self.inst.facts()["pref.a"], "new")

    def test_apply_episode_and_named_store(self):
        src = FakeInstance("d" * 32)
        self.addCleanup(src.cleanup)
        src.add_episode("an episode", store="notes")
        src.add_fact("pref.n", "v", store="notes")
        snap = MemoryAdapter(src.kirocrew, src.root / "tmp").snapshot({"facts", "episodes"}, ["notes"])
        res = self.adapter.apply({i: {"value": e["value"]} for i, e in snap.items()})
        self.assertTrue(all(v == "ok" for v in res.values()), res)
        self.assertEqual(self.inst.facts("notes"), {"pref.n": "v"})

    def test_import_failure_raises(self):
        db = self.inst.db()
        db["import_exit"] = 1
        self.inst.set_db(db)
        with self.assertRaises(KirocrewError):
            self.adapter.apply({"facts:pref.k": {"value": {"key": "pref.k", "value_json": '"x"'}}})

    def test_temp_import_file_removed(self):
        self.adapter.apply({"facts:pref.a": {"value": {"key": "pref.a", "value_json": '"x"'}}})
        tmp = self.inst.root / "tmp"
        self.assertEqual(list(tmp.iterdir()), [])


class HistoryTest(unittest.TestCase):
    A = "# 2026-12-20\n\n#### 09:00 PST\nfirst\n\n#### 10:00 PST\nthird\n"
    B = "# 2026-12-20\n\n#### 18:30 UTC\nsecond (10:30 PST)\n\n#### 09:00 PST\nfirst\n"

    def test_round_trip(self):
        header, entries = history.parse(self.A)
        self.assertEqual(header + "".join(entries), self.A)

    def test_merge_orders_by_utc_and_dedupes(self):
        merged = history.merge(self.A, self.B, "2026-12-20.md")
        order = [ln for ln in merged.splitlines() if ln.startswith("####")]
        self.assertEqual(order, ["#### 09:00 PST", "#### 10:00 PST", "#### 18:30 UTC"])
        self.assertEqual(merged.count("first"), 1)

    def test_merge_with_self_is_identity(self):
        self.assertEqual(history.merge(self.A, self.A, "2026-12-20.md"), self.A)

    def test_other_zones_and_numeric_offsets_order_by_utc(self):
        # 09:00 EST = 14:00 UTC; 15:30 CET = 14:30 UTC; 07:45-08:00 = 15:45 UTC; 16:00Z
        a = "# 2026-12-20\n\n#### 09:00 EST\nnew york\n\n#### 16:00Z\nzulu\n"
        b = "# 2026-12-20\n\n#### 07:45 -08:00\noffset\n\n#### 15:30 CET\nberlin\n"
        merged = history.merge(a, b, "2026-12-20.md")
        order = [ln for ln in merged.splitlines() if ln.startswith("####")]
        self.assertEqual(order, ["#### 09:00 EST", "#### 15:30 CET", "#### 07:45 -08:00", "#### 16:00Z"])

    def test_offset_forms(self):
        for zone, minutes in (("+0200", 120), ("+02:00", 120), ("-0530", -330), ("Z", 0), ("EDT", -240)):
            self.assertEqual(history._zone_minutes(zone), minutes, zone)
        for zone in ("IST", "AM", "+2500", "XYZ"):
            self.assertIsNone(history._zone_minutes(zone), zone)

    def test_titled_heading_keeps_place(self):
        text = "# d\n\n#### 09:00 PST\none\n\n#### 10:00 deploy chat\ntitled\n\n#### 11:00 PST\nthree\n"
        merged = history.merge(text, "# d\n", "2026-12-20.md")
        self.assertEqual(merged, text)

    def test_text_before_first_heading_kept(self):
        text = "# d\nintro line\n\n#### 09:00 PST\none\n"
        header, entries = history.parse(text)
        self.assertIn("intro line", header)
        self.assertEqual(history.merge(text, text, "2026-01-01.md"), text)

    def test_real_history_files_round_trip(self):
        real = Path.home() / ".kiro" / "crew" / "workspace" / "memory" / "history"
        files = sorted(real.glob("*.md")) if real.is_dir() else []
        if not files:
            self.skipTest("no real history files on this host")
        for path in files:
            text = path.read_text(encoding="utf-8")
            header, entries = history.parse(text)
            self.assertEqual(header + "".join(entries), text, path.name)
            merged = history.merge(text, text, path.name)
            self.assertEqual(identity.normalize_markdown(merged), identity.normalize_markdown(text), path.name)


class MarkdownAdapterTest(unittest.TestCase):
    def setUp(self):
        self.inst = FakeInstance()
        self.addCleanup(self.inst.cleanup)
        self.adapter = MarkdownAdapter(self.inst.memory_dir)

    def test_snapshot_and_apply(self):
        self.inst.write_md("preferences.md", "# P\n- a\n")
        self.inst.write_md("history/2026-12-20.md", "# d\n")
        snap = self.adapter.snapshot({"md"})
        self.assertEqual(set(snap), {"md:preferences.md", "md:history/2026-12-20.md"})
        res = self.adapter.apply({"md:projects.md": {"value": {"path": "projects.md", "text": "# Pr\n"}}})
        self.assertEqual(res["md:projects.md"], "ok")
        self.assertEqual(self.inst.read_md("projects.md"), "# Pr\n")

    def test_path_traversal_refused(self):
        res = self.adapter.apply({"md:../../etc/x.md": {"value": {"path": "x", "text": "t"}}})
        self.assertTrue(res["md:../../etc/x.md"].startswith("refused"))
        res = self.adapter.apply({"md:history/../x.md": {"value": {"path": "x", "text": "t"}}})
        self.assertTrue(res["md:history/../x.md"].startswith("refused"))

    def test_changed_during_sync_is_skipped(self):
        self.inst.write_md("preferences.md", "# P\n")
        planned = identity.md_hash("# P\n")
        self.inst.write_md("preferences.md", "# P\nchanged\n")
        res = self.adapter.apply({"md:preferences.md": {"value": {"path": "preferences.md", "text": "# New\n"},
                                                         "expect": planned}})
        self.assertIn("changed while", res["md:preferences.md"])
        self.assertEqual(self.inst.read_md("preferences.md"), "# P\nchanged\n")


if __name__ == "__main__":
    unittest.main()
