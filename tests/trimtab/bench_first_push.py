"""Time guard-github's decision on a part's first push (results in ADR 0063, Amendment 7). Not a test: run by hand.

    PYTHONPATH=.:tests/trimtab python3 tests/trimtab/bench_first_push.py [pull requests] [runs] [slowdown]

gh is faked, each call sleeping for what one took against GitHub, alone, when measured (2026-12-28), times `slowdown`:
GitHub answers several pages at once more slowly, which this does not model. The
checkout, git and the guard's own code are real. The deadline is the adapter's own."""

import os
import signal
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import plan_fixture
from first_push_fixture import Server, checkout, first_push
from trimtab.adapters.guard_github import DEADLINE
from trimtab.enforcement import guardgate

SMALL = 0.40  # a read of one ref, one branch or the repository
PAGE = 0.75  # 100 pull requests, about 2 MB
GATE = 0.55  # E21's own reads and gh's token, which the fixture stubs


def once(prs: int, slow: float, deadline: int) -> tuple[float, str]:
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp, "config")
        config.mkdir(mode=0o700)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config), "HOME": tmp}):
            repo, base = checkout(Path(tmp))
            server = Server(base, prs, small=SMALL * slow, page=PAGE * slow)
            signal.signal(signal.SIGALRM, guardgate.out_of_time)
            signal.alarm(deadline)
            start = time.monotonic()
            try:
                time.sleep(GATE * slow)
                code, message = first_push(repo, server)
                outcome = "allowed" if code == 0 else f"refused: {message[:90]}"
            except guardgate.OutOfTime:
                outcome = "OutOfTime"
            finally:
                signal.alarm(0)
            return time.monotonic() - start, f"{outcome} ({len(server.paths)} small reads, {len(server.listed)} pages)"


def main() -> None:
    given = sys.argv[1:]
    prs = int(given[0]) if given else 1418
    runs = int(given[1]) if len(given) > 1 else 3
    slow = float(given[2]) if len(given) > 2 else 1.0
    plan_fixture.set_up()
    try:
        for name, deadline in ((f"{DEADLINE} s deadline", DEADLINE), ("no deadline", 60)):
            found = [once(prs, slow, deadline) for _ in range(runs)]
            print(f"{name}: {prs} PRs, slowdown {slow}: median {statistics.median(t for t, _ in found):.2f} s, "
                  f"max {max(t for t, _ in found):.2f} s; {', '.join(sorted({o for _, o in found}))}")
    finally:
        plan_fixture.tear_down()


if __name__ == "__main__":
    main()
