"""The PR-create review gate (ADR 0105 decisions 1-3, 8 and 9).

guard-github collects each PR creation the command makes (`gh pr create`, a REST `POST .../pulls`, a
GraphQL `createPullRequest`) and hands them here after its own checks pass. Outside `plan/*` (E23 governs
those) and outside the instance's exempt repositories, a `gh pr create` opens only when `trimtab review-round
verdict`, run on the pushed head against the server's default branch, is `done`. An API creation is refused
there, with a pointer to `gh pr create --draft`.

`HOOK_ALLOW_UNREVIEWED_PR=1`, exported by the operator before launch, lets an interactive session open a PR
whose verdict is not `done`, titled and marked as unreviewed, and records that it did. The agent never sets it
(CFG-2): an inline prefix never reaches the hook.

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
BODY_LINE = "**Unreviewed:** opened without the pre-PR review loop (ADR 0105)."
GIT_SECONDS = 1.0
SERVER_SECONDS = 1.5  # one GraphQL read; measured about 0.4 s (ADR 0105 decision 8)
READER_SECONDS = 3.0  # the verdict; measured about 1.7 s. The hook's own deadline is 6 s.
API = "api"  # the kind of a creation by REST or GraphQL


class GateError(Exception):
    """A fact the gate needs could not be read: the creation is refused (SEC-2.5)."""


@dataclass(frozen=True)
class Request:
    """One PR creation, as the command spells it. None: not given. `fill`: the title or body would come from
    somewhere other than the command line (--fill*, --editor, --web, --template)."""

    kind: str = "create"  # create | api
    repo: str | None = None
    head: str | None = None
    base: str | None = None
    title: str | None = None
    body: str | None = None
    fill: bool = False


@dataclass(frozen=True)
class Server:
    default: str  # the default branch's name
    default_sha: str  # its head
    pushed: str | None  # the branch's head on GitHub, None when it is not there


class IO:
    """The gate's reads of GitHub and of the reader. Tests stand a fake in for both (TST-2: GitHub is a true
    external system; the reader is the installed command the gate shells out to)."""

    def server(self, repo: str, branch: str) -> Server:
        owner, name = repo.split("/")
        query = ("query($owner: String!, $name: String!, $ref: String!) { repository(owner: $owner, name: $name) "
                 "{ defaultBranchRef { name target { oid } } ref(qualifiedName: $ref) { target { oid } } } }")
        try:
            gh = trusted("gh")
            done = subprocess.run([gh, "api", "graphql", "-f", f"query={query}", "-F", f"owner={owner}",
                                   "-F", f"name={name}", "-F", f"ref=refs/heads/{branch}"],
                                  capture_output=True, text=True, timeout=SERVER_SECONDS, check=False)
        except (ToolError, OSError, subprocess.TimeoutExpired) as err:
            raise GateError(f"GitHub could not be asked for the branch heads ({type(err).__name__})") from err
        if done.returncode != 0:
            raise GateError(f"GitHub could not be asked for the branch heads (gh exited {done.returncode})")
        try:
            found = json.loads(done.stdout)["data"]["repository"]
            default = found["defaultBranchRef"]
            pushed = (found.get("ref") or {}).get("target") or {}
            return Server(default["name"], default["target"]["oid"], pushed.get("oid"))
        except (ValueError, KeyError, TypeError) as err:
            raise GateError("GitHub's answer about the branch heads has an unexpected shape") from err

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


def judge(requests: Sequence[Request], where: Path, session_id: object, environ: Mapping[str, str],
          config: Path, io: IO | None = None, *, in_run: bool = False) -> tuple[str, str]:
    """(why the creations are refused, a note to show when one is allowed): each "" when it does not apply.
    `in_run`: a plan-run signal holds for this session, so the escape does not apply."""
    if not requests:
        return "", ""
    io = io or IO()
    try:
        root, branch, head, repo = _checkout(where)
    except GateError as err:
        return str(err), ""
    if root is None:
        return "", ""  # a plan/* branch: E23 governs it
    try:
        found = instance.load(roots.instance_root(None, environ))
    except (instance.InstanceFileError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
        return f"the instance cannot be read, so whether {repo} is exempt is unknown ({err})", ""
    # What the PR targets is checked before the exemption, so an exempt checkout cannot open a PR elsewhere.
    host, chosen = environ.get("GH_HOST", ""), environ.get("GH_REPO", "")
    if host and host.casefold() != "github.com":
        return f"GH_HOST is {host!r}, so the PR may open somewhere the review gate does not judge", ""
    if chosen and chosen.casefold() != repo.casefold():
        return f"GH_REPO names {chosen}, not this checkout's origin, {repo}", ""
    for r in requests:
        if r.repo is not None and r.repo.casefold() != repo.casefold():
            return f"`--repo {r.repo}` is not this checkout's origin, {repo}", ""
        if r.head is not None:
            owner, _, name = r.head.rpartition(":")
            if name != branch or (owner and owner.casefold() != repo.split("/")[0].casefold()):
                return f"`--head {r.head}` is not this checkout's branch, {branch}", ""
    if repo.casefold() in {r.casefold() for r in found.review_exempt}:
        return "", ""
    if any(r.kind == API for r in requests):
        return (f"a PR is opened in {repo} with `gh pr create --draft`, where the review gate judges it; a "
                "creation through `gh api` is refused"), ""
    try:
        server = io.server(repo, branch)
    except GateError as err:
        return str(err), ""
    for r in requests:
        if r.base is not None and r.base != server.default:
            return f"`--base {r.base}` is not {repo}'s default branch, {server.default}", ""
    if server.pushed != head:
        return (f"the PR would open on GitHub's head of {branch}, which is not the local HEAD {head[:12]}: push "
                "the branch first"), ""
    try:
        v = io.verdict(root, repo, branch, head, server.default_sha)
    except GateError as err:
        return _escape(requests, session_id, environ, config, repo, branch, head, str(err), in_run)
    if v.get("verdict") == "done" and v.get("head") == head:
        return "", ""
    why = f"the review loop's verdict on {head[:12]} is {v.get('verdict')!r}: {v.get('reason') or v.get('code')}"
    return _escape(requests, session_id, environ, config, repo, branch, head, why, in_run)


def _escape(requests: Sequence[Request], session_id: object, environ: Mapping[str, str], config: Path,
            repo: str, branch: str, head: str, why: str, in_run: bool) -> tuple[str, str]:
    """Decision 2: open it unreviewed, only as the operator's launch override allows, and record that it was."""
    if environ.get(ESCAPE) != "1":
        return (f"{why}. Run the review loop (RVL-1) to `done` on the pushed head. In an interactive session the "
                f"operator may instead export {ESCAPE}=1 before launching claude, to open it marked unreviewed"), ""
    if in_run or environ.get(PLAN_RUN) == "1":
        return f"{why}; {ESCAPE} does not apply in an autonomous plan run", ""
    for r in requests:
        if r.fill:
            return f"{why}; under {ESCAPE} the title and body must be on the command line (no --fill, --editor, " \
                   "--web or --template)", ""
        if r.title is None or not r.title.startswith(TITLE_PREFIX):
            return f"{why}; under {ESCAPE} the literal --title must start with {TITLE_PREFIX!r}", ""
        if r.body is None or BODY_LINE not in r.body.splitlines():
            return f"{why}; under {ESCAPE} the body (--body or a readable --body-file) must hold the line " \
                   f"{BODY_LINE!r}", ""
    if not isinstance(session_id, str) or not session_id:
        return f"{why}; the hook payload carries no session id, so the unreviewed PR cannot be recorded", ""
    try:
        Ledger(config, repo, branch, clock=utc_now).unreviewed(session_id, head)
    except (LedgerError, OSError) as err:
        return f"{why}; the unreviewed PR could not be recorded ({err})", ""
    return "", f"guard-github: allowed under {ESCAPE}: the PR opens marked unreviewed ({why}); recorded."


def _checkout(where: Path) -> tuple[Path | None, str, str, str]:
    """(root, branch, head, repo), or (None, ...) on a plan/* branch. A checkout the gate cannot name raises."""
    try:
        top = bash_writes.find_root(str(where))
        if top is None:
            raise GateError("the PR is not opened from a git checkout the review gate can read")
        found = bash_writes.Repo(top, bash_writes.Deadline(GIT_SECONDS))
        branch, head = found.branch(), found.head()
        if not branch or head is None:
            raise GateError("the checkout is on no branch, so the review gate cannot name the PR's head")
        if planrows.plan_branch(branch):
            return None, branch, head, ""
        repo = found.github_repo()
    except bash_writes.BashWritesError as err:
        raise GateError(f"git could not answer for the review gate ({err})") from err
    except reviewround_repo.RepoError as err:
        raise GateError(f"the checkout's repository is a choice: {err}") from err
    if not repo:
        raise GateError("the checkout has no GitHub origin, so the review gate cannot judge the PR")
    return Path(top), branch, head, repo

