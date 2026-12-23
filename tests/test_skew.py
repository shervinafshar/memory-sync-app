"""Hub and spoke on different versions: what a rolling upgrade looks like."""

import json
import unittest

from memsync_backend import peer_ops
from memsync_backend.kiro_link import LinkError
from memsync_core import PROTOCOL_VERSION, incompatible_message
from tests import test_plugin


class SkewLink(test_plugin.FakeLink):
    """A hub's link to a spoke running another version of the plugin."""

    def __init__(self, instance):
        super().__init__(instance)
        self.spoke_protocol = PROTOCOL_VERSION
        self.spoke_tool = "0.0.1"
        self.spoke_lacks = set()  # operations an older spoke does not have
        self.seen = []

    async def call(self, rid, path, body):
        op = path.rsplit("/", 1)[1]
        self.seen.append(op)
        if op in self.spoke_lacks:
            raise LinkError("unknown_op", "there is no such operation", 404)
        if op != "hello" and body.get("protocol") != self.spoke_protocol:
            raise LinkError("protocol_mismatch", "the spoke refused the protocol", 409)
        reply = await super().call(rid, path, body)
        if op == "hello":
            reply = {**reply, "protocol": self.spoke_protocol, "tool_version": self.spoke_tool}
        return reply


class SkewCase(test_plugin.PluginCase):
    def setUp(self):
        super().setUp()
        self.hub_link.__class__ = SkewLink  # the hub's side of the tunnel
        self.hub_link.spoke_protocol = PROTOCOL_VERSION
        self.hub_link.spoke_tool = "0.0.1"
        self.hub_link.spoke_lacks = set()
        self.hub_link.seen = []
        self.hub_i.add_fact("pref.a", "x")


class HubSpokeSkewTest(SkewCase):
    def test_same_version_syncs(self):
        self.assertEqual(self.hub.run("spoke")["status"], "ok")

    def test_newer_hub_with_an_older_spoke_changes_nothing_and_says_to_upgrade_the_spoke(self):
        self.hub_link.spoke_protocol = PROTOCOL_VERSION - 1
        out = self.hub.run("spoke")
        self.assertEqual(out["status"], "refused")
        self.assertTrue(out["incompatible"])
        self.assertIn("Update Memory Sync on spoke", out["message"])
        self.assertIn("kirocrew app update memory-sync", out["message"])
        self.assertEqual(self.spoke_i.facts(), {})
        self.assertNotIn("apply_part", self.hub_link.seen)

    def test_older_hub_with_a_newer_spoke_says_to_upgrade_this_instance(self):
        self.hub_link.spoke_protocol = PROTOCOL_VERSION + 1
        out = self.hub.run("spoke")
        self.assertEqual(out["status"], "refused")
        self.assertTrue(out["incompatible"])
        self.assertIn("Update Memory Sync here", out["message"])
        self.assertIn(f"protocol {PROTOCOL_VERSION + 1}", out["message"])
        self.assertEqual(self.spoke_i.facts(), {})

    def test_a_spoke_that_sends_no_protocol_at_all_is_incompatible(self):
        self.hub_link.spoke_protocol = None
        out = self.hub.run("spoke")
        self.assertTrue(out["incompatible"])
        self.assertIn("no protocol version", out["message"])

    def test_the_refusal_shows_on_the_page_and_does_not_count_as_a_plain_failure(self):
        self.hub_link.spoke_protocol = PROTOCOL_VERSION + 1
        self.hub.run("spoke")
        last = self.hub.status()["remotes"][0]["last_run"]
        self.assertTrue(last["incompatible"])
        self.assertEqual(last["status"], "refused")

    def test_after_the_upgrade_the_next_sync_works(self):
        self.hub_link.spoke_protocol = PROTOCOL_VERSION + 1
        self.hub.run("spoke")
        self.hub_link.spoke_protocol = PROTOCOL_VERSION
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        self.assertEqual(self.spoke_i.facts()["pref.a"], "x")

    def test_a_spoke_that_refuses_a_later_call_by_protocol_is_also_incompatible(self):
        self.hub_link.spoke_protocol = PROTOCOL_VERSION
        orig = self.hub_link.call

        async def flip(rid, path, body):
            if path.endswith("/manifest"):
                raise LinkError("protocol_mismatch", "this side speaks another protocol", 409)
            return await orig(rid, path, body)

        self.hub_link.call = flip
        out = self.hub.run("spoke")
        self.assertEqual(out["status"], "refused")
        self.assertTrue(out["incompatible"])

    def test_an_older_spoke_without_end_still_completes_a_dry_run(self):
        # the hub sends `end` after a run that did not commit; a spoke without it must not break the run
        self.hub_link.spoke_lacks = {"end"}
        out = self.hub.run("spoke", dry_run=True)
        self.assertEqual(out["status"], "ok")
        self.assertIn("end", self.hub_link.seen)
        self.assertEqual(self.spoke_i.facts(), {})

    def test_an_older_spoke_without_end_still_syncs_for_real(self):
        self.hub_link.spoke_lacks = {"end"}
        self.assertEqual(self.hub.run("spoke")["status"], "ok")
        self.assertEqual(self.spoke_i.facts()["pref.a"], "x")


class SpokeSideTest(SkewCase):
    def test_a_spoke_refuses_a_call_from_another_protocol_and_hello_still_answers(self):
        reply = self.spoke.serve_peer("hello", {"protocol": PROTOCOL_VERSION + 1})
        self.assertEqual(reply["protocol"], PROTOCOL_VERSION)  # lets the hub see the version and decide
        with self.assertRaises(peer_ops.PeerOpError) as cm:
            self.spoke.serve_peer("manifest", {"protocol": PROTOCOL_VERSION + 1, "types": ["facts"], "stores": [None]})
        self.assertEqual((cm.exception.code, cm.exception.status), ("protocol_mismatch", 409))
        self.assertIn("Update Memory Sync", cm.exception.message)

    def test_a_call_with_no_protocol_is_refused(self):
        with self.assertRaises(peer_ops.PeerOpError) as cm:
            self.spoke.serve_peer("manifest", {"types": ["facts"], "stores": [None]})
        self.assertEqual(cm.exception.code, "protocol_mismatch")


class MessageTest(unittest.TestCase):
    def test_older_peer_means_upgrade_there(self):
        msg = incompatible_message(PROTOCOL_VERSION - 1, "laptop", "0.0.9")
        self.assertIn("on laptop", msg)
        self.assertIn("Memory Sync 0.0.9", msg)

    def test_newer_peer_means_upgrade_here(self):
        self.assertIn("here", incompatible_message(PROTOCOL_VERSION + 1, "laptop"))

    def test_the_message_is_json_safe_plain_text(self):
        json.dumps(incompatible_message(None))


if __name__ == "__main__":
    unittest.main()
