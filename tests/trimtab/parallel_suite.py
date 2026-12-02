#!/usr/bin/env python3
"""Run the unit suite one module per process, several at a time (ADR 0087).

    env -u TRIMTAB_INSTANCE python3 tests/trimtab/parallel_suite.py [--jobs N] [--timeout SECONDS]

Each tests/trimtab/test_*.py module runs as its own
`python3 -m unittest discover -s tests/trimtab -p <module>`, exactly as it
would alone, so a module sees the same imports and fixtures either way. At most
--jobs run at once (default: the core count), and each is killed after
--timeout seconds. The run fails if any module fails, errors, runs no tests,
skips every test it runs, times out, or prints no result line, and also if no
module is found. Every failed module's output is printed, with the reason.

The tests that ran must also add up to what unittest's own loader finds under
tests/trimtab (its default pattern, as the serial command and CI use), the
cross-check CI's unit step makes (ADR 0054). A module that stops early, or one
this runner never started, leaves the sum short and fails the run; so does any
other mismatch, and a loader count that cannot be read. The count runs in the
same pool as the modules, as one of the --jobs, bounded on its own, since it
imports every module again.

A module or count that cannot even start (an OSError, undecodable output) is
reported as that module's or the count's failure, so every other result still
prints.

Exit codes: 0 every module passed and the count matched; 1 a module failed, or
the count did not match or could not be read; 2 no modules, or bad arguments.
Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

SUITE = Path(__file__).resolve().parent
REPO = SUITE.parents[1]
DEFAULT_TIMEOUT = 900  # seconds per module; the slowest takes under 60 at 8 jobs
COUNT_TIMEOUT = 300  # seconds for the loader's count, as CI bounds it (ADR 0054)
COUNT_SCRIPT = "import sys, unittest; print(unittest.defaultTestLoader.discover(sys.argv[1]).countTestCases())"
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
    reason: str = ""  # why it failed, set on every failure; empty when it passed. Its output may still say OK.


@dataclass(frozen=True)
class Summary:
    ran: int
    skipped: int
    ok: bool
    failed: list[str] = field(default_factory=list)
    expected: int | None = None


def select(names) -> list[str]:
    """The test modules among `names`, sorted."""
    return sorted(n for n in names if n.startswith("test_") and n.endswith(".py"))


def parse(name: str, output: str, returncode: int) -> ModuleResult:
    """Read one module's unittest output. Passing needs exit 0, an OK verdict and at least one
    test that ran and was not skipped: a module whose every test skipped tested nothing."""
    ran_match = RAN.findall(output)
    verdicts = VERDICT.findall(output)
    ran = int(ran_match[-1]) if ran_match else 0
    verdict, detail = verdicts[-1] if verdicts else ("", "")
    skip = SKIPPED.search(detail)
    skipped = int(skip.group(1)) if skip else 0
    if returncode != 0:
        reason = f"exit code {returncode}"
    elif verdict != "OK":
        reason = "no OK verdict line"
    elif ran == 0:
        reason = "ran no tests"
    elif skipped >= ran:
        # Not "every test skipped": a SkipTest in setUpClass or setUpModule counts as one skip but
        # not as a test run, so skips can reach "Ran N" while a test passed. Say what was seen.
        reason = f"no test was seen to pass ({skipped} skipped, {ran} ran)"
    else:
        reason = ""
    return ModuleResult(name=name, ran=ran, skipped=skipped, ok=not reason, output=output, reason=reason)


def parse_count(output: str, returncode: int) -> int | None:
    """The loader's test count from its output, or None when it failed or printed anything but one number."""
    text = output.strip()
    return int(text) if returncode == 0 and text.isdigit() else None


def summarise(results, expected: int | None) -> Summary:
    """The run's verdict. It fails on a failed module, on no modules (it tested nothing), and
    unless the tests that ran add up to the loader's count `expected` (None: it could not be read)."""
    results = list(results)
    failed = [r.name for r in results if not r.ok]
    ran = sum(r.ran for r in results)
    return Summary(ran=ran, skipped=sum(r.skipped for r in results),
                   ok=bool(results) and not failed and expected is not None and ran == expected,
                   failed=failed, expected=expected)


def loader_count(env: dict[str, str], run=subprocess.run) -> tuple[int | None, str]:
    """How many tests unittest's loader finds under the suite, and its output for a failure report.
    None when it times out, exits non-zero, prints anything but one number, or cannot start."""
    try:
        done = run([sys.executable, "-c", COUNT_SCRIPT, str(SUITE)], cwd=REPO, env=env,
                   capture_output=True, text=True, timeout=COUNT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, f"the loader's count did not finish in {COUNT_TIMEOUT}s"
    except (OSError, UnicodeDecodeError) as exc:  # handled: reported as an unreadable count, which fails the run
        return None, f"the loader's count could not run: {exc!r}"
    return parse_count(done.stdout, done.returncode), done.stdout + done.stderr


def _text(stream) -> str:
    return stream.decode(errors="replace") if isinstance(stream, bytes) else (stream or "")


def run_module(name: str, timeout: float, env: dict[str, str], run=subprocess.run) -> tuple[ModuleResult, float]:
    """Run one module in its own process. A timeout, or a module that cannot start, is that module's failure."""
    started = time.monotonic()
    try:
        done = run([sys.executable, "-m", "unittest", "discover", "-s", str(SUITE), "-p", name],
                   cwd=REPO, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        output = f"{_text(exc.stdout)}{_text(exc.stderr)}\nTIMED OUT after {timeout:.0f}s\n"
        failed = replace(parse(name, output, -1), reason=f"timed out after {timeout:.0f}s")
        return failed, time.monotonic() - started
    except (OSError, UnicodeDecodeError) as exc:  # handled: reported as this module's failure
        failed = replace(parse(name, "", -1), reason=f"could not run: {exc!r}")
        return failed, time.monotonic() - started
    return parse(name, done.stdout + done.stderr, done.returncode), time.monotonic() - started


def main(argv=None, *, run=run_module, count=loader_count, listdir=os.listdir) -> int:
    """The command. `run`, `count` and `listdir` are the module runner, the loader count and the
    directory listing, passed in so a test can drive the verdict without starting a process."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="modules at once (default: cores)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds per module")
    args = parser.parse_args(argv)
    if args.jobs < 1 or args.timeout <= 0:
        parser.error("--jobs must be at least 1 and --timeout positive")

    modules = select(listdir(SUITE))
    if not modules:
        print(f"no test modules found in {SUITE}", file=sys.stderr)
        return 2

    env = {k: v for k, v in os.environ.items() if k != "TRIMTAB_INSTANCE"}
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        counting = pool.submit(count, env)
        timed = list(pool.map(lambda m: run(m, args.timeout, env), modules))
        expected, count_output = counting.result()
    wall = time.monotonic() - started

    results = [r for r, _ in timed]
    summary = summarise(results, expected)
    for r in results:
        if not r.ok:
            print(f"\n===== FAILED: {r.name} ({r.reason}) =====\n{r.output}", file=sys.stderr)
    if expected is None:
        print(f"\n===== FAILED: the loader's count =====\n{count_output}", file=sys.stderr)
    slowest = sorted(timed, key=lambda t: t[1], reverse=True)[:5]
    print("slowest: " + ", ".join(f"{r.name} {s:.1f}s" for r, s in slowest))
    print(f"Ran {summary.ran} tests in {len(results)} modules, {args.jobs} at a time, in {wall:.1f}s"
          f" (the loader counts {'?' if expected is None else expected})")
    if summary.ok:
        print(f"OK (skipped={summary.skipped})" if summary.skipped else "OK")
        return 0
    reasons = []
    if summary.failed:
        reasons.append(f"{len(summary.failed)} of {len(results)} modules: {', '.join(summary.failed)}")
    if expected is None:
        reasons.append("the loader's count could not be read")
    elif summary.ran != expected:
        reasons.append(f"ran {summary.ran} of the loader's {expected} tests")
    print(f"FAILED ({'; '.join(reasons) or 'no modules ran'})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
