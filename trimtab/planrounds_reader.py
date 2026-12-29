"""The passes `review-triage` selects for a plan part's heads, for the plan-run guard (ADR 0063 Amendment 9).

    run_module.py <root> trimtab.planrounds_reader <owner/name> <base ref> <head>...

Run from the checkout. It holds no selection logic: each answer is `reviewround_reader.Facts.required`, what
`trimtab review-round` recomputes for its own rounds, so the two cannot differ. A process of its own because that
reader needs PyYAML, which a hook's `-S` interpreter does not have (ADR 0105 decision 9).

Prints one JSON object, head to `{"required": [[all_of, any_of], ...], "failed": why or ""}`. Exit 0, or 2 when a
fact could not be read, and then nothing is printed for any head (SEC-2.5). Read-only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from trimtab import guardstate
from trimtab.reviewround_reader import Facts, ReadError


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("planrounds: usage: <owner/name> <base ref> <head>...", file=sys.stderr)
        return 2
    repo, base, *heads = argv
    out = {}
    try:
        facts = Facts(Path.cwd(), repo, "HEAD", base, guardstate.config_dir())
        for head in heads:
            commit = facts.sha(head)
            required, failed = facts.required(facts.merge_base(commit), commit)
            out[head] = {"failed": failed, "required": sorted([list(r.all_of), list(r.any_of)] for r in required)}
    except (ReadError, OSError) as err:
        print(f"planrounds: {err}", file=sys.stderr)
        return 2
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
