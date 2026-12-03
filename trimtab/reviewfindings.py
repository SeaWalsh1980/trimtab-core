"""The CI review's MEDIUM/LOW findings block and its `TRIMTAB-FINDING v1` lines (ADR 0088, piece 1).

Under `review.comment_policy: "blocking-only"` the review threads only CRITICAL and HIGH, and lists MEDIUM
and LOW in one block in its summary comment. A facts job (G1, not built yet) is to run `trimtab
review-findings` on that comment and the reviewed commit, which prints one `TRIMTAB-FINDING v1` line per
finding. The block is model output, so it is read strictly: any row out of shape fails the whole read,
and the facts job then reports `fail-closed`. A CRITICAL or HIGH row in the block fails too, so a blocker
can never be filed away as an issue.

The finding's text is never in the line; piece 2 reads it from the summary comment. Keys are E8's
(`planreview.thread_key`), computed from the reviewed commit, never taken from the model.

Pure: the functions take a `read_line` callable and do no I/O. `trimtab.reviewfindings_reader` reads the
reviewed commit and the summary file and runs the command, as `planfacts` does for `planreview`.
Standard library only (ENG-3).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from trimtab.planreview import PATH_CLASS, fact_lines, thread_key
from trimtab.planrows import FactsError

OPEN = "<!-- trimtab-findings v1 -->"
CLOSE = "<!-- /trimtab-findings -->"
HEADER = ("| severity | path | line | category | finding |", "|---|---|---|---|---|")
SEVERITIES = ("medium", "low")
MAX_ROWS = 200  # ENG-6.2: the block is model output, so its size is bounded like any other input
LINE_CLASS = r"[1-9][0-9]{0,6}"
PATH = re.compile(PATH_CLASS)
CATEGORY = re.compile(r"[a-z0-9-]+")
LINE = re.compile(LINE_CLASS)
RUN_CLASS = r"[1-9][0-9]*"  # a GitHub run id: a positive integer, written without a leading zero
RUN = re.compile(RUN_CLASS)
# Controls, format characters (the marks, overrides, zero-width and invisible ones), and the line and
# paragraph separators: by Unicode category, so the list cannot fall behind the standard
HIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})
_FINDING_LINE = re.compile(r"TRIMTAB-FINDING v1 run=(?P<run>" + RUN_CLASS + r") severity=(?P<severity>medium|low) "
                           r"path=(?P<path>" + PATH_CLASS + r") line=(?P<line>" + LINE_CLASS + r") "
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


def hidden(text: str) -> bool:
    """Whether the text holds a character that controls the terminal or renders as something other than
    its bytes. Unassigned code points are not refused: Python's Unicode tables differ between versions."""
    return any(unicodedata.category(char) in HIDDEN for char in text)


def path_ok(path: str) -> bool:
    """A repository-relative path in the one form GitHub shows: no empty, `.` or `..` segment, so no leading,
    trailing or doubled slash. A path in another form would key differently from the same file's thread."""
    return bool(PATH.fullmatch(path)) and all(seg not in ("", ".", "..") for seg in path.split("/"))


def _row(raw: str) -> tuple[str, str, int, str]:
    if not (raw.startswith("| ") and raw.endswith(" |")):
        raise FactsError("a findings row is not a table row")
    cells = [c.strip() for c in raw[2:-2].split(" | ")]
    if len(cells) != 5 or any("|" in c for c in cells):
        raise FactsError("a findings row must have exactly five cells")
    severity, path, line, category, text = cells
    if severity.lower() in SEVERITIES and severity not in SEVERITIES:
        raise FactsError(f"a findings row's severity {severity!r} must be lowercase")
    if severity not in SEVERITIES:
        raise FactsError(f"the findings block lists a {severity!r} finding; only medium and low belong there")
    if not path_ok(path) or not LINE.fullmatch(line) or not CATEGORY.fullmatch(category) or not text:
        raise FactsError("a findings row has a path, line, category or finding out of shape")
    return severity, path, int(line), category


def parse_block(body: str) -> list[tuple[str, str, int, str]]:
    """The rows of the summary's one findings block, as (severity, path, line, category).

    Only the block is held to the control-character rule: the rest of the summary is prose nobody parses.
    A line may end in CRLF; a carriage return anywhere else in a block line fails the read. A block of more
    than `MAX_ROWS` rows fails before any row is read."""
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
    if any(hidden(line) for line in inner):
        raise FactsError("the findings block holds a control character")
    if tuple(inner[:2]) != HEADER:
        raise FactsError("the findings block does not open with its header rows")
    if len(inner) - 2 > MAX_ROWS:
        raise FactsError(f"the findings block holds more than {MAX_ROWS} rows")
    return [_row(raw) for raw in inner[2:]]


def findings(run: str, body: str, read_line: Callable[[str, int], str | None]) -> list[Finding]:
    """The block's findings, keyed at the head; a row whose anchor is not at the head fails the read.

    A repeat is the same key on the same line: the same path, line and category. The key holds no line
    number, so the same text on two lines is two findings (ADR 0088, Amendment 1); two categories on one line
    are two findings too. A repeat at another severity fails the read: keeping either one would drop the
    other without a word. A run that is not a run id fails, so every line this returns `finding_line` can
    write and `parse_finding_lines` can read."""
    if not RUN.fullmatch(run):
        raise FactsError("the run must be a run id")
    out: dict[tuple[str, int], Finding] = {}
    for severity, path, line, category in parse_block(body):
        text = read_line(path, line)
        if text is None:
            raise FactsError(f"a finding names {path}:{line}, which is not at the reviewed head")
        key = thread_key(path, category, text)
        seen = out.setdefault((key, line), Finding(run, severity, path, line, category, key))
        if seen.severity != severity:
            raise FactsError(f"the {category} finding at {path}:{line} is listed at two severities")
    return list(out.values())


def finding_line(f: Finding) -> str:
    return (f"TRIMTAB-FINDING v1 run={f.run} severity={f.severity} path={f.path} line={f.line} "
            f"category={f.category} key={f.key}")


def parse_finding_lines(log: str) -> list[Finding]:
    """Every `TRIMTAB-FINDING v1` line at a line's start, under `planreview.parse_facts`'s rules.

    The reader is as strict as `finding_line` is: a run id with no leading zero, a line from 1 with no
    leading zero, a path in GitHub's form, and one run in the whole log."""
    out: list[Finding] = []
    for line in fact_lines(log):
        if line.startswith("TRIMTAB-FINDING"):
            m = _FINDING_LINE.fullmatch(line)
            if m is None or not path_ok(m["path"]):
                raise FactsError("a TRIMTAB-FINDING line is not in the v1 shape")
            out.append(Finding(m["run"], m["severity"], m["path"], int(m["line"]), m["category"], m["key"]))
    if len({f.run for f in out}) > 1:
        raise FactsError("TRIMTAB-FINDING lines name more than one run")
    return out
