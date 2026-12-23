"""Identifiers and content hashes.

An identifier is ``<type>:<id>``, with ``store/<name>/`` in front for a named
store. Types: facts, lessons, episodes, md, kb.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from typing import Any

TYPES = ("facts", "lessons", "episodes", "md", "kb")
# User-facing type names used by --only.
ONLY_NAMES = {"facts": "facts", "lessons": "lessons", "episodes": "episodes", "markdown": "md", "knowledge": "kb"}

_MACHINE_RE = re.compile(r"(/home/[^/\s\"']+|/Users/[^/\s\"']+)")


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def normalize_episode_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def normalize_markdown(text: str) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n") + "\n"


def episode_hash(text: str) -> str:
    return hashlib.sha256(normalize_episode_text(text).encode("utf-8")).hexdigest()


def qualify(store: str | None, ident: str) -> str:
    return f"store/{store}/{ident}" if store else ident


def split_ident(ident: str) -> tuple[str | None, str, str]:
    """(store or None, type, rest)."""
    store = None
    if ident.startswith("store/"):
        _, store, ident = ident.split("/", 2)
    kind, _, rest = ident.partition(":")
    return store, kind, rest


def type_of(ident: str) -> str:
    return split_ident(ident)[1]


def fact_type(key: str) -> str:
    return "lessons" if key.startswith("lesson.") else "facts"


def fact_ident(key: str, store: str | None = None) -> str:
    return qualify(store, f"{fact_type(key)}:{key}")


def fact_value(value_json: Any) -> Any:
    """The parsed value of a semantic row (value_json is JSON text)."""
    if isinstance(value_json, str):
        try:
            return json.loads(value_json)
        except ValueError:
            return value_json
    return value_json


def fact_hash(value_json: Any) -> str:
    return digest(fact_value(value_json))


def md_hash(text: str) -> str:
    return digest(normalize_markdown(text))


def excluded(ident: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(ident, pat) for pat in patterns)


_KEY_RE = re.compile(r"^[a-z][a-z0-9_.]*[a-z0-9]$")
MAX_KEY_LEN = 100


def valid_key(key: str) -> bool:
    """Kiro Crew's own rule for a semantic key (vector_memory_runtime/semantic.py)."""
    return bool(_KEY_RE.match(key)) and len(key) <= MAX_KEY_LEN


def keep_both_key(key: str, peer_name: str) -> str | None:
    """The key that holds the peer's version when I keep both: <key>.from_<peer>.

    Kiro Crew keys are lower case letters, digits, underscore and dot, so the peer
    name is cleaned to that set. Returns None when no valid key fits.
    """
    clean = re.sub(r"[^a-z0-9_]", "_", peer_name.lower()).strip("_") or "peer"
    alt = f"{key}.from_{clean}"
    while len(alt) > MAX_KEY_LEN and len(clean) > 1:
        clean = clean[:-1].rstrip("_") or "p"
        alt = f"{key}.from_{clean}"
    return alt if valid_key(alt) else None


def machine_specific(value: Any) -> bool:
    """True when a value mentions a host path or a lesson has a repo_scope."""
    parsed = fact_value(value) if isinstance(value, str) else value
    if isinstance(parsed, dict) and parsed.get("repo_scope"):
        return True
    return bool(_MACHINE_RE.search(canonical(parsed)))
