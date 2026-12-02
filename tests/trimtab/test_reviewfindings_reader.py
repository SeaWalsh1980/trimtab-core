"""`trimtab review-findings`: reading the checked-out head and the summary file (ADR 0088, piece 1)."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import tempfile
import unittest

from trimtab import cli, reviewfindings, reviewfindings_reader
from trimtab.planreview import thread_key

RUN = "12345"
OPEN = "<!-- trimtab-findings v1 -->"
CLOSE = "<!-- /trimtab-findings -->"
HEADER = "| severity | path | line | category | finding |\n|---|---|---|---|---|"


def summary(*rows: str) -> str:
    return "\n".join(["## Review", OPEN, HEADER, *rows, CLOSE, ""])


def expected(path: str, line: int, text: str) -> str:
    key = thread_key(path, "naming", text)
    return reviewfindings.finding_line(reviewfindings.Finding(RUN, "low", path, line, "naming", key)) + "\n"


class Head(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.root = self.tmp / "head"
        self.root.mkdir()
        self.body = self.tmp / "body.md"

    def write(self, path: str, data: bytes) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def run_main(self, body: str | bytes, *, run: str = RUN, entry=reviewfindings_reader.main) -> tuple[int, str, str]:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.body.write_bytes(body)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = entry(["--run", run, "--body", str(self.body), "--root", str(self.root)])
        return code, out.getvalue(), err.getvalue()


class Reading(Head):
    def test_prints_one_line_per_finding(self):
        self.write("trimtab/x.py", b"import os\ndef f():\n")

        result = self.run_main(summary("| low | trimtab/x.py | 2 | naming | f says nothing. |"))

        self.assertEqual(result, (0, expected("trimtab/x.py", 2, "def f():"), ""))

    def test_the_line_after_a_final_newline_is_past_the_end(self):
        self.write("a.py", b"one\ntwo\n")

        code, out, _ = self.run_main(summary("| low | a.py | 3 | naming | Past the end. |"))

        self.assertEqual((code, out), (2, ""))

    def test_the_last_line_without_a_final_newline_is_read(self):
        self.write("a.py", b"one\ntwo")

        result = self.run_main(summary("| low | a.py | 2 | naming | Last line. |"))

        self.assertEqual(result, (0, expected("a.py", 2, "two"), ""))

    def test_line_one_of_an_empty_file_is_past_the_end(self):
        self.write("a.py", b"")

        code, out, _ = self.run_main(summary("| low | a.py | 1 | naming | Empty. |"))

        self.assertEqual((code, out), (2, ""))

    def test_a_file_that_is_not_utf8_is_keyed_as_e8_reads_it(self):
        self.write("a.py", b"caf\xe9 = 1\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | Latin-1. |"))

        self.assertEqual(result, (0, expected("a.py", 1, "caf\ufffd = 1"), ""))

    def test_a_directory_named_as_the_path_reads_as_absent(self):
        (self.root / "pkg").mkdir()

        code, out, _ = self.run_main(summary("| low | pkg | 1 | naming | A directory. |"))

        self.assertEqual((code, out), (2, ""))

    def test_each_file_is_read_once_per_run(self):
        self.write("a.py", b"one\ntwo\nthree\n")
        read_line = reviewfindings_reader.checkout_reader(self.root)

        first = read_line("a.py", 1)
        self.write("a.py", b"changed\n")

        self.assertEqual([first, read_line("a.py", 3)], ["one", "three"])

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs POSIX symlinks")
    def test_a_path_that_resolves_outside_the_root_fails(self):
        (self.tmp / "secret.py").write_text("x\n")
        (self.root / "link.py").symlink_to(self.tmp / "secret.py")

        code, out, err = self.run_main(summary("| low | link.py | 1 | naming | Escapes the root. |"))

        self.assertEqual((code, out), (2, ""))
        self.assertIn("outside the reviewed checkout", err)


    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs POSIX symlinks")
    def test_a_symlink_loop_fails_as_an_error(self):
        (self.root / "a.py").symlink_to(self.root / "b.py")
        (self.root / "b.py").symlink_to(self.root / "a.py")

        code, out, err = self.run_main(summary("| low | a.py | 1 | naming | A loop. |"))

        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("error:"))


class Refusals(Head):
    def test_a_run_that_is_not_a_number_fails(self):
        code, out, err = self.run_main(summary(), run="abc")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--run", err)

    def test_an_empty_run_fails(self):
        code, out, err = self.run_main(summary(), run="")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--run", err)

    def test_an_error_names_the_run(self):
        _, _, err = self.run_main("## Review\n\nno block\n")

        self.assertTrue(err.startswith(f"error: run {RUN}: "))

    def test_a_body_that_is_not_utf8_fails(self):
        code, out, err = self.run_main(b"\xff" + summary().encode())

        self.assertEqual((code, out), (2, ""))
        self.assertIn("error:", err)

    def test_a_missing_body_file_fails(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = reviewfindings_reader.main(["--run", RUN, "--body", str(self.tmp / "nope.md"),
                                               "--root", str(self.root)])

        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertIn("error:", err.getvalue())

    def test_a_malformed_block_fails(self):
        code, out, err = self.run_main("## Review\n\nno block\n")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("findings block", err)


class Dispatch(Head):
    def test_the_trimtab_command_runs_review_findings(self):
        self.write("a.py", b"one\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | One. |"),
                               entry=lambda argv: cli.main(["review-findings", *argv]))

        self.assertEqual(result, (0, expected("a.py", 1, "one"), ""))


if __name__ == "__main__":
    unittest.main()
