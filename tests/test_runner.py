import threading
import unittest

from memsync_backend.kiro_link import LinkError
from memsync_backend.runner import BUSY, FAILED, OK, REFUSED, SyncRunner
from memsync_core.conflicts import ConflictStore
from memsync_core.deletions import APPLIED, CONFIRMED, DeletionStore
from memsync_core.endpoint import LocalEndpoint
from memsync_core.state import State, SyncLock
from tests.helpers import FakeInstance


def _forgetter(instance):
    return lambda ident: instance.forget(ident.split(":", 1)[1]) == 0


class RunnerCase(unittest.TestCase):
    def setUp(self):
        self.hub = FakeInstance("a" * 32)
        self.spoke = FakeInstance("b" * 32)
        self.addCleanup(self.hub.cleanup)
        self.addCleanup(self.spoke.cleanup)
        self.sh = State(self.hub.tool_home / self.hub.gid)
        self.ss = State(self.spoke.tool_home / self.spoke.gid)
        self.eh = LocalEndpoint(self.hub.gid, self.hub.home, self.sh, self.hub.kirocrew,
                                deleter=_forgetter(self.hub))
        self.es = LocalEndpoint(self.spoke.gid, self.spoke.home, self.ss, self.spoke.kirocrew,
                                deleter=_forgetter(self.spoke))
        self.deletions = DeletionStore(self.sh)
        self.peer = self.es  # replaced by tests that need a failing peer
        self.runner = SyncRunner(self.sh, self.eh, ConflictStore(self.sh), self.deletions,
                                 self.hub.gid, lambda rid: self.peer)


class RunTest(RunnerCase):
    def test_a_run_copies_both_ways_and_records_itself(self):
        self.hub.add_fact("pref.a", "x")
        self.spoke.add_fact("pref.b", "y")
        result = self.runner.run("i1", "spoke")
        self.assertEqual(result.status, OK)
        self.assertEqual(self.spoke.facts()["pref.a"], "x")
        self.assertEqual(self.hub.facts()["pref.b"], "y")
        history = self.runner.history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["status"], OK)
        self.assertEqual(history[0]["trigger"], "manual")
        self.assertIn("applied", (self.sh.root / "audit.jsonl").read_text())
        self.assertTrue(self.runner.run("i1", "spoke").in_sync)

    def test_the_run_names_what_it_did_without_memory_text(self):
        self.hub.add_fact("pref.a", "secret-text-a")
        self.spoke.add_fact("pref.b", "secret-text-b")
        result = self.runner.run("i1", "spoke")
        self.assertEqual(sorted(result.changes), [["facts:pref.a", "sent_new"], ["facts:pref.b", "got_new"]])
        self.assertEqual(result.changes_more, 0)
        self.assertNotIn("secret-text", repr(self.runner.history()))
        self.assertEqual(self.runner.run("i1", "spoke").changes, [])

    def test_a_long_change_list_is_cut_and_counted(self):
        from memsync_backend import runner as runner_module
        for n in range(5):
            self.hub.add_fact(f"pref.n{n}", "x")
        old = runner_module.CHANGES_KEPT
        runner_module.CHANGES_KEPT = 3
        self.addCleanup(setattr, runner_module, "CHANGES_KEPT", old)
        result = self.runner.run("i1", "spoke")
        self.assertEqual((len(result.changes), result.changes_more), (3, 2))

    def test_a_dry_run_changes_and_records_nothing(self):
        self.hub.add_fact("pref.a", "x")
        result = self.runner.run("i1", "spoke", dry_run=True)
        self.assertEqual(result.status, OK)
        self.assertEqual(self.spoke.facts(), {})
        self.assertEqual(self.runner.history(), [])

    def test_a_conflict_is_counted_and_both_sides_stay(self):
        self.hub.add_fact("pref.c", "one")
        self.spoke.add_fact("pref.c", "two")
        result = self.runner.run("i1", "spoke")
        self.assertEqual(result.conflicts_pending, 1)
        self.assertFalse(result.in_sync)
        self.assertEqual(self.hub.facts()["pref.c"], "one")

    def test_a_link_error_is_a_failed_run_with_plain_words(self):
        class Down:
            def hello(self, gid=None):
                raise LinkError("proxy_peer_not_connected", "the tunnel is not connected", 503)

        self.peer = Down()
        result = self.runner.run("i1", "spoke")
        self.assertEqual((result.status, result.message), (FAILED, "the tunnel is not connected"))
        self.assertEqual(self.runner.history()[0]["status"], FAILED)
        self.assertIsNone(self.sh.baseline(self.spoke.gid))

    def test_an_unexpected_bug_is_recorded_not_raised(self):
        class Broken:
            def hello(self, gid=None):
                raise ZeroDivisionError("secret detail")

        self.peer = Broken()
        result = self.runner.run("i1", "spoke")
        self.assertEqual(result.status, FAILED)
        self.assertNotIn("secret", result.message)

    def test_a_different_instance_behind_the_same_remote_is_refused(self):
        self.runner.run("i1", "spoke")
        other = FakeInstance("c" * 32)
        self.addCleanup(other.cleanup)
        self.peer = LocalEndpoint(other.gid, other.home, State(other.tool_home / other.gid), other.kirocrew)
        result = self.runner.run("i1", "spoke")
        self.assertEqual(result.status, REFUSED)
        self.assertIn("different instance", result.message)
        self.runner.forget_remote("i1")
        self.assertEqual(self.runner.run("i1", "spoke").status, OK)

    def test_over_the_first_sync_limit_the_run_is_refused_with_its_reason(self):
        for n in range(101):
            self.hub.add_fact(f"pref.k{n}", "v")
        result = self.runner.run("i1", "spoke")
        self.assertEqual(result.status, REFUSED)
        self.assertIn("first sync would change", result.message)


class BusyTest(RunnerCase):
    def test_a_second_run_while_one_is_running_is_refused(self):
        gate, entered = threading.Event(), threading.Event()
        original = self.es.hello

        def slow_hello(gid=None):
            entered.set()
            gate.wait(5)
            return original(gid)

        self.es.hello = slow_hello
        first = {}
        t = threading.Thread(target=lambda: first.update(r=self.runner.run("i1", "spoke")))
        t.start()
        self.assertTrue(entered.wait(5))
        second = self.runner.run("i1", "spoke")
        gate.set()
        t.join(10)
        self.assertEqual(second.status, BUSY)
        self.assertEqual(first["r"].status, OK)

    def test_a_lock_file_held_by_another_process_is_refused(self):
        with SyncLock(self.sh.lock_path):
            self.assertEqual(self.runner.run("i1", "spoke").status, BUSY)


class DeleteFlowTest(RunnerCase):
    def delete_on_hub(self, key):
        self.eh.add_tombstones([{"ident": f"facts:{key}", "at": "now", "instance": self.hub.gid}])
        db = self.hub.db()
        db["stores"][""]["semantic"] = [r for r in db["stores"][""]["semantic"] if r["key"] != key]
        self.hub.set_db(db)

    def test_a_delete_waits_then_one_confirm_applies_it(self):
        self.hub.add_fact("pref.t", "x")
        self.runner.run("i1", "spoke")
        self.delete_on_hub("pref.t")
        waiting = self.runner.run("i1", "spoke")
        self.assertEqual(waiting.waiting_deletes, 1)
        self.assertEqual(self.spoke.facts()["pref.t"], "x")
        self.assertEqual(self.deletions.state_of("facts:pref.t"), "waiting")
        self.deletions.confirm("facts:pref.t")
        done = self.runner.run("i1", "spoke")
        self.assertNotIn("pref.t", self.spoke.facts())
        self.assertEqual(done.waiting_deletes, 0)
        self.assertEqual(done.deleted, 1)
        self.assertIn(["facts:pref.t", "deleted_there"], done.changes)
        # gone on both sides now, so the delete is done
        self.assertEqual(self.deletions.state_of("facts:pref.t"), APPLIED)

    def test_a_confirmed_delete_already_gone_on_both_sides_ends_applied(self):
        self.hub.add_fact("pref.t", "x")
        self.runner.run("i1", "spoke")
        self.delete_on_hub("pref.t")
        db = self.spoke.db()
        db["stores"][""]["semantic"] = [r for r in db["stores"][""]["semantic"] if r["key"] != "pref.t"]
        self.spoke.set_db(db)  # someone removed it on the spoke by hand, too
        self.deletions.register("facts:pref.t")
        self.deletions.confirm("facts:pref.t")
        self.runner.run("i1", "spoke")
        self.assertEqual(self.deletions.state_of("facts:pref.t"), APPLIED)

    def test_a_declined_delete_brings_the_item_back(self):
        self.hub.add_fact("pref.t", "x")
        self.runner.run("i1", "spoke")
        self.delete_on_hub("pref.t")
        self.runner.run("i1", "spoke")
        self.deletions.decline("facts:pref.t")
        self.runner.run("i1", "spoke")
        self.assertEqual(self.hub.facts()["pref.t"], "x")


if __name__ == "__main__":
    unittest.main()
