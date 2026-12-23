import json
import unittest
from pathlib import Path

import memsync_core


class VersionTest(unittest.TestCase):
    def test_tool_version_matches_app_json(self):
        app = json.loads((Path(__file__).resolve().parent.parent / "app.json").read_text())
        self.assertEqual(memsync_core.__version__, app["version"])
