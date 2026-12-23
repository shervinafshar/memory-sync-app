import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class EntryTest(unittest.TestCase):
    def test_entry_loads_from_outside_the_repo_with_one_copy_of_each_module(self):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        out = subprocess.run(
            [sys.executable, str(ROOT / "tests" / "entry_probe.py"), str(ROOT)],
            cwd=tempfile.gettempdir(), env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        data = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(data["core_from"], str(ROOT / "memsync_core"))
        self.assertEqual(data["hooks_from"], str(ROOT / "memsync_backend"))
        self.assertTrue(data["same_hooks_module"])
        if not data["error"]:
            self.assertIn("/status", data["paths"])
            self.assertIn("/peer/hello", data["paths"])


if __name__ == "__main__":
    unittest.main()
