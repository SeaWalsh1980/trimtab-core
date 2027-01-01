"""The review loop's recorders (ADR 0104 decisions 1, 3-5; ADR 0105 B1-B2).

A branch of guard-paths on the Skill tool, after the plan-run recorder (`plan_review_record`):

- PreToolUse of `review-triage` (any plugin prefix) opens a round on the checkout's HEAD, or keeps the round
  already open there. An eleventh round is refused: RVL-1 allows ten. On a `plan/*` branch a loop another
  session ran is refused too, before any pass is paid for, since its verdict could only be a stop (ADR 0114).
  Elsewhere the skill still runs, for a review that only reports.
- PostToolUse of any other skill that did not fail, while a round is open on HEAD, records a `pass` under the
  skill's full name. With no round open nothing is recorded.

Also the checkout facts the other recorders key the ledger by (`checkout`), used by guard-github for
`trimtab review-round` calls and submissions and by bash-writes for commits.

Only on a branch of a checkout whose one GitHub remote is origin, `plan/*` included (ADR 0105 Amendment 1): a
plan run runs this loop too, and its own ledger, which counts E11's and E23's rounds (ADR 0063), is written apart
by `plan_review_record`. Standard library only: the hook runs Python with `-I -S` (ENG-3). Fails closed: a round
that cannot be recorded blocks the call.
"""

from __future__ import annotations

import json
import signal
import sys
from dataclasses import dataclass
from pathlib import Path

from trimtab import reviewround, reviewround_repo
from trimtab.adapters import bash_writes
from trimtab.guardstate import config_dir
from trimtab.planrows import plan_branch
from trimtab.reviewround_ledger import Ledger, LedgerError, session_hash, utc_now

ALLOW, BLOCK = 0, 2
DEADLINE = 6  # seconds, inside the hook's own budget (ADR 0103)
GIT_SECONDS = 3
EVENTS = ("PreToolUse", "PostToolUse")
TRIAGE = "review-triage"


@dataclass(frozen=True)
class Checkout:
    repo: str
    branch: str
    head: str


def checkout(where: Path, seconds: float = GIT_SECONDS) -> Checkout | None:
    """The repository, branch and head the ledger is keyed by, or None where there is no loop: no
    repository, a detached or unborn HEAD, no GitHub remote, or a choice between remotes. A git that cannot
    answer raises BashWritesError. `status` asks this too, so it reports a checkout nothing can be recorded for."""
    root = bash_writes.find_root(str(where))
    if root is None:
        return None
    repo = bash_writes.Repo(root, bash_writes.Deadline(seconds))
    branch, head = repo.branch(), repo.head()
    if not branch or head is None:
        return None
    try:
        name = repo.github_repo()
    except reviewround_repo.RepoError:
        return None  # the reader refuses such a checkout, so no round could count
    return Checkout(name, branch, head) if name else None


def ledger_for(found: Checkout, config: Path | None = None) -> Ledger:
    return Ledger(config or config_dir(), found.repo, found.branch, clock=utc_now)


def skill_name(skill: object) -> str | None:
    """The skill's full name as called: no leading slash, no arguments, the plugin prefix kept."""
    if not isinstance(skill, str) or not skill.strip():
        return None
    return skill.strip().split()[0].lstrip("/") or None


def failed(payload: dict) -> bool:
    """Whether the call's own result says the skill did not complete (as `plan_review_record.failed`)."""
    answer = payload.get("tool_response")
    if isinstance(answer, dict):
        return bool(answer.get("is_error") or answer.get("isError") or answer.get("error"))
    return False


def ownership(ledger: Ledger, head: str) -> reviewround.Ownership:
    """Who runs the loop a round on `head` would belong to, by the rule the verdict stops on."""
    heads = frozenset(r[0]["head"] for r in ledger.rounds()) | {head}
    return reviewround.ownership(reviewround.session_events(ledger.session_events()), heads)


def another_session(ledger: Ledger, head: str, session_id: object) -> bool:
    """Whether a session other than this one ran that loop, asked before this session's own call is recorded."""
    found = ownership(ledger, head)
    return found.conflict or found.owner not in ("", session_hash(session_id))


def plan_owner(ledger: Ledger, found: Checkout, session_id: str) -> str:
    """Who owns this `plan/*` branch's loop: "me", "nobody" or "another". "me" on any other branch, where a call joins
    the loop as before. Only an owner's look is recorded (ADR 0115): another's would end the owner's loop for good, and
    one before the loop began would make the looker its owner."""
    owner = ownership(ledger, found.head).owner if plan_branch(found.branch) else session_hash(session_id)
    return "nobody" if not owner else "me" if owner == session_hash(session_id) else "another"


def decide(payload: dict, config: Path | None = None) -> tuple[int, str]:
    """(exit code, message) for one Skill call."""
    event = payload.get("hook_event_name")
    if payload.get("tool_name") != "Skill" or event not in EVENTS:
        return ALLOW, ""
    full = skill_name((payload.get("tool_input") or {}).get("skill"))
    if full is None:
        return ALLOW, ""
    triage = full.rpartition(":")[2] == TRIAGE
    if event == "PreToolUse" and not triage or event == "PostToolUse" and (triage or failed(payload)):
        return ALLOW, ""
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        return BLOCK, "guard-paths: blocked: a review step whose checkout cannot be read (fail closed)"
    try:
        found = checkout(Path(cwd))
        if found is None:
            return ALLOW, ""
        ledger = ledger_for(found, config)
        if triage:
            if plan_branch(found.branch) and another_session(ledger, found.head, payload.get("session_id")):
                return BLOCK, ("guard-paths: blocked: another session already ran this branch's review loop, so "
                               "`trimtab review-round verdict` would be a stop whatever this session's passes find "
                               "(ADR 0114). No round was opened, so run no review pass yet. A plan run that was "
                               "resumed on this branch takes the loop over with `trimtab review-round resume` (ADR "
                               "0115); if that is refused, stop and report this to the operator.")
            ledger.triage(found.head)
            return ALLOW, ""
        rounds = ledger.rounds()
        if rounds and rounds[-1][0]["head"] == found.head:
            ledger.review_pass(found.head, full, payload.get("session_id"))
    except (bash_writes.BashWritesError, LedgerError, OSError) as err:
        why = type(err).__name__ if isinstance(err, OSError) else str(err)
        return BLOCK, (f"guard-paths: blocked: the review loop cannot record this step ({why}); a pass it "
                       "does not record does not count (ADR 0104)")
    return ALLOW, ""


def _out_of_time(signum, frame):
    raise TimeoutError("the deadline passed")


def main() -> int:
    signal.signal(signal.SIGALRM, _out_of_time)
    signal.alarm(DEADLINE)
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        code, message = decide(payload)
    except Exception as err:  # fail closed: a recorder that cannot read the call blocks it (ADR 0001)
        print(f"guard-paths: blocked: a review step could not be read ({type(err).__name__})", file=sys.stderr)
        return BLOCK
    if message:
        print(message, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
