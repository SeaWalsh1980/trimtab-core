"""`trimtab review-findings`: the I/O around `trimtab.reviewfindings` (ADR 0088, piece 1).

Reads the summary comment from a file and each anchored line from the reviewed commit, through git, and
prints one `TRIMTAB-FINDING v1` line per finding. All parsing is in `reviewfindings`; this module reads the
inputs, checks the command line and prints. Standard library only (ENG-3).
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys
from collections.abc import Callable

from trimtab import reviewfindings
from trimtab.enforcement.tools import Git, ToolError
from trimtab.planrows import FactsError

SHA = re.compile(r"[0-9a-f]{40}")
MAX_FILE_BYTES = 4 * 1024 * 1024  # a source file a review anchors to; anything larger fails rather than loads whole
MAX_READ_BYTES = 16 * 1024 * 1024  # all the files one run reads together (ENG-6.2): MAX_ROWS rows can name many files
MAX_BODY_BYTES = 1024 * 1024  # the summary comment; GitHub holds a comment to 65,536 characters


def commit_reader(git: Git, repo: pathlib.Path, head: str) -> Callable[[str, int], str | None]:
    """Lines of the files at commit `head` in `repo`, read through git as E8 reads them (`planfacts.line_text`:
    the blob at `<commit>:<path>`, UTF-8 with replacement, a final newline ending the last line), so the keys
    match. Each file is read once per run.

    Only a path the commit holds as a blob reads: an untracked file, `.git/`, or a directory reads as absent,
    and a symlink reads as its link text. E8 differs in two ways: it reads a directory as present, which
    GitHub cannot anchor a comment on, and it has no size limit (ADR 0088, Amendment 4). A blob over
    `MAX_FILE_BYTES` fails the read, and so do files over `MAX_READ_BYTES` together. A git failure fails the
    read as a `ToolError`, or as a `FactsError` naming the head when the head cannot be read.

    The clone and the commit are checked here, before any row is read, so a shallow clone, a root outside
    any git repository, or a head that is not a commit the clone holds fails even a run whose block has no rows
    (ENG-2). Git searches upward from `repo`, so a root inside the clone, or another clone holding the same
    commit, reads the same commit and passes."""
    git.check(repo)  # a shallow clone, grafts or alternates, or a root outside any repository
    try:
        kind = git(repo, "cat-file", "-t", head).strip()
    except ToolError as err:
        raise FactsError(f"{head} is not a commit the clone holds ({err})") from err
    if kind != "commit":
        raise FactsError(f"{head} is not a commit the clone holds (it is a {kind})")
    files: dict[str, list[str] | None] = {}
    read = 0

    def lines_of(path: str) -> list[str] | None:
        nonlocal read
        if path not in files:
            entries = [e for e in git(repo, "ls-tree", "-l", "-z", "--full-tree", head, "--", path).split("\0") if e]
            if len(entries) > 1:
                raise FactsError(f"{path} names more than one entry at the reviewed commit")
            meta, _, name = entries[0].partition("\t") if entries else ("", "", "")
            fields = meta.split()
            if not entries or name != path or len(fields) != 4 or fields[1] != "blob":
                files[path] = None
            else:
                size = int(fields[3])
                if size > MAX_FILE_BYTES:
                    raise FactsError(f"{path} is larger than {MAX_FILE_BYTES} bytes")
                read += size
                if read > MAX_READ_BYTES:
                    raise FactsError(f"the anchored files are larger than {MAX_READ_BYTES} bytes together")
                text = git.bytes(repo, "cat-file", "blob", fields[2]).decode("utf-8", "replace")
                files[path] = text.removesuffix("\n").split("\n") if text else []
        return files[path]

    def read_line(path: str, line: int) -> str | None:
        lines = lines_of(path)
        return lines[line - 1] if lines is not None and 1 <= line <= len(lines) else None

    return read_line


def read_summary(path: pathlib.Path) -> str:
    """The summary file as text: at most `MAX_BODY_BYTES`, strict UTF-8."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_BODY_BYTES + 1)
    except OSError as err:
        raise FactsError(f"the summary file cannot be read ({type(err).__name__})") from err
    if len(raw) > MAX_BODY_BYTES:
        raise FactsError(f"the summary is larger than {MAX_BODY_BYTES} bytes")
    try:
        return raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as err:
        raise FactsError(f"the summary is not UTF-8 (byte {err.start})") from err


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="trimtab review-findings",
                                     description="print a TRIMTAB-FINDING v1 line per MEDIUM/LOW finding (ADR 0088)")
    parser.add_argument("--run", required=True, help="the review run's id")
    parser.add_argument("--body", required=True, type=pathlib.Path, help="a file holding the summary comment")
    parser.add_argument("--root", required=True, type=pathlib.Path, help="a clone holding the reviewed commit")
    parser.add_argument("--head", required=True, help="the reviewed commit's full SHA")
    args = parser.parse_args(argv)
    # Neither error below can name the run: the first has no valid one, and the second may not.
    if not reviewfindings.RUN.fullmatch(args.run):
        print("error: --run must be a run id", file=sys.stderr)
        return 2
    if not SHA.fullmatch(args.head):
        print("error: --head must be a full commit SHA", file=sys.stderr)
        return 2
    try:
        read_line = commit_reader(Git(), args.root, args.head)
        found = reviewfindings.findings(args.run, read_summary(args.body), read_line)
    except (FactsError, ToolError, OSError) as err:
        print(f"error: run {args.run}: {err}", file=sys.stderr)
        return 2
    for f in found:
        print(reviewfindings.finding_line(f))
    return 0
