"""When each chosen Remote is due for a sync (design 3.8).

``Schedule`` is pure: it reads and writes the plugin config and is told the time, so tests
use a fake clock. ``run_loop`` is the asyncio task ``on_startup`` starts.
"""

from __future__ import annotations

import asyncio
import logging

DEFAULT_INTERVAL_MIN = 60
MIN_INTERVAL_MIN = 5
MAX_INTERVAL_MIN = 7 * 24 * 60
WAKE_SECS = 30
BACKOFF_BASE_MIN = 5

logger = logging.getLogger("kirocrew.app.memory-sync")


def backoff_minutes(interval_min: int, failures: int) -> int:
    """``min(interval, 5 * 2^(n-1))`` minutes after the n-th failure in a row."""
    if failures <= 0:
        return interval_min
    return min(interval_min, BACKOFF_BASE_MIN * 2 ** min(failures - 1, 20))


class Schedule:
    """The schedule part of the plugin config.

    Config keys: ``remotes`` ({id: {"name"}}), ``interval_min``, ``paused``,
    ``next_run`` ({id: epoch seconds}), ``failures`` ({id: count}), ``last_ok`` ({id: epoch}).
    """

    def __init__(self, load, save) -> None:
        self._load, self._save = load, save

    def config(self) -> dict:
        cfg = dict(self._load() or {})
        cfg.setdefault("remotes", {})
        cfg.setdefault("interval_min", DEFAULT_INTERVAL_MIN)
        cfg.setdefault("paused", False)
        cfg.setdefault("next_run", {})
        cfg.setdefault("failures", {})
        cfg.setdefault("last_ok", {})
        return cfg

    def set_interval(self, minutes: int) -> None:
        if (not isinstance(minutes, int) or isinstance(minutes, bool)
                or not MIN_INTERVAL_MIN <= minutes <= MAX_INTERVAL_MIN):
            raise ValueError(
                f"the interval must be a whole number of minutes from {MIN_INTERVAL_MIN} to {MAX_INTERVAL_MIN}")
        cfg = self.config()
        cfg["interval_min"] = minutes
        # The new interval counts from each Remote's last good sync, so a shorter one takes
        # effect now instead of after the old wait. A Remote in backoff keeps its retry time.
        for rid in cfg["remotes"]:
            last = cfg["last_ok"].get(rid)
            if last and not cfg["failures"].get(rid):
                cfg["next_run"][rid] = last + 60 * minutes
        self._save(cfg)

    def set_paused(self, paused: bool) -> None:
        cfg = self.config()
        cfg["paused"] = bool(paused)
        self._save(cfg)

    def set_remotes(self, remotes: dict[str, str], now: float) -> None:
        """Choose the Remotes to sync with (id -> name). A new one is due at once."""
        cfg = self.config()
        cfg["remotes"] = {rid: {"name": name} for rid, name in remotes.items()}
        for rid in remotes:
            cfg["next_run"].setdefault(rid, now)
        for table in ("next_run", "failures"):
            cfg[table] = {rid: v for rid, v in cfg[table].items() if rid in remotes}
        self._save(cfg)

    def due(self, now: float, connected) -> list[tuple[str, str]]:
        """Remotes whose next run is due and whose tunnel is connected: (id, name)."""
        cfg = self.config()
        if cfg["paused"]:
            return []
        out = []
        for rid, rec in sorted(cfg["remotes"].items()):
            if cfg["next_run"].get(rid, now) <= now and connected(rid):
                out.append((rid, rec.get("name", rid)))
        return out

    def postpone(self, remote_id: str, now: float) -> None:
        """Try again one interval from now, without counting a failure (it waits for the owner)."""
        cfg = self.config()
        cfg["next_run"][remote_id] = now + 60 * cfg["interval_min"]
        self._save(cfg)

    def finished(self, remote_id: str, ok: bool, now: float) -> None:
        """Record a run's outcome and set the next due time (with backoff after failures)."""
        cfg = self.config()
        failures = 0 if ok else cfg["failures"].get(remote_id, 0) + 1
        cfg["failures"][remote_id] = failures
        if ok:
            cfg["last_ok"][remote_id] = now
        cfg["next_run"][remote_id] = now + 60 * backoff_minutes(cfg["interval_min"], failures)
        self._save(cfg)


async def run_loop(schedule: Schedule, connected, run_one, clock, sleep=asyncio.sleep, wake: float = WAKE_SECS):
    """Wake every *wake* seconds and run each due Remote, one at a time.

    ``run_one(remote_id, name)`` is a coroutine returning True (ok), False (failed) or
    None (busy: try again at the next wake). A run that raises counts as failed. The loop
    stops only when it is cancelled.
    """
    while True:
        try:
            for rid, name in schedule.due(clock(), connected):
                try:
                    ok = await run_one(rid, name)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("memory-sync: scheduled run for %s failed", rid)
                    ok = False
                if ok is not None:
                    schedule.finished(rid, bool(ok), clock())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("memory-sync: scheduler wake failed")
        await sleep(wake)
