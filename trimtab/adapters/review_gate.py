"""The ready review gate (ADR 0105 decisions 1-3, 8 and 9, as amended by decision 13).

A draft PR opens freely (the draft rule still refuses any other). What the gate judges is marking a PR ready
for review, the step that starts the CI review and puts the PR before the admin's merge. guard-github collects
each ready mark the command makes (`gh pr ready`, a REST `PATCH .../pulls/<n>` with `draft: false`, the
GraphQL `markPullRequestReadyForReview`) and hands them here after its own checks pass.

A ready mark passes when the PR's repository is one the instance exempts, or when its head is a plan/* branch
(E23 and the plan acts govern it), or when it is this checkout's PR, the head GitHub holds is the local HEAD,
the base is the default branch, and `trimtab review-round verdict` on that head is `done`. The GraphQL mutation
names the PR by an ID the gate cannot read, so it is refused.

`HOOK_ALLOW_UNREVIEWED_PR=1`, exported by the operator before launch, lets an interactive session mark ready a
PR whose verdict is not `done`, when the PR on GitHub is titled and marked as unreviewed, and records that it
did. The agent never sets it (CFG-2): an inline prefix never reaches the hook.

Standard library only; it runs in the hook's `-S` interpreter. The verdict comes from the installed reader in
a subprocess (`-I`, not `-S`: the rule corpus is YAML, decision 9).
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from trimtab import instance, planrows, reviewround_repo, roots
from trimtab.adapters import bash_writes
from trimtab.enforcement.tools import ToolError, trusted
from trimtab.reviewround_ledger import Ledger, LedgerError, utc_now

ESCAPE = "HOOK_ALLOW_UNREVIEWED_PR"
PLAN_RUN = "TRIMTAB_PLAN_RUN"
TITLE_PREFIX = "[unreviewed] "
BODY_LINE = "**Unreviewed:** marked ready without the review loop (ADR 0105)."
GIT_SECONDS = 1.0
SERVER_SECONDS = 1.5  # one GraphQL read; measured about 0.4 s (ADR 0105 decision 8)
READER_SECONDS = 3.0  # the verdict; measured about 1.7 s. The hook's own deadline is 6 s.
GH, REST, GRAPHQL = "gh", "rest", "graphql"
STOP = "Stop and report this to the operator."


class GateError(Exception):
    """A fact the gate needs could not be read: the ready mark is refused (SEC-2.5)."""


@dataclass(frozen=True)
class Ready:
    """One ready mark, as the command spells it. `repo`: the repository it names (None: gh's own choice, the
    checkout's). `number` or `branch`: the PR it selects (both None: the checkout branch's PR)."""

    kind: str = GH  # gh | rest | graphql
    repo: str | None = None
    number: int | None = None
    branch: str | None = None


@dataclass(frozen=True)
class Pull:
    """What GitHub holds for the selected PR and its repository."""

    number: int
    head: str  # the head branch's name
    head_sha: str
    head_repo: str  # owner/name of the head branch's repository
    base: str
    title: str
    body: str
    default: str  # the repository's default branch
    default_sha: str


_FIELDS = ("number headRefName headRefOid headRepository { nameWithOwner } baseRefName title body")


class IO:
    """The gate's reads of GitHub and of the reader. Tests stand a fake in for both (TST-2: GitHub is a true
    external system; the reader is the installed command the gate shells out to)."""

    def pull(self, repo: str, number: int | None, branch: str) -> Pull:
        owner, name = repo.split("/")
        if number is not None:
            select, var = f"pullRequest(number: $n) {{ {_FIELDS} }}", ["-F", f"n={number}"]
            decl = ", $n: Int!"
        else:
            select = f"pullRequests(headRefName: $b, states: OPEN, first: 2) {{ nodes {{ {_FIELDS} }} }}"
            var, decl = ["-f", f"b={branch}"], ", $b: String!"
        query = (f"query($owner: String!, $name: String!{decl}) {{ repository(owner: $owner, name: $name) "
                 f"{{ defaultBranchRef {{ name target {{ oid }} }} {select} }} }}")
        try:
            gh = trusted("gh")
            done = subprocess.run([gh, "api", "graphql", "-f", f"query={query}", "-F", f"owner={owner}",
                                   "-F", f"name={name}", *var],
                                  capture_output=True, text=True, timeout=SERVER_SECONDS, check=False)
        except (ToolError, OSError, subprocess.TimeoutExpired) as err:
            raise GateError(f"GitHub could not be asked about the PR ({type(err).__name__})") from err
        if done.returncode != 0:
            raise GateError(f"GitHub could not be asked about the PR (gh exited {done.returncode})")
        try:
            found = (json.loads(done.stdout).get("data") or {})["repository"]
            default = found["defaultBranchRef"]
            if number is not None:
                pr = found["pullRequest"]
            else:
                nodes = found["pullRequests"]["nodes"]
                if len(nodes) != 1:
                    raise GateError(f"{len(nodes)} open PRs have the head {branch}, so the review gate cannot "
                                    "tell which is marked ready")
                pr = nodes[0]
            if pr is None:
                raise GateError(f"{repo} has no PR #{number}")
            return Pull(pr["number"], pr["headRefName"], pr["headRefOid"],
                        (pr["headRepository"] or {}).get("nameWithOwner", ""), pr["baseRefName"],
                        pr["title"], pr["body"] or "", default["name"], default["target"]["oid"])
        except (ValueError, KeyError, TypeError, AttributeError) as err:
            raise GateError("GitHub's answer about the PR has an unexpected shape") from err

    def verdict(self, root: Path, repo: str, branch: str, head: str, base: str) -> dict:
        code = roots.code_root()
        argv = [sys.executable, "-I", "-B", "-X", "pycache_prefix=/dev/null/trimtab",
                str(code / "hooks" / "run_module.py"), str(code), "trimtab.reviewround_reader", "verdict",
                "--repo", repo, "--branch", branch, "--head", head, "--base", base]
        try:
            done = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=READER_SECONDS,
                                  check=False)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise GateError(f"the review loop's verdict could not be read ({type(err).__name__})") from err
        if done.returncode != 0:
            last = (done.stderr.strip().splitlines() or [f"exit {done.returncode}"])[-1][:300]
            raise GateError(f"the review loop's verdict could not be read: {last}")
        try:
            body = json.loads(done.stdout)
        except ValueError as err:
            raise GateError("the review loop's verdict is not JSON") from err
        if not isinstance(body, dict):
            raise GateError("the review loop's verdict is not a JSON object")
        return body


def judge(readies: Sequence[Ready], where: Path, session_id: object, environ: Mapping[str, str],
          config: Path, io: IO | None = None, *, in_run: bool = False) -> tuple[str, str]:
    """(why the ready marks are refused, a note to show when one is allowed): each "" when it does not apply.
    `in_run`: a plan-run signal holds for this session, so the escape does not apply."""
    if not readies:
        return "", ""
    if len(readies) > 1:
        return f"a command marks {len(readies)} PRs ready; mark one at a time, each from its own checkout", ""
    r = readies[0]
    if r.kind == GRAPHQL:
        return ("the GraphQL mutation names the PR by an ID the review gate cannot read: mark it ready with "
                "`gh pr ready` from the PR's checkout"), ""
    io = io or IO()
    host, chosen = environ.get("GH_HOST", ""), environ.get("GH_REPO", "")
    if host and host.casefold() != "github.com":
        return f"GH_HOST is {host!r}, so the PR may be one the review gate does not judge. {STOP}", ""
    try:
        root, branch, head, repo = _checkout(where)
    except GateError as err:
        return f"{err}. {STOP}", ""
    target = r.repo or chosen or repo
    try:
        found = instance.load(roots.instance_root(None, environ))
    except (instance.InstanceFileError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
        return f"the instance cannot be read, so whether {target} is exempt is unknown ({err}). {STOP}", ""
    if target.casefold() in {e.casefold() for e in found.review_exempt}:
        return "", ""
    if target.casefold() != repo.casefold():
        return (f"the PR is in {target}, not this checkout's origin, {repo}: mark it ready from a checkout of "
                f"{target} on the PR's branch"), ""
    try:
        pr = io.pull(repo, r.number, r.branch or branch)
    except GateError as err:
        return f"{err}. {STOP}", ""
    if planrows.plan_branch(pr.head) and pr.head_repo.casefold() == repo.casefold():
        return "", ""  # a plan/* PR: E23 and the plan acts govern it
    if pr.head != branch or pr.head_repo.casefold() != repo.casefold():
        return (f"PR #{pr.number} has the head {pr.head_repo}:{pr.head}, not this checkout's branch, {branch}: "
                "mark it ready from a checkout on its branch"), ""
    if pr.base != pr.default:
        return (f"PR #{pr.number} merges into {pr.base}, not {repo}'s default branch, {pr.default}; the review "
                "gate marks ready only a PR into the default branch. For a stacked PR, stop and ask the "
                "operator"), ""
    if pr.head_sha != head:
        return (f"GitHub's head of {branch} is not the local HEAD {head[:12]}: push the branch, then mark it "
                "ready again"), ""
    if root is None:
        return "", ""  # unreachable: a plan/* checkout's PR has a plan/* head
    try:
        v = io.verdict(root, repo, branch, head, pr.default_sha)
    except GateError as err:
        return f"{err}. This is a fault in the review gate, not a missing review. {STOP}", ""
    if v.get("verdict") == "done" and v.get("head") == head:
        return "", ""
    why = (f"the review loop's verdict on {head[:12]} is {v.get('verdict')!r}: "
           f"{v.get('reason') or v.get('code') or 'no reason given'}")
    return _escape(pr, session_id, environ, config, repo, branch, head, why, in_run)


def _escape(pr: Pull, session_id: object, environ: Mapping[str, str], config: Path, repo: str, branch: str,
            head: str, why: str, in_run: bool) -> tuple[str, str]:
    """Decision 2: mark it ready unreviewed, only as the operator's launch override allows, and record it."""
    if in_run or environ.get(PLAN_RUN) == "1":
        return f"{why}. Run the review loop (RVL-1) to `done` on the pushed head, then mark it ready again", ""
    if environ.get(ESCAPE) != "1":
        return (f"{why}. Run the review loop (RVL-1) to `done` on the pushed head, then mark it ready again. "
                f"Otherwise only the operator can let it through unreviewed, by exporting {ESCAPE}=1 before "
                "launching claude"), ""
    if not pr.title.startswith(TITLE_PREFIX):
        return (f"{why}; under {ESCAPE} the PR's title must start with {TITLE_PREFIX!r}: edit it "
                "(`gh pr edit --title`), then mark it ready again"), ""
    if BODY_LINE not in pr.body.splitlines():
        return (f"{why}; under {ESCAPE} the PR's body must hold the line {BODY_LINE!r}: edit it "
                "(`gh pr edit --body`), then mark it ready again"), ""
    if not isinstance(session_id, str) or not session_id:
        return f"{why}; the hook payload carries no session id, so the unreviewed PR cannot be recorded. {STOP}", ""
    try:
        Ledger(config, repo, branch, clock=utc_now).unreviewed(session_id, head)
    except (LedgerError, OSError) as err:
        return f"{why}; the unreviewed PR could not be recorded ({err}). {STOP}", ""
    return "", (f"guard-github: allowed under {ESCAPE}: PR #{pr.number} is marked ready unreviewed ({why}); "
                "recorded. Tell the user the PR is unreviewed.")


def _checkout(where: Path) -> tuple[Path | None, str, str, str]:
    """(root, branch, head, repo), root None on a plan/* branch. A checkout the gate cannot name raises."""
    try:
        top = bash_writes.find_root(str(where))
        if top is None:
            raise GateError("the PR is not marked ready from a git checkout the review gate can read")
        found = bash_writes.Repo(top, bash_writes.Deadline(GIT_SECONDS))
        branch, head = found.branch(), found.head()
        if not branch or head is None:
            raise GateError("the checkout is on no branch, so the review gate cannot name the PR's head")
        repo = found.github_repo()
    except bash_writes.BashWritesError as err:
        raise GateError(f"git could not answer for the review gate ({err})") from err
    except reviewround_repo.RepoError as err:
        raise GateError(f"the checkout's repository is a choice: {err}") from err
    if not repo:
        raise GateError("the checkout has no GitHub origin, so the review gate cannot judge the PR")
    return (None if planrows.plan_branch(branch) else Path(top)), branch, head, repo
