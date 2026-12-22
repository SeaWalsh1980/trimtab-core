"""E21: what a guard asks before it allows anything in a run session (ADR 0063 §3).

`holds(project)` answers whether the enforcement cache holds a pass for the current key, and, where it
does not and a recorder could help, starts one so a merge to the default branch mid-run costs a short
wait rather than a stop. The guards never read the pass file themselves; they call this.

Standard library only: the hooks run Python with `-I -S` (ENG-3). Everything fails closed: a read that
fails, a key that cannot be built, or a pass under another key is no pass.
"""

from __future__ import annotations

import enum
import fcntl
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO, NamedTuple

from trimtab import guardstate, planfacts, planrows, roots
from trimtab.enforcement import gate, tools

MODULE = "trimtab.adapters.enforcement_record"
START_LOCK = "recorder.start"
RECORDER_LOCK = ".lock"  # the lock the recorder holds for its whole run (adapters/enforcement_record)
RUNNER = "run_module.py"
# A guard writes NO_REASON to the file that takes its recorder's stderr, and the child appends, so a child
# killed at any point still leaves a reason.
NO_REASON = "the recorder died before it could say why"
MAX_REASON = 1000
SWITCH = "TRIMTAB_ENFORCEMENT_RECORDER"  # `0` stops the session-mode hook's start, and a guard's too
# The verdict each refusal's last line opens with, and `next_steps` tells the run how to act on.
RETRY, STOP = "Retry once", "Do not retry"
# A path bash reads as typed, with at least one slash and nothing it expands: the only spelling of the report
# command's first word a guard accepts (`plan_gate.reports_only`), and so the only one a refusal gives.
PLAIN_PATH = re.compile(r"[A-Za-z0-9_.+@/-]*/[A-Za-z0-9_.+@/-]+")


class Outcome(enum.Enum):
    STARTED = "started"
    RUNNING = "running"
    FAILED = "failed"


class Start(NamedTuple):
    """What came of starting a recorder; `detail` is why it failed, or what about a started one went wrong.
    `retry` is whether the next call may do better."""
    outcome: Outcome
    detail: str = ""
    retry: bool = True


def started_status(repository: str) -> str:
    """The file with the stderr of the last recorder a guard started for `repository`. Named as a status line
    so that a session start clears it."""
    return gate.cache_name(repository) + ".started.status"


def installed_report() -> Path | None:
    """The `bin/trimtab` of the pinned base the guards run from, resolved, or None."""
    try:
        found = (roots.code_root() / "bin" / "trimtab").resolve()
    except (roots.InstanceError, OSError):
        return None
    return found if found.is_file() else None


def next_steps(override: str) -> str:
    """What a run refused by E21 does next, for both guards' messages. It always ends in stopping, so a fault
    that lasts cannot keep a run retrying. `override` is the narrowest variable that lifts the guard's half."""
    report = installed_report()
    if report and PLAIN_PATH.fullmatch(str(report)):
        last = (f"If it is refused again, run `{report} check-enforcement --repository OWNER/NAME` once, as the "
                "whole command, with the project's own OWNER/NAME. Then stop and report its output and the "
                "`trimtab:` lines above, even if it shows every row, is itself refused, or asks for a "
                "`git fetch`, which is refused here too. ")
    else:
        last = "If it is refused again, there is no report command to run here. Then stop and report those lines. "
    return (f"The last `trimtab:` line above says what to do. `{RETRY}`: wait a minute and retry the same call once; "
            f"while it says a recorder is still running, that may take up to five minutes. {last}`{STOP}`: stop now "
            "and report the `trimtab:` lines. Do not look for another route: the operator decides, and can lift "
            f"this guard's half of E21 by exporting {override}=1 before launching claude.")


def _say(text: str) -> None:
    print("trimtab: " + _printable(text), file=sys.stderr)


def _verdict(retry: bool, why: str) -> None:
    """The last line before a guard's refusal. The verdict comes first, so a long reason cannot cut it off."""
    _say(f"{RETRY if retry else STOP}: {why}")


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else " " for c in text)[:MAX_REASON]


def holds(project: Path, environ: Mapping[str, str] = os.environ, *, start: bool = True) -> bool:
    """Whether the gate's pass holds for this session's key; otherwise start the recorder and say no.

    `project` is the call's directory; the checkout it is in is what is judged. Why there is no pass, and
    whether waiting can help, is said on stderr, so a run that cannot pass the gate is diagnosable from the
    guard's own output rather than only from the cache's status line (ENG-2)."""
    config = guardstate.config_dir()
    try:
        git = tools.Git(environ=environ)
        root = gate.checkout_root(git, project)
        repository = planfacts.repository_of(git.config_get(root, "remote.origin.url"))
        instance_root, code = roots.instance_root(environ=environ), roots.code_root()
    except (gate.GateError, tools.ToolError, planrows.FactsError, OSError, ValueError) as err:
        _verdict(gate.temporary(err), f"this directory's github.com project cannot be named ({err})")
        return False
    except roots.InstanceError as err:
        _verdict(False, f"the Trimtab instance cannot be read ({err})")
        return False
    held = gate.held_pass(repository, root, instance_root, code, config, git)
    if held.holds:
        return True
    if not held.recorder:
        _verdict(held.retry, held.problem)
    elif start:
        reasons = last_reasons(config, repository)  # before the start, which replaces the last child's reason
        _say_start(held.problem, start_recorder(root, repository, environ), reasons)
    return False


def _say_start(problem: str, found: Start, reasons: list[str]) -> None:
    if found.outcome is Outcome.RUNNING:
        # The reasons on disk are the running one's own, not yet its last word.
        _verdict(True, f"a recorder is still running, perhaps another project's ({problem})")
        return
    for reason in reasons:
        _say(f"the last recorder's outcome: {reason}")
    if found.outcome is Outcome.STARTED:
        note = f"; {found.detail}" if found.detail else ""
        _verdict(True, f"a recorder was started ({problem}{note})")
    else:
        _verdict(found.retry, f"no recorder could be started: {found.detail} ({problem})")


def last_reasons(config: Path, repository: str) -> list[str]:
    """What this project's last recorders left: the one a guard started, then the status line. For the message
    only, never for the decision; a file that cannot be read is itself said. `passed` is left out: why that
    pass does not hold now is `held_pass`'s to say."""
    found: list[str] = []
    for name in (started_status(repository), gate.cache_name(repository) + ".status"):
        try:
            text = guardstate.read(guardstate.directory(config, *gate.CACHE_PARTS, create=False) / name)
        except (guardstate.GuardStateError, OSError) as err:
            text = f"its status could not be read ({type(err).__name__})"
        lines = (text or "").strip().splitlines()
        line = _printable(lines[-1]) if lines else ""
        if line and line != "passed" and line not in found:
            found.append(line)
    return found


def recorder_running(config: Path) -> bool:
    """Whether a recorder holds the cache lock, which it takes for its whole run (E21's "at most one").

    The probe is the recorder's own lock, not a second one: a lock a guard took and released on starting
    the child would say nothing about the child, which does not inherit it. A lock that cannot be opened
    raises, and the caller starts nothing (fail closed)."""
    directory = guardstate.directory(config, *gate.CACHE_PARTS, create=True)
    handle = os.open(directory / RECORDER_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        os.close(handle)


def _reason_file(path: Path) -> tuple[BinaryIO, str]:
    """(where the child's stderr goes, what is wrong with it). The reason is a message, so a file that cannot be
    written costs the reason and never the recorder."""
    try:
        guardstate.write(path, NO_REASON + "\n")  # replaces a planted link, never follows it
        return os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC), "ab"), ""
    except OSError as err:
        try:
            os.unlink(path)  # an earlier recorder's reason, which the next refusal would give as this one's
        except OSError:
            pass  # none there, or as unwritable as the file: `detail` already says no reason is kept
        return open(os.devnull, "wb"), f"its reason cannot be kept: {type(err).__name__}"


def start_recorder(root: Path, repository: str, environ: Mapping[str, str] = os.environ) -> Start:
    """Start one recorder in the background for the checkout at `root`, or nothing where one is already
    running (ADR 0063 §3)."""
    if environ.get(SWITCH) == "0":
        return Start(Outcome.FAILED, f"{SWITCH}=0 turns it off", retry=False)
    try:
        config = guardstate.config_dir()
        directory = guardstate.directory(config, *gate.CACHE_PARTS, create=True)
        handle = os.open(directory / START_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600)
    except (guardstate.GuardStateError, OSError) as err:
        return Start(Outcome.FAILED, f"{type(err).__name__}: {err}", gate.temporary(err))
    started = False
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return Start(Outcome.RUNNING)  # another guarded call started one, which still holds this lock
        if recorder_running(config):
            return Start(Outcome.RUNNING)  # it holds the cache lock for its whole run
        runner = roots.code_root() / "hooks" / RUNNER
        if not runner.is_file():
            return Start(Outcome.FAILED, f"this base has no hooks/{RUNNER}", retry=False)
        argv = [tools.trusted("python3"), "-I", "-S", "-B", "-X", "pycache_prefix=/dev/null/trimtab",
                str(runner), str(roots.code_root()), MODULE, "record", str(root)]
        said, wrong = _reason_file(directory / started_status(repository))
        with said, open(os.devnull, "wb") as quiet:
            try:
                # The child inherits the lock and holds it for its life, so a refused call that arrives while it
                # runs finds the lock taken. Released here the moment the child was spawned, it said nothing
                # about the child and every refused call started another recorder (review round 3).
                subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=quiet, stderr=said,
                                 start_new_session=True, cwd=str(root), env=dict(environ),
                                 pass_fds=(handle,))
            except (OSError, ValueError) as err:
                said.write(f"the recorder could not be started ({type(err).__name__})\n".encode())
                raise
        started = True
        return Start(Outcome.STARTED, wrong)
    except (OSError, guardstate.GuardStateError, tools.ToolError, roots.InstanceError, ValueError) as err:
        return Start(Outcome.FAILED, f"{type(err).__name__}: {err}", gate.temporary(err))
    finally:
        try:
            if not started:
                fcntl.flock(handle, fcntl.LOCK_UN)  # nothing took the lock over: release it
        finally:
            os.close(handle)  # on success only this process's copy; the child's keeps the lock


def main(argv: list[str]) -> int:
    """`python3 -m` entry for a guard that reports the gate's state: 0 when a pass holds, 1 when not."""
    project = Path(argv[1]) if len(argv) > 1 else Path.cwd()
    return 0 if holds(project) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
