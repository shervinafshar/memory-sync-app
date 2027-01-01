import json
import unittest

from memsync_backend import compat


class CompatTest(unittest.TestCase):
    def test_inside_the_bounds(self):
        for v in ("0.16.1", "0.16.9", "0.17.0", "0.18.0", "0.18.10"):
            self.assertIsNone(compat.check(v, "0.16.1", "0.18"), v)

    def test_too_old_says_upgrade(self):
        msg = compat.check("0.15.0", "0.16.1", "0.18")
        self.assertIn("0.16.1 or later", msg)
        self.assertIn("Upgrade Kiro Crew", msg)

    def test_too_new_says_what_to_do(self):
        msg = compat.check("0.19.0", "0.16.1", "0.18")
        self.assertIn("tested up to Kiro Crew 0.18.x", msg)
        self.assertIn("0.19.0", msg)

    def test_unknown_version_is_not_blocked(self):
        self.assertIsNone(compat.check(None, "0.16.1", "0.18"))
        self.assertIsNone(compat.check("dev", "0.16.1", "0.18"))

    def test_app_json_declares_both_bounds(self):
        minimum, maximum = compat.bounds()
        self.assertTrue(compat.parse(minimum))
        self.assertTrue(compat.parse(maximum))
        self.assertLessEqual(compat.parse(minimum)[:len(compat.parse(maximum))], compat.parse(maximum))
        json.loads(compat.APP_JSON.read_text())


if __name__ == "__main__":
    unittest.main()
