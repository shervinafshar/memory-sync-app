"""Route checks: owner-only on every route, body limits, error mapping (task 8.2).

Needs aiohttp, so it runs under the Python that runs Kiro Crew (which has it) and in CI.
It is skipped where aiohttp is missing.
"""

import asyncio
import json
import unittest

try:
    import aiohttp  # noqa: F401
except ImportError:  # pragma: no cover
    aiohttp = None


class FakeContent:
    """Hands the body over in small pieces, as a real connection does for a large body."""

    PIECE = 1000

    def __init__(self, data: bytes):
        self.data = data

    async def read(self, n=-1):
        # Like aiohttp: only what has "arrived", never the whole body at once.
        return self.data[: min(self.PIECE, len(self.data) if n < 0 else n)]

    async def iter_chunked(self, n):
        step = min(n, self.PIECE)
        for i in range(0, len(self.data), step):
            yield self.data[i : i + step]


class FakeRequest:
    def __init__(self, method, path, body=b"", query=None):
        self.method, self.path = method, path
        self.content = FakeContent(body)
        self.query = query or {}


class Audit:
    def __init__(self):
        self.rows = []

    def record(self, operation, outcome, resources="", error=""):
        self.rows.append((operation, outcome, resources))


@unittest.skipIf(aiohttp is None, "aiohttp is not installed")
class RoutesTest(unittest.TestCase):
    def setUp(self):
        from memsync_backend import hooks, kiro_link, routes

        self.routes = routes
        self.ctx = type("Ctx", (), {"audit": Audit(), "data_dir": "/nonexistent", "http_app": None})()
        self.owner = True
        self._old_owner = kiro_link.is_owner
        kiro_link.is_owner = lambda request: self.owner
        self.addCleanup(setattr, kiro_link, "is_owner", self._old_owner)

        class FakePlugin:
            def status(self):
                return {"ok": True}

            def serve_peer(self, op, body):
                return {"op": op, "body": body}

            def run(self, remote, dry_run=False, confirm_large=False):
                from memsync_backend.plugin import PluginError

                raise PluginError("unknown_remote", "that Remote is not chosen for sync", 404)

        self._old_get = hooks._plugin
        hooks._plugin = FakePlugin()
        self.addCleanup(setattr, hooks, "_plugin", self._old_get)
        self.table = {(r.method, r.path): r.handler for r in routes.register_routes(self.ctx)}

    def call(self, method, path, body=b"", query=None):
        resp = asyncio.run(self.table[(method, path)](FakeRequest(method, path, body, query), self.ctx))
        return resp.status, json.loads(resp.body.decode())

    def test_every_route_refuses_a_non_owner_and_audits_it(self):
        self.owner = False
        for (method, path) in self.table:
            status, body = self.call(method, path, b"{}")
            self.assertEqual((status, body["code"]), (403, "owner_only"), path)
        self.assertEqual(len(self.ctx.audit.rows), len(self.table))
        self.assertTrue(all(r[1] == "denied" for r in self.ctx.audit.rows))

    def test_no_route_sits_on_a_path_kiro_crew_answers_itself(self):
        for (_method, path) in self.table:
            first = path.strip("/").split("/", 1)[0]
            self.assertNotIn(first, self.routes.RESERVED_FIRST_SEGMENTS, path)

    def test_every_peer_op_has_a_route(self):
        from memsync_backend import peer_ops

        for op in peer_ops.OPS:
            self.assertIn(("POST", f"/peer/{op}"), self.table)

    def test_owner_gets_answers(self):
        self.assertEqual(self.call("GET", "/status"), (200, {"ok": True}))
        status, body = self.call("POST", "/peer/hello", b'{"protocol": 1}')
        self.assertEqual((status, body["op"]), (200, "hello"))

    def test_plugin_errors_keep_their_code_and_status(self):
        status, body = self.call("POST", "/run", b'{"remote": "x"}')
        self.assertEqual((status, body["code"]), (404, "unknown_remote"))

    def test_a_body_that_arrives_in_many_pieces_is_read_whole(self):
        baseline = {f"facts:pref.k{n}": "a" * 64 for n in range(3000)}
        raw = json.dumps({"protocol": 1, "peer_gid": "a" * 32, "baseline": baseline}).encode()
        self.assertGreater(len(raw), 100 * FakeContent.PIECE)
        status, body = self.call("POST", "/peer/commit", raw)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["body"]["baseline"]), 3000)

    def test_bad_bodies_are_refused(self):
        for raw in (b"not json", b"[1, 2]", b"\xff\xfe"):
            status, body = self.call("POST", "/peer/hello", raw)
            self.assertEqual((status, body["code"]), (400, "bad_request"))
        status, _ = self.call("POST", "/run", b"{}")
        self.assertEqual(status, 400)

    def test_an_oversize_body_is_refused(self):
        big = b'{"pad": "' + b"x" * (self.routes.MAX_BODY + 10) + b'"}'
        status, body = self.call("POST", "/peer/apply_part", big)
        self.assertEqual((status, body["code"]), (413, "too_large"))

    def test_an_unexpected_error_does_not_leak_its_text(self):
        from memsync_backend import hooks

        class Broken:
            def status(self):
                raise RuntimeError("/secret/path")

        hooks._plugin = Broken()
        status, body = self.call("GET", "/status")
        self.assertEqual(status, 500)
        self.assertNotIn("secret", body["error"])


if __name__ == "__main__":
    unittest.main()
