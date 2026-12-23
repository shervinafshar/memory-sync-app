import json
import unittest

from memsync_core import parts
from memsync_core.endpoint import EndpointError
from tests.test_engine import Pair


def fact(key, text):
    return {"value": {"key": key, "value_json": json.dumps(text), "confidence": 0.9}, "expect": None}


class SplitTest(unittest.TestCase):
    def test_small_batch_is_one_part(self):
        out, big = parts.split_changes({"facts:pref.a": fact("pref.a", "x")})
        self.assertEqual((len(out), big), (1, []))

    def test_batch_is_split_at_the_limit_and_keeps_order(self):
        changes = {f"facts:pref.k{n}": fact(f"pref.k{n}", "y" * 400) for n in range(10)}
        out, big = parts.split_changes(changes, limit=1500)
        self.assertGreater(len(out), 1)
        self.assertEqual([i for p in out for i in p], list(changes))
        self.assertTrue(all(len(json.dumps(p)) <= 1500 + 200 for p in out))
        self.assertEqual(big, [])

    def test_item_over_the_limit_alone_is_named(self):
        changes = {"facts:pref.big": fact("pref.big", "z" * 5000), "facts:pref.ok": fact("pref.ok", "o")}
        out, big = parts.split_changes(changes, limit=1000)
        self.assertEqual(big, ["facts:pref.big"])
        self.assertEqual([list(p) for p in out], [["facts:pref.ok"]])

    def test_empty_batch_has_no_parts(self):
        self.assertEqual(parts.split_changes({}), ([], []))


class ApplyPartTest(unittest.TestCase):
    def setUp(self):
        self.p = Pair()
        self.addCleanup(self.p.cleanup)
        self.ep = self.p.eb
        self.p.eb.hello()
        self.p.eb.manifest(["facts"], [None])

    def part(self, run, n, of, *keys):
        return self.ep.apply_part(run, n, of, {f"facts:{k}": fact(k, k) for k in keys})

    def test_applies_only_when_the_last_part_arrives(self):
        self.assertEqual(self.part("r1", 1, 2, "pref.a")["status"], "received")
        self.assertNotIn("pref.a", self.p.b.facts())
        done = self.part("r1", 2, 2, "pref.b")
        self.assertEqual(done["status"], "done")
        self.assertEqual(set(done["results"]), {"facts:pref.a", "facts:pref.b"})
        self.assertEqual(set(self.p.b.facts()), {"pref.a", "pref.b"})

    def test_out_of_order_parts_apply_the_same(self):
        self.part("r2", 2, 2, "pref.b")
        self.assertEqual(self.part("r2", 1, 2, "pref.a")["status"], "done")
        self.assertEqual(set(self.p.b.facts()), {"pref.a", "pref.b"})

    def test_a_repeated_part_changes_nothing(self):
        self.part("r3", 1, 2, "pref.a")
        again = self.part("r3", 1, 2, "pref.a")
        self.assertEqual(again, {"status": "received", "have": 1})

    def test_a_missing_part_leaves_everything_unapplied(self):
        self.part("r4", 1, 3, "pref.a")
        self.part("r4", 3, 3, "pref.c")
        self.assertEqual(self.p.b.facts(), {})

    def test_a_part_after_completion_gets_the_stored_results(self):
        first = self.part("r5", 1, 1, "pref.a")
        self.p.b.add_fact("pref.a", "changed after")
        again = self.part("r5", 1, 1, "pref.a")
        self.assertEqual(again, first)
        self.assertEqual(self.p.b.facts()["pref.a"], "changed after")

    def test_an_interrupted_run_is_finished_by_sending_the_missing_part(self):
        self.part("r6", 1, 2, "pref.a")
        # the tunnel drops here; a later call sends part 2 again with the same run id
        self.assertEqual(self.part("r6", 2, 2, "pref.b")["status"], "done")

    def test_bad_numbers_and_run_ids_are_refused(self):
        with self.assertRaises(EndpointError):
            self.part("r7", 0, 2, "pref.a")
        with self.assertRaises(EndpointError):
            self.part("r7", 3, 2, "pref.a")
        with self.assertRaises(EndpointError):
            self.part("r7", 1, 10_000, "pref.a")
        with self.assertRaises(ValueError):
            self.part("../x", 1, 1, "pref.a")


if __name__ == "__main__":
    unittest.main()
