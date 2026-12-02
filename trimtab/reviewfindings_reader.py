"""`trimtab review-findings`: the I/O around `trimtab.reviewfindings` (ADR 0088, piece 1).

Reads the summary comment from a file and each anchored line from the checked-out reviewed head, and prints
one `TRIMTAB-FINDING v1` line per finding. All parsing is in `reviewfindings`; this module only reads.
Standard library only (ENG-3).
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from collections.abc import Callable

from trimtab import reviewfindings
from trimtab.planrows import FactsError


def checkout_reader(root: pathlib.Path) -> Callable[[str, int], str | None]:
    """Lines of the checkout under `root`, each file read once per run and decoded as E8 reads the commit
    (`planfacts.line_text`: UTF-8 with replacement, a final newline ending the last line), so the keys match.

    A path that resolves outside `root`, through a symlink for one, or that is a symlink loop, fails the read."""
    base = root.resolve()
    files: dict[str, list[str] | None] = {}

    def lines_of(path: str) -> list[str] | None:
        if path not in files:
            try:
                target = (base / path).resolve()
            except RuntimeError:  # a symlink loop, before Python 3.13
                raise FactsError(f"{path} is a symlink loop") from None
            if not target.is_relative_to(base):
                raise FactsError(f"{path} resolves outside the reviewed checkout")
            if not target.is_file():
                files[path] = None
            else:
                text = target.read_bytes().decode("utf-8", "replace")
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
    if not reviewfindings.RUN.fullmatch(args.run):
        print("error: --run must be a run id", file=sys.stderr)
        return 2
    try:
        body = args.body.read_text(encoding="utf-8", errors="strict")
        found = reviewfindings.findings(args.run, body, checkout_reader(args.root))
    except (FactsError, OSError, UnicodeDecodeError) as err:
        print(f"error: run {args.run}: {err}", file=sys.stderr)
        return 2
    for f in found:
        print(reviewfindings.finding_line(f))
    return 0
