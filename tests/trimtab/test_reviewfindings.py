"""The MEDIUM/LOW findings block and its `TRIMTAB-FINDING v1` lines (ADR 0088, piece 1): the pure parsers."""

from __future__ import annotations

import unittest

from trimtab import reviewfindings
from trimtab.planreview import thread_key
from trimtab.planrows import FactsError

RUN = "12345"
OTHER_RUN = "67890"
OPEN = "<!-- trimtab-findings v1 -->"
CLOSE = "<!-- /trimtab-findings -->"
HEADER = "| severity | path | line | category | finding |\n|---|---|---|---|---|"
FILES = {"trimtab/x.py": ["import os", "def f():", "    return  os.sep"]}
KEY = "1" * 64


def block(*rows: str) -> str:
    return "\n".join([OPEN, HEADER, *rows, CLOSE])


def summary(*rows: str) -> str:
    return f"## Review\n\nNo blocking findings.\n\n{block(*rows)}\n"


def read_line(path: str, line: int) -> str | None:
    lines = FILES.get(path)
    if lines is None or not 1 <= line <= len(lines):
        return None
    return lines[line - 1]


def row(path: str = "trimtab/x.py", line: str = "2", severity: str = "low", category: str = "naming",
        text: str = "f says nothing.") -> str:
    return f"| {severity} | {path} | {line} | {category} | {text} |"


def finding_line(run: str = RUN, path: str = "a.py", line: str = "1", severity: str = "low") -> str:
    return f"TRIMTAB-FINDING v1 run={run} severity={severity} path={path} line={line} category=naming key={KEY}"


MEDIUM_ROW = row(severity="medium", line="3", category="error-handling", text="Returns a separator nobody checks.")
LOW_ROW = row()


def refuses(test: unittest.TestCase, body: str) -> None:
    with test.assertRaises(FactsError):
        reviewfindings.parse_block(body)


class Block(unittest.TestCase):
    def test_a_block_yields_one_finding_per_row(self):
        found = reviewfindings.findings(RUN, summary(MEDIUM_ROW, LOW_ROW), read_line)

        self.assertEqual([(f.severity, f.path, f.line, f.category) for f in found],
                         [("medium", "trimtab/x.py", 3, "error-handling"), ("low", "trimtab/x.py", 2, "naming")])

    def test_an_empty_block_yields_none(self):
        # An empty block cannot be told from a cut-down one here; piece 2 checks counts (ADR 0088 Amendment 2).
        self.assertEqual(reviewfindings.findings(RUN, summary(), read_line), [])

    def test_a_missing_block_fails(self):
        refuses(self, "## Review\n\nNothing to see.\n")

    def test_two_blocks_fail(self):
        refuses(self, block(MEDIUM_ROW) + "\n" + block(LOW_ROW))

    def test_an_unclosed_block_fails(self):
        refuses(self, "\n".join([OPEN, HEADER, LOW_ROW]))

    def test_a_block_closed_before_it_opens_fails(self):
        refuses(self, "\n".join([CLOSE, HEADER, LOW_ROW, OPEN]))

    def test_a_block_with_another_header_fails(self):
        refuses(self, "\n".join([OPEN, "| sev | path | line | category | finding |", "|---|---|---|---|---|",
                                 LOW_ROW, CLOSE]))

    def test_a_block_with_no_header_fails(self):
        refuses(self, "\n".join([OPEN, LOW_ROW, CLOSE]))

    def test_the_key_matches_thread_key(self):
        (found,) = reviewfindings.findings(RUN, summary(MEDIUM_ROW), read_line)

        self.assertEqual(found.key, thread_key("trimtab/x.py", "error-handling", "    return  os.sep"))

    def test_a_repeated_finding_is_listed_once(self):
        found = reviewfindings.findings(RUN, summary(LOW_ROW, LOW_ROW), read_line)

        self.assertEqual(len(found), 1)

    def test_two_categories_on_one_line_are_two_findings_at_their_own_severities(self):
        found = reviewfindings.findings(RUN, summary(LOW_ROW, row(severity="medium", category="dead-code")), read_line)

        self.assertEqual([(f.category, f.severity) for f in found], [("naming", "low"), ("dead-code", "medium")])

    def test_a_run_that_is_not_a_number_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.findings("abc", summary(LOW_ROW), read_line)

    def test_a_run_with_a_leading_zero_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.findings("0123", summary(LOW_ROW), read_line)

    def test_one_anchor_listed_at_two_severities_fails(self):
        with self.assertRaisesRegex(FactsError, "severit"):
            reviewfindings.findings(RUN, summary(LOW_ROW, row(severity="medium")), read_line)

    def test_the_same_text_on_two_lines_is_listed_twice(self):
        files = {"a.py": ["pass", "pass"]}
        rows = (row(path="a.py", line="1", category="dead-code"), row(path="a.py", line="2", category="dead-code"))

        found = reviewfindings.findings(RUN, summary(*rows), lambda p, n: files[p][n - 1])

        self.assertEqual([f.line for f in found], [1, 2])

    def test_control_characters_outside_the_block_are_allowed(self):
        body = "## Review\n\tIndented\x1b[0m prose.\r\n\n" + block(LOW_ROW).replace("\n", "\r\n") + "\r\n"

        self.assertEqual(len(reviewfindings.parse_block(body)), 1)


class Size(unittest.TestCase):
    def test_a_block_of_the_maximum_rows_is_read(self):
        rows = reviewfindings.parse_block(block(*[LOW_ROW] * reviewfindings.MAX_ROWS))

        self.assertEqual(len(rows), reviewfindings.MAX_ROWS)

    def test_a_block_over_the_maximum_rows_fails(self):
        with self.assertRaisesRegex(FactsError, str(reviewfindings.MAX_ROWS)):
            reviewfindings.parse_block(block(*[LOW_ROW] * (reviewfindings.MAX_ROWS + 1)))

    def test_the_maximum_is_two_hundred(self):
        self.assertEqual(reviewfindings.MAX_ROWS, 200)


class Anchors(unittest.TestCase):
    def test_a_path_absent_at_the_head_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.findings(RUN, summary(row(path="trimtab/gone.py", line="1")), read_line)

    def test_a_line_past_the_end_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.findings(RUN, summary(row(line="99")), read_line)


class Rows(unittest.TestCase):
    def test_a_critical_row_fails(self):
        refuses(self, block(row(severity="critical")))

    def test_a_high_row_fails(self):
        refuses(self, block(row(severity="high")))

    def test_an_uppercase_severity_is_refused_as_a_case_error(self):
        with self.assertRaisesRegex(FactsError, "lowercase"):
            reviewfindings.parse_block(block(row(severity="MEDIUM")))

    def test_an_extra_cell_fails(self):
        refuses(self, block("| low | trimtab/x.py | 2 | naming | a | b |"))

    def test_a_missing_cell_fails(self):
        refuses(self, block("| low | trimtab/x.py | 2 | naming |"))

    def test_a_row_without_its_outer_pipes_fails(self):
        refuses(self, block("low | trimtab/x.py | 2 | naming | a"))

    def test_an_empty_finding_fails(self):
        refuses(self, block("| low | trimtab/x.py | 2 | naming |  |"))

    def test_a_control_character_in_a_cell_fails(self):
        refuses(self, block(row(text="a\x0bTRIMTAB-FINDING v1")))

    def test_a_carriage_return_inside_a_cell_fails(self):
        refuses(self, block(row(text="a\rTRIMTAB-FINDING v1")))

    def test_a_delete_character_in_a_cell_fails(self):
        refuses(self, block(row(text="a\x7fb")))

    def test_a_next_line_character_in_a_cell_fails(self):
        refuses(self, block(row(text="a\x85b")))

    def test_a_line_separator_in_a_cell_fails(self):
        refuses(self, block(row(text="a\u2028b")))

    def test_a_paragraph_separator_in_a_cell_fails(self):
        refuses(self, block(row(text="a\u2029b")))

    def test_a_c1_control_in_a_cell_fails(self):
        refuses(self, block(row(text="a\x9b31mb")))

    def test_a_right_to_left_override_in_a_cell_fails(self):
        refuses(self, block(row(text="a\u202eb")))

    def test_a_directional_isolate_in_a_cell_fails(self):
        refuses(self, block(row(text="a\u2066b")))

    def test_a_right_to_left_mark_in_a_cell_fails(self):
        refuses(self, block(row(text="a\u200fb")))

    def test_every_hidden_category_fails(self):
        for char in ("\x00", "\x1f", "\x7f", "\x9f", "\xad", "\u061c", "\u180e", "\u200b", "\u200f", "\u2028",
                     "\u2029", "\u202e", "\u2060", "\u2064", "\u2066", "\u206f", "\ufeff", "\ufff9",
                     "\U000e0001", "\U000e0020", "\U000e007f"):
            with self.subTest(code=hex(ord(char))):
                refuses(self, block(row(text=f"a{char}b")))

    def test_visible_neighbours_of_hidden_characters_are_read(self):
        for char in ("\xa0", "\xac", "\u061b", "\u061d", "\u200a", "\u2010", "\u2027", "\u202f", "\u205f",
                     "\ufefe", "\uff00", "\ufffc", "\u00e9", "\u4e2d"):
            with self.subTest(code=hex(ord(char))):
                self.assertEqual(len(reviewfindings.parse_block(block(row(text=f"a{char}b")))), 1)

    def test_an_emoji_with_a_variation_selector_is_read(self):
        self.assertEqual(len(reviewfindings.parse_block(block(row(text="Keep \u2764\ufe0f here")))), 1)

    def test_a_joined_emoji_fails_because_the_joiner_is_hidden(self):
        refuses(self, block(row(text="Rename the \U0001f469\u200d\U0001f4bb helper")))

    def test_a_category_that_is_not_a_slug_fails(self):
        refuses(self, block(row(category="Not A Slug")))

    def test_a_line_that_is_not_a_number_fails(self):
        refuses(self, block(row(line="two")))

    def test_line_zero_fails(self):
        refuses(self, block(row(line="0")))

    def test_a_line_with_a_leading_zero_fails(self):
        refuses(self, block(row(line="02")))

    def test_a_line_of_eight_digits_fails(self):
        refuses(self, block(row(line="12345678")))

    def test_a_line_of_seven_digits_is_read(self):
        self.assertEqual(reviewfindings.parse_block(block(row(line="9999999")))[0][2], 9999999)


class Paths(unittest.TestCase):
    def test_a_parent_segment_fails(self):
        refuses(self, block(row(path="../etc/passwd")))

    def test_an_absolute_path_fails(self):
        refuses(self, block(row(path="/trimtab/x.py")))

    def test_a_leading_dot_segment_fails(self):
        refuses(self, block(row(path="./trimtab/x.py")))

    def test_an_inner_dot_segment_fails(self):
        refuses(self, block(row(path="trimtab/./x.py")))

    def test_a_doubled_slash_fails(self):
        refuses(self, block(row(path="trimtab//x.py")))

    def test_a_trailing_slash_fails(self):
        refuses(self, block(row(path="trimtab/")))

    def test_a_dotfile_is_canonical(self):
        self.assertEqual(reviewfindings.parse_block(block(row(path=".github/x.yml")))[0][1], ".github/x.yml")


class Lines(unittest.TestCase):
    def test_lines_round_trip_through_the_reader(self):
        found = reviewfindings.findings(RUN, summary(MEDIUM_ROW, LOW_ROW), read_line)
        log = "\n".join(["2026-12-01T10:00:00.0000000Z setup", *(reviewfindings.finding_line(f) for f in found)])

        self.assertEqual(reviewfindings.parse_finding_lines(log), found)

    def test_a_timestamped_crlf_line_is_read(self):
        log = f"2026-12-01T10:00:00.0000000Z {finding_line()}\r\n"

        self.assertEqual(reviewfindings.parse_finding_lines(log),
                         [reviewfindings.Finding(RUN, "low", "a.py", 1, "naming", KEY)])

    def test_a_log_without_finding_lines_reads_as_none(self):
        self.assertEqual(reviewfindings.parse_finding_lines("setup\nTRIMTAB-REVIEW v1 run=1\n"), [])

    def test_a_high_severity_line_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(severity="high"))

    def test_a_run_that_is_not_a_number_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(run="abc"))

    def test_line_zero_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(line="0"))

    def test_a_line_with_a_leading_zero_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(line="01"))

    def test_a_non_canonical_path_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(path="./a.py"))

    def test_an_absolute_path_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(path="/a.py"))

    def test_a_trailing_slash_path_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(path="a/"))

    def test_an_inner_dot_segment_path_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(path="a/./b.py"))

    def test_a_run_with_a_leading_zero_on_a_line_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(run="0123"))

    def test_a_doubled_slash_path_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(path="a//b.py"))

    def test_a_parent_segment_path_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(path="../a.py"))

    def test_a_line_of_eight_digits_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line(line="12345678"))

    def test_a_short_key_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line().replace(KEY, KEY[:63]))

    def test_a_key_that_is_not_hex_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line().replace(KEY, "g" * 64))

    def test_an_uppercase_category_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line().replace("category=naming", "category=Naming"))

    def test_a_category_with_a_space_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line().replace("category=naming", "category=nam ing"))

    def test_a_line_separator_does_not_start_a_finding_line(self):
        self.assertEqual(reviewfindings.parse_finding_lines("path=x\u2028" + finding_line()), [])

    def test_a_next_line_character_does_not_start_a_finding_line(self):
        self.assertEqual(reviewfindings.parse_finding_lines("path=x\x85" + finding_line()), [])

    def test_a_bare_carriage_return_does_not_start_a_finding_line(self):
        self.assertEqual(reviewfindings.parse_finding_lines("path=x\r" + finding_line()), [])

    def test_lines_from_two_runs_fail(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line() + "\n" + finding_line(run=OTHER_RUN))

    def test_another_version_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines(finding_line().replace(" v1 ", " v2 "))

    def test_a_marker_inside_a_longer_line_is_not_read(self):
        self.assertEqual(reviewfindings.parse_finding_lines("model said: " + finding_line()), [])


if __name__ == "__main__":
    unittest.main()
