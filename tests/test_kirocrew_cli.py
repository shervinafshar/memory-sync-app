import os
import stat
import tempfile
import unittest
from pathlib import Path

from memsync_core.kirocrew import Kirocrew, KirocrewError


class CliFailureTest(unittest.TestCase):
    def script(self, body: str) -> str:
        d = Path(tempfile.mkdtemp())
        exe = d / "kirocrew"
        exe.write_text("#!/bin/sh\n" + body + "\n")
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        self.addCleanup(lambda: [p.unlink() for p in d.iterdir()] and d.rmdir())
        return str(exe)

    def test_a_command_that_never_finishes_is_an_error_naming_the_command(self):
        cli = Kirocrew(exe=self.script("sleep 5"), timeout=1)
        with self.assertRaises(KirocrewError) as cm:
            cli.backup()
        self.assertIn("memory backup", str(cm.exception))
        self.assertIn("did not finish in 1 s", str(cm.exception))

    def test_a_missing_program_is_an_error(self):
        cli = Kirocrew(exe="/nonexistent/kirocrew")
        with self.assertRaises(KirocrewError) as cm:
            cli.backup()
        self.assertIn("could not be run", str(cm.exception))

    def test_a_failing_command_carries_its_output_tail(self):
        cli = Kirocrew(exe=self.script("echo boom >&2; exit 3"))
        with self.assertRaises(KirocrewError) as cm:
            cli.backup()
        self.assertIn("(3)", str(cm.exception))
        self.assertIn("boom", str(cm.exception))

    def test_import_exit_1_with_skipped_is_counted_and_reasons_are_parsed(self):
        body = ("echo 'Skipped: 2'; "
                "echo \"Semantic write rejected for 'pref.a': Conflicting update saved for review (proposal 7); current fact retained\" >&2; exit 1")
        cli = Kirocrew(exe=self.script(body))
        out = cli.import_file(Path("/dev/null"))
        self.assertEqual(out["returncode"], 1)
        self.assertEqual(out["skipped"], 2)
        self.assertIn("proposal 7", out["rejections"]["pref.a"])


if __name__ == "__main__":
    unittest.main()
