"""Scale and soak benchmark for the sync engine, run against the stub Kiro Crew.

Not part of `python run_tests.py` (it is slow at full size). Run it with

    python -m tests.bench.soak                 # full size
    SOAK_FACTS=300 SOAK_EPISODES=300 SOAK_DOC_MB=1 python -m tests.bench.soak   # smoke

It builds one big instance, syncs it to an empty one, and checks:
  * both sides hold the same data afterwards, and a second sync changes nothing;
  * the batch splits into parts of at most 512 KiB with nothing lost, and an item
    larger than one part is reported, not dropped silently;
  * no single endpoint call, and not the whole sync, runs past the limits the
    transport has (300 s per call, 600 s spoke lease);
  * peak resident memory of this process stays under SOAK_MAX_RSS_MB.

What it does not cover: real gateway memory/CPU. The stub is a Python process
that keeps the store in one JSON file, so the numbers measure this tool's own
work (snapshot, diff, split, apply), not Kiro Crew's.
Exit status is 1 when a check fails; the numbers are printed as JSON either way.
"""

from __future__ import annotations

import json
import os
import resource
import sys
import time

from memsync_core import engine
from memsync_core.conflicts import ConflictStore
from memsync_core.endpoint import LocalEndpoint
from memsync_core.parts import MAX_PART_BYTES, split_changes
from memsync_core.state import State
from tests.helpers import FakeInstance

CALL_LIMIT_S = 300
LEASE_LIMIT_S = 600


def _env(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


class Timed:
    """Wrap an endpoint and record the slowest call."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.slowest = ("", 0.0)

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def run(*a, **kw):
            t = time.monotonic()
            try:
                return attr(*a, **kw)
            finally:
                took = time.monotonic() - t
                if took > self.slowest[1]:
                    self.slowest = (name, took)

        return run


def _peak_rss_mb() -> float:
    kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return kb / 1024 if sys.platform != "darwin" else kb / (1024 * 1024)


def main() -> int:
    facts = _env("SOAK_FACTS", 5000)
    episodes = _env("SOAK_EPISODES", 5000)
    md_files = _env("SOAK_MD_FILES", 50)
    doc_mb = _env("SOAK_DOC_MB", 4)
    max_rss = _env("SOAK_MAX_RSS_MB", 1024)
    failures: list[str] = []
    out: dict = {"facts": facts, "episodes": episodes, "md_files": md_files, "doc_mb": doc_mb}

    a, b = FakeInstance("a" * 32), FakeInstance("b" * 32)
    try:
        t0 = time.monotonic()
        db = a.db()
        st = db["stores"][""]
        for i in range(facts):
            st["semantic"].append({"key": f"pref.soak_{i:06d}", "value_json": json.dumps(f"value {i} " + "word " * 40),
                                   "confidence": 0.9, "source": "soak", "updated_at": "2026-01-01T00:00:00", "is_deleted": 0})
        for i in range(episodes):
            st["episodic"].append({"id": f"e{i:06d}", "text": f"episode {i} " + "text " * 60, "tags": "[]",
                                   "importance": 0.5, "created_at": "2026-01-01T00:00:00"})
        a.set_db(db)
        for i in range(md_files):
            a.write_md(f"history/2025-{1 + i // 28:02d}-{1 + i % 28:02d}.md", f"# File {i}\n" + "line of notes\n" * 2000)
        out["seed_s"] = round(time.monotonic() - t0, 2)

        sa = State(a.tool_home / a.gid)
        sb = State(b.tool_home / b.gid)
        ea = Timed(LocalEndpoint(a.gid, a.home, sa, a.kirocrew))
        eb = Timed(LocalEndpoint(b.gid, b.home, sb, b.kirocrew))
        cs = ConflictStore(sa)
        opts = engine.Options(peer_name="spoke", yes=True)

        t = time.monotonic()
        first = engine.sync(ea, eb, sa, cs, a.gid, opts)
        out["first_sync_s"] = round(time.monotonic() - t, 2)
        t = time.monotonic()
        again = engine.sync(ea, eb, sa, cs, a.gid, opts)
        out["second_sync_s"] = round(time.monotonic() - t, 2)

        got = b.facts()
        if len(got) != facts:
            failures.append(f"facts on the second instance: {len(got)}, expected {facts}")
        if len(b.db()["stores"][""]["episodic"]) != episodes:
            failures.append("episode count differs after the first sync")
        last = f"history/2025-{1 + (md_files - 1) // 28:02d}-{1 + (md_files - 1) % 28:02d}.md"
        if md_files and b.read_md(last) != a.read_md(last):
            failures.append("a markdown file differs after the first sync")
        if not again.in_sync or again.changed:
            failures.append(f"second sync was not a no-op (changed={again.changed})")
        out["items_moved"] = first.changed

        slow = max(ea.slowest, eb.slowest, key=lambda x: x[1])
        out["slowest_call"] = {"name": slow[0], "seconds": round(slow[1], 2)}
        if slow[1] > CALL_LIMIT_S:
            failures.append(f"call {slow[0]} took {slow[1]:.0f}s, over the {CALL_LIMIT_S}s per-call limit")
        if out["first_sync_s"] > LEASE_LIMIT_S:
            failures.append(f"first sync took {out['first_sync_s']}s, over the {LEASE_LIMIT_S}s spoke lease")

        # Part splitting over everything the first sync moved, plus an oversized document.
        idents = list(ea.manifest(["facts", "episodes", "md"], [None]))
        changes = {k: {"value": v} for k, v in ea.fetch(idents).items()}
        parts, too_large = split_changes(changes)
        sizes = [len(json.dumps(p, sort_keys=True).encode()) for p in parts]
        out["parts"] = {"count": len(parts), "largest_bytes": max(sizes) if sizes else 0, "limit_bytes": MAX_PART_BYTES}
        if sizes and max(sizes) > MAX_PART_BYTES + 1024:
            failures.append("a part is far over the part limit")
        if sum(len(p) for p in parts) + len(too_large) != len(changes):
            failures.append("part splitting lost or duplicated items")
        huge = {"kb:agent/huge": {"value": {"items": ["z" * 1024] * (doc_mb * 1024)}}, **changes}
        parts2, too_large2 = split_changes(huge)
        out["oversized_doc"] = {"mb": doc_mb, "reported_too_large": too_large2 == ["kb:agent/huge"] if doc_mb * 1024 > MAX_PART_BYTES // 1024 else None}
        if doc_mb * 1024 * 1024 > MAX_PART_BYTES and too_large2 != ["kb:agent/huge"]:
            failures.append("an item over the part limit was not reported as too large")
        if sum(len(p) for p in parts2) != len(changes):
            failures.append("splitting with an oversized item dropped other items")
    finally:
        out["peak_rss_mb"] = round(_peak_rss_mb(), 1)
        a.cleanup()
        b.cleanup()
    if out["peak_rss_mb"] > max_rss:
        failures.append(f"peak memory {out['peak_rss_mb']} MB is over {max_rss} MB")
    out["failures"] = failures
    print(json.dumps(out, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
