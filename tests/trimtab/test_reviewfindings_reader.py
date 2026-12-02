"""`trimtab review-findings`: reading the reviewed commit and the summary file (ADR 0088, piece 1)."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import tempfile
import unittest

from test_enforcement_tools import git
from test_scrub import isolate_git
from trimtab import cli, reviewfindings, reviewfindings_reader
from trimtab.enforcement.tools import Git
from trimtab.planreview import thread_key

RUN = "12345"
OPEN = "<!-- trimtab-findings v1 -->"
CLOSE = "<!-- /trimtab-findings -->"
HEADER = "| severity | path | line | category | finding |\n|---|---|---|---|---|"
UNKNOWN_HEAD = "f" * 40
REPLACEMENT = chr(0xFFFD)  # what UTF-8 decoding with "replace" puts for a byte it cannot read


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
        isolate_git(self, self.tmp)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.body = self.tmp / "body.md"

    def record(self, *paths: str) -> str:
        git(self.repo, "add", *paths)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", paths[0])
        return git(self.repo, "rev-parse", "HEAD")

    def commit_bytes(self, path: str, data: bytes) -> str:
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return self.record(path)

    def run_main(self, body: str | bytes, head: str, *, run: str = RUN,
                 entry=reviewfindings_reader.main) -> tuple[int, str, str]:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.body.write_bytes(body)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = entry(["--run", run, "--body", str(self.body), "--root", str(self.repo), "--head", head])
        return code, out.getvalue(), err.getvalue()


class Reading(Head):
    def test_prints_one_line_per_finding(self):
        head = self.commit_bytes("trimtab/x.py", b"import os\ndef f():\n")

        result = self.run_main(summary("| low | trimtab/x.py | 2 | naming | f says nothing. |"), head)

        self.assertEqual(result, (0, expected("trimtab/x.py", 2, "def f():"), ""))

    def test_the_line_after_a_final_newline_is_past_the_end(self):
        head = self.commit_bytes("a.py", b"one\ntwo\n")

        code, out, _ = self.run_main(summary("| low | a.py | 3 | naming | Past the end. |"), head)

        self.assertEqual((code, out), (2, ""))

    def test_the_last_line_without_a_final_newline_is_read(self):
        head = self.commit_bytes("a.py", b"one\ntwo")

        result = self.run_main(summary("| low | a.py | 2 | naming | Last line. |"), head)

        self.assertEqual(result, (0, expected("a.py", 2, "two"), ""))

    def test_line_one_of_an_empty_file_is_past_the_end(self):
        head = self.commit_bytes("a.py", b"")

        code, out, _ = self.run_main(summary("| low | a.py | 1 | naming | Empty. |"), head)

        self.assertEqual((code, out), (2, ""))

    def test_a_file_that_is_not_utf8_is_keyed_as_e8_reads_it(self):
        head = self.commit_bytes("a.py", b"caf\xe9 = 1\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | Latin-1. |"), head)

        self.assertEqual(result, (0, expected("a.py", 1, f"caf{REPLACEMENT} = 1"), ""))

    def test_a_directory_reads_as_absent(self):
        head = self.commit_bytes("pkg/a.py", b"one\n")

        code, out, _ = self.run_main(summary("| low | pkg | 1 | naming | A directory. |"), head)

        self.assertEqual((code, out), (2, ""))

    def test_the_commit_is_read_not_the_working_tree(self):
        head = self.commit_bytes("a.py", b"committed\n")
        (self.repo / "a.py").write_bytes(b"edited\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | Committed. |"), head)

        self.assertEqual(result, (0, expected("a.py", 1, "committed"), ""))

    def test_an_untracked_file_reads_as_absent(self):
        head = self.commit_bytes("a.py", b"one\n")
        (self.repo / "b.py").write_bytes(b"untracked\n")

        code, out, _ = self.run_main(summary("| low | b.py | 1 | naming | Untracked. |"), head)

        self.assertEqual((code, out), (2, ""))

    def test_the_git_directory_reads_as_absent(self):
        head = self.commit_bytes("a.py", b"one\n")

        code, out, _ = self.run_main(summary("| low | .git/config | 1 | naming | Config. |"), head)

        self.assertEqual((code, out), (2, ""))

    @unittest.skipUnless(hasattr(os, "symlink") and os.name == "posix", "needs POSIX symlinks")
    def test_a_symlink_is_keyed_on_its_link_text_as_e8_keys_it(self):
        (self.repo / "real.py").write_bytes(b"real\n")
        (self.repo / "link.py").symlink_to("real.py")
        head = self.record("link.py", "real.py")

        result = self.run_main(summary("| low | link.py | 1 | naming | A link. |"), head)

        self.assertEqual(result, (0, expected("link.py", 1, "real.py"), ""))

    def test_each_file_is_read_once_per_run(self):
        head = self.commit_bytes("a.py", b"one\ntwo\nthree\n")
        read_line = reviewfindings_reader.commit_reader(Git(), self.repo, head)

        first = read_line("a.py", 1)
        self.commit_bytes("a.py", b"changed\n")

        self.assertEqual([first, read_line("a.py", 3)], ["one", "three"])


    def test_line_one_of_a_file_holding_only_a_newline_is_an_empty_line(self):
        head = self.commit_bytes("a.py", b"\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | Blank. |"), head)

        self.assertEqual(result, (0, expected("a.py", 1, ""), ""))


class Refusals(Head):
    def test_a_file_over_the_size_limit_fails(self):
        head = self.commit_bytes("big.txt", b"x\n" * (reviewfindings_reader.MAX_FILE_BYTES // 2 + 1))

        code, out, err = self.run_main(summary("| low | big.txt | 1 | naming | Big. |"), head)

        self.assertEqual((code, out), (2, ""))
        self.assertIn("larger than", err)

    def test_an_unknown_head_fails(self):
        self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary("| low | a.py | 1 | naming | One. |"), UNKNOWN_HEAD)

        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(f"error: run {RUN}: "))

    def test_a_head_that_is_not_a_sha_fails(self):
        self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary(), "HEAD")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--head", err)

    def test_a_run_that_is_not_a_number_fails(self):
        head = self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary(), head, run="abc")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--run", err)

    def test_an_empty_run_fails(self):
        head = self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary(), head, run="")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--run", err)

    def test_a_run_with_a_leading_zero_fails(self):
        head = self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary(), head, run="0123")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("--run", err)

    def test_an_error_names_the_run(self):
        head = self.commit_bytes("a.py", b"one\n")

        _, _, err = self.run_main("## Review\n\nno block\n", head)

        self.assertTrue(err.startswith(f"error: run {RUN}: "))

    def test_a_body_that_is_not_utf8_fails_as_a_decoding_error(self):
        head = self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(b"\xff" + summary().encode(), head)

        self.assertEqual((code, out), (2, ""))
        self.assertIn("can't decode", err)

    def test_a_missing_body_file_fails_as_a_missing_file(self):
        head = self.commit_bytes("a.py", b"one\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = reviewfindings_reader.main(["--run", RUN, "--body", str(self.tmp / "nope.md"),
                                               "--root", str(self.repo), "--head", head])

        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertIn("No such file", err.getvalue())

    def test_a_malformed_block_fails(self):
        head = self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main("## Review\n\nno block\n", head)

        self.assertEqual((code, out), (2, ""))
        self.assertIn("findings block", err)


    def test_a_block_over_the_row_limit_fails_naming_the_run(self):
        head = self.commit_bytes("a.py", b"one\n")
        rows = ["| low | a.py | 1 | naming | One. |"] * (reviewfindings.MAX_ROWS + 1)

        code, out, err = self.run_main(summary(*rows), head)

        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(f"error: run {RUN}: "))
        self.assertIn(str(reviewfindings.MAX_ROWS), err)


class Dispatch(Head):
    def test_the_trimtab_command_runs_review_findings(self):
        head = self.commit_bytes("a.py", b"one\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | One. |"), head,
                               entry=lambda argv: cli.main(["review-findings", *argv]))

        self.assertEqual(result, (0, expected("a.py", 1, "one"), ""))


if __name__ == "__main__":
    unittest.main()
