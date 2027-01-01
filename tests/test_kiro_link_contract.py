"""Fails with a message naming the internal Kiro Crew name that moved.

Reads the installed Kiro Crew package as text; it imports nothing from it.
Set KIROCREW_PACKAGE to a package directory to check another version.
"""

import importlib.util
import os
import unittest
from pathlib import Path


def package_dir() -> Path | None:
    env = os.environ.get("KIROCREW_PACKAGE")
    if env:
        return Path(env)
    found = Path.home() / ".kiro"
    for cand in sorted(found.glob("crew-venv-*/lib/python*/site-packages/kiro_crew")):
        return cand
    spec = importlib.util.find_spec("kiro_crew")
    return Path(spec.submodule_search_locations[0]) if spec and spec.submodule_search_locations else None


NAMES = [
    ("instances/ssh_tunnel_manager_peer.py", "async def proxy_request(", "state.instances_manager.proxy_request"),
    ("instances/ssh_tunnel_manager_peer.py", "class ProxyRequestError", "ProxyRequestError"),
    ("instances/ssh_tunnel_manager_peer.py", "self.http_status = http_status", "ProxyRequestError.http_status"),
    ("instances/ssh_tunnel_manager_lifecycle.py", "def status(self", "state.instances_manager.status"),
    ("instances/ssh_tunnel_manager_child.py", "class TunnelState", "TunnelState"),
    ("instances/ssh_tunnel_manager_child.py", 'CONNECTED = "connected"', "TunnelState.CONNECTED"),
    ("instances/registry.py", "    def list(self)", "InstancesRegistry.list"),
    ("instances/registry.py", "class Instance:", "Instance"),
    ("dashboard/handlers_instances_gate.py", 'getattr(state, "instances_registry"', "state.instances_registry"),
    ("dashboard/handlers_instances_peer.py", 'getattr(state, "instances_manager"', "state.instances_manager"),
    ("apps/session_check_sdk.py", 'http_app.get("state")', 'ctx.http_app["state"]'),
    ("dashboard/handlers/source_providers.py", "is_owner_dashboard_request", "is_owner_dashboard_request (defined there up to 0.17, re-exported from owner_identity.py since 0.18)"),
    ("dashboard/handlers/_shared_memory_stores.py", "async def vector_memory_for_store(", "vector_memory_for_store"),
    ("vector_memory.py", "    def delete_semantic(", "VectorMemoryStore.delete_semantic"),
    ("vector_memory.py", "expect_value_json: str | None = None", "delete_semantic(expect_value_json=)"),
    ("vector_memory.py", "    def set_semantic(", "VectorMemoryStore.set_semantic"),
    ("vector_memory.py", "    def get_semantic(", "VectorMemoryStore.get_semantic"),
    ("dashboard/handlers/knowledge_access.py", 'request.app["state"].knowledge_store', "state.knowledge_store"),
    ("knowledge/store_parts/bundle_transfer.py", "def export_all(", "KnowledgeStore.export_all"),
    ("knowledge/store_parts/bundle_transfer.py", "def import_bundle(", "KnowledgeStore.import_bundle"),
    ("dashboard/handlers/notifications_push.py", "bus.register_channel(full_channel", "notification_bus.register_channel"),
    ("dashboard/handlers/notifications_push.py", "bus.is_registered(full_channel)", "notification_bus.is_registered"),
    ("dashboard/handlers/notifications_push.py", 'source=f"app:{app_name}"', "NotificationPayload source app:<name>"),
    ("notifications/bus.py", "    def push(self, payload", "NotificationBus.push"),
    ("notifications/bus.py", "class NotificationPayload", "NotificationPayload"),
    ("knowledge/store.py", "def ingestion_in_flight(", "KnowledgeStore.ingestion_in_flight"),
    ("knowledge/store_parts/item_rows.py", "def get_item(", "KnowledgeStore.get_item"),
    ("knowledge/store_parts/item_rows.py", "def delete_item(", "KnowledgeStore.delete_item"),
    ("knowledge/store_parts/item_rows.py", "def delete_source_cascade(", "KnowledgeStore.delete_source_cascade"),
]


def check_names(root: Path) -> list[str]:
    """One line per internal name that is missing under *root*."""
    missing = []
    for rel, needle, name in NAMES:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except OSError:
            missing.append(f"{name}: file {rel} is gone")
            continue
        if needle not in text:
            missing.append(f"{name}: {needle!r} not found in {rel}")
    return missing


class ContractTest(unittest.TestCase):
    def test_every_internal_name_is_still_there(self):
        root = package_dir()
        if root is None or not root.is_dir():
            self.skipTest("no Kiro Crew package found")
        missing = check_names(root)
        self.assertEqual(missing, [], "Kiro Crew moved names the plugin uses:\n" + "\n".join(missing))

    def test_a_removed_proxy_request_fails_with_its_name(self):
        root = package_dir()
        if root is None or not root.is_dir():
            self.skipTest("no Kiro Crew package found")
        import shutil
        import tempfile

        tmp = Path(tempfile.mkdtemp(prefix="contract-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for rel, _needle, _name in NAMES:
            dest = tmp / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy(root / rel, dest)
        peer = tmp / "instances/ssh_tunnel_manager_peer.py"
        peer.write_text(peer.read_text().replace("async def proxy_request(", "async def renamed_request("))
        missing = check_names(tmp)
        self.assertEqual(len(missing), 1)
        self.assertIn("state.instances_manager.proxy_request", missing[0])


if __name__ == "__main__":
    unittest.main()
