import asyncio
import json
import threading
import unittest

from memsync_backend import peer_ops
from memsync_backend.kiro_link import LinkError
from memsync_backend.peers import RemotePeer
from memsync_core import engine, parts
from memsync_core.conflicts import ConflictStore
from memsync_core.endpoint import LocalEndpoint
from memsync_core.state import State
from tests.helpers import FakeInstance


class LoopbackLink:
    """Stands in for KiroLink: the 'Remote' is a LocalEndpoint behind peer_ops, over JSON."""

    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.calls = []
        self.fail_after = None  # drop the tunnel after this many calls
        self.missing_plugin = False
        self.reply_override = None

    async def call(self, instance_id, path, body):
        self.calls.append(path.rsplit("/", 1)[1])
        if self.missing_plugin:
            raise LinkError("plugin_missing", "the plugin is not installed on that Remote", 404)
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise LinkError("proxy_peer_not_connected", "tunnel dropped", 503)
        body = json.loads(json.dumps(body))  # what the wire does to it
        try:
            reply = peer_ops.handle(self.endpoint, path.rsplit("/", 1)[1], body)
        except peer_ops.PeerOpError as exc:
            raise LinkError(exc.code, exc.message, exc.status) from None
        return json.loads(json.dumps(reply))


class LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def stop(self):
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.05), self.loop).result(5)  # let cancellations settle
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class RemoteSyncTest(unittest.TestCase):
    def setUp(self):
        self.hub = FakeInstance("a" * 32)
        self.spoke = FakeInstance("b" * 32)
        self.addCleanup(self.hub.cleanup)
        self.addCleanup(self.spoke.cleanup)
        self.sh = State(self.hub.tool_home / self.hub.gid)
        self.ss = State(self.spoke.tool_home / self.spoke.gid)
        self.eh = LocalEndpoint(self.hub.gid, self.hub.home, self.sh, self.hub.kirocrew)
        self.es = LocalEndpoint(self.spoke.gid, self.spoke.home, self.ss, self.spoke.kirocrew)
        self.link = LoopbackLink(self.es)
        self.loops = LoopThread()
        self.addCleanup(self.loops.stop)
        self.remote = RemotePeer(self.link, "i1", self.loops.loop, timeout=20)
        self.conflicts = ConflictStore(self.sh)

    def sync(self, **kw):
        return engine.sync(self.eh, self.remote, self.sh, self.conflicts, self.hub.gid,
                           engine.Options(peer_name="spoke", **kw))

    def test_a_full_sync_through_the_link_matches_a_local_one(self):
        self.hub.add_fact("pref.a", "from hub")
        self.hub.add_episode("episode on the hub")
        self.hub.write_md("preferences.md", "# P\n- a\n")
        self.spoke.add_fact("pref.b", "from spoke")
        report = self.sync()
        self.assertEqual(self.hub.facts()["pref.b"], "from spoke")
        self.assertEqual(self.spoke.facts()["pref.a"], "from hub")
        self.assertEqual(self.spoke.read_md("preferences.md"), "# P\n- a\n")
        self.assertEqual(len(self.spoke.db()["stores"][""]["episodic"]), 1)
        self.assertEqual(report.counts["facts"]["pushed_new"], 1)
        again = self.sync()
        self.assertTrue(again.in_sync)

    def test_conflict_is_pending_and_nothing_changes(self):
        self.hub.add_fact("pref.c", "one")
        self.spoke.add_fact("pref.c", "two")
        report = self.sync()
        self.assertEqual(report.conflicts_pending, 1)
        self.assertEqual(self.hub.facts()["pref.c"], "one")
        self.assertEqual(self.spoke.facts()["pref.c"], "two")

    def test_a_large_batch_goes_in_several_parts_and_arrives_whole(self):
        for n in range(30):
            self.hub.add_fact(f"pref.k{n}", "x" * 300)
        self.remote.part_limit = 3000
        self.sync()
        self.assertEqual(len(self.spoke.facts()), 30)
        self.assertGreater(self.link.calls.count("apply_part"), 1)

    def test_an_item_too_big_for_one_part_is_refused_and_the_rest_arrive(self):
        self.hub.add_fact("pref.big", "z" * 6000)
        self.hub.add_fact("pref.ok", "o")
        self.remote.part_limit = 2000
        report = self.sync()
        self.assertEqual(self.spoke.facts().get("pref.ok"), "o")
        self.assertNotIn("pref.big", self.spoke.facts())
        self.assertEqual([i for i, _ in report.refused], ["facts:pref.big"])

    def test_tunnel_drop_mid_run_leaves_the_baseline_alone_and_the_next_run_finishes(self):
        self.hub.add_fact("pref.a", "x")
        self.link.fail_after = 3  # hello, manifest, backup answer; the apply is cut
        with self.assertRaises(LinkError):
            self.sync()
        self.assertIsNone(self.sh.baseline(self.spoke.gid))
        self.assertEqual(self.spoke.facts(), {})
        self.link.fail_after = None
        self.link.calls.clear()
        self.sync()
        self.assertEqual(self.spoke.facts()["pref.a"], "x")
        self.assertTrue(self.sync().in_sync)

    def test_tunnel_drop_at_commit_is_finished_by_the_next_run_with_no_duplicate(self):
        self.hub.add_fact("pref.a", "x")
        self.link.fail_after = 4  # everything lands; only the spoke's commit is cut
        with self.assertRaises(LinkError):
            self.sync()
        self.assertEqual(self.spoke.facts()["pref.a"], "x")
        self.link.fail_after = None
        report = self.sync()
        self.assertEqual(report.conflicts_pending, 0)
        self.assertEqual(len(self.spoke.facts()), 1)
        self.assertTrue(self.sync().in_sync)

    def test_missing_plugin_stops_before_any_change(self):
        self.hub.add_fact("pref.a", "x")
        self.link.missing_plugin = True
        with self.assertRaises(LinkError) as cm:
            self.sync()
        self.assertEqual(cm.exception.code, "plugin_missing")
        self.assertEqual(self.spoke.facts(), {})

    def test_a_peer_on_another_protocol_is_refused(self):
        original = self.es.hello
        self.es.hello = lambda gid=None: {**original(gid), "protocol": 99}
        with self.assertRaises(engine.EngineError):
            self.sync()

    def test_confirmed_delete_reaches_the_spoke_through_the_link(self):
        self.hub.add_fact("pref.t", "x")
        self.sync()
        self.eh.add_tombstones([{"ident": "facts:pref.t", "at": "now", "instance": self.hub.gid}])
        db = self.hub.db()
        db["stores"][""]["semantic"] = []
        self.hub.set_db(db)
        self.es.deleter = lambda ident: self.spoke.forget("pref.t") == 0
        report = self.sync(confirmed={"facts:pref.t"}, run_id="d1")
        self.assertNotIn("pref.t", self.spoke.facts())
        self.assertEqual(report.deleted_remotely, ["facts:pref.t"])

    def test_a_timeout_names_the_operation(self):
        async def slow(*a, **k):
            await asyncio.sleep(5)

        self.link.call = slow
        self.remote.timeout = 0.2
        with self.assertRaises(LinkError) as cm:
            self.remote.hello()
        self.assertEqual(cm.exception.code, "peer_timeout")
        self.assertIn("hello", cm.exception.message)


class PeerOpsValidationTest(unittest.TestCase):
    def setUp(self):
        self.inst = FakeInstance("b" * 32)
        self.addCleanup(self.inst.cleanup)
        state = State(self.inst.tool_home / self.inst.gid)
        self.ep = LocalEndpoint(self.inst.gid, self.inst.home, state, self.inst.kirocrew)

    def call(self, op, **body):
        body.setdefault("protocol", 1)
        return peer_ops.handle(self.ep, op, body)

    def refused(self, op, code="bad_request", **body):
        with self.assertRaises(peer_ops.PeerOpError) as cm:
            self.call(op, **body)
        self.assertEqual(cm.exception.code, code)

    def test_unknown_op_and_wrong_protocol(self):
        with self.assertRaises(peer_ops.PeerOpError) as cm:
            peer_ops.handle(self.ep, "rm_rf", {"protocol": 1})
        self.assertEqual(cm.exception.status, 404)
        self.refused("backup", code="protocol_mismatch", protocol=2)

    def test_bad_keys_paths_and_hashes_are_refused_before_the_endpoint(self):
        self.refused("fetch", idents=["facts:Bad Key"])
        self.refused("fetch", idents=["facts:pref." + "a" * 200])
        self.refused("fetch", idents=[5])
        self.refused("fetch", idents="facts:pref.a")
        self.refused("fetch", idents=["store/../x/facts:pref.a"])
        self.refused("commit", peer_gid="a" * 32, baseline={"facts:pref.a": "not a hash"})
        self.refused("commit", peer_gid="nope", baseline={})
        self.refused("forget_apply", run_id="../x", idents=[])
        self.refused("apply_part", run_id="r", part=0, of=1, changes={})
        self.refused("apply_part", run_id="r", part=1, of=1, changes={"facts:pref.a": "no value"})
        self.refused("manifest", types=["secrets"], stores=[None])
        self.refused("create_store", name="a/b")

    def test_a_crafted_markdown_path_cannot_write_outside_the_memory_directory(self):
        change = {"md:../../etc/passwd": {"value": {"path": "../../etc/passwd", "text": "x"}, "expect": None}}
        reply = self.call("apply_part", run_id="r1", part=1, of=1, changes=change)
        self.assertTrue(reply["results"]["md:../../etc/passwd"].startswith("refused"))

    def test_a_valid_hello_works(self):
        self.assertEqual(self.call("hello", peer_gid=None)["gateway_id"], "b" * 32)


if __name__ == "__main__":
    unittest.main()
