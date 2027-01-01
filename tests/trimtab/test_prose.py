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
                        "# ruff: noqa", "# fmt: off", "# explained here  # noqa", "# trivy:ignore:X-1",
                        "# checkov:skip=X", "# semgrep: off", "# NOSONAR", "# vim: set fileencoding=latin-1",
                        "# anytool[rule]", "# key=value"):
            with self.subTest(comment):
                self.assertEqual(lines_of(f"{comment}\nx = 1\n"), [])

    def test_a_docstring_after_wide_characters_is_still_found(self):
        self.assertEqual(lines_of('class Ünï: """é — ü"""\n'), [])
        self.assertEqual(lines_of('def f():\n    """é — ü"""\n    # ü\n'), [2, 3])

    def test_a_file_that_does_not_parse_has_none(self):
        for text in ("# a comment\ndef f(:\n", '"""open\n', "# a\x00b\n", "# a comment\rx = 1\n"):
            with self.subTest(text):
                self.assertEqual(lines_of(text), [])

    def test_a_plain_comment_with_a_colon_counts(self):
        self.assertEqual(lines_of("# Note: this is why.\nx = 1\n"), [1])

    def test_a_file_with_inline_script_metadata_has_none(self):
        self.assertEqual(lines_of('# /// script\n# dependencies = ["x"]\n# ///\n# A comment.\n'), [])

    def test_a_file_python_would_decode_otherwise_has_none(self):
        for text in ("# coding: utf-7\n# a comment\n", "# a comment\n# \ufffd\n", "# coding: no-such\n# a\n"):
            with self.subTest(text):
                self.assertEqual(lines_of(text), [])

    def test_lines_are_counted_as_git_counts_them(self):
        self.assertEqual(lines_of("x = 1\r\n# a comment\r\n"), [2])
        self.assertEqual(lines_of("x = 1\f\n# a comment\n"), [2])


class OtherFiles(unittest.TestCase):
    def test_every_line_of_a_markdown_file_that_says_something_counts(self):
        self.assertEqual(lines_of("# Title\n\nText.\n", "docs/a.md"), [1, 3])

    def test_a_markdown_line_a_tool_or_reader_would_run_does_not_count(self):
        text = ("---\nname: x\n---\nText.\n```sh\nrun it\n```\nMore.\n\n    indented code\n<!-- a marker\nstill -->\n"
                "Last.\n  \trun it\n-     run it\n1.      run it\n- An item.\n")

        self.assertEqual(lines_of(text, "docs/a.md"), [4, 8, 13, 17])

    def test_a_longer_fence_holds_a_shorter_one(self):
        self.assertEqual(lines_of("````\n```\nrun\n```\n````\nText.\n", "docs/a.md"), [6])

    def test_markdown_with_a_fence_or_front_matter_it_cannot_follow_has_none(self):
        for text in ("Text.\n     ```\nText.\n", "> ```\n> run\n", "---\nname: x\n",
                     "```not a fence``` text\n\n```\nrun\n```\n",
                     "1. ```sh\n   run it\n   ```\n\nText.\n", "2) ~~~\n   run it\n", "Text with ``` in it.\n",
                     "Text.\n~~~\nnever closed\n", "<!--\n```\n-->\nText.\n```\nrun it\n```\nText.\n```\n"):
            with self.subTest(text):
                self.assertEqual(lines_of(text, "docs/a.md"), [])

    def test_a_fence_line_with_a_language_inside_an_open_block_does_not_close_it(self):
        self.assertEqual(lines_of("```\n```sh\nrun it\n```\nText.\n", "docs/a.md"), [5])

    def test_a_tab_indented_line_and_all_after_an_unclosed_comment_do_not_count(self):
        self.assertEqual(lines_of("Text.\n\trun it\n<!-- hidden\nstill hidden\n", "docs/a.md"), [1])

    def test_markdown_that_steers_an_agent_has_none(self):
        for path in ("CLAUDE.md", "app/AGENTS.md", "HARNESS.md", "skills/x/SKILL.md", "agents/a.md", "commands/c.md",
                     "a/rules/r.md", ".claude/rules/r.md", ".github/x.md", "docs/" "plans/p.md", "app/.cursor/r.md",
                     "routines/r.md", "hooks/h.md", "app/claude.md"):
            with self.subTest(path):
                self.assertEqual(lines_of("Text.\n", path), [])

    def test_no_line_of_any_other_file_counts(self):
        for path in ("app/x.sh", "app/x.pyi", "config.yaml", "README", "a.md.txt"):
            with self.subTest(path):
                self.assertEqual(lines_of("# a comment\n", path), [])

    def test_a_file_too_large_to_read_has_none(self):
        self.assertEqual(lines_of("# " + "a" * (1 << 20) + "\n"), [])


if __name__ == "__main__":
    unittest.main()
