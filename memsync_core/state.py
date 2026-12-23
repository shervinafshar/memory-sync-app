"""The tool's own files: atomic writes, modes, a lock, and typed loaders."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any


_GID_RE = re.compile(r"^[0-9a-f]{32}$")


class LockBusy(Exception):
    """Another sync holds the lock."""


def ensure_dir(path: Path) -> Path:
    """Create *path* with mode 700. An existing directory keeps its mode."""
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Write a temp file in the same directory, fsync, then rename over *path*."""
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, obj: Any, mode: int = 0o600) -> None:
    atomic_write_bytes(path, json.dumps(obj, indent=2, sort_keys=True).encode("utf-8"), mode)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class SyncLock:
    """Exclusive, non-blocking flock on sync.lock."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh = None

    def __enter__(self) -> "SyncLock":
        ensure_dir(self.path.parent)
        self._fh = open(self.path, "a+")
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._fh.close()
            self._fh = None
            raise LockBusy("sync already running") from None
        return self

    def __exit__(self, *exc: object) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None


class State:
    """Everything this tool stores for one instance."""

    def __init__(self, root: Path) -> None:
        self.root = root
        ensure_dir(root)

    # -- paths
    @property
    def lock_path(self) -> Path:
        return self.root / "sync.lock"

    @property
    def log_path(self) -> Path:
        return self.root / "sync.log"

    # -- config
    def config(self) -> dict:
        return read_json(self.root / "config.json", {})

    def save_config(self, cfg: dict) -> None:
        atomic_write_json(self.root / "config.json", cfg)

    # -- exclude list
    def excludes(self) -> list[str]:
        try:
            lines = (self.root / "exclude.txt").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]

    def add_exclude(self, pattern: str) -> None:
        current = self.excludes()
        if pattern not in current:
            current.append(pattern)
        atomic_write_bytes(self.root / "exclude.txt", ("\n".join(current) + "\n").encode("utf-8"))

    # -- tombstones: list of {ident, at, instance}
    def tombstones(self) -> list[dict]:
        return read_json(self.root / "tombstones.json", [])

    def save_tombstones(self, items: list[dict]) -> None:
        atomic_write_json(self.root / "tombstones.json", items)

    # -- baselines: {ident: hash}
    def _baseline_path(self, peer_gid: str) -> Path:
        """The baseline file for a peer. The id becomes a file name, so it is checked first."""
        if not isinstance(peer_gid, str) or not _GID_RE.match(peer_gid):
            raise ValueError("a Gateway ID is 32 lowercase hex characters")
        return self.root / "baselines" / f"{peer_gid}.json"

    def baseline(self, peer_gid: str) -> dict[str, str] | None:
        data = read_json(self._baseline_path(peer_gid), None)
        if not isinstance(data, dict) or "items" not in data:
            return None
        return data["items"]

    def save_baseline(self, peer_gid: str, items: dict[str, str]) -> None:
        atomic_write_json(self._baseline_path(peer_gid), {"version": 1, "items": items})

    def baseline_digest(self, peer_gid: str) -> str | None:
        items = self.baseline(peer_gid)
        if items is None:
            return None
        blob = json.dumps(items, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()

    # -- held back: {peer_gid: {ident: {"side": "here"|"peer", "hash": str, "reason": str}}}
    def held(self, peer_gid: str) -> dict:
        return read_json(self.root / "held.json", {}).get(peer_gid, {})

    def save_held(self, peer_gid: str, items: dict) -> None:
        data = read_json(self.root / "held.json", {})
        if items:
            data[peer_gid] = items
        else:
            data.pop(peer_gid, None)
        atomic_write_json(self.root / "held.json", data)

    # -- conflicts
    @property
    def conflicts_dir(self) -> Path:
        return ensure_dir(self.root / "conflicts")

    def pending(self) -> dict:
        """{peer_gid: {ident: record}}"""
        return read_json(self.conflicts_dir / "pending.json", {})

    def save_pending(self, data: dict) -> None:
        atomic_write_json(self.conflicts_dir / "pending.json", data)

    # -- run records: results of a call that must not repeat (forget_runs, apply_runs)
    RUN_RECORDS_KEPT = 50

    def run_record(self, kind: str, run_id: str) -> dict | None:
        rec = read_json(self.root / f"{kind}.json", {}).get(run_id)
        return rec["results"] if isinstance(rec, dict) else None

    def save_run_record(self, kind: str, run_id: str, results: dict) -> None:
        data = read_json(self.root / f"{kind}.json", {})
        data[run_id] = {"results": results, "at": time.time()}
        if len(data) > self.RUN_RECORDS_KEPT:
            newest = sorted(data.items(), key=lambda kv: kv[1].get("at", 0), reverse=True)
            data = dict(newest[: self.RUN_RECORDS_KEPT])
        atomic_write_json(self.root / f"{kind}.json", data)

    # -- parts of an apply that is still arriving
    PART_MAX_AGE = 24 * 3600

    def _parts_dir(self, run_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
            raise ValueError("bad run id")
        return ensure_dir(self.root / "parts" / run_id)

    def save_part(self, run_id: str, part: int, changes: dict) -> None:
        atomic_write_json(self._parts_dir(run_id) / f"{part}.json", changes)

    def parts(self, run_id: str) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for path in self._parts_dir(run_id).glob("*.json"):
            if path.stem.isdigit():
                out[int(path.stem)] = read_json(path, {})
        return out

    def drop_parts(self, run_id: str) -> None:
        shutil.rmtree(self._parts_dir(run_id), ignore_errors=True)

    def purge_old_parts(self) -> None:
        root = self.root / "parts"
        if not root.is_dir():
            return
        for child in root.iterdir():
            try:
                if time.time() - child.stat().st_mtime > self.PART_MAX_AGE:
                    shutil.rmtree(child, ignore_errors=True)
            except OSError:
                pass
