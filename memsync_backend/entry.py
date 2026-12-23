"""The hook entry points named in app.json.

Kiro Crew loads this file under a private module name and puts nothing on ``sys.path``.
So before anything else it registers the plugin's two packages, ``memsync_core`` and
``memsync_backend``, under their real names from this app's own directory. The rest of
the plugin then uses ordinary absolute imports, and there is one copy of each module (one
scheduler, one Plugin) however many hooks Kiro Crew calls.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_PACKAGES = ("memsync_core", "memsync_backend")


def _register(name: str) -> None:
    pkg_dir = _ROOT / name
    current = sys.modules.get(name)
    if current is not None and list(getattr(current, "__path__", [])) == [str(pkg_dir)]:
        return
    spec = importlib.util.spec_from_file_location(
        name, pkg_dir / "__init__.py", submodule_search_locations=[str(pkg_dir)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)


for _name in _PACKAGES:
    _register(_name)


def register_routes(ctx):
    from memsync_backend import routes

    return routes.register_routes(ctx)


async def on_startup(ctx) -> None:
    from memsync_backend import hooks

    await hooks.on_startup(ctx)


async def on_shutdown(ctx) -> None:
    from memsync_backend import hooks

    await hooks.on_shutdown(ctx)
