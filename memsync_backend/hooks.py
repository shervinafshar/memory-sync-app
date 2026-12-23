"""Gateway lifecycle hooks: build the plugin and run its schedule (design 3.8)."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from memsync_backend import attention, scheduler
from memsync_backend.kiro_link import KiroLink

logger = logging.getLogger("kirocrew.app.memory-sync")

_plugin = None
_task: asyncio.Task | None = None
_attention_task: asyncio.Task | None = None


def get_plugin(ctx):
    """The one Plugin for this gateway process, built on first use."""
    global _plugin
    if _plugin is None:
        from memsync_backend import compat
        from memsync_backend.kiro_link import LinkError
        from memsync_backend.plugin import Plugin

        message = compat.problem()
        if message:
            raise LinkError("kiro_crew_version", message, 503)

        _plugin = Plugin(Path(ctx.data_dir), KiroLink.from_http_app(ctx.http_app), asyncio.get_running_loop(),
                         audit=getattr(ctx, "audit", None))
    return _plugin


async def on_startup(ctx) -> None:
    global _task, _attention_task
    try:
        plugin = get_plugin(ctx)
    except Exception:
        # No gateway id yet, or no dashboard state: the routes say why when the page opens.
        logger.exception("memory-sync: could not start")
        return
    _task = asyncio.get_running_loop().create_task(
        scheduler.run_loop(plugin.schedule, plugin.link.is_connected, plugin.scheduled_run, time.time)
    )
    _attention_task = asyncio.get_running_loop().create_task(attention.run_attention(plugin, time.time))


async def on_shutdown(ctx) -> None:
    """Stop the schedule. A run already in a worker thread finishes its current call."""
    global _task, _attention_task, _plugin
    for task in (_task, _attention_task):
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
    _task = _attention_task = None
    _plugin = None
