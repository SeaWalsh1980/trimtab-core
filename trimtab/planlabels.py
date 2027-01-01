"""Who set or cleared a plan label, read from the server's issue events (ADR 0080).

plan-run used to have the model read `gh api .../issues/<n>/events` by hand and
decide who added `plan:continue`, and which PR a restart is about. This module
does it as one command, from the server alone, in two modes:

1. **the actor of `plan:continue`** on one PR: the label is on the PR now, its
   most recent `labeled` event is the label's last event, and its actor is the
   agent, approver or admin account the instance names;
2. **a restart**: across every PR whose head is `plan/<plan>/item-*`, open or
   closed, and the PR that added the plan, the most recent `labeled` event for
   `plan:blocked` marks the stopped PR; the restart is valid only if the admin's
   `unlabeled` event for it follows, and the label is absent now. Their events come from one
   read of the repository-wide issue events, newest first, back to the plan's merge, never one
   request per PR.

Every failure is named, not just the first. A read that fails, a list cut off
at its bound, an event that is not the shape this expects, or events that are
not in order raise, so the caller exits 2 and nothing is vouched for. Two
labelled events this cannot order, or a label whose events and presence
disagree, are named problems, never a guess. The logins come from the caller,
which takes them from the instance, never from the PR.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from trimtab import mergeauthority, planauth, planrecord, planscope
from trimtab.capture.sources import GhApi, Run, SourceError
from trimtab.planstops import (
    BLOCKED_LABEL, LABEL_EVENTS, Event, LabelCheckError, blocked_problems, header, label_event, label_events,
    labels_now, last_labeled, read_json, removal_problems,
)

CONTINUE_LABEL = "plan:continue"
ACTOR_LABELS = (CONTINUE_LABEL,)  # the labels whose adder mode 1 judges
NOTHING_TO_RESTART = "nothing to restart"  # opens the one problem of a plan that has no stop at all (for people)
PULLS_LIMIT = 5000  # PRs a restart lists to find the plan's item PRs; past it, an error
EVENTS_PAGE = 100  # rows per page of the repository-wide issue events (REST's largest)
# Pages of the repository-wide events a restart reads, newest first, looking for the plan's merge time: about 5,000
# events since the plan merged. This repository's whole history is 15 pages, so 50 is 3.3 times that: a busier
# repository is reached only while the plan is recent enough. A read stays at most 50 calls (twice, with the
# snapshot). Past it the command exits 2 (ADR 0080).
WINDOW_PAGES_LIMIT = 50


@dataclass(frozen=True)
class Verdict:
    problems: tuple[str, ...]
    pr: int | None = None  # mode 1: the PR checked; mode 2: the stopped PR
    actor: str = ""  # the login that set (mode 1) or cleared (mode 2) the label
    no_stop: bool = False  # mode 2: no `plan:blocked` event anywhere since the plan merged (the one problem says so)


def name_problems(repository: str, pr: int | None = None, plan: str | None = None, label: str | None = None
                  ) -> tuple[str, ...]:
    """Why a name is not one at all. Checked before any REST path is built: no re-run fixes a typo."""
    problems: list[str] = []
    if not planauth.REPOSITORY.fullmatch(repository) or ".." in repository:
        problems.append(f"{repository!r} is not owner/name")
    if pr is not None and (type(pr) is not int or pr < 1):
        problems.append(f"{pr!r} is not a PR number")
    if plan is not None:
        problems += planrecord.name_problems(plan)
    if label is not None and label not in ACTOR_LABELS:
        problems.append(f"{label!r} is not a label whose actor this checks ({', '.join(ACTOR_LABELS)})")
    return tuple(problems)


def check_actor(repository: str, pr: int, label: str, who: mergeauthority.Accounts, run: Run | None = None
                ) -> Verdict:
    """Whether `label` is on PR `pr` of `repository` now and its latest `labeled` event, which must also be the
    label's last event, was by the agent, approver or admin."""
    problems = name_problems(repository, pr=pr, label=label)
    if problems:
        return Verdict(problems)
    api = GhApi(run)
    present = labels_now(api, repository, pr)
    events = label_events(api, repository, pr)
    mine = [e for e in events if e.label.casefold() == label.casefold()]
    problems = []
    if label.casefold() not in present:
        problems.append(f"{label} is not on PR #{pr}")
    labeled = [e for e in mine if e.action == "labeled"]
    if not labeled:
        problems.append(f"PR #{pr} has no labeled event for {label}")
        return Verdict(tuple(problems), pr)
    last = labeled[-1]
    if mine[-1].action != "labeled" and label.casefold() in present:
        problems.append(f"{label} is on PR #{pr}, but its last event is an unlabeled one: the events and the "
                        "label disagree")
    allowed = {a.casefold() for a in (who.agent, who.approver, who.admin) if a}
    if last.actor is None:
        problems.append(f"{label} was added to PR #{pr} by a deleted account, not the agent, approver or admin")
    elif last.actor.casefold() not in allowed:
        problems.append(f"{label} was added to PR #{pr} by {last.actor}, not the agent, approver or admin")
    return Verdict(tuple(problems), pr, last.actor or "")


def check_restart(repo: str, repository: str, plan: str, who: mergeauthority.Accounts, run: Run | None = None
                  ) -> Verdict:
    """Whether the stopped PR of `plan` in `repository`, whose checkout `repo` has fetched its default branch, had
    `plan:blocked` removed by the admin after it was last added, and no longer carries it. On a pass `pr` is the
    stopped PR."""
    problems = name_problems(repository, plan=plan)
    if problems:
        return Verdict(problems)
    if not who.admin:
        raise LabelCheckError("no admin login to compare the removal with")
    api = GhApi(run)
    found = _plan_pr(api, repo, repository, plan, run)
    if not isinstance(found, _PlanPr):
        return Verdict(found)
    return _restart(api, repository, plan, who, found)


@dataclass(frozen=True)
class Stops:
    """Which in-flight work a `plan:blocked` stop forbids resuming (ADR 0081)."""
    problems: tuple[str, ...]  # nothing could be judged: the plan is not a plan, or its adding PR is not one
    prs: Mapping[int, tuple[str, ...]]  # each open PR asked about: why its stop stands; () when it may resume
    branch: tuple[str, ...]  # why a branch with no PR may not resume (asked for on request); () when it may
    stopped: int | None = None  # the PR that held the stop `branch` was judged by; None when there was none


def check_stops(repo: str, repository: str, plan: str, who: mergeauthority.Accounts,
                open_prs: Mapping[int, frozenset[str]], branches: bool, run: Run | None = None) -> Stops:
    """The `plan:blocked` half of the in-flight check. For each open item PR in `open_prs` (number -> the labels it
    carries now, casefolded): whether its newest stop was cleared, by the admin alone, and the label is gone. When
    `branches` is set, the same for a branch that has no PR, which has no events of its own: it is stopped unless the
    plan's newest stop anywhere was cleared or there was none. Every PR's events come from one bounded read of the
    repository-wide issue events, never one request per PR."""
    problems = name_problems(repository, plan=plan)
    problems += tuple(f"{n!r} is not a PR number" for n in open_prs if type(n) is not int or n < 1)
    if problems:
        return Stops(problems, {}, ())
    if not who.admin:
        raise LabelCheckError("no admin login to compare the removal with")
    api = GhApi(run)
    found = _plan_pr(api, repo, repository, plan, run)
    if not isinstance(found, _PlanPr):
        return Stops(found, {}, ())
    prs: dict[int, tuple[str, ...]] = {}
    if open_prs:
        window = _window(api, repository, found.since, frozenset(open_prs), found.number)
        prs = {n: blocked_problems(n, window[n], frozenset(x.casefold() for x in open_prs[n]), who.admin)
               for n in sorted(open_prs)}
    branch: tuple[str, ...] = ()
    stopped = None
    if branches:
        verdict = _restart(api, repository, plan, who, found)
        branch, stopped = () if verdict.no_stop else verdict.problems, verdict.pr
    return Stops((), prs, branch, stopped)


@dataclass(frozen=True)
class _PlanPr:
    number: int  # the PR that added the plan
    since: str  # when it merged: nothing the plan could have labelled is older


def _plan_pr(api: GhApi, repo: str, repository: str, plan: str, run: Run | None) -> _PlanPr | tuple[str, ...]:
    """The PR that added the plan and its merge time, or why `plan` is not a plan whose adding PR can be named."""
    try:
        fetched = planrecord.fetched(repo, repository, run=run)
        problems = planrecord.plan_problems(repo, fetched.tip, plan)
        if problems:
            return problems
        added = planscope.added_by(repo, fetched.tip, f"{planscope.AUTHORISED}/{plan}.md")
    except (planrecord.PlanRecordError, planscope.PlanScopeError, UnicodeDecodeError, ValueError) as err:
        raise LabelCheckError(str(err)) from err
    plan_pr = _adding_pr(api, repository, fetched.default, added)
    if isinstance(plan_pr, str):
        return (plan_pr,)
    return _PlanPr(plan_pr, _merged_at(api, repository, plan_pr))


def _restart(api: GhApi, repository: str, plan: str, who: mergeauthority.Accounts, found: _PlanPr) -> Verdict:
    plan_pr, since = found.number, found.since
    # Read twice and require the same answer: a PR opened or a stop labelled while the first read ran would be
    # missed, and the newest stop would then be an older, cleared one.
    candidates, marked = _snapshot(api, repository, plan, plan_pr, since)
    if _snapshot(api, repository, plan, plan_pr, since) != (candidates, marked):
        raise LabelCheckError(f"the PRs or label events of plan {plan} changed while they were read; run it again")
    stops = {n: i for n, es in marked.items() if (i := last_labeled(es)) is not None}  # PR -> its stop's index
    if not stops:
        return Verdict((f"{NOTHING_TO_RESTART}: none of the PRs {_listed(candidates)} has a {BLOCKED_LABEL} event",),
                       no_stop=True)
    newest = max(marked[n][i].at for n, i in stops.items())
    tied = sorted(n for n, i in stops.items() if marked[n][i].at == newest)
    if len(tied) > 1:
        return Verdict((f"PRs {_listed(tied)} were labelled {BLOCKED_LABEL} in the same second, {newest}; which "
                        "stopped last cannot be read",))
    stopped = tied[0]
    present = labels_now(api, repository, stopped)
    problems, actor = removal_problems(stopped, marked[stopped][stops[stopped]], marked[stopped][stops[stopped] + 1:],
                                       present, who.admin)
    return Verdict(problems, stopped, actor)


def _snapshot(api: GhApi, repository: str, plan: str, plan_pr: int, since: str
              ) -> tuple[list[int], dict[int, list[Event]]]:
    """Every candidate PR, and each one's `plan:blocked` events since the plan merged, as read now."""
    candidates = sorted({plan_pr, *_item_prs(api, repository, plan)})
    return candidates, _window(api, repository, since, frozenset(candidates), plan_pr)


def _listed(numbers) -> str:
    return ", ".join(f"#{n}" for n in numbers)


def _window(api: GhApi, repository: str, since: str, candidates: frozenset[int], plan_pr: int
            ) -> dict[int, list[Event]]:
    """Each candidate PR's `plan:blocked` events, oldest first, taken from the repository-wide issue events (one
    list, newest first) read page by page until an event older than `since` (the plan's merge) is seen, or the list
    ends having shown the plan PR's own `merged` event. Events older than `since` are dropped, and so are other
    PRs' events. Whole-list rules, since this is one list: every row needs an id, a time and an issue number; ids
    must fall and times must not rise from row to row. Past the page cap without reaching `since` is an error, never a shorter window."""
    what = "gh api repository issue events"
    found: dict[int, list[Event]] = {n: [] for n in candidates}
    last_id, last_at = None, None
    merged_seen = False
    for page in range(1, WINDOW_PAGES_LIMIT + 1):
        rows = read_json(api, f"repos/{repository}/issues/events", what, {"per_page": EVENTS_PAGE, "page": page})
        if not isinstance(rows, list):
            raise LabelCheckError(f"{what} returned unexpected JSON")
        reached = False
        for row in rows:
            ident, at, kind = header(row, what)
            issue = row.get("issue")
            number = issue.get("number") if isinstance(issue, dict) else None
            if type(number) is not int or number < 1:
                raise LabelCheckError(f"{what} returned unexpected JSON")
            if last_id is not None and (ident >= last_id or at > last_at):
                raise LabelCheckError(f"{what} are not in the order this reads them in (event {ident}); a new "
                                      "event shifted the pages, run it again")
            last_id, last_at = ident, at
            if kind == "merged" and number == plan_pr and at == since:
                merged_seen = True
            if at < since:
                reached = True
            elif kind in LABEL_EVENTS and number in candidates:
                event = label_event(row, ident, at, kind, what)
                if event.label.casefold() == BLOCKED_LABEL:
                    found[number].insert(0, event)  # newest first in, oldest first out
        if reached:
            return found
        if len(rows) < EVENTS_PAGE:
            # A short page is the end of the list only if the list is whole back to the merge: the plan PR's own
            # `merged` event, which the server stamps with exactly `merged_at`, must have been read. A short page
            # that is not the end, or a list missing its tail, would otherwise pass as a complete window.
            if merged_seen:
                return found
            raise LabelCheckError(f"{what} ended before the plan's merge event (PR #{plan_pr} at {since}); "
                                  "refusing to work from a partial list")
    raise LabelCheckError(f"{what} holds more than {WINDOW_PAGES_LIMIT} pages since the plan merged at {since}; "
                          "refusing to work from a partial list")


def _merged_at(api: GhApi, repository: str, number: int) -> str:
    """When the PR was merged, as the server reports it."""
    row = read_json(api, f"repos/{repository}/pulls/{number}", "gh api pull")
    at = row.get("merged_at") if isinstance(row, dict) else None
    if not (isinstance(row, dict) and row.get("number") == number and isinstance(at, str)
            and mergeauthority.TIME.fullmatch(at)):
        raise LabelCheckError(f"gh api pull returned unexpected JSON, or PR #{number} has no merge time")
    return at


def _item_prs(api: GhApi, repository: str, plan: str) -> list[int]:
    """Every PR, open or closed, whose head is `plan/<plan>/item-*`. Oldest first, so a PR opened while this reads
    lands on a later page and is not skipped."""
    what = "gh api pulls"
    try:
        rows = api.all_pages(f"repos/{repository}/pulls", {"state": "all", "sort": "created", "direction": "asc"},
                             PULLS_LIMIT, what)
    except SourceError as err:
        raise LabelCheckError(str(err)) from err
    prefix = f"plan/{plan}/item-"
    found = []
    for row in rows:
        head = row.get("head") if isinstance(row, dict) else None
        ref = head.get("ref") if isinstance(head, dict) else None
        number = row.get("number") if isinstance(row, dict) else None
        if not isinstance(ref, str) or type(number) is not int or number < 1:
            raise LabelCheckError(f"{what} returned unexpected JSON")
        if ref.startswith(prefix):
            found.append(number)
    return found


def _adding_pr(api: GhApi, repository: str, default: str, sha: str) -> int | str:
    """The one PR merged into the default branch that the plan's adding commit belongs to, or why there is not."""
    try:
        merged = planauth.merged_prs_of(api, repository, default, sha)
    except planauth.PlanAuthError as err:
        raise LabelCheckError(str(err)) from err
    if len(merged) != 1:
        return f"the commit {sha[:12]} that added the plan belongs to {len(merged)} PRs merged into {default}, not one"
    return merged[0]
