"""The CI review's MEDIUM/LOW findings block and its `TRIMTAB-FINDING v1` lines (ADR 0088, piece 1).

Under `review.comment_policy: "blocking-only"` the review threads only CRITICAL and HIGH, and lists MEDIUM
and LOW in one block in its summary comment. The facts job runs `trimtab review-findings` on that comment and
the checked-out head, and prints one `TRIMTAB-FINDING v1` line per finding. The block is model output, so it
is read strictly: any row out of shape fails the whole read, and the facts job then reports `fail-closed`.
A CRITICAL or HIGH row in the block fails too, so a blocker can never be filed away as an issue.

The finding's text is never in the line; piece 2 reads it from the summary comment. Keys are E8's
(`planreview.thread_key`), computed here from the head, never taken from the model.

Standard library only (ENG-3). The pure functions take a `read_line` callable; only `main` reads files.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass

from trimtab.planreview import thread_key
from trimtab.planrows import FactsError

OPEN = "<!-- trimtab-findings v1 -->"
CLOSE = "<!-- /trimtab-findings -->"
HEADER = ("| severity | path | line | category | finding |", "|---|---|---|---|---|")
SEVERITIES = ("medium", "low")
PATH = re.compile(r"[A-Za-z0-9._/@+-]+")  # planreview._THREAD_LINE's path class
CATEGORY = re.compile(r"[a-z0-9-]+")
LINE = re.compile(r"[1-9][0-9]{0,6}")
CONTROL = re.compile(r"[\x00-\x1f\x7f\x85  ]")
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
_FINDING_LINE = re.compile(r"TRIMTAB-FINDING v1 run=(?P<run>\S+) severity=(?P<severity>medium|low) "
                           r"path=(?P<path>[A-Za-z0-9._/@+-]+) line=(?P<line>[0-9]+) "
                           r"category=(?P<category>[a-z0-9-]+) key=(?P<key>[0-9a-f]{64})")


@dataclass(frozen=True)
class Finding:
    """One MEDIUM or LOW finding from the summary block, anchored and keyed at the reviewed head."""

    run: str
    severity: str
    path: str
    line: int
    category: str
    key: str


def _path_ok(path: str) -> bool:
    return bool(PATH.fullmatch(path)) and not path.startswith("/") and ".." not in path.split("/")


def _row(raw: str) -> tuple[str, str, int, str]:
    if not (raw.startswith("| ") and raw.endswith(" |")):
        raise FactsError("a findings row is not a table row")
    cells = [c.strip() for c in raw[2:-2].split(" | ")]
    if len(cells) != 5 or any("|" in c for c in cells):
        raise FactsError("a findings row must have exactly five cells")
    severity, path, line, category, text = cells
    if severity not in SEVERITIES:
        raise FactsError(f"the findings block lists a {severity!r} finding; only medium and low belong there")
    if not _path_ok(path) or not LINE.fullmatch(line) or not CATEGORY.fullmatch(category) or not text:
        raise FactsError("a findings row has a path, line, category or finding out of shape")
    return severity, path, int(line), category


def parse_block(body: str) -> list[tuple[str, str, int, str]]:
    """The rows of the summary's one findings block, as (severity, path, line, category).

    Only the block is held to the control-character rule: the rest of the summary is prose nobody parses.
    A line may end in CRLF; a carriage return anywhere else in a block line fails the read."""
    lines = [line.removesuffix("\r") for line in body.split("\n")]
    opens = [i for i, line in enumerate(lines) if line == OPEN]
    if len(opens) != 1 or sum(line == CLOSE for line in lines) != 1:
        raise FactsError("the summary must hold exactly one findings block")
    start = opens[0]
    try:
        end = lines.index(CLOSE, start)
    except ValueError:
        raise FactsError("the findings block is not closed after it opens") from None
    inner = lines[start + 1:end]
    if any(CONTROL.search(line) for line in inner):
        raise FactsError("the findings block holds a control character")
    if tuple(inner[:2]) != HEADER:
        raise FactsError("the findings block does not open with its header rows")
    return [_row(raw) for raw in inner[2:]]


def findings(run: str, body: str, read_line: Callable[[str, int], str | None]) -> list[Finding]:
    """The block's findings, keyed at the head; a row whose anchor is not at the head fails the read.

    A repeat is the same key on the same line. The key holds no line number, so the same text on two lines
    is two findings (ADR 0088, Amendment 1)."""
    out: dict[tuple[str, int], Finding] = {}
    for severity, path, line, category in parse_block(body):
        text = read_line(path, line)
        if text is None:
            raise FactsError(f"a finding names {path}:{line}, which is not at the reviewed head")
        key = thread_key(path, category, text)
        out.setdefault((key, line), Finding(run, severity, path, line, category, key))
    return list(out.values())


def finding_line(f: Finding) -> str:
    return (f"TRIMTAB-FINDING v1 run={f.run} severity={f.severity} path={f.path} line={f.line} "
            f"category={f.category} key={f.key}")


def parse_finding_lines(log: str) -> list[Finding]:
    """Every `TRIMTAB-FINDING v1` line at a line's start, under `planreview.parse_facts`'s rules."""
    out: list[Finding] = []
    for raw in log.split("\n"):  # "\n" only, as Actions logs do (see parse_facts)
        line = _STAMP.sub("", raw.removesuffix("\r"), count=1)
        if line.startswith("TRIMTAB-FINDING"):
            m = _FINDING_LINE.fullmatch(line)
            if m is None:
                raise FactsError("a TRIMTAB-FINDING line is not in the v1 shape")
            out.append(Finding(m["run"], m["severity"], m["path"], int(m["line"]), m["category"], m["key"]))
    return out


def _reader(root: pathlib.Path) -> Callable[[str, int], str | None]:
    """Lines of the checkout under `root`, each file read once per run and decoded as E8 reads the commit
    (`planfacts.line_text`: UTF-8 with replacement), so the keys match E8's."""
    base = root.resolve()
    files: dict[str, list[str] | None] = {}

    def lines_of(path: str) -> list[str] | None:
        if path not in files:
            target = (base / path).resolve()
            if not target.is_relative_to(base):
                raise FactsError(f"{path} resolves outside the reviewed checkout")
            if not target.is_file():
                files[path] = None
            else:
                text = target.read_bytes().decode("utf-8", "replace")
                # A final newline ends the last line; it does not start one more.
                files[path] = text.removesuffix("\n").split("\n") if text else []
        return files[path]

    def read_line(path: str, line: int) -> str | None:
        lines = lines_of(path)
        return lines[line - 1] if lines is not None and 1 <= line <= len(lines) else None

    return read_line


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="trimtab review-findings",
                                     description="print a TRIMTAB-FINDING v1 line per MEDIUM/LOW finding (ADR 0088)")
    parser.add_argument("--run", required=True, help="the review run's id")
    parser.add_argument("--body", required=True, type=pathlib.Path, help="a file holding the summary comment")
    parser.add_argument("--root", required=True, type=pathlib.Path, help="the checked-out reviewed head")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]+", args.run):
        print("error: --run must be a run id", file=sys.stderr)
        return 2
    try:
        body = args.body.read_text(encoding="utf-8", errors="strict")
        found = findings(args.run, body, _reader(args.root))
    except (FactsError, OSError, UnicodeDecodeError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    for f in found:
        print(finding_line(f))
    return 0
