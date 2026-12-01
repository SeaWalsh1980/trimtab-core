"""What the policy merger runs right before it merges: one PR, one head, from the server's facts (ADR 0085).

`check-merge-authority` judges a PR at one moment from the event and may pass it on the policy merger's approval
(`mergeauthority.decide`). A pass there is not leave to merge, for the reason `check-approver-route` is not the
job's check (ADR 0057): a check cannot vouch for its own slot, and a PR can change between a pass and the merge. So
the merger runs this first, and merges only on `act`:

- the PR is open, not a draft, not merged, not a plan run's, in this repository, aimed at the default branch, with
  none of the blocking labels and with GitHub's auto-merge off, so the merge is the merger's own and is recorded
  under its identity; the head is the one the write will be pinned to;
- the merge policy at the base (the approvals file, its siblings, CODEOWNERS) lets the merger merge the diff
  (`mergepolicy.assess`), and the file is armed (`mode: enforce`);
- the policy merger approved the head, and neither the admin nor the approver has a request for changes standing;
- the server's facts hold, as for the approver's own writes: the agent opened the PR and alone pushed its branch in
  an unbroken chain, every required check including `merge-authority` has passed from its bound App as a real job,
  nothing is stamped as a commit status under a required name, the ruleset's containment is on, and the head is
  fresh against the default branch's tip, read last among those facts (ADR 0065);
- the merger has merged fewer than `mergepolicy.MERGE_LIMIT` PRs in the last 24 hours, from the server's events,
  read after those facts and just before the PR is read once more to see that nothing moved.

A read that fails is an error (exit 2), never a verdict. Every verdict is one JSON log line (`log_line`), with no
credential in it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from trimtab import mergeauthority as ma
from trimtab import mergepolicy, planscope
from trimtab.capture.sources import GhApi, Run

LABEL = "policy route"


@dataclass(frozen=True)
class PolicyMergeResult:
    verdict: str  # ma.ACT, ma.NOOP or ma.REFUSE: the merger writes only on ACT
    problems: tuple[str, ...]
    rules: tuple[int, ...] = ()  # the allow rules that covered the diff
    count: int | None = None  # the merger's merges in the window; None where it was not read
    armed: bool = False
    would_pass: bool = False  # the policy would let it through but for the file's mode


def pull_problems(pull: ma.Pull, head: str) -> list[str]:
    """Why the merger may not touch this PR, from the PR alone. A label may only refuse (SEC-2.3)."""
    problems = []
    if pull.state != "open":
        problems.append("the PR is closed")
    if pull.draft:
        problems.append("the PR is a draft")
    problems += [f"the PR carries the {name} label" for name in ma.BLOCKING_LABELS if name in pull.labels]
    if pull.pr.head != head:
        problems.append(f"{head[:12]} is not the PR's head, {pull.pr.head[:12]}")
    if planscope.plan_of(pull.pr.head_ref).ref is not planscope.Ref.NOT_PLAN:
        problems.append("the head is under plan/, and the policy merger never merges a plan run's PR")
    if pull.pr.head_repo.casefold() != pull.pr.repository.casefold():
        problems.append(f"the head is in {pull.pr.head_repo!r}, not this repository")
    if not planscope.targets_default(pull.pr.base_ref, pull.pr.default_branch):
        problems.append(f"the PR targets {pull.pr.base_ref!r}, not the default branch")
    if pull.auto_merge:
        problems.append("GitHub's auto-merge is on, so a merge it makes would not be recorded under the merger")
    return problems


def check_policy_merge(repo: str, repository: str, number: int, base: str, head: str, who: ma.Accounts,
                       gates: list[str], now: datetime, run: Run | None = None,
                       workflows: list[str] | None = None) -> PolicyMergeResult:
    """Judge one merge the policy merger is about to make on one head. The PR comes from the server, not an event,
    so this answers for the moment it runs; `head` is what the write will be pinned to, and must be in repo."""
    if not who.policy_merger:
        raise ma.MergeAuthorityError("no policy merger login is configured")
    if not who.agent:
        raise ma.MergeAuthorityError("no agent login is configured")
    if not gates:
        raise ma.MergeAuthorityError("no --gate is named")
    for name, sha in (("base", base), ("head", head)):
        if not ma.SHA.fullmatch(sha):
            raise ma.MergeAuthorityError(f"--{name} must be a 40-hex commit")
    if not ma.REPOSITORY.fullmatch(repository) or ".." in repository:
        raise ma.MergeAuthorityError("--repository must be OWNER/NAME")
    if number < 1:
        raise ma.MergeAuthorityError("--pr must be a positive number")
    api = GhApi(run)
    pull = ma.read_pull(api, repository, number)
    if pull.merged:
        return PolicyMergeResult(ma.NOOP, ())
    early = pull_problems(pull, head)
    if early:
        return PolicyMergeResult(ma.REFUSE, tuple(early))
    try:
        found = planscope.changes(repo, base, head)
        in_tree = bool(planscope.present(repo, base, [ma.CHECKER_MARK]))
        inputs = mergepolicy.read_policy_inputs(repo, base)
        held = mergepolicy.assess(inputs, found, who.policy_merger, who.agent, lambda p: ma.admin_only(p, in_tree))
        problems = [f"merge policy: {p}" for p in held.problems]

        reviews = ma.read_reviews(api, repository, number)
        last = ma.last_reviews(reviews, (who.admin, who.approver, who.policy_merger))
        problems += ma.changes_requested(who, last)
        if not ma.approves(last.get(who.policy_merger.casefold()), head):
            problems.append(f"no approval from {who.policy_merger} on the head commit {head[:12]}")

        facts = ma.read_route_facts(api, pull.pr, number, workflows, own=True, gates=tuple(gates), author=pull.author)
        # Read last among the facts (SEC-2.3 "Fresh"): the tip the server reports now, against the base judged.
        facts = ma.fresh(facts, repo, base, pull.pr, found, tip=ma.read_tip(api, repository, pull.pr.default_branch))
        problems += ma.route_problems(who, pull.pr, last, in_tree, lambda: facts, own=True, label=LABEL)

        count = mergepolicy.read_merge_events(api, repository, who.policy_merger, now)
        problems += mergepolicy.limit_problems(count)
        again = ma.read_pull(api, repository, number)
    except planscope.PlanScopeError as err:
        raise ma.MergeAuthorityError(str(err)) from err
    except mergepolicy.ReadError as err:
        raise ma.MergeAuthorityError(str(err)) from err
    if again.merged:
        return PolicyMergeResult(ma.NOOP, ())
    problems += [f"the PR changed while it was judged: {p}" for p in pull_problems(again, head)]
    # `held.armed` is also what the judgement's own problems say; here it is a second, independent gate.
    verdict = ma.REFUSE if problems or not held.armed else ma.ACT
    return PolicyMergeResult(verdict, tuple(problems), held.rules, count, held.armed, held.would_pass)


def log_line(result: PolicyMergeResult, repository: str, number: int, head: str, run_id: str = "") -> str:
    """One JSON line for a verdict. It names the PR, the head, the rules that matched and the count, and nothing
    that is a credential: the problems are the checker's own sentences."""
    return json.dumps({"event": "policy-merge", "repository": repository, "pr": number, "head": head,
                       "verdict": result.verdict, "armed": result.armed, "would_pass": result.would_pass,
                       "rules": list(result.rules), "count": result.count, "limit": mergepolicy.MERGE_LIMIT,
                       "problems": list(result.problems), "run": run_id}, sort_keys=True)
