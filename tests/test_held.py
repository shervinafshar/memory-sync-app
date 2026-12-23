import unittest

from tests.test_engine import Pair


class HeldRecordTest(unittest.TestCase):
    def setUp(self):
        self.p = Pair()
        self.addCleanup(self.p.cleanup)

    def test_the_held_record_keeps_reason_and_proposal_number(self):
        self.p.b.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        db = self.p.a.db()
        db["import_deleted"] = ["lesson.0123456789ab"]
        self.p.a.set_db(db)
        self.p.sync()
        rec = self.p.sa.held(self.p.b.gid)["lessons:lesson.0123456789ab"]
        self.assertEqual(rec["side"], "here")
        self.assertEqual(rec["proposal"], 1)
        self.assertIn("saved for review", rec["reason"])

    def test_a_record_without_its_text_gets_it_at_the_next_sync(self):
        self.p.b.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        db = self.p.a.db()
        db["import_deleted"] = ["lesson.0123456789ab"]
        self.p.a.set_db(db)
        self.p.sync()
        held = self.p.sa.held(self.p.b.gid)
        held["lessons:lesson.0123456789ab"].pop("value")  # as an older record stored it
        self.p.sa.save_held(self.p.b.gid, held)
        self.p.sync()
        rec = self.p.sa.held(self.p.b.gid)["lessons:lesson.0123456789ab"]
        self.assertEqual(rec["value"]["key"], "lesson.0123456789ab")
        self.assertEqual(self.p.a.db()["proposals"], 1)  # fetched, not sent again

    def test_a_retry_with_the_same_text_does_not_open_a_second_proposal(self):
        self.p.b.add_fact("lesson.0123456789ab", {"rule": "r", "category": "tool", "negative": ""})
        db = self.p.a.db()
        db["import_deleted"] = ["lesson.0123456789ab"]
        self.p.a.set_db(db)
        for _ in range(3):
            self.p.sync()
        self.assertEqual(self.p.a.db()["proposals"], 1)


if __name__ == "__main__":
    unittest.main()
