"""E21: what a guard asks before it allows anything in a run session (ADR 0063 §3).

`holds(project)` answers whether the enforcement cache holds a pass for the current key, and, where it
does not, starts the recorder once so a merge to the default branch mid-run costs a short wait rather
than a stop. The guards never read the pass file themselves; they call this.

Standard library only: the hooks run Python with `-I -S` (ENG-3). Everything fails closed: a read that
fails, a key that cannot be built, or a pass under another key is no pass.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from trimtab import guardstate, planfacts, roots
from trimtab.enforcement import gate, tools

MODULE = "trimtab.adapters.enforcement_record"
START_LOCK = "recorder.start"
RECORDER_LOCK = ".lock"  # the lock the recorder holds for its whole run (adapters/enforcement_record)
RUNNER = "run_module.py"
# The stderr of the last recorder a guard started. The guard writes NO_REASON first and the child appends, so
# a child killed at any point still leaves a reason. Named as a status line so that a session start clears it.
STARTED_STATUS = "guard-started.status"
NO_REASON = "the recorder died before it could say why"
MAX_REASON = 1000


def repository_of(project: Path, environ: Mapping[str, str] = os.environ) -> str | None:
    """The project's repository, from its `origin` as configured. None where it names none."""
    try:
        git = tools.Git(environ=environ)
        return planfacts.repository_of(git.config_get(project, "remote.origin.url"))
    except Exception:  # noqa: BLE001 - every failure is "no repository", which is no pass
        return None


def holds(project: Path, environ: Mapping[str, str] = os.environ, *, start: bool = True) -> bool:
    """Whether the gate's pass holds for this session's key; otherwise start the recorder and say no.

    Why no pass is said on stderr, so a run that cannot pass the gate is diagnosable from the guard's
    own output rather than only from the cache's status line (ENG-2)."""
    config = guardstate.config_dir()
    repository = repository_of(project, environ)
    if repository is None:
        return False
    try:
        instance_root = roots.instance_root(environ=environ)
        code = roots.code_root()
    except roots.InstanceError:
        return False
    if gate.pass_holds(repository, project, instance_root, code, config, tools.Git(environ=environ)):
        return True
    if start:
        reasons = last_reasons(config, repository)  # before the start, which replaces the last child's reason
        if start_recorder(project, environ):
            print("trimtab: the enforcement gate has not passed; a recorder was started", file=sys.stderr)
            for reason in reasons:
                print(f"trimtab: the last recorder said: {reason}", file=sys.stderr)
        else:
            print("trimtab: the enforcement gate has not passed and no recorder was started (one is "
                  "running, or it could not be started)", file=sys.stderr)
    return False


def last_reasons(config: Path, repository: str) -> list[str]:
    """What the last recorders left: the one a guard started, then the project's status line. For the message
    only, never for the decision; a file that cannot be read is itself said."""
    found: list[str] = []
    for name in (STARTED_STATUS, gate.cache_name(repository) + ".status"):
        try:
            text = guardstate.read(guardstate.directory(config, *gate.CACHE_PARTS, create=False) / name)
        except (guardstate.GuardStateError, OSError) as err:
            text = f"its status could not be read ({type(err).__name__})"
        lines = (text or "").strip().splitlines()
        if not lines:
            continue
        line = "".join(c if c.isprintable() else " " for c in lines[-1])[:MAX_REASON]
        if line == "passed":
            line = "passed, but for another checkout's settings, default-branch head, install or session"
        if line not in found:
            found.append(line)
    return found


def recorder_running(config: Path) -> bool:
    """Whether a recorder holds the cache lock, which it takes for its whole run (E21's "at most one").

    The probe is the recorder's own lock, not a second one: a lock a guard took and released on starting
    the child would say nothing about the child, which does not inherit it."""
    try:
        directory = guardstate.directory(config, *gate.CACHE_PARTS, create=True)
        handle = os.open(directory / RECORDER_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600)
    except (guardstate.GuardStateError, OSError):
        return True  # a lock this guard cannot probe is read as held, so it starts nothing (fail closed)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False
    finally:
        os.close(handle)


def start_recorder(project: Path, environ: Mapping[str, str] = os.environ) -> bool:
    """Start one recorder in the background, or nothing where one is already running (ADR 0063 §3)."""
    try:
        config = guardstate.config_dir()
        directory = guardstate.directory(config, *gate.CACHE_PARTS, create=True)
        handle = os.open(directory / START_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600)
    except (guardstate.GuardStateError, OSError):
        return False
    started = False
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False  # another guarded call started one, and its recorder still holds this lock
        if recorder_running(config):
            return False  # one is already running: it holds the cache lock for its whole run
        runner = roots.code_root() / "hooks" / RUNNER
        if not runner.is_file():
            return False
        argv = [tools.trusted("python3"), "-I", "-S", "-B", "-X", "pycache_prefix=/dev/null/trimtab",
                str(runner), str(roots.code_root()), MODULE, "record", str(project)]
        reason = directory / STARTED_STATUS
        guardstate.write(reason, NO_REASON + "\n")  # replaces a planted link, never follows it
        flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
        with open(os.devnull, "wb") as quiet, os.fdopen(os.open(reason, flags), "ab") as said:
            # The child inherits the lock and holds it for its life, so a refused call that arrives while it
            # runs finds the lock taken. Released here the moment the child was spawned, it said nothing
            # about the child and every refused call started another recorder (review round 3).
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=quiet, stderr=said,
                             start_new_session=True, cwd=str(project), env=dict(environ),
                             pass_fds=(handle,))
        started = True
        return True
    except (OSError, tools.ToolError, ValueError):
        return False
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
