"""A plan run's new session takes over the review loop a stopped one left (ADR 0115).

guard-github asks `take_over` before `trimtab review-round resume` runs, and nothing else writes a takeover. It is
recorded only when each of these holds, and any read that fails refuses:

- the branch is `plan/<plan>/item-NN-partK`, claude was launched with `TRIMTAB_PLAN_RUN=1`, and E21 holds (the guard
  asks that of every command in a run, before this);
- an earlier session ran the loop, or committed here before this one began; no two ran it at once; and this session
  has not itself been replaced;
- the head is the pushed one, and E13 passes on it (`planacts.resume_ok`);
- the plan's `plan:blocked` stop, if it has one, was cleared by the admin. A run that ended without a stop, because its
  session was lost, is taken over too, as `trimtab check-inflight` lets it be resumed.

The last one reads every event since the plan merged, which took 38 s on a real repository, where a hook has 6. So it
runs in the background, as E21's recorder does (ADR 0063 §3):

    python3 -I -B hooks/run_module.py <root> trimtab.adapters.review_takeover <checkout> <branch> <head> <session>

The first `resume` starts it and is refused. It asks `planinflight.check`, unchanged, and leaves one result under
guard-state, which a later `resume` of the same session, branch and head uses for ten minutes. Two things are read
again, live, before the takeover is recorded: the labels and events of the PR that stopped, and whether the label was put
on or taken off anything since the check began. Such a change is one the check may not have seen, so it starts again. What
a check that cannot start prints is in the `.log` file beside its result.

Standard library only for what the hook runs, with `-I -S` (ENG-3). `check` alone reaches `planinflight`, which needs
the base's own PyYAML, so it imports it itself and the background process runs without `-S`, as `pr_body_check` does.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from trimtab import guardstate, instance, planacts, planstops, reviewround, roots
from trimtab.adapters import bash_writes, review_round_record
from trimtab.capture.ghapi import SourceError
from trimtab.enforcement import tools
from trimtab.planrows import FactsError, Refusal, Unreadable
from trimtab.reviewround_ledger import HEX64, LedgerError, session_hash, utc_now

MODULE = "trimtab.adapters.review_takeover"
RUNNER = "run_module.py"
PARTS = ("review-takeovers",)
VALID = timedelta(minutes=10)
CHECK_SECONDS = 300
CHECKOUT_SECONDS = 2  # of the hook's six
RESULT_VERSION = 1
AGAIN = ("Run `trimtab review-round resume` again in about a minute, up to five times; if it is still refused, stop "
         "and report this.")
ONCE = "Run it once more; if it is refused again, stop and report this."
STOP = "Do not look for another route: stop and report this to the operator."


@dataclass(frozen=True)
class Found:
    """What the background check found."""
    pr: int | None  # the PR whose cleared stop it judged; None when the plan has had no stop
    seen: int  # the repository's newest issue event when it began
    problems: tuple[str, ...]  # why the plan may not be resumed
    failed: str = ""  # why the check could not be made, which another attempt may mend


class Refused(Exception):
    """Why this session does not take the loop over, and what it may do next."""


def take_over(support, where: Path, session_id: object, config: Path, environ: Mapping[str, str] = os.environ) -> None:
    """Record that this session takes the loop over, or raise `Refused`. A session that already owns it changes
    nothing."""
    try:
        _take_over(support, where, session_id, config, environ)
    except Unreadable as err:
        raise Refused(f"{err}. {ONCE}") from err
    except Refusal as err:
        raise Refused(f"{err}. {STOP}") from err
    except (bash_writes.BashWritesError, LedgerError, FactsError, guardstate.GuardStateError, tools.ToolError,
            planstops.LabelCheckError, SourceError, instance.InstanceFileError, roots.InstanceError,
            subprocess.SubprocessError, OSError) as err:
        why = type(err).__name__ if isinstance(err, (OSError, subprocess.SubprocessError)) else str(err)
        raise Refused(f"a fact the takeover needs could not be read ({why}). {ONCE}") from err


def _take_over(support, where: Path, session_id: object, config: Path, environ: Mapping[str, str]) -> None:
    if not isinstance(session_id, str) or not session_id:
        raise Refused(f"the hook payload carries no session id. {STOP}")
    found = review_round_record.checkout(where, CHECKOUT_SECONDS)
    if found is None or planacts.part_of(found.branch) is None:
        raise Refused("only the loop of a plan/<plan>/item-NN-partK branch can be taken over")
    if not support.plan_run:
        raise Refused(f"only a session launched with TRIMTAB_PLAN_RUN=1 can take a plan run's loop over. {STOP}")
    ledger, me = review_round_record.ledger_for(found, config), session_hash(session_id)
    rounds = ledger.rounds()
    heads = frozenset(r[0]["head"] for r in rounds) | {found.head}
    events = reviewround.session_events(ledger.session_events())
    own = reviewround.ownership(events, heads)
    if own.conflict:
        raise Refused(f"{reviewround.MANY_SESSIONS}, and a takeover does not mend that. {STOP}")
    if me in own.owners and me != own.owner:
        raise Refused("another session has taken this loop over from this one, and it is not taken back: two live "
                      "sessions could then pass it between them. Stop here; to go on with the part, start a new session")
    follows = reviewround.predecessor(events, own, me)
    if not follows:
        return
    pushed = support.facts.branch_head(found.branch)
    if pushed != found.head:
        raise Refused(f"the checkout's head {found.head[:12]} is not the pushed one "
                      f"({pushed[:12] if pushed else 'the branch is not on the remote'}): a takeover starts from what "
                      "the stopped run pushed")
    planacts.resume_ok(support, found.branch)
    _stop_cleared(found, me, config, where, environ)
    while follows:  # the owner, or every earlier run that left commits and no call, latest first
        ledger.resume(session_id, found.head, follows, len(rounds))
        events = reviewround.session_events(ledger.session_events())
        follows = reviewround.predecessor(events, reviewround.ownership(events, heads), me)


def _stop_cleared(found, me: str, config: Path, where: Path, environ: Mapping[str, str]) -> None:
    """Refuse unless the background check passed for this session and head, and the stop is still cleared now."""
    path = _result_path(config, found.repo, found.branch)
    result = _result(path, me, found.head)
    if result is not None and result.problems:
        os.unlink(path)  # said once: the next attempt checks again
        raise Refused(f"the plan may not be resumed: {'; '.join(result.problems)}. {STOP}")
    if result is not None and result.failed:
        os.unlink(path)
        raise Refused(f"whether the admin cleared the plan's stop could not be checked ({result.failed}). {AGAIN}")
    run = tools.gh_runner(tools.GhAuth(environ)) if result is not None else None
    if result is not None and result.pr is not None:
        admin = (instance.load(roots.instance_root(environ=environ)).admin or "").strip()
        problems = planstops.stop_problems(found.repo, result.pr, admin, run)
        if problems:
            raise Refused(f"the plan may not be resumed: {'; '.join(problems)}. {STOP}")
    if result is None or planstops.stopped_since(found.repo, result.seen, run):
        if result is not None:
            os.unlink(path)
        running = _start(path, bash_writes.find_root(str(where)), found.branch, found.head, me, environ)
        raise Refused("whether the admin cleared the plan's stop is being checked in the background"
                      f"{' already' if running else ''}. {AGAIN} If no check ever finishes, {_log_path(path)} says why")


# ---- the background check --------------------------------------------------------------------------------

def _result_path(config: Path, repo: str, branch: str) -> Path:
    key = hashlib.sha256(f"{repo.casefold()}\0{branch}".encode()).hexdigest()
    return guardstate.directory(config, *PARTS, create=True) / f"{key}.json"


def _log_path(path: Path) -> Path:
    return path.with_suffix(".log")


def save(path: Path, session: str, head: str, found: Found, now: str) -> None:
    guardstate.write(path, json.dumps({"v": RESULT_VERSION, "time": now, "session": session, "head": head,
                                       "pr": found.pr, "seen": found.seen, "problems": list(found.problems),
                                       "failed": found.failed}) + "\n")


def _result(path: Path, session: str, head: str) -> Found | None:
    """The check's result for this session and head from the last ten minutes, or None: start another."""
    text = guardstate.read(path)
    try:
        found = json.loads(text or "")
        age = datetime.fromisoformat(utc_now()) - datetime.fromisoformat(found["time"])
        if (found["v"], found["session"], found["head"]) != (RESULT_VERSION, session, head) \
                or not timedelta() <= age <= VALID:
            return None
        pr, seen, problems, failed = found["pr"], found["seen"], found["problems"], found["failed"]
    except (ValueError, KeyError, TypeError):
        return None
    if not (isinstance(problems, list) and all(isinstance(p, str) for p in (*problems, failed))
            and type(seen) is int and seen >= 0 and (pr is None or type(pr) is int and pr > 0)):
        return None
    return Found(pr, seen, tuple(problems), failed)


def _start(path: Path, root: str, branch: str, head: str, session: str, environ: Mapping[str, str]) -> bool:
    """Start one check in the background. True when one is already at work."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    handle, log = os.open(path.with_suffix(".lock"), flags, 0o600), None
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        code = roots.code_root()
        argv = [tools.trusted("timeout"), "-k", "5", str(CHECK_SECONDS), tools.trusted("python3"), "-I", "-B",
                "-X", "pycache_prefix=/dev/null/trimtab", str(code / "hooks" / RUNNER), str(code), MODULE,
                root, branch, head, session]
        log = os.open(_log_path(path), flags | os.O_TRUNC, 0o600)
        # The child inherits the lock and holds it for its life, as the enforcement recorder does.
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                         start_new_session=True, cwd=root, env=dict(environ), pass_fds=(handle,))
        return False
    finally:
        os.close(handle)  # this process's copy; a child's keeps the lock
        if log is not None:
            os.close(log)


def check(root: str, repo: str, branch: str, head: str, environ: Mapping[str, str] = os.environ) -> Found:
    """Whether the plan may be resumed at `head` of `branch`."""
    from trimtab import mergeauthority, planinflight

    loaded = instance.load(roots.instance_root(environ=environ))
    who = mergeauthority.accounts(loaded.admin or "", loaded.approver, loaded.agent)
    run = tools.gh_runner(tools.GhAuth(environ))
    seen = planstops.newest_event(repo, run)  # first, so that a stop set while the rest is read shows as new later
    problems = mergeauthority.plan_admin_problems(who.admin, repo, run)
    if problems:
        return Found(None, seen, problems)
    verdict = planinflight.check(root, repo, planacts.part_of(branch)[0], who, run)
    if verdict.problems:
        return Found(None, seen, verdict.problems)
    found = verdict.resume
    if found is None or (found.branch, found.sha) != (branch, head):
        return Found(None, seen, (f"what the plan has in flight is {found.line() if found else 'nothing'}, not "
                                     f"{branch} at {head[:12]}",))
    return Found(verdict.stopped, seen, ())


def _told_to_end(signum, frame):
    raise TimeoutError("the check ran out of time")


def main(argv: list[str], environ: Mapping[str, str] = os.environ) -> int:
    if len(argv) != 5 or not HEX64.fullmatch(argv[4]):
        return 2
    root, branch, head, session = argv[1:]
    signal.signal(signal.SIGTERM, _told_to_end)
    found = review_round_record.checkout(Path(root), CHECK_SECONDS)
    if found is None or found.branch != branch or planacts.part_of(branch) is None:
        print(f"review-takeover: {root} is not on {branch}", file=sys.stderr)
        return 2
    path = _result_path(guardstate.config_dir(), found.repo, branch)
    try:
        result = check(root, found.repo, branch, head, environ)
    except Exception as err:  # noqa: BLE001 - left as the result, whose reader then refuses and may try again
        result = Found(None, 0, (), f"{type(err).__name__}: {str(err)[:500]}")
    save(path, session, head, result, utc_now())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
