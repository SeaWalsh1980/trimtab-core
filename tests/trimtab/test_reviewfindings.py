"""The MEDIUM/LOW findings block and its `TRIMTAB-FINDING v1` lines (ADR 0088, piece 1)."""

from __future__ import annotations

import contextlib
import io
import pathlib
import tempfile
import unittest

from trimtab import reviewfindings
from trimtab.planreview import thread_key
from trimtab.planrows import FactsError

RUN = "12345"
OPEN = "<!-- trimtab-findings v1 -->"
CLOSE = "<!-- /trimtab-findings -->"
HEADER = "| severity | path | line | category | finding |\n|---|---|---|---|---|"
FILES = {"trimtab/x.py": ["import os", "def f():", "    return  os.sep"]}


def block(*rows: str) -> str:
    return "\n".join([OPEN, HEADER, *rows, CLOSE])


def summary(*rows: str) -> str:
    return f"## Review\n\nNo blocking findings.\n\n{block(*rows)}\n"


def read_line(path: str, line: int) -> str | None:
    lines = FILES.get(path)
    if lines is None or not 1 <= line <= len(lines):
        return None
    return lines[line - 1]


MEDIUM_ROW = "| medium | trimtab/x.py | 3 | error-handling | Returns a separator nobody checks. |"
LOW_ROW = "| low | trimtab/x.py | 2 | naming | f says nothing. |"


class Block(unittest.TestCase):
    def test_a_block_yields_one_line_per_row(self):
        found = reviewfindings.findings(RUN, summary(MEDIUM_ROW, LOW_ROW), read_line)

        self.assertEqual([(f.severity, f.path, f.line, f.category) for f in found],
                         [("medium", "trimtab/x.py", 3, "error-handling"), ("low", "trimtab/x.py", 2, "naming")])

    def test_an_empty_block_yields_none(self):
        self.assertEqual(reviewfindings.findings(RUN, summary(), read_line), [])

    def test_a_missing_block_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_block("## Review\n\nNothing to see.\n")

    def test_two_blocks_fail(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_block(block(MEDIUM_ROW) + "\n" + block(LOW_ROW))

    def test_a_critical_or_high_row_fails(self):
        for severity in ("critical", "high"):
            with self.subTest(severity), self.assertRaises(FactsError):
                reviewfindings.parse_block(block(f"| {severity} | trimtab/x.py | 3 | auth | Hidden blocker. |"))

    def test_a_path_absent_at_the_head_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.findings(RUN, summary("| low | trimtab/gone.py | 1 | naming | Gone. |"), read_line)

    def test_a_line_past_the_end_fails(self):
        with self.assertRaises(FactsError):
            reviewfindings.findings(RUN, summary("| low | trimtab/x.py | 99 | naming | Past the end. |"), read_line)

    def test_a_pipe_or_control_character_in_a_cell_fails(self):
        bad = {
            "an extra cell": "| low | trimtab/x.py | 2 | naming | a | b |",
            "a control character": "| low | trimtab/x.py | 2 | naming | a\x0bTRIMTAB-FINDING v1 |",
            "a bad path": "| low | ../etc/passwd | 2 | naming | a |",
            "a bad category": "| low | trimtab/x.py | 2 | Not A Slug | a |",
            "a line that is not a number": "| low | trimtab/x.py | two | naming | a |",
        }
        for name, row in bad.items():
            with self.subTest(name), self.assertRaises(FactsError):
                reviewfindings.parse_block(block(row))

    def test_a_repeated_finding_is_listed_once(self):
        found = reviewfindings.findings(RUN, summary(LOW_ROW, LOW_ROW), read_line)

        self.assertEqual(len(found), 1)

    def test_the_key_matches_thread_key(self):
        (found,) = reviewfindings.findings(RUN, summary(MEDIUM_ROW), read_line)

        self.assertEqual(found.key, thread_key("trimtab/x.py", "error-handling", "    return  os.sep"))


class Lines(unittest.TestCase):
    def test_lines_round_trip_through_the_reader(self):
        found = reviewfindings.findings(RUN, summary(MEDIUM_ROW, LOW_ROW), read_line)
        log = "\n".join(["2026-12-01T10:00:00.0000000Z setup", *(reviewfindings.finding_line(f) for f in found)])

        self.assertEqual(reviewfindings.parse_finding_lines(log), found)

    def test_a_malformed_finding_line_fails_the_read(self):
        with self.assertRaises(FactsError):
            reviewfindings.parse_finding_lines("TRIMTAB-FINDING v1 run=1 severity=high path=a line=1 category=x key=0")

    def test_a_marker_inside_a_longer_line_is_not_read(self):
        (found,) = reviewfindings.findings(RUN, summary(LOW_ROW), read_line)
        echoed = "model said: " + reviewfindings.finding_line(found)

        self.assertEqual(reviewfindings.parse_finding_lines(echoed), [])


class Cli(unittest.TestCase):
    def run_cli(self, root: pathlib.Path, body: str) -> tuple[int, str, str]:
        body_file = root.parent / "body.md"
        body_file.write_text(body)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = reviewfindings.main(["--run", RUN, "--body", str(body_file), "--root", str(root)])
        return code, out.getvalue(), err.getvalue()

    def test_the_cli_prints_one_line_per_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "head"
            (root / "trimtab").mkdir(parents=True)
            (root / "trimtab" / "x.py").write_text("\n".join(FILES["trimtab/x.py"]) + "\n")

            code, out, _ = self.run_cli(root, summary(MEDIUM_ROW))

        self.assertEqual((code, out.count("TRIMTAB-FINDING v1 ")), (0, 1))

    def test_the_cli_refuses_a_path_outside_the_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "head"
            root.mkdir()
            (pathlib.Path(tmp) / "secret.py").write_text("x\n")
            (root / "link.py").symlink_to(pathlib.Path(tmp) / "secret.py")

            code, out, err = self.run_cli(root, summary("| low | link.py | 1 | naming | Escapes the root. |"))

        self.assertEqual((code, out), (2, ""))
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
