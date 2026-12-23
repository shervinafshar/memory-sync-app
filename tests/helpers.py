"""Shared test helpers: temporary instances backed by the stub kirocrew."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from memsync_core.kirocrew import Kirocrew

STUB = Path(__file__).with_name("stub_kirocrew.py")


class FakeInstance:
    """A throwaway Kiro Crew home plus a stub `kirocrew` bound to it."""

    def __init__(self, gid: str = "a" * 32) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="msync-test-"))
        self.home = self.root / "crew"
        self.home.mkdir()
        (self.home / "gateway_id").write_text(gid + "\n")
        self.memory_dir = self.home / "workspace" / "memory"
        (self.memory_dir / "history").mkdir(parents=True)
        self.tool_home = self.root / "tool"
        self.db_path = self.root / "stub.json"
        self.db_path.write_text(json.dumps({"stores": {"": {"semantic": [], "episodic": []}}}))
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        exe = bin_dir / "kirocrew"
        exe.write_text("#!%s\nimport os, sys\nsys.path.insert(0, %r)\nimport stub_kirocrew\nsys.exit(stub_kirocrew.main(sys.argv[1:]))\n" % (sys.executable, str(STUB.parent)))
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        self.exe = str(exe)
        self.gid = gid
        self.kirocrew = Kirocrew(home=self.home, exe=self.exe)
        self.kirocrew.env["STUB_DB"] = str(self.db_path)

    def db(self) -> dict:
        return json.loads(self.db_path.read_text())

    def set_db(self, db: dict) -> None:
        self.db_path.write_text(json.dumps(db))

    def add_fact(self, key: str, value, store: str = "", confidence: float = 0.9) -> None:
        db = self.db()
        st = db["stores"].setdefault(store, {"semantic": [], "episodic": []})
        st["semantic"] = [r for r in st["semantic"] if r["key"] != key]
        st["semantic"].append(
            {"key": key, "value_json": json.dumps(value), "confidence": confidence, "source": "test",
             "updated_at": "2026-01-01T00:00:00", "is_deleted": 0}
        )
        self.set_db(db)

    def add_episode(self, text: str, store: str = "") -> None:
        db = self.db()
        st = db["stores"].setdefault(store, {"semantic": [], "episodic": []})
        st["episodic"].append({"id": "e%d" % len(st["episodic"]), "text": text, "tags": "[]",
                               "importance": 0.5, "created_at": "2026-01-01T00:00:00"})
        self.set_db(db)

    def facts(self, store: str = "") -> dict:
        st = self.db()["stores"].get(store, {"semantic": []})
        return {r["key"]: json.loads(r["value_json"]) for r in st["semantic"]}

    def write_md(self, rel: str, text: str) -> None:
        path = self.memory_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def read_md(self, rel: str) -> str:
        return (self.memory_dir / rel).read_text()

    def forget(self, key: str) -> int:
        """Delete one key in the stub store, as the plugin's in-process delete would."""
        return self.kirocrew._run(["memory", "forget", key], check=False).returncode

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
