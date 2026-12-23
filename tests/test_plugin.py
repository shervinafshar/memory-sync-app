"""The plugin wired end to end: a hub Plugin and a spoke Plugin, linked in memory."""

import asyncio
import json
import threading
import unittest
from pathlib import Path

from memsync_backend.kiro_link import LinkError, Remote
from memsync_backend.plugin import Plugin, PluginError
from memsync_backend import peer_ops
from memsync_core import PROTOCOL_VERSION
from tests.helpers import FakeInstance


class LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class FakeLink:
    """KiroLink's surface. Peer calls go to another Plugin's serve_peer, as JSON."""

    def __init__(self, instance):
        self.instance = instance
        self.peers = {}  # remote id -> Plugin
        self.connected = set()
        self.knowledge_store = None
        self.deleted, self.restored = [], []

    def remotes(self):
        return [Remote(rid, rid, "connected" if rid in self.connected else "disconnected") for rid in self.peers]

    def is_connected(self, rid):
        return rid in self.connected

    async def call(self, rid, path, body):
        if rid not in self.connected:
            raise LinkError("proxy_peer_not_connected", "the tunnel is not connected", 503)
        op = path.rsplit("/", 1)[1]
        peer = self.peers[rid]
        try:
            reply = await asyncio.to_thread(peer.serve_peer, op, json.loads(json.dumps(body)))
        except peer_ops.PeerOpError as exc:
            raise LinkError(exc.code, exc.message, exc.status) from None
        return json.loads(json.dumps(reply))

    def delete_key(self, loop, key):
        self.deleted.append(key)
        return self.instance.forget(key) == 0

    def restore_key(self, loop, key, value_json):
        self.restored.append(key)
        self.instance.add_fact(key, json.loads(value_json))
        return True


class Audit:
    def __init__(self):
        self.rows = []

    def record(self, operation, outcome, resources="", error=""):
        self.rows.append((operation, outcome, resources))


class PluginCase(unittest.TestCase):
    def setUp(self):
        self.loops = LoopThread()
        self.addCleanup(self.loops.stop)
        self.hub_i = FakeInstance("a" * 32)
        self.spoke_i = FakeInstance("b" * 32)
        self.addCleanup(self.hub_i.cleanup)
        self.addCleanup(self.spoke_i.cleanup)
        self.hub_link = FakeLink(self.hub_i)
        self.spoke_link = FakeLink(self.spoke_i)
        self.audit = Audit()
        self.hub = Plugin(self.hub_i.root / "app-data", self.hub_link, self.loops.loop,
                          home=self.hub_i.home, kirocrew=self.hub_i.kirocrew, audit=self.audit,
                          name="hubbox")
        self.spoke = Plugin(self.spoke_i.root / "app-data", self.spoke_link, self.loops.loop,
                            home=self.spoke_i.home, kirocrew=self.spoke_i.kirocrew, name="spokebox")
        self.hub_link.peers["spoke"] = self.spoke
        self.hub_link.connected.add("spoke")
        self.hub.set_config({"remotes": ["spoke"]})


class RunTest(PluginCase):
    def test_choose_a_remote_and_sync(self):
        self.hub_i.add_fact("pref.a", "x")
        self.spoke_i.add_fact("pref.b", "y")
        out = self.hub.run("spoke")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(self.spoke_i.facts()["pref.a"], "x")
        self.assertEqual(self.hub_i.facts()["pref.b"], "y")
        status = self.hub.status()
        self.assertEqual(status["remotes"][0]["gateway_id"], "b" * 32)
        self.assertEqual(status["remotes"][0]["last_run"]["status"], "ok")
        self.assertIn(("memory_sync.run", "success", "spoke"), self.audit.rows)

    def test_an_unknown_remote_is_refused(self):
        with self.assertRaises(PluginError):
            self.hub.run("nope")
        with self.assertRaises(PluginError):
            self.hub.set_config({"remotes": ["nope"]})

    def test_an_unreachable_remote_is_a_failed_run_with_plain_words(self):
        self.hub_link.connected.clear()
        out = self.hub.run("spoke")
        self.assertEqual((out["status"], out["message"]), ("failed", "the tunnel is not connected"))
        self.assertEqual(self.hub.status()["remotes"][0]["tunnel"], "disconnected")

    def test_the_scheduler_entry_point(self):
        ok = asyncio.run_coroutine_threadsafe(self.hub.scheduled_run("spoke", "spoke"), self.loops.loop).result(30)
        self.assertTrue(ok)

    def test_interval_and_pause(self):
        self.hub.set_config({"interval_min": 15, "paused": True})
        self.assertEqual((self.hub.status()["interval_min"], self.hub.status()["paused"]), (15, True))
        with self.assertRaises(PluginError):
            self.hub.set_config({"interval_min": 1})


class ConflictTest(PluginCase):
    def test_resolve_on_the_page_then_the_next_run_applies_it(self):
        self.hub_i.add_fact("pref.c", "one")
        self.spoke_i.add_fact("pref.c", "two")
        self.assertEqual(self.hub.run("spoke")["conflicts_pending"], 1)
        views = self.hub.conflict_views("spoke")
        self.assertEqual((views[0]["mine"], views[0]["theirs"]), ("one", "two"))
        self.assertEqual(self.hub.resolve_conflict("spoke", "facts:pref.c", "theirs")["outcome"], "recorded")
        self.hub.run("spoke")
        self.assertEqual(self.hub_i.facts()["pref.c"], "two")
        self.assertEqual(self.hub.conflict_views("spoke"), [])

    def test_conflicts_before_any_sync_are_refused(self):
        with self.assertRaises(PluginError):
            self.hub.conflict_views("spoke")


class DeleteTest(PluginCase):
    def test_delete_on_the_hub_waits_then_one_confirm_reaches_the_remote(self):
        self.hub_i.add_fact("pref.t", "x")
        self.hub.run("spoke")
        out = self.hub.delete("facts:pref.t")
        self.assertEqual(out["state"], "waiting")
        self.assertNotIn("pref.t", self.hub_i.facts())
        self.hub.run("spoke")
        self.assertEqual(self.spoke_i.facts()["pref.t"], "x")  # waiting: kept on the Remote
        self.assertNotIn("pref.t", self.hub_i.facts())  # and not pushed back
        self.hub.decide_delete("facts:pref.t", "confirm")
        self.hub.run("spoke")
        self.assertNotIn("pref.t", self.spoke_i.facts())
        self.assertIn("pref.t", self.spoke_link.deleted)

    def test_declining_brings_the_item_back(self):
        self.hub_i.add_fact("pref.t", "x")
        self.hub.run("spoke")
        self.hub.delete("facts:pref.t")
        self.hub.decide_delete("facts:pref.t", "decline")
        self.hub.run("spoke")
        self.assertEqual(self.hub_i.facts()["pref.t"], "x")

    def test_bad_and_non_deletable_items_are_refused(self):
        for ident in ("facts:Bad Key", "episodes:abc", "md:preferences.md"):
            with self.assertRaises(PluginError):
                self.hub.delete(ident)
        with self.assertRaises(PluginError):
            self.hub.decide_delete("facts:pref.none", "confirm")


class HeldTest(PluginCase):
    def setUp(self):
        super().setUp()
        self.spoke_i.add_fact("pref.h", "incoming text")
        db = self.hub_i.db()
        db["import_deleted"] = ["pref.h"]
        self.hub_i.set_db(db)
        self.hub.run("spoke")

    def test_held_items_are_listed_with_reason_proposal_and_text(self):
        held = self.hub.held_list("spoke")
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["ident"], "facts:pref.h")
        self.assertEqual(held[0]["proposal"], 1)
        self.assertEqual(held[0]["incoming"], "incoming text")

    def test_keep_stops_listing_it(self):
        self.hub.decide_held("spoke", "facts:pref.h", "keep")
        self.assertEqual(self.hub.held_list("spoke"), [])

    def test_restore_writes_it_as_the_owners_choice(self):
        out = self.hub.decide_held("spoke", "facts:pref.h", "restore")
        self.assertIn("proposal stays open", out["proposal_note"])
        self.assertEqual(self.hub_link.restored, ["pref.h"])
        self.assertEqual(self.hub.held_list("spoke"), [])

    def test_delete_everywhere_removes_it_on_the_remote_at_the_next_sync(self):
        self.assertEqual(self.spoke_i.facts()["pref.h"], "incoming text")
        self.hub.decide_held("spoke", "facts:pref.h", "delete_everywhere")
        self.assertEqual(self.hub.held_list("spoke"), [])
        self.assertEqual(self.hub.deletions.state_of("facts:pref.h"), "confirmed")
        self.hub.run("spoke")
        self.assertNotIn("pref.h", self.spoke_i.facts())
        self.assertIn("pref.h", self.spoke_link.deleted)
        self.assertNotIn("pref.h", self.hub_i.facts())
        self.assertTrue(self.hub.run("spoke")["status"] == "ok")

    def test_an_unknown_decision_is_refused(self):
        with self.assertRaises(PluginError):
            self.hub.decide_held("spoke", "facts:pref.h", "shred")


class PeerSideTest(PluginCase):
    def test_the_spoke_refuses_a_peer_call_while_busy(self):
        class Busy:
            def acquire(self, timeout=None, blocking=True):
                return False

            def locked(self):
                return True

        self.spoke.peer_lock = Busy()
        with self.assertRaises(peer_ops.PeerOpError) as cm:
            self.spoke.serve_peer("hello", {"protocol": 1})
        self.assertEqual(cm.exception.code, "busy")


class SessionLeaseTest(PluginCase):
    """A spoke serves one hub's sync at a time, from hello to commit."""

    A, C = "a" * 32, "c" * 32

    def call(self, op, gid, **body):
        if gid:
            body["peer_gid"] = gid
        body.setdefault("protocol", PROTOCOL_VERSION)
        return self.spoke.serve_peer(op, body)

    def manifest(self, gid):
        return self.call("manifest", gid, types=["facts"], stores=[None])

    def test_another_hub_is_refused_mid_session(self):
        self.call("hello", self.A)
        with self.assertRaises(peer_ops.PeerOpError) as cm:
            self.call("hello", self.C)
        self.assertEqual(cm.exception.code, "busy")
        with self.assertRaises(peer_ops.PeerOpError):
            self.manifest(self.C)
        with self.assertRaises(peer_ops.PeerOpError):
            self.manifest(None)  # a call that names no hub is not the session's
        self.manifest(self.A)

    def test_the_lease_expires_when_the_hub_goes_quiet(self):
        now = [1000.0]
        self.spoke.clock = lambda: now[0]
        self.call("hello", self.A)
        now[0] += 599
        with self.assertRaises(peer_ops.PeerOpError):
            self.call("hello", self.C)
        now[0] += 2
        self.call("hello", self.C)

    def test_a_finished_sync_releases_the_lease(self):
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        self.assertIsNone(self.spoke._lease)
        self.call("hello", self.C)

    def test_the_spoke_does_not_start_its_own_run_mid_session(self):
        self.spoke_link.peers["other"] = self.hub
        self.spoke_link.connected.add("other")
        self.spoke.set_config({"remotes": ["other"]})
        self.call("hello", self.A)
        out = self.spoke.run("other")
        self.assertEqual(out["status"], "busy")
        self.assertIn("another machine is syncing", out["message"])

    def test_a_dry_run_leaves_no_lease(self):
        self.hub_i.add_fact("pref.a", "x")
        self.assertEqual(self.hub.run("spoke", dry_run=True)["status"], "ok")
        self.assertIsNone(self.spoke._lease)

    def test_a_failed_run_leaves_no_lease(self):
        def boom(*a, **kw):
            raise RuntimeError("boom")

        self.spoke.local.manifest = boom
        self.assertEqual(self.hub.run("spoke")["status"], "failed")
        self.assertIsNone(self.spoke._lease)

    def test_a_lone_call_opens_no_session(self):
        self.manifest(self.C)
        self.assertIsNone(self.spoke._lease)

    def test_only_the_holder_can_end_its_session(self):
        self.call("hello", self.A)
        self.call("end", self.C)
        self.assertEqual(self.spoke._lease[0], self.A)
        self.call("end", self.A)
        self.assertIsNone(self.spoke._lease)

    def test_every_hub_call_names_the_hub(self):
        seen = []
        real = self.spoke.serve_peer

        def spy(op, body):
            seen.append((op, body.get("peer_gid")))
            return real(op, body)

        self.spoke.serve_peer = spy
        self.hub_i.add_fact("pref.a", "x")
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        self.assertTrue(seen)
        self.assertEqual({g for _, g in seen}, {self.A})


class RolesTest(PluginCase):
    def test_the_spoke_lists_the_hub_that_synced_into_it(self):
        self.assertEqual(self.spoke.status()["synced_by"], [])
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        rows = self.spoke.status()["synced_by"]
        self.assertEqual([(r["gateway_id"], r["name"]) for r in rows], [("a" * 32, "hubbox")])
        self.assertIsNotNone(rows[0]["last_sync"])
        self.assertEqual(self.hub.status()["synced_by"], [])
        self.assertEqual(self.spoke.status()["remotes"], [])

    def test_a_dry_run_does_not_count_as_a_sync(self):
        self.hub.run("spoke", dry_run=True)
        self.assertEqual(self.spoke.status()["synced_by"], [])

    def test_the_hub_name_from_the_other_side_is_cleaned(self):
        self.hub.name = "bad\x1bname" + "x" * 100
        self.hub.run("spoke")
        name = self.spoke.status()["synced_by"][0]["name"]
        self.assertNotIn("\x1b", name)
        self.assertEqual(len(name), 64)

    def test_a_two_way_pair_is_refused_and_nothing_changes(self):
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        self.spoke_link.peers["hub"] = self.hub
        self.spoke_link.connected.add("hub")
        self.spoke.set_config({"remotes": ["hub"]})
        self.spoke_i.add_fact("pref.new", "z")
        out = self.spoke.run("hub")
        self.assertEqual(out["status"], "refused")
        self.assertEqual(out["message"], "hubbox already syncs with this machine as its hub. "
                                         "A pair syncs from one side only.")
        self.assertNotIn("pref.new", self.hub_i.facts())
        self.assertEqual(self.hub.status()["synced_by"], [])

    def test_after_the_hub_drops_the_remote_the_other_way_works(self):
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        self.hub.set_config({"remotes": []})
        self.spoke_link.peers["hub"] = self.hub
        self.spoke_link.connected.add("hub")
        self.spoke.set_config({"remotes": ["hub"]})
        self.assertEqual(self.spoke.run("hub")["status"], "ok")
        self.assertEqual([r["name"] for r in self.hub.status()["synced_by"]], ["spokebox"])


class LargeFirstSyncTest(PluginCase):
    def setUp(self):
        super().setUp()
        for n in range(101):
            self.hub_i.add_fact(f"pref.k{n}", n)

    def test_a_large_first_sync_waits_for_the_owners_yes(self):
        out = self.hub.run("spoke")
        self.assertEqual((out["status"], out["needs_confirm"]), ("refused", True))
        self.assertIn("confirm to go ahead", out["message"])
        self.assertNotIn("--yes", out["message"])
        self.assertEqual(self.spoke_i.facts(), {})
        out = self.hub.run("spoke", confirm_large=True)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(len(self.spoke_i.facts()), 101)

    def test_a_sync_stopped_by_the_guard_leaves_no_lease(self):
        self.assertEqual(self.hub.run("spoke")["status"], "refused")
        self.assertIsNone(self.spoke._lease)

    def test_a_scheduled_run_never_says_yes_for_the_owner(self):
        out = self.hub.run("spoke", trigger="schedule", confirm_large=True)
        self.assertEqual(out["status"], "refused")
        self.assertEqual(self.spoke_i.facts(), {})

    def test_a_scheduled_run_waiting_for_a_yes_is_postponed_not_failed(self):
        before = self.hub.schedule.config()["next_run"]["spoke"]
        result = asyncio.run_coroutine_threadsafe(self.hub.scheduled_run("spoke", "spoke"), self.loops.loop).result(30)
        cfg = self.hub.schedule.config()
        self.assertIsNone(result)
        self.assertEqual(cfg["failures"].get("spoke", 0), 0)
        self.assertGreater(cfg["next_run"]["spoke"], before)


if __name__ == "__main__":
    unittest.main()


class KbRestoreLockTest(PluginCase):
    """A Knowledge restore waits for the same locks a sync or delete takes."""
    def setUp(self):
        SessionLeaseTest.setUp(self)

    def test_restore_is_busy_while_the_peer_lock_is_held(self):
        class Busy:
            def acquire(self, timeout=None, blocking=True):
                return False

            def release(self):
                raise AssertionError("never acquired")

        self.spoke.peer_lock = Busy()
        with self.assertRaises(PluginError) as cm:
            self.spoke.kb_archive_restore("x.json")
        self.assertEqual(cm.exception.code, "busy")

    def test_restore_is_busy_while_another_hub_has_a_session_open(self):
        self.spoke._lease_held_by_other = lambda caller: True
        with self.assertRaises(PluginError) as cm:
            self.spoke.kb_archive_restore("x.json")
        self.assertEqual(cm.exception.code, "busy")
        self.assertFalse(self.spoke.peer_lock.locked())
