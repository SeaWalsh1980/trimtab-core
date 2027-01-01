"""Which lines of a file hold documentation and no code (ADR 0115)."""

import unittest

from trimtab.prose import prose_lines

PYTHON = '''"""The module.

More about it.
"""
import os  # why it is here
# A plain comment.
LIMIT = 3


def f(x):
    """Return x.

    >>> f(1)
    1

    The end.
    """
    text = """not a docstring
    but data"""
    return x  # the same


class C:
    "One line."
    y = "data"
'''


def lines_of(text, path="app/x.py"):
    return sorted(prose_lines(path, text))


class Python(unittest.TestCase):
    def test_only_comment_and_docstring_lines_count(self):
        self.assertEqual(lines_of(PYTHON), [1, 3, 4, 6, 11, 16, 17, 24])

    def test_a_docstring_that_shares_its_line_with_code_does_not_count(self):
        for text in ('def f(): "doc"\n', '"""doc"""; x = 1\n', 'def f():\n    """doc\n    more"""; x = 1\n'):
            with self.subTest(text):
                self.assertNotIn(text.count("\n"), lines_of(text))

    def test_a_string_statement_that_is_no_docstring_does_not_count(self):
        self.assertEqual(lines_of('x = 1\n"""loose"""\n'), [])

    def test_a_comment_a_tool_acts_on_does_not_count(self):
        for comment in ("#!/usr/bin/env python3", "# -*- coding: latin-1 -*-", "# type: ignore", "# noqa: E501",
                        "# pragma: no cover", "# nosec B101", "# pylint: disable=all", "# mypy: ignore-errors",
                        "# ruff: noqa", "# fmt: off", "# explained here  # noqa"):
            with self.subTest(comment):
                self.assertEqual(lines_of(f"{comment}\nx = 1\n"), [])

    def test_a_docstring_after_wide_characters_is_still_found(self):
        self.assertEqual(lines_of('class Ünï: """é — ü"""\n'), [])
        self.assertEqual(lines_of('def f():\n    """é — ü"""\n    # ü\n'), [2, 3])

    def test_a_file_that_does_not_parse_has_none(self):
        for text in ("# a comment\ndef f(:\n", '"""open\n', "# a\x00b\n", "# a comment\rx = 1\n"):
            with self.subTest(text):
                self.assertEqual(lines_of(text), [])

    def test_lines_are_counted_as_git_counts_them(self):
        self.assertEqual(lines_of("x = 1\r\n# a comment\r\n"), [2])
        self.assertEqual(lines_of("x = 1\f\n# a comment\n"), [2])


class OtherFiles(unittest.TestCase):
    def test_every_line_of_a_markdown_file_that_says_something_counts(self):
        self.assertEqual(lines_of("# Title\n\nText.\n", "docs/a.md"), [1, 3])

    def test_no_line_of_any_other_file_counts(self):
        for path in ("app/x.sh", "app/x.pyi", "config.yaml", "README", "a.md.txt"):
            with self.subTest(path):
                self.assertEqual(lines_of("# a comment\n", path), [])

    def test_a_file_too_large_to_read_has_none(self):
        self.assertEqual(lines_of("# " + "a" * (1 << 20) + "\n"), [])


if __name__ == "__main__":
    unittest.main()
