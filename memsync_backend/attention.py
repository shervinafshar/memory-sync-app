"""Decide when a broken sync or a waiting item deserves a note in Kiro Crew's bell (issue #23).

``Attention.check`` is pure apart from its small state file: it reads the status the page
shows (``Plugin.status()``), is told the time, and returns the notes that are due. The
caller delivers them and then calls ``sent``, so a note that could not be delivered is
offered again at the next check.

Avoiding alert fatigue:

* A Remote that is only a little late (a laptop asleep for a few hours) says nothing. A
  plain failure needs ``FAIL_COUNT`` failures in a row *and* ``FAIL_MIN_AGE`` hours without
  a good sync. A Remote that does not answer at all needs ``UNREACHABLE_AFTER`` hours.
* Something the owner must undo (the Remote was refused, or is set up two-way) will not
  heal by retrying, so ``HARD_COUNT`` failures in a row are enough.
* Waiting conflicts, held-back items and deletes get ``WAIT_AFTER`` hours of grace.
* Each condition notes once, then at most once per ``REMIND_AFTER`` hours while it lasts.
  A change of reason on the same Remote notes at once. A condition that clears is forgotten,
  so a later recurrence gets its own grace period.
* Nothing is noted while the schedule is paused: the owner chose that.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from memsync_core.state import atomic_write_json, read_json

logger = logging.getLogger("kirocrew.app.memory-sync")

HOUR = 3600.0
FAIL_COUNT = 3
FAIL_MIN_AGE = 6 * HOUR
HARD_COUNT = 2
UNREACHABLE_AFTER = 24 * HOUR
WAIT_AFTER = 6 * HOUR
REMIND_AFTER = 24 * HOUR
CHECK_EVERY_SECS = 600

#: The notification channel declared in app.json.
CHANNEL = "attention"
PAGE_URL = "/apps/memory-sync"


@dataclass(frozen=True)
class Alert:
    key: str  # one per condition, e.g. "remote:<id>" or "waiting:<id>"
    reason: str  # which variant of the condition; a change re-notes at once
    title: str
    body: str


def _hours(seconds: float) -> str:
    h = int(seconds // HOUR)
    return f"{h} hours" if h < 48 else f"{h // 24} days"


def _clip(text: str, limit: int = 200) -> str:
    out = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    return out if len(out) <= limit else out[: limit - 1] + "…"


class Attention:
    """State: ``{"since": {key: epoch}, "sent": {key: [reason, epoch]}}`` in one JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> dict:
        data = read_json(self.path, {})
        if not isinstance(data, dict):
            data = {}
        for name in ("since", "sent"):
            if not isinstance(data.get(name), dict):
                data[name] = {}
        return data

    def check(self, status: dict, now: float) -> list[Alert]:
        data = self._load()
        since: dict = data["since"]
        active: dict[str, Alert] = {}
        seen: set[str] = set()
        paused = bool(status.get("paused"))
        for rem in status.get("remotes", []):
            rid, name = rem["id"], rem.get("name") or rem["id"]
            seen.add(f"first:{rid}")
            baseline = rem.get("last_ok") or since.setdefault(f"first:{rid}", now)
            if not paused:
                alert = self._remote_alert(rem, rid, name, now, baseline)
                if alert:
                    active[alert.key] = alert
            waiting = int(rem.get("conflicts") or 0) + int(rem.get("held") or 0)
            wkey = f"waiting:{rid}"
            if waiting and not paused:
                first = since.setdefault(wkey, now)
                if now - first >= WAIT_AFTER:
                    active[wkey] = Alert(
                        wkey, "waiting", f"{name}: {waiting} sync item(s) wait for you",
                        f"Conflicts and held-back items with {name} have been waiting for {_hours(now - first)}. "
                        "Open Memory Sync to decide them.")
        deletes = int(status.get("waiting_deletes") or 0)
        if deletes and not paused:
            first = since.setdefault("waiting:deletes", now)
            if now - first >= WAIT_AFTER:
                active["waiting:deletes"] = Alert(
                    "waiting:deletes", "waiting", f"{deletes} delete(s) wait for your decision",
                    f"Deletions have been waiting for {_hours(now - first)}. Nothing is deleted until you decide.")
        # Forget what no longer applies, so a recurrence starts a fresh grace period.
        for key in list(since):
            if key.startswith("first:"):
                if key not in seen:
                    del since[key]
            elif key.startswith("waiting:") and not self._still_waiting(key, status, paused):
                del since[key]
        for key in list(data["sent"]):
            if key not in active:
                del data["sent"][key]
        atomic_write_json(self.path, data)
        return [a for key, a in sorted(active.items()) if self._due(data["sent"].get(key), a, now)]

    @staticmethod
    def _still_waiting(key: str, status: dict, paused: bool) -> bool:
        if paused:
            return False
        if key == "waiting:deletes":
            return bool(status.get("waiting_deletes"))
        rid = key.split(":", 1)[1]
        rem = next((r for r in status.get("remotes", []) if r["id"] == rid), None)
        return bool(rem and (int(rem.get("conflicts") or 0) + int(rem.get("held") or 0)))

    @staticmethod
    def _due(sent, alert: Alert, now: float) -> bool:
        if not sent:
            return True
        reason, at = sent
        return reason != alert.reason or now - at >= REMIND_AFTER

    @staticmethod
    def _remote_alert(rem: dict, rid: str, name: str, now: float, baseline: float) -> Alert | None:
        key = f"remote:{rid}"
        failures = int(rem.get("failures") or 0)
        last = rem.get("last_run") or {}
        message = _clip(last.get("message", ""))
        silent_for = now - baseline
        hard = last.get("status") == "refused" and not last.get("needs_confirm")
        if hard and failures >= HARD_COUNT:
            return Alert(key, "refused", f"{name}: sync is refused",
                         f"{message or 'The last syncs were refused.'} Retrying will not fix this. "
                         "Open Memory Sync for details.")
        if failures >= FAIL_COUNT and silent_for >= FAIL_MIN_AGE:
            return Alert(key, "failing", f"{name}: sync keeps failing",
                         f"{failures} syncs in a row failed and the last good one was {_hours(silent_for)} ago. "
                         f"Last error: {message or 'none recorded'}")
        if silent_for >= UNREACHABLE_AFTER and rem.get("tunnel") != "connected":
            return Alert(key, "unreachable", f"{name} has not been reachable for {_hours(silent_for)}",
                         "No sync has finished since then. Check that the other instance is running and its "
                         "Remote Crew link is up.")
        return None

    def sent(self, alert: Alert, now: float) -> None:
        data = self._load()
        data["sent"][alert.key] = [alert.reason, now]
        atomic_write_json(self.path, data)


async def run_attention(plugin, clock, sleep=asyncio.sleep, every: float = CHECK_EVERY_SECS):
    """Every *every* seconds, note what is due. Stops only when cancelled."""
    while True:
        try:
            alerts = await asyncio.to_thread(plugin.attention_due)
            for alert in alerts:
                try:
                    plugin.link.push_note(CHANNEL, alert.title, alert.body, url=PAGE_URL, group_key=alert.key)
                except Exception:
                    logger.warning("memory-sync: could not post a note for %s", alert.key, exc_info=True)
                    continue
                plugin.attention.sent(alert, clock())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("memory-sync: attention check failed")
        await sleep(every)
