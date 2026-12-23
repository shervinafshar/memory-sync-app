import asyncio
import tempfile
import unittest
from pathlib import Path

from memsync_backend import attention
from memsync_backend.attention import HOUR, Attention


def remote(**kw):
    base = {"id": "r1", "name": "laptop", "tunnel": "connected", "last_ok": None, "failures": 0,
            "conflicts": 0, "held": 0, "last_run": None}
    base.update(kw)
    return base


def status(*remotes, paused=False, deletes=0):
    return {"paused": paused, "remotes": list(remotes), "waiting_deletes": deletes}


class AttentionTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.a = Attention(Path(self.dir.name) / "attention.json")
        self.t = 1_000_000.0

    def check(self, st, plus=0.0):
        return self.a.check(st, self.t + plus)

    def test_a_healthy_remote_says_nothing(self):
        self.assertEqual(self.check(status(remote(last_ok=self.t - 100))), [])

    def test_a_laptop_asleep_for_hours_says_nothing(self):
        st = status(remote(last_ok=self.t - 5 * HOUR, tunnel="disconnected"))
        self.assertEqual(self.check(st), [])

    def test_failures_alone_wait_for_the_minimum_age(self):
        st = status(remote(last_ok=self.t - 2 * HOUR, failures=5))
        self.assertEqual(self.check(st), [])
        st = status(remote(last_ok=self.t - 7 * HOUR, failures=5, last_run={"status": "failed", "message": "boom"}))
        alerts = self.check(st)
        self.assertEqual([x.reason for x in alerts], ["failing"])
        self.assertIn("boom", alerts[0].body)

    def test_two_failures_are_not_enough_for_a_plain_failure(self):
        st = status(remote(last_ok=self.t - 20 * HOUR, failures=2, tunnel="connected"))
        self.assertEqual(self.check(st), [])

    def test_unreachable_over_a_day(self):
        st = status(remote(last_ok=self.t - 25 * HOUR, tunnel="disconnected"))
        self.assertEqual([x.reason for x in self.check(st)], ["unreachable"])

    def test_a_remote_that_never_synced_is_measured_from_first_sight(self):
        st = status(remote(tunnel="disconnected"))
        self.assertEqual(self.check(st), [])
        self.assertEqual(self.check(st, 23 * HOUR), [])
        self.assertEqual([x.reason for x in self.check(st, 25 * HOUR)], ["unreachable"])

    def test_a_refusal_alerts_after_two_in_a_row(self):
        run = {"status": "refused", "message": "different instance", "needs_confirm": False}
        self.assertEqual(self.check(status(remote(last_ok=self.t, failures=1, last_run=run))), [])
        alerts = self.check(status(remote(last_ok=self.t, failures=2, last_run=run)))
        self.assertEqual([x.reason for x in alerts], ["refused"])

    def test_a_large_first_sync_waiting_for_a_yes_is_not_a_refusal(self):
        run = {"status": "refused", "message": "large", "needs_confirm": True}
        self.assertEqual(self.check(status(remote(last_ok=self.t, failures=4, last_run=run))), [])

    def test_one_note_then_a_daily_reminder(self):
        st = status(remote(last_ok=self.t - 30 * HOUR, tunnel="disconnected"))
        alerts = self.check(st)
        self.assertEqual(len(alerts), 1)
        self.a.sent(alerts[0], self.t)
        self.assertEqual(self.check(st, 12 * HOUR), [])
        self.assertEqual(len(self.check(st, 25 * HOUR)), 1)

    def test_an_unsent_note_is_offered_again(self):
        st = status(remote(last_ok=self.t - 30 * HOUR, tunnel="disconnected"))
        self.assertEqual(len(self.check(st)), 1)
        self.assertEqual(len(self.check(st, 60)), 1)

    def test_a_new_reason_notes_at_once(self):
        st = status(remote(last_ok=self.t - 30 * HOUR, tunnel="disconnected"))
        self.a.sent(self.check(st)[0], self.t)
        run = {"status": "refused", "message": "x", "needs_confirm": False}
        st = status(remote(last_ok=self.t - 30 * HOUR, failures=2, last_run=run))
        self.assertEqual([x.reason for x in self.check(st, 60)], ["refused"])

    def test_recovery_resets_the_cooldown(self):
        down = status(remote(last_ok=self.t - 30 * HOUR, tunnel="disconnected"))
        self.a.sent(self.check(down)[0], self.t)
        self.assertEqual(self.check(status(remote(last_ok=self.t + 10)), 10), [])
        again = status(remote(last_ok=self.t - 30 * HOUR + 3600, tunnel="disconnected"))
        self.assertEqual(len(self.check(again, 3600)), 1)

    def test_waiting_items_get_a_grace_period(self):
        st = status(remote(last_ok=self.t, conflicts=2, held=1))
        self.assertEqual(self.check(st), [])
        self.assertEqual(self.check(st, 5 * HOUR), [])
        alerts = self.check(st, 7 * HOUR)
        self.assertEqual([x.key for x in alerts], ["waiting:r1"])
        self.assertIn("3 sync item", alerts[0].title)

    def test_resolving_waiting_items_restarts_the_grace(self):
        waiting = status(remote(last_ok=self.t, conflicts=1))
        self.check(waiting)
        self.check(status(remote(last_ok=self.t)), 3 * HOUR)
        self.assertEqual(self.check(waiting, 7 * HOUR), [])

    def test_waiting_deletes(self):
        st = status(remote(last_ok=self.t), deletes=2)
        self.check(st)
        alerts = self.check(st, 7 * HOUR)
        self.assertEqual([x.key for x in alerts], ["waiting:deletes"])

    def test_paused_says_nothing(self):
        st = status(remote(last_ok=self.t - 90 * HOUR, tunnel="disconnected", conflicts=3), paused=True, deletes=1)
        self.assertEqual(self.check(st, 30 * HOUR), [])

    def test_a_removed_remote_is_forgotten(self):
        self.check(status(remote(tunnel="disconnected")))
        self.check(status())
        self.assertEqual(self.a._load()["since"], {})

    def test_a_damaged_state_file_is_ignored(self):
        self.a.path.write_text("[1]", encoding="utf-8")
        self.assertEqual(self.check(status(remote(last_ok=self.t))), [])


class RunAttentionTest(unittest.TestCase):
    def test_delivered_notes_are_marked_and_failed_ones_are_retried(self):
        alert = attention.Alert("remote:r1", "failing", "t", "b")

        class Link:
            def __init__(self):
                self.posted, self.fail = [], True

            def push_note(self, channel, title, body, *, url, group_key):
                if self.fail:
                    raise RuntimeError("bus down")
                self.posted.append((channel, group_key, url))

        class P:
            link = Link()
            marked = []

            def __init__(self):
                self.attention = self

            def attention_due(self):
                return [alert]

            def sent(self, a, now):
                self.marked.append(a.key)

        p = P()
        n = 0

        async def sleep(_):
            nonlocal n
            n += 1
            p.link.fail = n < 2
            if n >= 3:
                raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(attention.run_attention(p, lambda: 5.0, sleep=sleep, every=0))
        self.assertEqual(p.link.posted[0], ("attention", "remote:r1", "/apps/memory-sync"))
        self.assertEqual(p.marked, ["remote:r1"])
        self.assertEqual(len(p.link.posted), 1)


if __name__ == "__main__":
    unittest.main()
