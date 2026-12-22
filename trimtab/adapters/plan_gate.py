"""E21 for guard-paths: in a run session, nothing is written until the gate has passed (ADR 0063 §3).

Unless the enforcement cache holds a pass for the current key, guard-paths refuses every Edit, Write,
MultiEdit and NotebookEdit, and every Bash command except `trimtab check-enforcement` as the whole
command — a shell can write any file, so the only command left while the gate fails is the one that
reports on it. A guard that finds no pass starts the recorder where one could help (at most one), so a
merge to the default branch mid-run costs a short wait rather than a stop.

guard-github has the other half (every GitHub write and every `git push`), in its own adapter, which
asks `reports_only` here which command is the report.

Standard library only: the hook runs Python with `-I -S` (ENG-3). Fails closed (ADR 0001): a payload
it cannot read in a run session blocks.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import sys
from pathlib import Path

from trimtab import planacts, planguard, planledger, planrows
from trimtab.enforcement import guardgate

ALLOW, BLOCK = 0, 2
# The call is the report command: allowed, and guard-paths leaves its first word, the installed
# `bin/trimtab`, out of the path scans that would refuse it as live control plane (Amendment 5). Only
# `reports_only` gives it, so the hook never decides for itself which command is the report.
REPORT = 3
DEADLINE = 8  # seconds, inside the hook's own 10: the ls-remote alone is bounded at 3 (ADR 0063 §3)
WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# A Skill call writes no file, but a review round recorded while the gate fails would count for E10,
# E11 and E23, so a run needs the pass for one too: tighter than the row's own list (Amendment 3).
GATED_TOOLS = (*WRITE_TOOLS, "Bash", "Skill")
# The one command a run may make while the gate fails: `trimtab check-enforcement`, as the whole
# command. Its own options are allowed; anything else in the command text is not. The first word must
# name the installed `bin/trimtab` by a plain, unquoted path that resolves to it — a bare name would take
# whatever the session's PATH finds, and a basename match would run any file a run called `trimtab`.
REPORT_SUB = "check-enforcement"
# The options a run may give it, each with a value. Not `--server`: that form is CI's, and `bin/trimtab` takes
# python3 from the caller's PATH for it.
REPORT_OPTIONS = {"--repository", "--repo", "--instance"}
# A word bash passes on exactly as typed: no brace, glob, tilde, quote or escape for it to turn into other words.
LITERAL_WORD = re.compile(r"[A-Za-z0-9_.+@/=:-]+")
MESSAGE = ("E21: no enforcement pass holds for this checkout's settings, install, default-branch head and "
           "session, so a plan run writes nothing (ADR 0063 §3, AGW-4). ")
OVERRIDE = "HOOK_ALLOW_HARNESS"  # HOOK_ALLOW_PATHS lifts it too, with every other layer of guard-paths
ALSO_LIFTS = ("the write allowlist, the refusal to edit harness files, the plan's write scope, the resume check (E13) "
              "and the Bash-write detector")


def reports_only(command: str, where: Path | None = None) -> bool:
    """Whether a Bash command is the installed `trimtab check-enforcement` and nothing else."""
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if len(words) < 2 or words[1] != REPORT_SUB:
        return False
    # The file judged below must be the one bash runs, so the first word as typed is a plain path: a bare name
    # is looked up on PATH, and `~`, a glob, a brace, a quote or an assignment is not read literally.
    if not guardgate.PLAIN_PATH.fullmatch(words[0]) or re.split(r"[ \t]", command, maxsplit=1)[0] != words[0]:
        return False
    installed = guardgate.installed_report()
    if installed is None:
        return False  # nothing to compare the command against: no command is the report (fail closed)
    try:
        named = Path(words[0]) if Path(words[0]).is_absolute() else (where or Path.cwd()) / words[0]
        if named.resolve() != installed:
            return False
    except OSError:
        return False
    # Only this subcommand's own options, and the value of each that takes one, may follow: a separator, a
    # word that could start another command or an option the subcommand does not have makes it more than
    # a report. A carriage return splits words for shlex and not for bash, so the two would run different names.
    # So every word is one bash reads literally, and the words judged are the words typed: bash turns
    # `--repo {.,--server}` into an option this list leaves out.
    if words != re.split(r"[ \t]+", command.rstrip(" \t")) or not all(LITERAL_WORD.fullmatch(w) for w in words):
        return False
    expecting_value = False
    for word in words[2:]:
        if word.startswith("-"):
            name, has_value, _ = word.partition("=")
            if name not in REPORT_OPTIONS or expecting_value:
                return False
            expecting_value = not has_value
        elif expecting_value:
            expecting_value = False
        else:
            return False
    return not expecting_value


def decide(payload: dict, holds=None, resume=planacts.resume_ok) -> tuple[int, str]:
    """(exit code, message) for one call in a run session. The caller decides the session is a run.

    `holds` is resolved at the call, so both guards' halves of E21 rest on the one decision function the
    enforcement manifest names (`guardgate.holds`)."""
    holds = holds or guardgate.holds
    tool = payload.get("tool_name")
    command = (payload.get("tool_input") or {}).get("command")
    if tool not in GATED_TOOLS:
        return ALLOW, ""
    # The payload's directory first, for every tool: the report command is resolved against it, so a payload
    # that gives none must not let a relative path resolve against the hook process's own directory.
    cwd = payload.get("cwd")
    where = Path(cwd) if isinstance(cwd, str) and cwd.startswith("/") else None
    if where is None:
        return BLOCK, "guard-paths: blocked: a call in a plan run whose checkout cannot be read"
    if tool == "Bash":
        if not isinstance(command, str):
            return BLOCK, "guard-paths: blocked: a Bash command that is not a string, in a plan run"
        if reports_only(command, where):
            return REPORT, ""
    if not holds(where):
        return BLOCK, f"BLOCKED by guard-paths: {MESSAGE}{guardgate.next_steps(OVERRIDE, ALSO_LIFTS)}"
    if tool == "Skill":
        return ALLOW, ""  # it writes no file, so E13's resume check has nothing to judge for it
    try:
        return _resume(_checkout_of(payload, where), resume)
    except guardgate.OutOfTime:
        return BLOCK, ("BLOCKED by guard-paths: E13: the branch's resume check did not finish before the guard's "
                       "deadline; refusing (ADR 0063 §5). Make the same call once more; if it is refused again, stop "
                       "and report this line.")


def _checkout_of(payload: dict, where: Path) -> Path:
    """The directory whose branch E13 judges: for a file tool, the file's own checkout, not the session's.

    A file under the session's directory is judged by it. One elsewhere (a worktree or a sibling clone that
    sits on a `plan/*` branch while the session stands on another) is judged by the nearest existing directory
    above it, since the file may not exist yet. A Bash command's own `git -C other` or `cd` is not resolved:
    guard-paths does not confine Bash writes (ADR 0041), which Amendment 3 names as a residual."""
    if payload.get("tool_name") not in WRITE_TOOLS:
        return where
    given = payload.get("tool_input") or {}
    raw = next((given[k] for k in ("file_path", "notebook_path", "path")
                if isinstance(given.get(k), str) and given[k].startswith("/")), None)
    if raw is None:
        return where
    here = Path(os.path.realpath(where))
    target = Path(os.path.realpath(raw))
    if target == here or here in target.parents:
        return where
    for parent in target.parents:
        if parent.is_dir():
            return parent
    return where


def _resume(where: Path, resume) -> tuple[int, str]:
    """E13: a write on a `plan/*` branch needs the resume check passed for the branch's head
    (ADR 0063 §5). The branch comes from the checkout, so a call in another repository reads nothing."""
    support = planguard.PlanSupport(where)
    branch = support.head_branch(where)
    if branch is None:
        # No branch to judge: no repository here, or a detached HEAD, which is no `plan/*` branch. A git that
        # failed to answer is the one case that must not read as "nothing to judge" (SEC-2.5).
        if support.branch_unreadable(where):
            return BLOCK, ("BLOCKED by guard-paths: the checkout's branch cannot be read, so E13 cannot be "
                           "judged; a plan run writes nothing until it can (ADR 0063 §5)")
        return ALLOW, ""
    if not planrows.plan_branch(branch):
        return ALLOW, ""
    try:
        resume(support, branch)
    except planrows.Refusal as why:
        return BLOCK, (f"BLOCKED by guard-paths: {why} The plan-run layer makes no write on a branch "
                       "whose resume check has not passed for its head (ADR 0063 §5).")
    except (planrows.FactsError, planledger.LedgerError) as why:
        return BLOCK, (f"BLOCKED by guard-paths: the branch's resume check could not be read ({why}); "
                       "refusing (ADR 0063 §5)")
    return ALLOW, ""


def main() -> int:
    signal.signal(signal.SIGALRM, guardgate.out_of_time)
    signal.alarm(DEADLINE)
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        code, message = decide(payload)
    except (Exception, guardgate.OutOfTime) as err:  # fail closed: a check that cannot run blocks (ADR 0001)
        print(f"BLOCKED by guard-paths: E21: the enforcement gate could not be read ({type(err).__name__}); "
              "a plan run writes nothing until it passes (ADR 0063 §3). Make the same call once more; if it is "
              "refused again, stop and report this line.", file=sys.stderr)
        return BLOCK
    if message:
        print(message, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
