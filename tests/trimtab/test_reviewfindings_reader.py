"""`trimtab review-findings`: reading the reviewed commit and the summary file (ADR 0088, piece 1)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import pathlib
import subprocess
import tempfile
import unittest

from test_enforcement_tools import git
from test_scrub import isolate_git
from trimtab import cli, planfacts, reviewfindings, reviewfindings_reader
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


class TreeGit:
    """An in-memory stand-in for `Git` that answers the reads `commit_reader` makes. Each path lists as one
    blob of its own content's size, unless `sizes` names another; `listing` replaces every listing, to show
    entries real git does not produce for one path; `kind` is what the head is."""

    def __init__(self, files: dict[str, bytes], *, sizes: dict[str, int] | None = None,
                 listing: str | None = None, kind: str = "commit"):
        self.files, self.sizes, self.listing, self.kind = files, sizes or {}, listing, kind

    def check(self, repo) -> None:
        pass

    def __call__(self, repo, *args: str) -> str:
        if args[:2] == ("cat-file", "-t"):
            return self.kind + "\n"
        if self.listing is not None:
            return self.listing
        path = args[-1]
        if path not in self.files:
            return ""
        return entry(path, self.sizes.get(path, len(self.files[path])), oid=oid(path))

    def bytes(self, repo, *args: str) -> bytes:
        return next(data for path, data in self.files.items() if oid(path) == args[-1])


def oid(path: str) -> str:
    return hashlib.sha1(path.encode()).hexdigest()


def entry(path: str, size: int = 4, kind: str = "blob", oid: str = "b" * 40) -> str:
    return f"100644 {kind} {oid} {size:>7}\t{path}\0"


def outside_any_repository(path: pathlib.Path) -> bool:
    """Whether git, searching upward from `path` as `Git` does (it drops GIT_CEILING_DIRECTORIES), finds no
    work tree."""
    env = {k: v for k, v in os.environ.items() if k != "GIT_CEILING_DIRECTORIES"}
    done = subprocess.run(["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"], env=env,
                          capture_output=True, text=True)
    return done.returncode != 0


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
        git_ = TreeGit({"a.py": b"one\ntwo\nthree\n"})
        read_line = reviewfindings_reader.commit_reader(git_, self.repo, "a" * 40)

        first = read_line("a.py", 1)
        git_.files["a.py"] = b"changed\n"

        self.assertEqual([first, read_line("a.py", 3)], ["one", "three"])

    def test_an_entry_named_other_than_the_path_reads_as_absent(self):
        read_line = reviewfindings_reader.commit_reader(TreeGit({}, listing=entry("b.py")), self.repo, "a" * 40)

        self.assertIsNone(read_line("a.py", 1))

    def test_an_entry_out_of_shape_reads_as_absent(self):
        read_line = reviewfindings_reader.commit_reader(TreeGit({}, listing="100644 blob\ta.py\0"), self.repo, "a" * 40)

        self.assertIsNone(read_line("a.py", 1))

    def test_a_path_with_two_entries_fails(self):
        read_line = reviewfindings_reader.commit_reader(TreeGit({}, listing=entry("a.py") * 2), self.repo, "a" * 40)

        with self.assertRaises(reviewfindings_reader.FactsError):
            read_line("a.py", 1)

    def test_a_submodule_reads_as_absent(self):
        self.commit_bytes("a.py", b"one\n")
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{'c' * 40},sub")
        head = self.record("a.py")

        code, out, err = self.run_main(summary("| low | sub | 1 | naming | A submodule. |"), head)

        self.assertEqual((code, out), (2, ""))
        self.assertIn("sub:1, which is not at the reviewed head", err)

    def test_a_file_of_exactly_the_size_limit_is_read(self):
        head = self.commit_bytes("big.txt", b"x\n" * (reviewfindings_reader.MAX_FILE_BYTES // 2))

        result = self.run_main(summary("| low | big.txt | 1 | naming | At the limit. |"), head)

        self.assertEqual(result, (0, expected("big.txt", 1, "x"), ""))

    def test_keys_match_e8_on_the_same_commit(self):
        cases = {"plain.py": b"one\ntwo\n", "open.py": b"one\ntwo", "blank.py": b"\n", "latin.py": b"caf\xe9\n"}
        for path, data in cases.items():
            (self.repo / path).write_bytes(data)
        head = self.record(*cases)
        e8 = planfacts.GitHubFacts("o/r", None, Git(), self.repo, None)
        read_line = reviewfindings_reader.commit_reader(Git(), self.repo, head)

        for path, line in (("plain.py", 2), ("open.py", 2), ("blank.py", 1), ("latin.py", 1), ("plain.py", 3)):
            with self.subTest(path=path, line=line):
                self.assertEqual(read_line(path, line), e8.line_text(head, path, line))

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

    def test_an_empty_block_at_an_unknown_head_fails(self):
        self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary(), UNKNOWN_HEAD)

        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(f"error: run {RUN}: "))
        self.assertIn(f"{UNKNOWN_HEAD} is not a commit the clone holds", err)

    def test_an_empty_block_in_a_shallow_clone_fails(self):
        self.commit_bytes("a.py", b"one\n")
        head = self.commit_bytes("b.py", b"two\n")
        shallow = self.tmp / "shallow"
        git(self.tmp, "clone", "-q", "--depth", "1", f"file://{self.repo}", str(shallow))
        self.repo = shallow

        code, out, err = self.run_main(summary(), head)

        self.assertEqual((code, out), (2, ""))
        self.assertIn("shallow", err)

    def test_an_empty_block_at_a_root_outside_any_repository_fails(self):
        head = self.commit_bytes("a.py", b"one\n")
        self.repo = self.tmp / "not-a-repo"
        self.repo.mkdir()
        if not outside_any_repository(self.repo):
            self.skipTest("the temporary directory is inside a git work tree, which git finds by searching upward")

        code, out, err = self.run_main(summary(), head)

        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(f"error: run {RUN}: git rev-parse in not-a-repo exited"))

    def test_a_head_that_names_a_tree_fails(self):
        self.commit_bytes("a.py", b"one\n")
        tree = git(self.repo, "rev-parse", "HEAD^{tree}")

        code, out, err = self.run_main(summary(), tree)

        self.assertEqual((code, out), (2, ""))
        self.assertIn(f"{tree} is not a commit the clone holds (it is a tree)", err)

    def test_a_summary_of_exactly_the_size_limit_is_read(self):
        head = self.commit_bytes("a.py", b"one\n")
        body = summary()

        result = self.run_main(body + "x" * (reviewfindings_reader.MAX_BODY_BYTES - len(body)), head)

        self.assertEqual(result, (0, "", ""))

    def test_a_summary_one_byte_over_the_size_limit_fails_naming_the_run(self):
        head = self.commit_bytes("a.py", b"one\n")
        body = summary()

        code, out, err = self.run_main(body + "x" * (reviewfindings_reader.MAX_BODY_BYTES + 1 - len(body)), head)

        self.assertEqual((code, out), (2, ""))
        limit = reviewfindings_reader.MAX_BODY_BYTES
        self.assertEqual(err, f"error: run {RUN}: the summary is larger than {limit} bytes\n")

    def test_an_unknown_head_fails(self):
        self.commit_bytes("a.py", b"one\n")

        code, out, err = self.run_main(summary("| low | a.py | 1 | naming | One. |"), UNKNOWN_HEAD)

        self.assertEqual((code, out), (2, ""))
        self.assertIn(f"error: run {RUN}: {UNKNOWN_HEAD} is not a commit the clone holds", err)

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
        self.assertEqual(err, f"error: run {RUN}: the summary is not UTF-8 (byte 0)\n")

    def test_a_missing_body_file_fails_as_a_missing_file(self):
        head = self.commit_bytes("a.py", b"one\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = reviewfindings_reader.main(["--run", RUN, "--body", str(self.tmp / "nope.md"),
                                               "--root", str(self.repo), "--head", head])

        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertEqual(err.getvalue(), f"error: run {RUN}: the summary file cannot be read (FileNotFoundError)\n")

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


class TotalLimit(unittest.TestCase):
    """Four files at the per-file limit together make exactly the total limit."""

    def reader(self, *sizes: int):
        files = {f"f{i}.txt": b"x\n" for i in range(len(sizes))}
        listed = {f"f{i}.txt": size for i, size in enumerate(sizes)}
        return reviewfindings_reader.commit_reader(TreeGit(files, sizes=listed), pathlib.Path("."), "a" * 40)

    def test_the_limits_fit_four_files_at_the_file_limit(self):
        self.assertEqual(reviewfindings_reader.MAX_FILE_BYTES * 4, reviewfindings_reader.MAX_READ_BYTES)

    def test_anchored_files_of_exactly_the_total_limit_are_read(self):
        read_line = self.reader(*[reviewfindings_reader.MAX_FILE_BYTES] * 4)

        self.assertEqual([read_line(f"f{i}.txt", 1) for i in range(4)], ["x"] * 4)

    def test_anchored_files_one_byte_over_the_total_limit_fail(self):
        read_line = self.reader(*[reviewfindings_reader.MAX_FILE_BYTES] * 4, 1)
        for i in range(4):
            read_line(f"f{i}.txt", 1)

        with self.assertRaisesRegex(reviewfindings_reader.FactsError, "together"):
            read_line("f4.txt", 1)

    def test_a_file_read_again_is_not_counted_again(self):
        read_line = self.reader(*[reviewfindings_reader.MAX_FILE_BYTES] * 4)
        for i in range(4):
            read_line(f"f{i}.txt", 1)

        self.assertEqual(read_line("f0.txt", 1), "x")


class Dispatch(Head):
    def test_the_trimtab_command_runs_review_findings(self):
        head = self.commit_bytes("a.py", b"one\n")

        result = self.run_main(summary("| low | a.py | 1 | naming | One. |"), head,
                               entry=lambda argv: cli.main(["review-findings", *argv]))

        self.assertEqual(result, (0, expected("a.py", 1, "one"), ""))


if __name__ == "__main__":
    unittest.main()
