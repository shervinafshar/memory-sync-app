import json
import unittest

from memsync_core import engine, identity
from memsync_core.conflicts import ConflictStore
from memsync_core.endpoint import LocalEndpoint
from memsync_core.state import State
from tests.helpers import FakeInstance


class Pair:
    def __init__(self):
        self.a = FakeInstance("a" * 32)
        self.b = FakeInstance("b" * 32)
        self.sa = State(self.a.tool_home / self.a.gid)
        self.sb = State(self.b.tool_home / self.b.gid)
        self.ea = LocalEndpoint(self.a.gid, self.a.home, self.sa, self.a.kirocrew)
        self.eb = LocalEndpoint(self.b.gid, self.b.home, self.sb, self.b.kirocrew)
        self.ca = ConflictStore(self.sa)

    def sync(self, **kw):
        opts = engine.Options(peer_name="spoke", **kw)
        return engine.sync(self.ea, self.eb, self.sa, self.ca, self.a.gid, opts)

    def cleanup(self):
        self.a.cleanup()
        self.b.cleanup()


class ClassifyTest(unittest.TestCase):
    def test_table(self):
        c = engine.classify
        self.assertEqual(c("1", "1", None, False), "same")
        self.assertEqual(c(None, "2", None, False), "pull")
        self.assertEqual(c(None, "2", "1", False), "pull")
        self.assertEqual(c("1", None, None, False), "push")
        self.assertEqual(c("1", None, "1", False), "push")
        self.assertEqual(c("1", "2", "1", False), "pull")
        self.assertEqual(c("1", "2", "2", False), "push")
        self.assertEqual(c("1", "2", "3", False), "conflict")
        self.assertEqual(c("1", "2", None, False), "conflict")
        self.assertEqual(c("1", "2", "1", True), "skip")
        self.assertEqual(c(None, None, "1", False), "skip")


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.p = Pair()
        self.addCleanup(self.p.cleanup)

    def test_first_sync_moves_everything_both_ways(self):
        a, b = self.p.a, self.p.b
        a.add_fact("pref.a", "from a")
        a.add_episode("episode on a")
        a.write_md("preferences.md", "# P\n- a\n")
        b.add_fact("pref.b", "from b")
        b.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        report = self.p.sync()
        self.assertEqual(a.facts()["pref.b"], "from b")
        self.assertEqual(b.facts()["pref.a"], "from a")
        self.assertIn("lesson.0123456789ab", a.facts())
        self.assertEqual(b.read_md("preferences.md"), "# P\n- a\n")
        self.assertEqual(len(b.db()["stores"][""]["episodic"]), 1)
        self.assertEqual(report.counts["facts"]["pulled_new"], 1)
        self.assertEqual(report.counts["facts"]["pushed_new"], 1)
        again = self.p.sync()
        self.assertTrue(again.in_sync)
        self.assertEqual(again.changed, 0)

    def test_one_sided_change_after_baseline(self):
        self.p.a.add_fact("pref.x", "v1")
        self.p.sync()
        self.p.b.add_fact("pref.x", "v2")
        report = self.p.sync()
        self.assertEqual(self.p.a.facts()["pref.x"], "v2")
        self.assertEqual(report.counts["facts"]["pulled_updated"], 1)
        self.p.a.add_fact("pref.x", "v3")
        report = self.p.sync()
        self.assertEqual(self.p.b.facts()["pref.x"], "v3")
        self.assertEqual(report.counts["facts"]["pushed_updated"], 1)

    def test_dry_run_changes_nothing(self):
        self.p.a.add_fact("pref.a", "x")
        before_a = self.p.a.db_path.read_text()
        before_b = self.p.b.db_path.read_text()
        report = self.p.sync(dry_run=True)
        self.assertEqual(report.plan["push"], ["facts:pref.a"])
        self.assertEqual(self.p.a.db_path.read_text(), before_a)
        self.assertEqual(self.p.b.db_path.read_text(), before_b)
        self.assertIsNone(self.p.sa.baseline(self.p.b.gid))
        self.assertIsNone(self.p.sb.baseline(self.p.a.gid))

    def test_an_unanswered_conflict_is_pending_and_untouched(self):
        self.p.a.add_fact("pref.c", "one")
        self.p.b.add_fact("pref.c", "two")
        self.p.a.add_fact("pref.other", "o")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 1)
        self.assertEqual(self.p.a.facts()["pref.c"], "one")
        self.assertEqual(self.p.b.facts()["pref.c"], "two")
        self.assertEqual(self.p.b.facts()["pref.other"], "o")
        self.assertEqual(self.p.ca.pending_count(), 1)

    def _conflict(self):
        self.p.a.add_fact("pref.c", "one")
        self.p.b.add_fact("pref.c", "two")

    def answer(self, key, decision):
        """What the page does: the conflict is recorded by a sync, then the owner answers it."""
        self.p.sync()
        self.p.ca.decide(self.p.b.gid, f"facts:{key}", decision)

    def test_choose_local_and_peer(self):
        self._conflict()
        self.answer("pref.c", "local")
        self.p.sync()
        self.assertEqual(self.p.b.facts()["pref.c"], "one")
        logged = self.p.ca.log_entries()
        self.assertEqual(logged[0]["side"], "peer")
        self.assertEqual(json.loads(logged[0]["value"]["value_json"]), "two")
        self.p.a.add_fact("pref.d", "one")
        self.p.b.add_fact("pref.d", "two")
        self.answer("pref.d", "peer")
        self.p.sync()
        self.assertEqual(self.p.a.facts()["pref.d"], "two")

    def test_unchosen_version_is_saved_once_and_only_when_the_choice_took_effect(self):
        self._conflict()
        db = self.p.b.db()
        db["import_skip"] = ["pref.c"]  # the peer refuses the pushed value
        self.p.b.set_db(db)
        self.answer("pref.c", "local")
        self.p.sync()
        self.assertEqual(self.p.ca.log_entries(), [])  # nothing took effect, nothing to save
        db["import_skip"] = []
        self.p.b.set_db(db)
        self.answer("pref.c", "local")
        self.p.sync()
        self.assertEqual(len(self.p.ca.log_entries()), 1)
        # saving the same version again adds nothing
        entry = self.p.ca.log_entries()[0]
        self.p.ca.log_unchosen(entry["ident"], entry["side"], entry["value"], entry["hash"], entry["instance"])
        self.assertEqual(len(self.p.ca.log_entries()), 1)

    def test_choose_both_keeps_peer_version_under_new_key(self):
        self._conflict()
        self.answer("pref.c", "both")
        self.p.sync()
        for inst in (self.p.a, self.p.b):
            self.assertEqual(inst.facts()["pref.c"], "one")
            self.assertEqual(inst.facts()["pref.c.from_spoke"], "two")

    def test_choose_both_lists_the_new_key_on_both_sides(self):
        self._conflict()
        self.answer("pref.c", "both")
        report = self.p.sync()
        self.assertIn(("facts:pref.c.from_spoke", "got_new"), report.changes)
        self.assertIn(("facts:pref.c.from_spoke", "sent_new"), report.changes)

    def test_a_merged_history_file_is_listed_for_each_side_it_changed(self):
        self.p.a.write_md("history/2026-12-20.md", "# d\n\n#### 09:00 PST\nA entry\n")
        self.p.b.write_md("history/2026-12-20.md", "# d\n\n#### 10:00 PST\nB entry\n")
        report = self.p.sync()
        self.assertIn(("md:history/2026-12-20.md", "got_update"), report.changes)
        self.assertIn(("md:history/2026-12-20.md", "sent_update"), report.changes)

    def test_skip_then_resolve_later(self):
        self._conflict()
        self.p.sync()
        self.assertEqual(self.p.ca.pending_count(), 1)
        self.p.ca.decide(self.p.b.gid, "facts:pref.c", "peer")
        report = self.p.sync()
        self.assertEqual(self.p.a.facts()["pref.c"], "two")
        self.assertEqual(report.conflicts_pending, 0)
        self.assertEqual(self.p.ca.pending_count(), 0)

    def test_stale_decision_asks_again(self):
        self._conflict()
        self.p.sync()
        self.p.ca.decide(self.p.b.gid, "facts:pref.c", "peer")
        self.p.b.add_fact("pref.c", "three")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 1)
        self.assertEqual(self.p.a.facts()["pref.c"], "one")

    def test_digest_mismatch_makes_conflicts_not_overwrites(self):
        self.p.a.add_fact("pref.m", "v1")
        self.p.sync()
        # one side loses its baseline, as after a crash between apply and commit
        self.p.sb.save_baseline(self.p.a.gid, {"facts:pref.m": "stale"})
        self.p.a.add_fact("pref.m", "v2")
        self.p.b.add_fact("pref.m", "v3")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 1)
        self.assertEqual(self.p.a.facts()["pref.m"], "v2")
        self.assertEqual(self.p.b.facts()["pref.m"], "v3")

    def test_backup_failure_stops_before_any_import(self):
        self.p.a.add_fact("pref.a", "x")
        db = self.p.b.db()
        db["fail_backup"] = True
        self.p.b.set_db(db)
        with self.assertRaises(Exception):
            self.p.sync()
        self.assertNotIn("pref.a", self.p.b.facts())
        self.assertIsNone(self.p.sa.baseline(self.p.b.gid))

    def test_first_sync_over_100_items_needs_yes(self):
        for i in range(101):
            self.p.a.add_fact(f"pref.k{i}", i)
        report = self.p.sync()
        self.assertIn("101", report.aborted)
        self.assertNotIn("pref.k0", self.p.b.facts())
        report = self.p.sync(yes=True)
        self.assertIsNone(report.aborted)
        self.assertIn("pref.k100", self.p.b.facts())

    def test_missing_item_is_re_added_not_deleted(self):
        self.p.a.add_fact("pref.gone", "x")
        self.p.sync()
        db = self.p.b.db()
        db["stores"][""]["semantic"] = []
        self.p.b.set_db(db)
        report = self.p.sync()
        self.assertEqual(self.p.b.facts()["pref.gone"], "x")
        self.assertIn("facts:pref.gone", report.missing_since_last)

    def test_history_files_merge_without_conflict(self):
        self.p.a.write_md("history/2026-12-20.md", "# d\n\n#### 09:00 PST\nA entry\n")
        self.p.b.write_md("history/2026-12-20.md", "# d\n\n#### 10:00 PST\nB entry\n")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 0)
        for inst in (self.p.a, self.p.b):
            text = inst.read_md("history/2026-12-20.md")
            self.assertLess(text.index("A entry"), text.index("B entry"))
        self.assertTrue(self.p.sync().in_sync)

    def test_item_kept_deleted_by_the_receiver_is_held_and_not_resent(self):
        self.p.b.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        db = self.p.a.db()
        db["import_deleted"] = ["lesson.0123456789ab"]  # the laptop holds it as deleted
        self.p.a.set_db(db)
        report = self.p.sync()
        self.assertEqual(report.held_new, [("lessons:lesson.0123456789ab", "here")])
        self.assertEqual(report.refused, [])
        self.assertEqual(self.p.a.db()["proposals"], 1)
        again = self.p.sync()
        self.assertEqual(again.held_new, [])
        self.assertEqual(again.held_known, 1)
        self.assertTrue(again.in_sync)
        self.assertEqual(self.p.a.db()["proposals"], 1)  # no new proposal: not sent again
        # when the sender's version changes, it is tried once more
        self.p.b.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": "changed"})
        third = self.p.sync()
        self.assertEqual(third.held_new, [("lessons:lesson.0123456789ab", "here")])
        self.assertEqual(self.p.a.db()["proposals"], 2)

    def test_held_on_the_peer_side_too(self):
        self.p.a.add_fact("pref.gone_there", "x")
        db = self.p.b.db()
        db["import_deleted"] = ["pref.gone_there"]
        self.p.b.set_db(db)
        report = self.p.sync()
        self.assertEqual(report.held_new, [("facts:pref.gone_there", "peer")])
        self.assertEqual(self.p.sync().held_known, 1)

    def test_refusal_reason_names_the_receivers_rule(self):
        self.p.a.add_fact("pref.bad", "x")
        db = self.p.b.db()
        db["import_skip"] = ["pref.bad"]
        self.p.b.set_db(db)
        report = self.p.sync()
        self.assertIn("Value contains blocked content patterns", report.refused[0][1])

    def test_refused_rows_are_reported_and_not_in_baseline(self):
        self.p.a.add_fact("pref.bad", "x")
        db = self.p.b.db()
        db["import_skip"] = ["pref.bad"]
        self.p.b.set_db(db)
        report = self.p.sync()
        self.assertEqual(len(report.refused), 1)
        self.assertEqual(report.refused[0][0], "facts:pref.bad")
        self.assertNotIn("facts:pref.bad", self.p.sa.baseline(self.p.b.gid))
        self.assertFalse(report.in_sync)

    def test_listener_side_audit_finding_goes_to_its_log(self):
        db = self.p.b.db()
        db["audit"] = [["suspicious", "pref.odd looks wrong"], ["other", "pref.unrelated"]]
        self.p.b.set_db(db)
        self.p.a.add_fact("pref.odd", "x")
        self.p.sync()
        text = self.p.sb.log_path.read_text()
        self.assertIn("facts:pref.odd", text)
        self.assertNotIn("unrelated", text)
        self.assertNotIn('"x"', text)

    def test_a_batch_the_receiver_refuses_entirely_does_not_stop_the_sync(self):
        # the real command exits 1 when it writes nothing; every row here is refused
        self.p.a.add_fact("pref.only_bad", "x")
        db = self.p.b.db()
        db["import_skip"] = ["pref.only_bad"]
        self.p.b.set_db(db)
        self.p.a.add_fact("pref.c", "one")
        self.p.b.add_fact("pref.c", "two")
        self.p.sync()
        self.p.ca.decide(self.p.b.gid, "facts:pref.c", "local")
        report = self.p.sync()
        self.assertEqual([i for i, _ in report.refused], ["facts:pref.only_bad"])
        self.assertEqual(self.p.b.facts()["pref.c"], "one")  # the rest of the sync still ran
        self.assertIsNotNone(self.p.sa.baseline(self.p.b.gid))

    def test_exclude_list_keeps_items_home(self):
        self.p.sa.add_exclude("facts:pref.secret*")
        self.p.a.add_fact("pref.secret1", "s")
        self.p.a.add_fact("pref.public", "p")
        self.p.sync()
        self.assertNotIn("pref.secret1", self.p.b.facts())
        self.assertIn("pref.public", self.p.b.facts())
        # the other side refuses it too
        self.p.b.add_fact("pref.secret2", "s2")
        self.p.sync()
        self.assertNotIn("pref.secret2", self.p.a.facts())
        self.p.sb.add_exclude("facts:pref.secret*")

    def test_tombstone_keeps_deleted_item_from_returning(self):
        self.p.a.add_fact("pref.t", "x")
        self.p.sync()
        self.p.ea.add_tombstones([{"ident": "facts:pref.t", "at": "now", "instance": self.p.a.gid}])
        db = self.p.a.db()
        db["stores"][""]["semantic"] = []
        self.p.a.set_db(db)
        report = self.p.sync()
        self.assertNotIn("pref.t", self.p.a.facts())
        self.assertEqual(report.waiting_remote_deletions, ["facts:pref.t"])
        self.assertEqual(self.p.sb.tombstones()[0]["ident"], "facts:pref.t")

    def test_a_peer_deletion_waits_here_until_the_owner_confirms_it(self):
        self.p.a.add_fact("pref.t", "x")
        self.p.sync()
        self.p.eb.add_tombstones([{"ident": "facts:pref.t", "at": "now", "instance": self.p.b.gid}])
        db = self.p.b.db()
        db["stores"][""]["semantic"] = []
        self.p.b.set_db(db)
        report = self.p.sync()
        self.assertEqual(report.waiting_local_deletions, ["facts:pref.t"])
        self.assertIn("pref.t", self.p.a.facts())
        self.p.ea.deleter = lambda ident: self.p.a.forget(identity.split_ident(ident)[2]) == 0
        report = self.p.sync(confirmed={"facts:pref.t"}, run_id="c1")
        self.assertNotIn("pref.t", self.p.a.facts())
        self.assertEqual(report.waiting_local_deletions, [])

    def test_named_store_and_skipped_private_store(self):
        for inst in (self.p.a, self.p.b):
            (inst.home / "config.json").write_text(json.dumps({"memory_stores": {
                "default": {}, "notes": {"memory_version": 1},
                "member-x": {"owner_member": "x", "memory_version": 2}}}))
        self.p.a.add_fact("pref.n", "in notes", store="notes")
        report = self.p.sync()
        self.assertEqual(self.p.b.facts("notes"), {"pref.n": "in notes"})
        self.assertEqual(report.skipped_stores, ["member-x"])
        only = self.p.sync(store="default")
        self.assertTrue(only.in_sync)

    def test_machine_specific_flag_in_dry_run(self):
        self.p.a.add_fact("pref.path", "see /home/bob/project")
        report = self.p.sync(dry_run=True)
        self.assertEqual(report.machine_specific, ["facts:pref.path"])

    def test_only_types(self):
        self.p.a.add_fact("pref.a", "x")
        self.p.a.write_md("preferences.md", "# P\n")
        self.p.sync(types={"md"})
        self.assertNotIn("pref.a", self.p.b.facts())
        self.assertEqual(self.p.b.read_md("preferences.md"), "# P\n")

    def test_a_partial_run_keeps_the_baseline_of_what_it_did_not_cover(self):
        self.p.a.add_fact("pref.a", "x")
        self.p.a.write_md("preferences.md", "# P\n")
        self.p.sync()
        self.p.sync(types={"md"})
        self.p.a.add_fact("pref.a", "changed here")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 0)
        self.assertEqual(self.p.b.facts()["pref.a"], "changed here")

    def test_a_partial_run_keeps_pending_conflicts_and_held_items(self):
        self.p.a.add_fact("pref.c", "one")
        self.p.b.add_fact("pref.c", "two")
        self.p.a.add_fact("pref.gone_there", "x")
        db = self.p.b.db()
        db["import_deleted"] = ["pref.gone_there"]
        self.p.b.set_db(db)
        self.p.sync()
        self.assertEqual(self.p.ca.pending_count(), 1)
        self.p.sync(types={"md"})
        self.assertEqual(self.p.ca.pending_count(), 1)
        self.assertIn("facts:pref.gone_there", self.p.sa.held(self.p.b.gid))
        again = self.p.sync()
        self.assertEqual(again.held_known, 1)
        self.assertEqual(self.p.b.db()["proposals"], 1)  # not sent again

    def test_a_one_store_run_keeps_the_other_stores_baseline(self):
        for inst in (self.p.a, self.p.b):
            (inst.home / "config.json").write_text(json.dumps({"memory_stores": {
                "default": {}, "notes": {"memory_version": 1}}}))
        self.p.a.add_fact("pref.d", "default")
        self.p.a.add_fact("pref.n", "in notes", store="notes")
        self.p.sync()
        self.p.sync(store="notes")
        self.p.b.add_fact("pref.d", "changed there")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 0)
        self.assertEqual(self.p.a.facts()["pref.d"], "changed there")

    def test_a_held_keep_both_key_counts_once_as_held(self):
        self._conflict_both_held()
        report = self.p.sync()
        self.assertEqual(report.counts["facts"]["held"], 1)
        self.assertEqual(report.counts["facts"]["refused"], 0)

    def _conflict_both_held(self):
        self.p.a.add_fact("pref.c", "one")
        self.p.b.add_fact("pref.c", "two")
        self.p.sync()
        self.p.ca.decide(self.p.b.gid, "facts:pref.c", "both")
        db = self.p.b.db()
        db["import_deleted"] = ["pref.c.from_spoke"]  # the peer holds the new key as deleted
        self.p.b.set_db(db)

    def test_same_gateway_id_refused(self):
        self.p.eb.gid = self.p.a.gid
        with self.assertRaises(engine.EngineError):
            self.p.sync()

    def test_lesson_value_conflict_has_no_keep_both(self):
        key = "lesson.0123456789ab"
        self.p.a.add_fact(key, {"rule": "r", "category": "tool", "negative": ""})
        self.p.b.add_fact(key, {"rule": "r", "category": "other", "negative": ""})
        self.p.sync()
        self.p.ca.decide(self.p.b.gid, f"lessons:{key}", "both")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 1)


if __name__ == "__main__":
    unittest.main()
