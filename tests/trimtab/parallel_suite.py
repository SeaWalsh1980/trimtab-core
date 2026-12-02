#!/usr/bin/env python3
"""Run the unit suite one module per process, several at a time (ADR 0087).

    env -u TRIMTAB_INSTANCE python3 tests/trimtab/parallel_suite.py [--jobs N] [--timeout SECONDS]

Each tests/trimtab/test_*.py module runs as its own
`python3 -m unittest discover -s tests/trimtab -p <module>`, exactly as it
would alone, so a module sees the same imports and fixtures either way. At most
--jobs run at once (default: the core count), and each is killed after
--timeout seconds. The run fails if any module fails, errors, runs no tests,
times out, or prints no result line, and also if no module is found. Every
failed module's full output is printed.

Exit codes: 0 every module passed; 1 a module failed; 2 no modules, or bad
arguments. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

SUITE = Path(__file__).resolve().parent
REPO = SUITE.parents[1]
DEFAULT_TIMEOUT = 900  # seconds per module; the slowest takes under 60 at 8 jobs
RAN = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
VERDICT = re.compile(r"^(OK|FAILED)\b(.*)$", re.MULTILINE)
SKIPPED = re.compile(r"skipped=(\d+)")


@dataclass(frozen=True)
class ModuleResult:
    name: str
    ran: int
    skipped: int
    ok: bool
    output: str


@dataclass(frozen=True)
class Summary:
    ran: int
    skipped: int
    ok: bool
    failed: list[str] = field(default_factory=list)


def select(names) -> list[str]:
    """The test modules among `names`, sorted."""
    return sorted(n for n in names if n.startswith("test_") and n.endswith(".py"))


def parse(name: str, output: str, returncode: int) -> ModuleResult:
    """Read one module's unittest output. Passing needs exit 0, an OK verdict and at least one test."""
    ran_match = RAN.findall(output)
    verdicts = VERDICT.findall(output)
    ran = int(ran_match[-1]) if ran_match else 0
    verdict, detail = verdicts[-1] if verdicts else ("", "")
    skip = SKIPPED.search(detail)
    ok = returncode == 0 and verdict == "OK" and ran > 0
    return ModuleResult(name=name, ran=ran, skipped=int(skip.group(1)) if skip else 0, ok=ok, output=output)


def summarise(results) -> Summary:
    """The run's verdict. A run with no modules fails: it tested nothing."""
    results = list(results)
    failed = [r.name for r in results if not r.ok]
    return Summary(ran=sum(r.ran for r in results), skipped=sum(r.skipped for r in results),
                   ok=bool(results) and not failed, failed=failed)


def run_module(name: str, timeout: float, env: dict[str, str]) -> tuple[ModuleResult, float]:
    started = time.monotonic()
    try:
        done = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(SUITE), "-p", name],
                              cwd=REPO, env=env, capture_output=True, text=True, timeout=timeout)
        output, code = done.stdout + done.stderr, done.returncode
    except subprocess.TimeoutExpired as exc:
        partial = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        output, code = f"{partial}\nTIMED OUT after {timeout:.0f}s\n", -1
    return parse(name, output, code), time.monotonic() - started


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="modules at once (default: cores)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds per module")
    args = parser.parse_args(argv)
    if args.jobs < 1 or args.timeout <= 0:
        parser.error("--jobs must be at least 1 and --timeout positive")

    modules = select(os.listdir(SUITE))
    if not modules:
        print(f"no test modules found in {SUITE}", file=sys.stderr)
        return 2

    env = {k: v for k, v in os.environ.items() if k != "TRIMTAB_INSTANCE"}
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        timed = list(pool.map(lambda m: run_module(m, args.timeout, env), modules))
    wall = time.monotonic() - started

    results = [r for r, _ in timed]
    summary = summarise(results)
    for r in results:
        if not r.ok:
            print(f"\n===== FAILED: {r.name} =====\n{r.output}", file=sys.stderr)
    slowest = sorted(timed, key=lambda t: t[1], reverse=True)[:5]
    print("slowest: " + ", ".join(f"{r.name} {s:.1f}s" for r, s in slowest))
    print(f"Ran {summary.ran} tests in {len(results)} modules, {args.jobs} at a time, in {wall:.1f}s")
    if summary.ok:
        print(f"OK (skipped={summary.skipped})" if summary.skipped else "OK")
        return 0
    print(f"FAILED ({len(summary.failed)} of {len(results)} modules: {', '.join(summary.failed)})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
