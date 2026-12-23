"""The only module that runs the `kirocrew` command.

Arguments are always passed as a list, never through a shell.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path


class KirocrewError(Exception):
    """A kirocrew command failed."""


class ExportTruncated(KirocrewError):
    """The export cut a list that holds items (semantic or episodic)."""


_TRUNC_RE = re.compile(r"exported (\d+) of (\d+) (\w+)")
_COUNT_RE = {
    "semantic": re.compile(r"Semantic:\s+(\d+)"),
    "episodic": re.compile(r"Episodic:\s+(\d+)"),
    "skipped": re.compile(r"Skipped:\s+(\d+)"),
}
_FINDING_RE = re.compile(r"^\s*\[(\w+)\]\s+(.*)$")
_REJECT_RE = re.compile(r"Semantic write rejected for '([^']+)': (.+)")


class Kirocrew:
    def __init__(self, home: Path | None = None, exe: str = "kirocrew", timeout: int = 600,
                 env: dict | None = None) -> None:
        self.exe = exe
        self.timeout = timeout
        self.env = dict(os.environ if env is None else env)
        if home is not None:
            self.env["KIROCREW_HOME"] = str(home)

    def _run(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(
                [self.exe, *args],
                capture_output=True,
                text=True,
                env=self.env,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            raise KirocrewError(f"`kirocrew {' '.join(args)}` did not finish in {self.timeout} s") from None
        except OSError as exc:
            raise KirocrewError(f"`{self.exe}` could not be run: {exc.strerror or type(exc).__name__}") from None
        if check and proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise KirocrewError(f"`kirocrew {' '.join(args)}` failed ({proc.returncode}): {tail}")
        return proc

    def export(self, store: str | None = None, include_markdown: bool = False) -> dict:
        args = ["memory", "export"]
        if store:
            args += ["--store", store]
        if include_markdown:
            args.append("--include-markdown")
        proc = self._run(args)
        for shown, total, kind in _TRUNC_RE.findall(proc.stderr or ""):
            if kind in ("semantic", "episodic"):
                raise ExportTruncated(
                    f"kirocrew cut the {kind} export at {shown} of {total}. A short list would "
                    "look like deletions, so the sync stops."
                )
        try:
            data = json.loads(proc.stdout)
        except ValueError as exc:
            raise KirocrewError(f"`kirocrew memory export` did not print JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise KirocrewError("`kirocrew memory export` did not print a JSON object")
        return data

    def import_file(self, path: Path, store: str | None = None) -> dict:
        args = ["-v", "memory", "import"]
        if store:
            args += ["--store", store]
        args.append(str(path))
        proc = self._run(args, check=False)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        counts = {k: int((rx.search(out) or [None, "0"])[1]) for k, rx in _COUNT_RE.items()}
        counts["returncode"] = proc.returncode
        counts["detail"] = (proc.stderr or "").strip()
        # `-v` makes the command say why it refused each semantic row
        counts["rejections"] = {k: why.strip() for k, why in _REJECT_RE.findall(proc.stderr or "")}
        return counts

    def backup(self) -> None:
        self._run(["memory", "backup"])

    def audit(self) -> list[tuple[str, str]]:
        proc = self._run(["memory", "audit"], check=False)
        findings = []
        for line in (proc.stdout or "").splitlines():
            m = _FINDING_RE.match(line)
            if m:
                findings.append((m.group(1), m.group(2)))
        return findings

    def create_store(self, name: str) -> None:
        self._run(["memory", "create-store", name])
