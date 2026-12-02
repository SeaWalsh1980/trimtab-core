# 0087. The unit suite runs one process per module, several at a time

## Status

Proposed (2026-12-02). Not accepted until the operator merges it.

## Context

A full local test pass (the unit suite plus the shell suites in README
"Running the tests") had grown to well over ten minutes on the operator's
machine. Measured on an 8-core Debian workstation, 2026-12-01 and 2026-12-02:

| Part | Time |
| :-- | :-- |
| Unit suite, `python3 -m unittest discover -s tests/trimtab` (one process) | 236.9 s, 4911 tests, 79 modules |
| `tests/guard-tests.sh hooks` | 207.5 s |
| `tests/bootstrap-env-tests.sh` | 87.0 s |
| `tests/rule-usage-tests.sh` | 1.3 s |

No single test dominates. Under `--durations`, the slowest unit tests take
0.4–3 s, and the cost is spread across thousands of them. Many start a
process (`bin/trimtab`, a hook, `git`) or build a git repository in a
temporary directory. `unittest` has no parallel mode, so the documented local
command ran that work on one core while seven sat idle.

CI already does better. ADR 0054
(`docs/adr/0054-ci-runs-each-matrix-pass-once.md`) runs CI's unit step module by
module, four at a time, with a bound per module and on the loader. Its
cross-check requires the sum of `Ran N` to equal the loader's
`countTestCases()`, so a module that stops early or is never started cannot
pass. It rejected pytest-xdist and GNU parallel on ENG-3. This record brings the
same approach, and the same count check, to the local command.

A trial ran every module as its own process, 8 at a time: all 79 passed, with
79.1 s wall time while other work shared the machine, and 69.1 s in the
recorded run. The modules already share no state that breaks under
concurrency. Each builds its fixtures in its own temporary directories.

## Decision

Add `tests/trimtab/parallel_suite.py`, standard library only. It runs each
`tests/trimtab/test_*.py` as
`python3 -m unittest discover -s tests/trimtab -p <module>`, at most `--jobs`
at once (default: the core count), each killed after `--timeout` seconds
(default 900). The run fails when any module fails, errors, times out, cannot
start, prints no result line, runs no tests, or has no test seen to pass (every
test it ran was skipped), and when no module is found. It also fails unless the
tests that ran add up exactly to the loader's own count under `tests/trimtab`,
ADR 0054's cross-check: the count runs in the same pool as the modules, as one
of the `--jobs`, bounded at 300 s as CI bounds it, and a count that cannot be
read fails the run. The loader uses unittest's default pattern (`test*.py`, as
the serial command and CI do), so a module it finds that the runner's
`test_*.py` would skip also fails the run. It prints every failed module's
output with the reason, the five slowest modules, and a total line naming both
counts. On success the last line is unittest's own (`OK (skipped=4)`); on
failure it is the runner's (`FAILED (...)`, naming the modules and the count).

The README names it as the way to run the unit suite. The serial
`unittest discover` command stays beside it, running the same tests, for a
single traceback stream or a debugger. Its verdict is the same except in one
case: a module with no test seen to pass fails here, and passes there and in
CI's step. The runner's verdict logic, the count and the module runner are
covered by `tests/trimtab/test_parallel_suite.py` with in-memory fakes. The
real pool around them is covered by running the suite itself.

CI is unchanged, and stays on its own step (see the first rejected option): its
workflow is a security control (doctrine Security §7), and the unit gate belongs
in it.

## Options considered

- **Reuse CI's unit step for the local command, or move CI onto this runner**
  (one script under `tests/` that both call). Rejected, for the reason ADR 0054
  already gave when it rejected "Move the unit-test driver into a script under
  `tests/`": it moves the count check out of the guarded workflow file. The
  bounds and the count check are the unit gate. In `ci.yml` they are a security
  control (SEC-7), so changing them takes that control's authorisation and a PR
  of its own; in a file under `tests/`, any PR could change them alongside the
  tests they judge. The local runner takes 0054's guarantees instead (a bound
  per module, a bound on the loader, the count check), and CI keeps its own
  step. The cost accepted is two implementations of one gate, which can drift;
  the all-skipped rule above is the one difference today.
- **pytest with pytest-xdist.** Rejected. It adds two third-party packages
  and their dependency trees to a repository that is standard library only
  (doctrine ENG-3). pytest's collection and fixture rules also differ enough
  from unittest's that "the same result" would need checking module by
  module.
- **An in-process parallel `TestSuite` (threads or `multiprocessing` over
  test cases).** Rejected. Modules set environment variables, change
  directory and patch module globals in `setUp`. Splitting below the module
  would make tests share process state they were never written to share. A
  process per module keeps each module exactly as isolated as when it runs
  alone.
- **Make the slow tests faster first** (call `bin/trimtab` in-process, share
  git fixtures per class). Not rejected, deferred. It touches many files for
  a gain on the per-test cost. This change removes the idle cores without
  touching a test. Both can be done, and this one is cheaper.
- **Keep the serial command.** Rejected. It leaves seven of eight cores idle
  for about four minutes on every pass.

## Consequences

- The unit suite took 69.1 s instead of 236.9 s here: 3.4× faster, the same
  4911 tests, `OK (skipped=4)`.
- The total is now bounded by the slowest modules (`test_bash_writes` at
  about 50 s under load). Splitting those or cutting their per-test cost is
  the next gain for this suite.
- Process start-up is paid once per module (79 times), not once overall. This
  is negligible next to the tests themselves.
- **Accepted risk.** A future module that shares state between modules (a
  fixed path, a port, a file under `$HOME`) could pass serially and fail or
  flake under the runner. The serial command is kept to tell the two apart.
  The fix belongs in that module.
- **Accepted difference.** A module with no test seen to pass fails under the
  runner but passes the serial command and CI's step. The runner's verdict is
  the stricter: such a module tested nothing.
- The count check, trialled after the PR 210 review (2026-12-02, reverted): a
  temporary `tests/trimtab/testx_probe.py`, which the loader's `test*.py` finds
  and the runner's `test_*.py` skips, failed the run with
  `FAILED (ran 4956 of the loader's 4957 tests)`. Removed, the run passed with
  the counts equal. The count alone took 0.26–0.28 s over three runs, so as one
  of the `--jobs` it costs well under a second of one worker.
- The shell suites are unchanged: `guard-tests.sh` (207.5 s) is now the
  largest single item in a full pass.

## Amendment 2026-12-02: guard-tests.sh runs its guard-github cases concurrently

### Context

A profile of `tests/guard-tests.sh hooks` (bash xtrace with
`$EPOCHREALTIME` and `BASH_LINENO`, each trace line charged to its
top-level calling line; 174 s traced) showed that the time is not in a few
sections but in one kind of case:

| Cases | Count | Time | Each |
| :-- | :-- | :-- | :-- |
| `tg` (guard-github, through `gg_payload`) | 368 | 106.8 s | 290 ms |
| Timed cases: `gg_long` (under 8 s), the hanging adapter (under 10 s) | 7 | about 26 s | 3–7 s |
| Every other case (`t`, `pb`, …) | about 1,400 | about 40 s | about 20 ms |

A `tg` case starts python3 twice: `gg_payload` builds the JSON, and the
guard runs its Python adapter. The 368 cases sit together in lines
3134–3555, with nothing between them but variable assignments and the
`gg_long` block.

### Decision

`tg` starts each case as a background job, at most `GUARD_TESTS_JOBS` at once
(default: the core count; `1` runs them one by one). Each job writes its one
PASS/FAIL line to its own numbered file. `tg_flush` waits for every job,
prints the lines in call order and counts the FAILs, so the output and the
verdict are those of a serial run. It is flushed before the timed `gg_long`
cases, which must not share the machine with `tg` jobs, and after the last
`tg`.

A case passes only on exactly one whole line, ending in a newline, that starts
`PASS  `. Everything else fails it, and adds one to the failure count however
many ways it failed: no line (a job that printed nothing, or never wrote its
file), a line cut off before its newline (a job killed mid-write), a line in
neither of `t`'s shapes, or more than one line. Before the verdict,
`tg_all_counted` fails the run if any `tg` case was started but never flushed
(one placed after the last `tg_flush` would otherwise run unread). Both are
checked by a self-test that runs before any case: one synthetic result file of
each shape, against the exact output and failure count expected (amended after
the PR 210 review, 2026-12-02). The self-test lives in `guard-tests.sh` itself,
not in a sourced helper: CI runs the base branch's copy of this script against a
PR's tree, and a sourced file would come from the PR.

This is sound because the cases are independent. guard-github writes no file
(the hook and `trimtab/adapters/guard_github.py` only read). The fixture under
`$GG` is only read while `tg` jobs run (`gg_long` writes `long.json` after a
flush). `tg`'s own arguments are expanded in the parent shell; its payload is
built inside the job, from those values. A subshell does not run the parent's
`EXIT` trap (checked on bash 5.2.37), so no job removes `$CPTMP`.

### Options considered

- **Split the script into sections run in parallel** (the first plan).
  Rejected. Fixtures are defined mid-script and reused (`CPTMP`, the
  `EXIT` trap replaced at line 2897, the git fixtures, the payload log
  checked once at the end), and the cost is not in any one section. Making
  4,100 lines safe to split would change most of the script for less gain than
  one helper.
- **Run every case concurrently, `t` included.** Rejected. Many `t` cases
  depend on state changed between them (git fixtures, guard state written by
  `sm_start`/`ss`, stubs and planted files). At about 20 ms each they would
  save at most about 35 s.
- **Build the `tg` payload with printf instead of python3.** Not taken.
  It would save about 40 ms per case, but `j()` already records why a command
  that needs JSON quoting must not be spliced raw: invalid JSON is blocked for
  the wrong reason and the case passes testing nothing.
- **Make guard-github cheaper per call.** Out of scope: it changes a guard,
  not its tests.

### Consequences

- Measured on the same 8-core machine: 90.5 s concurrent against 175.5 s
  with `GUARD_TESTS_JOBS=1` (207.5 s before the change, untraced). The two
  outputs are identical, all 1,821 lines in the same order, once the random
  temporary directory names are normalised.
- Trials on copies of the script, reverted: changing one `tg` expectation
  from 2 to 0 fails the run and names the case. Sending one job's output to
  `/dev/null` fails the run with `tg case 5 printed no result`. (Note,
  2026-12-02: that message is now `tg case 5 printed 0 lines, not one result`.)
- Trials of the whole-line rule and the counted check, on copies, reverted
  (2026-12-02): a case cut off as `PASS  gua` with no newline, and a case
  printing `garbage`, each fail by name (before the rule, the cut-off case
  printed and counted nothing). One `tg` added after the last flush fails the run
  as `1 tg case(s) after the last tg_flush were never counted`. The self-test
  fails when `tg_flush` accepts a cut-off line, when `tg_all_counted` always
  passes, and when a bad case counts once per line instead of once.
- A trial under `bash -x` failed one pr-monitor case that checks no output
  names a URL: the trace lines themselves name it. Profile with xtrace only
  for timing, never for a verdict.
- **Accepted risk.** A future `tg` case that depends on state another changes,
  or a case that writes under `$GG`, would race. The comment on `tg` states
  the condition, and `GUARD_TESTS_JOBS=1` tells a race from a real failure.
- The timed cases and the about 1,400 cheap cases still run serially. The
  290 ms per `tg` case is the guard's own cost and is unchanged.

## Amendment 2026-12-02, "all suites": one command runs every suite

### Context

After the two changes above, a full pass run suite by suite takes about
250 s: unit about 70 s, guard about 90 s, bootstrap about 87 s, rule-usage
about 1 s. The guard matrix holds timed cases (a crafted command under 8 s, a
hanging adapter killed under 10 s) that fail if the machine is loaded enough.

### Decision

`tests/all-tests.sh` runs the unit suite (through `parallel_suite.py`),
`bootstrap-env-tests.sh` and `rule-usage-tests.sh` together, then
`guard-tests.sh hooks` alone. Every suite runs even after one fails. Each
writes to its own log. The script prints one line per suite (exit code,
seconds, last line), then the full log of each failed suite. It exits 1 if any
suite exits non-zero, and counts a suite that recorded no exit code as failed.

### Options considered

Both schedules were trialled once on the same 8-core machine, and every suite
passed in each:

| Schedule | Wall |
| :-- | :-- |
| A. All four at once | 150.7 s (unit 94.7, bootstrap 115.5, guard 150.7) |
| B. Unit, bootstrap and usage together, then guard alone (chosen) | 181.1 s (phase 1 92.3, guard 88.8) |

- **A.** Rejected despite being about 30 s faster. Its guard run overlapped
  bootstrap for most of its length, so the timed cases ran on a loaded
  machine. One pass does not show their margin (a passing case prints no
  time), and a timed case that fails under load is a flake that teaches people
  to rerun. Doctrine ENG-5 puts reliability above speed.
- **B.** Chosen. The guard matrix runs under the same conditions as when it
  is run on its own.
- **Run the suites one after another.** Rejected. About 250 s, and phase 1
  shows the three suites share the machine without failing.

### Consequences

- A full pass takes about 180 s, against about 250 s suite by suite after the
  two changes above, and about 9 minutes measured here before this record (the
  operator reported over 16 minutes on their own runs).
- Verified: in a fake checkout where `bootstrap-env-tests.sh` exits 1, the
  script exits 1, prints that suite's log, and still runs the guard suite.
- If the timed cases are ever given margin to spare, or moved to a phase of
  their own, schedule A is the next gain.
- CI is unchanged. It still runs its own commands, and changing that is a
  separate, authorised change to a security control.

## Amendment 2026-12-02, "in-process CLI": tests call trimtab.cli.main, not bin/trimtab

### Context

About 360 test calls started `bin/trimtab` as a process: 42 call sites in 15
modules, 4 more through `merge_args()` in `test_mergeauthority_policy`, and
`make_instance` once per fixture instance (54 call sites in 23 modules). Each
start is `python3 -I -B hooks/run_module.py`, which imports the package from
scratch.

A trial (a script outside the tree that patched `subprocess.run` in memory for
`bin/trimtab` argvs only) ran the 16 modules both ways:

| Mode | 1,326 tests | Per CLI call (319 calls) |
| :-- | :-- | :-- |
| A process per call (as before) | 94.4 s | 163 ms |
| `trimtab.cli.main` in the test process | 51.1 s | 30 ms |

So about 130 ms of each call was interpreter start-up and import. The rest is
the command's own work, including the `git` and fake `gh` processes it still
starts. Four tests did not pass in the trial. Two hand the command a file it
cannot write (`test_output_that_cannot_be_written_exits_2` in `test_planauth`
and `test_planrecord`), which only a real process can show. Two fed stdin,
which the trial did not pass through.

### Decision

`tests/trimtab/cli_fixture.py` provides `run(argv, **kwargs)`, a drop-in for
`subprocess.run` on a `bin/trimtab` argv. It calls `trimtab.cli.main(argv[1:])`
with the call's environment, working directory, stdin and `sys.argv` swapped in
and restored afterwards. It answers as a process would: the exit code from the
return value or `SystemExit`, an uncaught exception as exit 1 with its
traceback, stdout captured as bytes (so `sys.stdout.buffer` writes stay in
order), stderr with `backslashreplace`, text or bytes as asked, and `check`.

It refuses what it cannot imitate: an argv that is not `bin/trimtab`, a
`bin/trimtab` from another checkout (the imported package would not be the code
that path runs), and a file as stdout or stderr. Every migrated call site uses
it. The file-as-stdout branch of `test_planauth.Cli.cli` stays a real process,
so the two "cannot be written" tests still run one.

`tests/trimtab/test_cli_fixture.py` pins the helper with a fake `main`. It also
keeps the wrapper under test as a real process: every command path (29 plus
`routine render`) must answer `--help` through `bin/trimtab`, and four argvs
(`--help`, an unknown command, `instance --help`, `ids --bogus`) must give the
same exit code, stdout and stderr in process and as a process.

### Options considered

- **Keep a process per call.** Rejected. About 130 ms per call for nothing
  the per-command real-process tests do not already show.
- **Call each command's function directly** (`cli.cmd_registry(args)` and so
  on). Rejected. It skips argparse and `main`'s own error handling, which the
  tests check today, and needs a rewrite at each call site instead of a
  drop-in.
- **A long-lived `trimtab` server process the tests send commands to.**
  Rejected. It adds infrastructure (doctrine ENG-5) and shares one process's
  state across every test anyway, which is the risk this change takes on
  without the extra moving part.
- **Also share git fixtures per class.** Not taken here. It is a separate
  change to each module's `setUp`, with its own isolation risk.

### Consequences

- Unit suite, 8 at a time: 48.4 s, against 69–74 s. The slowest module,
  `test_bash_writes`, is unchanged code but fell from about 51 s to 33 s,
  because the others now use less CPU.
- Unit suite in one process (the serial command): 168.0 s, against
  220–237 s. All 4,934 tests pass, `OK (skipped=4)`. Run in a single process
  this way, the suite also shows that no state carries from one test to the
  next.
- `bootstrap-env-tests.sh` (through `make_instance`): 61.0 s, against
  82–87 s.
- Trials, reverted: breaking each of five behaviours of the helper (restoring
  the working directory, the return code, the checkout check, `sys.argv`,
  `SystemExit`) fails `test_cli_fixture.py`. Making `main` return 0 instead of
  2 on an instance error fails three tests in `test_roots` through the helper.
- Added after the PR 210 review (2026-12-02): every real-process check had
  exited through argparse's `SystemExit`, so dropping `sys.exit` from
  `trimtab/__main__.py` passed every test. A real-process test now takes a
  plain `return 2` from `main` (`instance --root` with no instance); with that
  break planted it fails `(2, 0) != (2, 2)`, and nothing else does (reverted).
  The comparison pins `COLUMNS=80` on both sides, since argparse wraps help to
  the terminal in process and to 80 in a child; it failed at 160 columns
  before, and a test now checks the pin takes effect at 40 and 120.
- **Accepted risk.** In-process calls share module state. No `trimtab`
  module reads the environment, home directory or working directory at import,
  and none installs a signal handler on a CLI path (only hook adapters do). A
  future one that does could make tests depend on order. The serial command
  runs them all in one process and is the check for it.
- The `-I -B` isolation of the wrapper is exercised once per command (the
  `--help` matrix), not once per test.
