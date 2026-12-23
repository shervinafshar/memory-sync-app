import json
import unittest

from memsync_core import resolve
from tests.test_engine import Pair


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.p = Pair()
        self.addCleanup(self.p.cleanup)
        self.p.a.add_fact("pref.c", "one")
        self.p.b.add_fact("pref.c", "two")
        self.p.sync()
        self.gid = self.p.b.gid

    def record(self, choice, ident="facts:pref.c"):
        return resolve.record_choice(self.p.ca, self.gid, ident, choice)

    def test_the_page_gets_both_texts_and_a_word_diff(self):
        views = resolve.pending_views(self.p.ca, self.gid)
        self.assertEqual(len(views), 1)
        self.assertEqual((views[0]["mine"], views[0]["theirs"]), ("one", "two"))
        self.assertEqual(views[0]["peer"], "spoke")
        self.assertTrue(views[0]["can_keep_both"])
        self.assertEqual([s["op"] for s in views[0]["diff"]], ["removed", "added"])

    def test_mine_writes_the_hub_version_to_the_peer_and_saves_the_other(self):
        self.assertEqual(self.record("mine"), "recorded")
        self.p.sync()
        self.assertEqual(self.p.b.facts()["pref.c"], "one")
        saved = self.p.ca.log_entries()
        self.assertEqual(len(saved), 1)
        self.assertEqual(json.loads(saved[0]["value"]["value_json"]), "two")

    def test_theirs_writes_the_peer_version_here(self):
        self.record("theirs")
        self.p.sync()
        self.assertEqual(self.p.a.facts()["pref.c"], "two")
        self.assertEqual(self.p.ca.pending_count(), 0)

    def test_both_keeps_the_peer_text_under_a_second_key(self):
        self.record("both")
        self.p.sync()
        for inst in (self.p.a, self.p.b):
            self.assertEqual(inst.facts()["pref.c"], "one")
            self.assertEqual(inst.facts()["pref.c.from_spoke"], "two")

    def test_skip_changes_nothing_and_the_conflict_stays_open(self):
        self.assertEqual(self.record("skip"), "skipped")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 1)
        self.assertEqual(self.p.a.facts()["pref.c"], "one")
        self.assertEqual(self.p.b.facts()["pref.c"], "two")

    def test_a_change_after_the_choice_reopens_the_conflict(self):
        self.record("theirs")
        self.p.b.add_fact("pref.c", "three")
        report = self.p.sync()
        self.assertEqual(report.conflicts_pending, 1)
        self.assertEqual(self.p.a.facts()["pref.c"], "one")
        self.assertEqual(resolve.pending_views(self.p.ca, self.gid)[0]["theirs"], "three")

    def test_unknown_choice_and_closed_conflict_are_refused(self):
        with self.assertRaises(resolve.ResolveError):
            self.record("whatever")
        with self.assertRaises(resolve.ResolveError):
            self.record("mine", ident="facts:pref.nope")

    def test_keep_both_is_refused_for_a_lesson(self):
        self.p.a.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        self.p.b.add_fact("lesson.0123456789ab", {"rule": "s", "category": "tool", "negative": ""})
        self.p.sync()
        with self.assertRaises(resolve.ResolveError):
            self.record("both", ident="lessons:lesson.0123456789ab")


if __name__ == "__main__":
    unittest.main()
