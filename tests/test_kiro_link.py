import asyncio
import contextlib
import json
import tempfile
import unittest
from pathlib import Path

from memsync_backend import kiro_link
from memsync_backend.kiro_link import KiroLink, LinkError


class Enum:
    def __init__(self, value):
        self.value = value


class Inst:
    def __init__(self, id, name):
        self.id, self.name = id, name


class Registry:
    def list(self):
        return [Inst("i1", "spoke"), Inst("i2", "mac")]


class Content:
    def __init__(self, data):
        self.data = data

    async def iter_chunked(self, n):
        for i in range(0, len(self.data), n):
            yield self.data[i : i + n]


class Resp:
    def __init__(self, status, body):
        self.status = status
        self.content = Content(body)


class ProxyRequestError(Exception):
    def __init__(self, code, message, http_status=502):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


class Manager:
    def __init__(self, status=200, body=b"{}", error=None):
        self.calls = []
        self.status_, self.body, self.error = status, body, error

    def status(self, instance_id):
        if instance_id == "i1":
            return type("S", (), {"state": Enum("connected")})()
        return None

    @contextlib.asynccontextmanager
    async def proxy_request(self, instance_id, method, path, *, data=None, content_type=""):
        self.calls.append((instance_id, method, path, data, content_type))
        if self.error:
            raise self.error
        yield Resp(self.status_, self.body)


class State:
    def __init__(self, manager=None, registry=None):
        self.instances_manager = manager
        self.instances_registry = registry


def run(coro):
    return asyncio.run(coro)


class RemotesTest(unittest.TestCase):
    def test_lists_remotes_with_tunnel_state(self):
        link = KiroLink(State(Manager(), Registry()))
        self.assertEqual(
            [(r.id, r.name, r.state) for r in link.remotes()],
            [("i1", "spoke", "connected"), ("i2", "mac", "disconnected")],
        )
        self.assertTrue(link.is_connected("i1"))
        self.assertFalse(link.is_connected("i2"))

    def test_no_registry_means_no_remotes(self):
        self.assertEqual(KiroLink(State()).remotes(), [])

    def test_from_http_app_needs_state(self):
        with self.assertRaises(LinkError):
            KiroLink.from_http_app({})
        self.assertIsInstance(KiroLink.from_http_app({"state": State()}), KiroLink)


class CallTest(unittest.TestCase):
    def link(self, **kw):
        self.mgr = Manager(**kw)
        return KiroLink(State(self.mgr, Registry()))

    def test_posts_json_and_decodes_the_reply(self):
        link = self.link(body=json.dumps({"ok": True}).encode())
        self.assertEqual(run(link.call("i1", "/api/apps/memory-sync/peer/hello", {"a": 1})), {"ok": True})
        iid, method, path, data, ctype = self.mgr.calls[0]
        self.assertEqual((iid, method, path, ctype), ("i1", "POST", "/api/apps/memory-sync/peer/hello", "application/json"))
        self.assertEqual(json.loads(data), {"a": 1})

    def test_missing_plugin_is_named(self):
        for status in (404, 405):
            with self.assertRaises(LinkError) as cm:
                run(self.link(status=status).call("i1", "/p", {}))
            self.assertEqual(cm.exception.code, "plugin_missing")

    def test_refused_credential_and_peer_error(self):
        with self.assertRaises(LinkError) as cm:
            run(self.link(status=403).call("i1", "/p", {}))
        self.assertEqual(cm.exception.code, "credential_refused")
        with self.assertRaises(LinkError) as cm:
            run(self.link(status=500).call("i1", "/p", {}))
        self.assertEqual(cm.exception.code, "peer_error")

    def test_oversize_reply_is_refused(self):
        old = kiro_link.MAX_REPLY_BYTES
        kiro_link.MAX_REPLY_BYTES = 100
        self.addCleanup(setattr, kiro_link, "MAX_REPLY_BYTES", old)
        with self.assertRaises(LinkError) as cm:
            run(self.link(body=b"x" * 500).call("i1", "/p", {}))
        self.assertEqual(cm.exception.code, "reply_too_large")

    def test_reply_that_is_not_a_json_object(self):
        for body in (b"not json", b"[1]"):
            with self.assertRaises(LinkError) as cm:
                run(self.link(body=body).call("i1", "/p", {}))
            self.assertEqual(cm.exception.code, "bad_reply")

    def test_tunnel_errors_become_link_errors_with_their_code(self):
        link = self.link(error=ProxyRequestError("proxy_peer_not_connected", "not connected", 503))
        with self.assertRaises(LinkError) as cm:
            run(link.call("i1", "/p", {}))
        self.assertEqual((cm.exception.code, cm.exception.http_status), ("proxy_peer_not_connected", 503))

    def test_other_errors_do_not_leak_their_text(self):
        with self.assertRaises(LinkError) as cm:
            run(self.link(error=OSError("secret path /x")).call("i1", "/p", {}))
        self.assertEqual(cm.exception.code, "peer_call_failed")
        self.assertNotIn("secret", cm.exception.message)

    def test_manager_off(self):
        with self.assertRaises(LinkError) as cm:
            run(KiroLink(State(None)).call("i1", "/p", {}))
        self.assertEqual(cm.exception.code, "manager_unavailable")


class GatewayIdTest(unittest.TestCase):
    def test_reads_and_checks_the_id(self):
        home = Path(tempfile.mkdtemp())
        (home / "gateway_id").write_text("a" * 32 + "\n")
        self.assertEqual(kiro_link.gateway_id(home), "a" * 32)
        (home / "gateway_id").write_text("short")
        with self.assertRaises(LinkError):
            kiro_link.gateway_id(home)


if __name__ == "__main__":
    unittest.main()
