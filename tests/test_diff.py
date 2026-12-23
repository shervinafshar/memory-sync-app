import unittest

from memsync_core import diff


class WordDiffTest(unittest.TestCase):
    def test_identical_text_is_one_same_span(self):
        self.assertEqual(diff.word_diff("a b c", "a b c"), [{"op": "same", "text": "a b c"}])

    def test_one_word_changed(self):
        spans = diff.word_diff("use tabs always", "use spaces always")
        self.assertEqual(
            spans,
            [
                {"op": "same", "text": "use"},
                {"op": "removed", "text": "tabs"},
                {"op": "added", "text": "spaces"},
                {"op": "same", "text": "always"},
            ],
        )

    def test_added_paragraph(self):
        spans = diff.word_diff("one", "one two three")
        self.assertEqual(spans, [{"op": "same", "text": "one"}, {"op": "added", "text": "two three"}])

    def test_empty_side(self):
        self.assertEqual(diff.word_diff("", "new text"), [{"op": "added", "text": "new text"}])
        self.assertEqual(diff.word_diff("old text", ""), [{"op": "removed", "text": "old text"}])
        self.assertEqual(diff.word_diff("", ""), [])

    def test_conflict_view_is_plain_data_without_control_characters(self):
        info = {
            "ident": "facts:pref.a", "id": "abcd1234", "peer": "spoke",
            "local": {"key": "pref.a", "value_json": '"mine"'},
            "remote": {"key": "pref.a", "value_json": "\"\x1b[2J theirs\""},
            "local_at": "2026-01-01T10:00:00", "remote_at": None,
        }
        view = diff.conflict_view(info)
        self.assertEqual(view["mine"], "mine")
        self.assertNotIn("\x1b", view["theirs"])
        self.assertEqual(view["theirs_at"], "unknown time")
        self.assertEqual(view["peer"], "spoke")
        self.assertTrue(all(set(s) == {"op", "text"} for s in view["diff"]))

    def test_times_from_rows_and_from_files(self):
        self.assertEqual(diff.when("2026-12-22T20:22:05+00:00"), "2026-12-22 20:22 UTC")
        self.assertEqual(diff.when(0), "1970-01-01 00:00 UTC")
        self.assertEqual(diff.when(None), "unknown time")

    def test_plain_text_of_a_fact_and_safe_clipping(self):
        from memsync_core.textutil import safe

        self.assertEqual(diff.plain_text({"value_json": '"hi"'}), "hi")
        self.assertEqual(diff.plain_text({"value_json": '{"b": 1, "a": 2}'}), '{"a": 2, "b": 1}')
        self.assertEqual(safe("a\x1b[2Jb\x00c"), "a?[2Jb?c")
        self.assertEqual(safe("x" * 10, 5), "xxxx…")


if __name__ == "__main__":
    unittest.main()
