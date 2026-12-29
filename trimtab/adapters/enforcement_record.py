"""The only writer of E20's pass cache: started by hooks/session-mode.sh in a run session, and by a guard that
finds no pass (ADR 0063 §2-§3).

    python3 -I -B -X pycache_prefix=<none> hooks/run_module.py <root> trimtab.adapters.enforcement_record clear <dir>
    python3 -I -B -X pycache_prefix=<none> hooks/run_module.py <root> trimtab.adapters.enforcement_record record <dir> [<epoch>]

The hook starts a new epoch, runs `clear` synchronously (bounded at 4 s; it removes every pass and
reads no git), then starts `record` in the background with that epoch, both with the operator's
launch environment, never the session's shell. With no epoch argument, `record` takes the one current
when it starts (a guard's start). With a malformed one, or when there is no current epoch or it cannot be read, it reads
nothing and writes no pass (it removes nothing either: a pass is only accepted under the current
epoch, which such a recorder does not hold). Otherwise it holds one lock for its whole run, removes
this checkout's cached pass once it knows which project it is for and before it reads anything else (another
checkout's pass of the same project is left: Amendment 6), fetches the default branch into a fresh
repository, runs the gate, and writes a pass only when every row is shown, the checkout's own
`origin/<default>` has been brought to the server's head (`tools.Git.track`, Amendment 8) and the epoch it was
handed is still current, checked before and after the write (so a recorder an earlier session
left running, or still waiting on the lock, cannot write after a later session's clear). It
writes its status line under the lock too. Every other way out leaves this checkout no pass: an error,
SIGTERM from the hook's timeout (raised as an exit, so the cleanup runs), or a kill (the pass was
already removed). A one-line status beside the cache names why.

A guard starts `record` with no epoch (E21, `guardgate.start_recorder`). `<dir>` may be any directory of
the checkout: `record` judges the checkout's top directory.

`clear` exits 1 when it fails, so the hook removes every pass itself; `record` exits 0 whatever
happens, since no pass is what guards refuse on. `record` says its outcome on stderr, and `clear` only
a failure: the session-mode hook drops it, and a guard keeps it for its next refusal (Amendment 5).

Residuals (ADR 0063 Consequences): a session can run this module, or any code, itself, and write
the cache through a path guard-paths cannot read from the command text; and the project's
repository is taken from its `origin` as configured, which the session can point at another
project the instance names. The server-side E22 job and the approver re-check every server fact,
so neither gains anything at merge.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import signal
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from trimtab import guardstate, instance, roots
from trimtab.enforcement import gate, tools

REMOTE = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
STATUS_SUFFIX = ".status"
UNKNOWN = "unknown-repository"
LOCK = ".lock"
EPOCH = gate.EPOCH
PASSED = "passed"
CLEAR_LOCK_SECONDS = 1.0
ATTEMPTS = 2  # a merge or a lost connection between the gate's reads and the checkout's fetch gets one more
RETRY_SECONDS = 5
RETRY_WITHIN = 90  # of judging. Later, a second try could well be cut off by the 300 s a recorder has in all
ROOT_SECONDS = 30.0  # no call waits on a recorder, so it can outwait a busy disk
EPOCH_SHAPE = gate.EPOCH_SHAPE


def repository_of(project: Path, git: tools.Git) -> str:
    # The URL as configured, not as `insteadOf` rewrites it. It only names which project this is; the
    # gate then requires the instance file to name it, and fetches from github.com itself.
    url = git.config_get(project, "remote.origin.url")
    m = REMOTE.match(url)
    if not m or ".." in m.group(1):
        raise gate.GateError("origin is not a github.com repository")
    return m.group(1)


@contextmanager
def _locked(config: Path, wait: float | None = None):
    """The cache lock: blocking, or for at most `wait` seconds, after which the body runs unlocked (a clear
    may: the epoch stops any recorder it races from writing)."""
    directory = guardstate.directory(config, *gate.CACHE_PARTS, create=True)
    fd = os.open(directory / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        if wait is None:
            fcntl.flock(fd, fcntl.LOCK_EX)  # two recorders never interleave a clear and a write
        else:
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as err:
                    if err.errno not in (errno.EAGAIN, errno.EACCES) or time.monotonic() > deadline:
                        break
                    time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _epoch_problem(config: Path, expected: str) -> str | None:
    """Why a pass may not be written under `expected` now, or None. Unread is not said to have moved."""
    try:
        now = gate.read_epoch(config)
    except (guardstate.GuardStateError, OSError) as err:
        return f"the enforcement epoch cannot be read ({err})"
    return None if now == expected else "a later session started a new epoch while this ran"


def _status(config: Path, repository: str | None, checkout: Path, line: str) -> None:
    directory = guardstate.directory(config, *gate.CACHE_PARTS, create=True)
    name = gate.cache_name(repository, checkout) if repository else UNKNOWN
    # A reason can name a path, which need not be text.
    said = line[:4000].encode("utf-8", "backslashreplace").decode()
    guardstate.write(directory / (name + STATUS_SUFFIX), said + "\n")


def clear(project: Path) -> None:
    """Remove every cached pass. A session start clears them all, not by the project's `origin`, which the
    session could point elsewhere to spare its own project's pass. It reads no git, so nothing can stall it."""
    del project  # named for the hook's call; deliberately not read
    config = guardstate.config_dir()
    with _locked(config, wait=CLEAR_LOCK_SECONDS):
        gate.clear_pass(config, None)
        # The status lines go too: one left saying "passed" would contradict an empty cache.
        for status in guardstate.directory(config, *gate.CACHE_PARTS, create=False).glob("*" + STATUS_SUFFIX):
            os.unlink(status)


def record(project: Path, epoch: str | None = None) -> str:
    """Run the gate for `project`; cache a pass only if every row is shown and `epoch` (the one the hook handed
    over, else the current one) is still current, before and after the write. Returns the status line."""
    config = guardstate.config_dir()
    repository = None
    line = "not passed: the recorder did not finish"
    expected = epoch if epoch is None or EPOCH_SHAPE.fullmatch(epoch) else ""
    none = "there is no epoch to write a pass under; only the start of a run session writes one"
    if expected is None:
        # A recorder a guard starts mid-session (E21) takes the epoch current when it starts, before it waits
        # on the lock: a later session that moves the epoch meanwhile then stops it from writing.
        try:
            expected = gate.read_epoch(config) or ""
        except (guardstate.GuardStateError, OSError) as err:
            expected, none = "", f"the enforcement epoch cannot be read ({err})"
    if not expected:
        # No epoch to write under: nothing it read could become a pass, so it reads nothing.
        line = f"not passed: {none}"
        _try_status(config, None, project, line)
        return line
    written = False
    try:
        with _locked(config):
            scratch = None
            try:
                git = tools.Git()
                # Whoever started it named the session's directory, which may be inside the checkout. A project
                # that cannot be named costs every project its pass (below), so a slow git gets longer here.
                project = gate.checkout_root(git, project, ROOT_SECONDS)
                repository = repository_of(project, git)
                # Before any read: an interrupted run leaves no pass. Only this checkout's (Amendment 6).
                gate.clear_pass(config, repository, project)
                # And no "passed": a kill runs none of the cleanup below, so this is what it leaves.
                _try_status(config, repository, project, "not passed: the recorder has not finished, or was stopped before "
                                                "it could")
                scratch = tools.private_tempdir()
                facts, failing = _judge(git, repository, project, config, scratch, expected)
                if failing:
                    line = "not passed: " + " | ".join(failing)
                elif moved := _epoch_problem(config, expected):
                    line = f"not passed: {moved}"
                else:
                    # The pass carries its epoch, so a guard refuses it the moment the epoch moves.
                    gate.record_pass(config, repository, project, facts.pinned, expected)
                    # Checked again after the write: an epoch that moved during it voids the pass.
                    moved = _epoch_problem(config, expected)
                    line = f"not passed: as the pass was written, {moved}" if moved else PASSED
            except (gate.GateError, tools.ToolError, roots.InstanceError, instance.InstanceFileError) as err:
                line = f"not passed: {err}"
            finally:
                if scratch is not None:
                    tools.remove_tree(scratch)
                if line != PASSED:
                    # This checkout's pass; every pass when the repository is unknown.
                    gate.clear_pass(config, repository, project if repository else None)
                # Under the lock, so a later session's clear (which takes it) cannot be followed by this status.
                written = _try_status(config, repository, project, line)
    finally:
        if not written:
            _try_status(config, repository, project, line)  # the lock itself failed: still say why
    return line


def _judge(git: tools.Git, repository: str, project: Path, config: Path,
           scratch: Path, expected: str) -> tuple[gate.Facts, list[str]]:
    """The facts and the rows not shown. Where every row is, the checkout's `origin/<default>` is then at the head
    they were judged at: a pass lets a run work, and E13 needs the default branch, which a run may not fetch."""
    started, first = time.monotonic(), ""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            if first and (moved := _epoch_problem(config, expected)):  # that session's recorder waits for this one
                raise gate.GateError(moved)
            facts = gate.gather(repository, project, roots.instance_root(), roots.code_root(), config, git=git,
                                fetch_into=scratch / f"head-{attempt}.git")
            failing = [f"{r.id}: {r.problem}" for r in gate.decide(facts) if r.problem]
            if failing:
                return facts, failing
            if moved := _epoch_problem(config, expected):
                raise gate.GateError(moved)
            git.track(project, repository, facts.default, facts.pinned[2], scratch / f"track-{attempt}.git",
                      tools.GhAuth)
            return facts, []
        except (gate.GateError, tools.ToolError) as err:
            if first:
                raise gate.GateError(f"{err}; before that, {first}") from err
            if not isinstance(err, tools.FetchError) or time.monotonic() - started > RETRY_WITHIN:
                raise
            first = str(err)
            # Said now, for a second try that is killed.
            _try_status(config, repository, project, f"not passed: {first}; trying once more")
            time.sleep(RETRY_SECONDS)
    raise AssertionError("unreachable: the last attempt returns or raises")


def _try_status(config: Path, repository: str | None, checkout: Path, line: str) -> bool:
    try:
        _status(config, repository, checkout, line)
        return True
    except (guardstate.GuardStateError, OSError):
        return False  # the status is the operator's note; the pass, the fact guards read, is already settled


def _terminate(signum, frame):
    raise SystemExit(128 + signum)  # unwinds through record's finally, which removes any pass


def main(argv: list[str]) -> int:
    shapes = {"clear": (2,), "record": (2, 3)}
    if not argv or argv[0] not in shapes or len(argv) not in shapes[argv[0]]:
        print("not passed: the recorder was started with arguments it does not take, so it did nothing",
              file=sys.stderr)
        # A clear that did not run must not read as one that did: the hook then removes every pass itself.
        return 1 if argv and argv[0] == "clear" else 0
    signal.signal(signal.SIGTERM, _terminate)
    try:
        if argv[0] == "clear":
            clear(Path(argv[1]))
        else:
            print(record(Path(argv[1]), argv[2] if len(argv) == 3 else None), file=sys.stderr)
    except Exception as err:  # noqa: BLE001 - said on stderr, which a guard keeps (E21); no pass is left
        print(f"not passed: {argv[0]} failed ({type(err).__name__}: {err})", file=sys.stderr)
        # A failed clear exits 1, so the hook removes every pass itself; a failed record has already removed its own.
        return 1 if argv[0] == "clear" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
