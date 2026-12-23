import asyncio
import unittest

from memsync_backend import scheduler
from memsync_backend.scheduler import Schedule


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class ScheduleCase(unittest.TestCase):
    def setUp(self):
        self.store = {}
        self.clock = Clock()
        self.s = self.make()
        self.s.set_remotes({"spoke": "spoke"}, self.clock())

    def make(self):
        return Schedule(lambda: self.store.get("cfg"), lambda c: self.store.__setitem__("cfg", c))


class ScheduleTest(ScheduleCase):
    def test_defaults(self):
        cfg = self.s.config()
        self.assertEqual((cfg["interval_min"], cfg["paused"]), (60, False))

    def test_a_new_remote_is_due_at_once_then_after_the_interval(self):
        self.assertEqual(self.s.due(self.clock(), lambda r: True), [("spoke", "spoke")])
        self.s.finished("spoke", True, self.clock())
        self.assertEqual(self.s.due(self.clock() + 59 * 60, lambda r: True), [])
        self.assertEqual(self.s.due(self.clock() + 60 * 60, lambda r: True), [("spoke", "spoke")])

    def test_an_unconnected_remote_is_not_due(self):
        self.assertEqual(self.s.due(self.clock(), lambda r: False), [])

    def test_pause_stops_runs_and_resume_restarts_them(self):
        self.s.set_paused(True)
        self.assertEqual(self.s.due(self.clock(), lambda r: True), [])
        self.s.set_paused(False)
        self.assertEqual(len(self.s.due(self.clock(), lambda r: True)), 1)

    def test_interval_limits_and_change(self):
        for bad in (4, 0, -1, 10081, "60", True):
            with self.assertRaises(ValueError):
                self.s.set_interval(bad)
        self.s.set_interval(5)
        self.s.finished("spoke", True, self.clock())
        self.assertEqual(self.store["cfg"]["next_run"]["spoke"], self.clock() + 300)

    def test_a_new_interval_counts_from_the_last_good_sync(self):
        self.s.finished("spoke", True, self.clock())  # next run in 60 minutes
        self.clock.t += 6 * 60
        self.s.set_interval(5)
        self.assertEqual(self.s.due(self.clock(), lambda r: True), [("spoke", "spoke")])
        self.s.set_interval(120)
        self.assertEqual(self.store["cfg"]["next_run"]["spoke"], self.store["cfg"]["last_ok"]["spoke"] + 7200)

    def test_a_remote_in_backoff_keeps_its_retry_time(self):
        self.s.finished("spoke", True, self.clock())
        self.s.finished("spoke", False, self.clock())
        retry = self.store["cfg"]["next_run"]["spoke"]
        self.s.set_interval(30)
        self.assertEqual(self.store["cfg"]["next_run"]["spoke"], retry)

    def test_a_restart_resumes_without_a_burst(self):
        self.s.finished("spoke", True, self.clock())
        self.assertEqual(self.make().due(self.clock() + 60, lambda r: True), [])

    def test_removed_remotes_lose_their_state(self):
        self.s.finished("spoke", False, self.clock())
        self.s.set_remotes({"mac": "mac"}, self.clock())
        cfg = self.s.config()
        self.assertNotIn("spoke", cfg["next_run"])
        self.assertNotIn("spoke", cfg["failures"])


class BackoffTest(ScheduleCase):
    def test_backoff_grows_and_is_capped_by_the_interval(self):
        self.assertEqual([scheduler.backoff_minutes(60, n) for n in range(6)], [60, 5, 10, 20, 40, 60])
        self.assertEqual(scheduler.backoff_minutes(60, 400), 60)

    def test_three_failures_then_a_success_resets(self):
        for n, wait in ((1, 5), (2, 10), (3, 20)):
            self.s.finished("spoke", False, self.clock())
            self.assertEqual(self.store["cfg"]["failures"]["spoke"], n)
            self.assertEqual(self.store["cfg"]["next_run"]["spoke"] - self.clock(), wait * 60)
        self.s.finished("spoke", True, self.clock())
        self.assertEqual(self.store["cfg"]["failures"]["spoke"], 0)
        self.assertEqual(self.store["cfg"]["last_ok"]["spoke"], self.clock())
        self.assertEqual(self.store["cfg"]["next_run"]["spoke"] - self.clock(), 3600)


class LoopTest(ScheduleCase):
    def run_loop(self, run_one, wakes):
        count = {"n": 0}

        async def sleep(_secs):
            count["n"] += 1
            self.clock.t += 61 * 60
            if count["n"] >= wakes:
                raise asyncio.CancelledError

        async def main():
            try:
                await scheduler.run_loop(self.s, lambda r: True, run_one, self.clock, sleep=sleep)
            except asyncio.CancelledError:
                pass

        asyncio.run(main())

    def test_due_runs_happen_and_outcomes_are_recorded(self):
        seen = []

        async def run_one(rid, name):
            seen.append(rid)
            return True

        self.run_loop(run_one, wakes=3)
        self.assertEqual(seen, ["spoke", "spoke", "spoke"])

    def test_a_raising_run_counts_as_a_failure_and_the_loop_keeps_going(self):
        calls = []

        async def run_one(rid, name):
            calls.append(rid)
            raise RuntimeError("boom")

        self.run_loop(run_one, wakes=2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.store["cfg"]["failures"]["spoke"], 2)

    def test_a_busy_run_is_not_recorded(self):
        async def run_one(rid, name):
            return None

        self.run_loop(run_one, wakes=1)
        self.assertEqual(self.store["cfg"]["failures"], {})


if __name__ == "__main__":
    unittest.main()
