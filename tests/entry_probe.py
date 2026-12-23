"""Loads memsync_backend/entry.py the way Kiro Crew's module loader does, from outside the repo.

Run as a script with the repo root as argv[1]: a private dotted module name, synthetic
namespace parents, nothing on sys.path. Prints JSON with what it found.
"""

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
sys.path = [p for p in sys.path if Path(p or ".").resolve() != root]
ns = "_kirocrew_app_memory-sync"
for name, path in ((ns, root), (f"{ns}.memsync_backend", root / "memsync_backend")):
    pkg = importlib.util.module_from_spec(importlib.machinery.ModuleSpec(name, None, is_package=True))
    pkg.__path__ = [str(path)]
    sys.modules[name] = pkg
spec = importlib.util.spec_from_file_location(f"{ns}.memsync_backend.entry", root / "memsync_backend" / "entry.py")
entry = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = entry
spec.loader.exec_module(entry)
# load a second time, as a second hook would: must not re-register different copies
spec2 = importlib.util.spec_from_file_location(f"{ns}.memsync_backend.entry", root / "memsync_backend" / "entry.py")
entry2 = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(entry2)

ctx = type("Ctx", (), {"audit": None, "data_dir": "/nonexistent", "http_app": None})()
try:
    routes = entry.register_routes(ctx)
    paths = sorted(r.path for r in routes)
    err = ""
except ImportError as exc:  # aiohttp missing in this Python
    paths, err = [], f"ImportError: {exc}"
import memsync_backend.hooks as h1
import memsync_core

print(json.dumps({
    "paths": paths, "error": err,
    "core_from": str(Path(memsync_core.__file__).resolve().parent),
    "hooks_from": str(Path(h1.__file__).resolve().parent),
    "same_hooks_module": sys.modules["memsync_backend.hooks"] is h1,
}))
