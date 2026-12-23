import json
import unittest

from memsync_core import engine, identity
from memsync_core.deletions import APPLIED, CONFIRMED, DECLINED, WAITING, DeletionStore
from tests.test_engine import Pair


def _deleter(instance):
    def delete(ident: str) -> bool:
        return instance.forget(identity.split_ident(ident)[2]) == 0

    return delete


class DeletionPair(Pair):
    def __init__(self):
        super().__init__()
        self.ea.deleter = _deleter(self.a)
        self.eb.deleter = _deleter(self.b)

    def delete_on_b(self, key: str) -> None:
        """What the hub page does: write a tombstone, remove the item."""
        self.eb.add_tombstones([{"ident": f"facts:{key}", "at": "now", "instance": self.b.gid}])
        db = self.b.db()
        db["stores"][""]["semantic"] = [r for r in db["stores"][""]["semantic"] if r["key"] != key]
        self.b.set_db(db)


class DeletionStoreTest(unittest.TestCase):
    def setUp(self):
        self.p = DeletionPair()
        self.addCleanup(self.p.cleanup)
        self.store = DeletionStore(self.p.sa)

    def test_new_delete_waits(self):
        self.store.register("facts:pref.t")
        self.assertEqual(self.store.state_of("facts:pref.t"), WAITING)
        self.assertEqual(self.store.idents(WAITING), ["facts:pref.t"])

    def test_register_twice_keeps_the_state(self):
        self.store.register("facts:pref.t")
        self.store.confirm("facts:pref.t")
        self.store.register("facts:pref.t")
        self.assertEqual(self.store.state_of("facts:pref.t"), CONFIRMED)

    def test_applied_only_when_every_instance_finished(self):
        self.store.register("facts:pref.t")
        self.store.confirm("facts:pref.t")
        self.store.mark_applied("facts:pref.t", "a", {"a", "b"})
        self.assertEqual(self.store.state_of("facts:pref.t"), CONFIRMED)
        self.store.mark_applied("facts:pref.t", "b", {"a", "b"})
        self.assertEqual(self.store.state_of("facts:pref.t"), APPLIED)

    def test_an_applied_delete_cannot_be_declined(self):
        self.store.register("facts:pref.t")
        self.store.mark_applied("facts:pref.t", "a", {"a"})
        with self.assertRaises(ValueError):
            self.store.decline("facts:pref.t")

    def test_unknown_delete_is_an_error(self):
        with self.assertRaises(KeyError):
            self.store.confirm("facts:pref.nope")


class WaitingDeleteTest(unittest.TestCase):
    def setUp(self):
        self.p = DeletionPair()
        self.addCleanup(self.p.cleanup)
        self.p.a.add_fact("pref.t", "x")
        self.p.sync()

    def test_waiting_delete_is_kept_on_the_other_side_and_not_pushed_back(self):
        self.p.delete_on_b("pref.t")
        for _ in range(2):
            report = self.p.sync()
            self.assertEqual(report.waiting_local_deletions, ["facts:pref.t"])
            self.assertEqual(self.p.a.facts()["pref.t"], "x")
            self.assertNotIn("pref.t", self.p.b.facts())

    def test_confirmed_delete_removes_the_item_on_the_other_side(self):
        self.p.delete_on_b("pref.t")
        report = self.p.sync(confirmed={"facts:pref.t"}, run_id="r1")
        self.assertNotIn("pref.t", self.p.a.facts())
        self.assertEqual(report.deleted_locally, ["facts:pref.t"])
        self.assertEqual(report.waiting_local_deletions, [])
        self.assertTrue(self.p.sync().in_sync)

    def test_confirmed_delete_on_the_hub_side_reaches_the_peer(self):
        self.p.ea.add_tombstones([{"ident": "facts:pref.t", "at": "now", "instance": self.p.a.gid}])
        db = self.p.a.db()
        db["stores"][""]["semantic"] = []
        self.p.a.set_db(db)
        report = self.p.sync(confirmed={"facts:pref.t"}, run_id="r2")
        self.assertNotIn("pref.t", self.p.b.facts())
        self.assertEqual(report.deleted_remotely, ["facts:pref.t"])

    def test_declined_delete_is_an_ordinary_difference(self):
        self.p.delete_on_b("pref.t")
        self.p.sync(declined={"facts:pref.t"})
        self.assertEqual(self.p.b.facts()["pref.t"], "x")
        self.assertEqual(self.p.sa.tombstones(), [])
        self.assertEqual(self.p.sb.tombstones(), [])

    def test_item_that_cannot_be_deleted_is_reported_not_dropped(self):
        self.p.ea.deleter = None
        self.p.delete_on_b("pref.t")
        report = self.p.sync(confirmed={"facts:pref.t"}, run_id="r3")
        self.assertEqual(self.p.a.facts()["pref.t"], "x")
        self.assertEqual([r[:2] for r in report.delete_refused], [("facts:pref.t", "here")])


class ForgetApplyTest(unittest.TestCase):
    def setUp(self):
        self.p = DeletionPair()
        self.addCleanup(self.p.cleanup)
        self.p.a.add_fact("pref.t", "x")
        self.p.ea.add_tombstones([{"ident": "facts:pref.t", "at": "now", "instance": "z"}])

    def test_deletes_once_and_repeats_return_the_first_answer(self):
        first = self.p.ea.forget_apply("run-1", ["facts:pref.t"])
        self.assertEqual(first, {"facts:pref.t": "ok"})
        self.assertNotIn("pref.t", self.p.a.facts())
        self.p.a.add_fact("pref.t", "typed again")
        again = self.p.ea.forget_apply("run-1", ["facts:pref.t"])
        self.assertEqual(again, first)
        self.assertEqual(self.p.a.facts()["pref.t"], "typed again")

    def test_refuses_an_item_with_no_tombstone(self):
        self.p.a.add_fact("pref.other", "y")
        result = self.p.ea.forget_apply("run-2", ["facts:pref.other"])
        self.assertTrue(result["facts:pref.other"].startswith("refused"))
        self.assertEqual(self.p.a.facts()["pref.other"], "y")

    def test_absent_item_is_reported_absent(self):
        db = self.p.a.db()
        db["stores"][""]["semantic"] = []
        self.p.a.set_db(db)
        self.assertEqual(self.p.ea.forget_apply("run-3", ["facts:pref.t"]), {"facts:pref.t": "absent"})

    def test_episodes_cannot_be_deleted(self):
        self.p.ea.add_tombstones([{"ident": "episodes:abc", "at": "now", "instance": "z"}])
        result = self.p.ea.forget_apply("run-4", ["episodes:abc"])
        self.assertTrue(result["episodes:abc"].startswith("refused"))


if __name__ == "__main__":
    unittest.main()
