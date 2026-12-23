"""HTTP routes under ``/api/apps/memory-sync`` (design 3.2 and 5).

Every route is owner-only. Bodies are JSON objects of at most ``MAX_BODY`` bytes. Item
identifiers travel in bodies, not in paths, because they hold ``:`` and ``/``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Callable

from aiohttp import web

from memsync_backend import kiro_link, peer_ops
from memsync_backend.hooks import get_plugin
from memsync_backend.kiro_link import LinkError
from memsync_backend.plugin import PluginError

MAX_BODY = 8 * 1024 * 1024

#: Paths Kiro Crew answers itself in every app's namespace (docs/apps.md: `config`,
#: `enable`, `kiro`). A plugin route on one of them is never reached.
RESERVED_FIRST_SEGMENTS = frozenset({"config", "enable", "kiro"})


@dataclass
class Route:
    method: str
    path: str
    handler: Callable[..., Any]


def _error(code: str, message: str, status: int) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _refused(ctx, request, why: str) -> web.Response:
    audit = getattr(ctx, "audit", None)
    if audit is not None:
        try:
            audit.record("memory_sync.route", "denied", resources=request.path, error=why)
        except Exception:
            pass
    return _error("owner_only", "this route is for the owner only", 403)


async def _body(request) -> dict:
    # Read to the end. `content.read(n)` returns only what has arrived so far, so a large
    # body (a commit with every agreed hash) would be cut short.
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.content.iter_chunked(65536):
        total += len(chunk)
        if total > MAX_BODY:
            raise PluginError("too_large", "the request body is too large", 413)
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise PluginError("bad_request", "the body is not JSON") from None
    if not isinstance(data, dict):
        raise PluginError("bad_request", "the body must be a JSON object")
    return data


def _str(body: dict, name: str) -> str:
    value = body.get(name)
    if not isinstance(value, str) or not value or len(value) > 300:
        raise PluginError("bad_request", f"`{name}` is required")
    return value


def handler(fn):
    """Owner check, body parsing, blocking work off the loop, and error mapping."""

    async def wrapped(request, ctx):
        if not kiro_link.is_owner(request):
            return _refused(ctx, request, "not the owner")
        try:
            plugin = get_plugin(ctx)
            body = await _body(request) if request.method in ("POST", "PUT") else dict(request.query)
            result = await asyncio.to_thread(fn, plugin, body)
            return web.json_response(result)
        except PluginError as exc:
            return _error(exc.code, exc.message, exc.status)
        except peer_ops.PeerOpError as exc:
            return _error(exc.code, exc.message, exc.status)
        except LinkError as exc:
            return _error(exc.code, exc.message, exc.http_status)
        except Exception as exc:
            return _error("internal", f"the plugin hit an error: {type(exc).__name__}", 500)

    return wrapped


# -- UI routes
def _status(p, b):
    return p.status()


def _remotes(p, b):
    return {"remotes": p.available_remotes()}


def _config(p, b):
    return p.set_config(b)


def _run(p, b):
    return p.run(_str(b, "remote"), dry_run=bool(b.get("dry_run")), confirm_large=b.get("confirm_large") is True)


def _conflicts(p, b):
    return {"conflicts": p.conflict_views(_str(b, "remote"))}


def _resolve(p, b):
    return p.resolve_conflict(_str(b, "remote"), _str(b, "ident"), _str(b, "choice"))


def _deletes(p, b):
    return {"deletes": p.delete_list()}


def _delete(p, b):
    return p.delete(_str(b, "ident"))


def _delete_decide(p, b):
    return p.decide_delete(_str(b, "ident"), _str(b, "decision"))


def _held(p, b):
    return {"held": p.held_list(_str(b, "remote"))}


def _held_decide(p, b):
    return p.decide_held(_str(b, "remote"), _str(b, "ident"), _str(b, "decision"))


def _kb_archives(p, b):
    return {"archives": p.kb_archive_list()}


def _kb_restore(p, b):
    return p.kb_archive_restore(_str(b, "name"))


def _peer(op):
    def run(p, b):
        return p.serve_peer(op, b)

    return run


def register_routes(ctx):
    routes = [
        Route("GET", "/status", handler(_status)),
        Route("GET", "/remotes", handler(_remotes)),
        Route("PUT", "/settings", handler(_config)),
        Route("POST", "/run", handler(_run)),
        Route("GET", "/conflicts", handler(_conflicts)),
        Route("POST", "/conflicts/resolve", handler(_resolve)),
        Route("GET", "/deletes", handler(_deletes)),
        Route("POST", "/deletes", handler(_delete)),
        Route("POST", "/deletes/decide", handler(_delete_decide)),
        Route("GET", "/held", handler(_held)),
        Route("POST", "/held/decide", handler(_held_decide)),
        Route("GET", "/kb-archives", handler(_kb_archives)),
        Route("POST", "/kb-archives/restore", handler(_kb_restore)),
    ]
    for op in peer_ops.OPS:
        routes.append(Route("POST", f"/peer/{op}", handler(_peer(op))))
    return routes
