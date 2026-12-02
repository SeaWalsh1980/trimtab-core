"""The merge policy in merge-authority and check-policy-merge (ADR 0086): a policy merger's approval, judged against the
policy at the base and the approver route's server facts, and what the merger runs just before it merges.

Where a test names a guard, it fails without that guard (the ADR's mutation trial)."""

import json
import os
import subprocess
import unittest
from dataclasses import replace

import cli_fixture
import test_mergeauthority as tm
import test_mergepolicy as tp
from gh_fake import FakeGh, path_of
from trimtab import mergeauthority, mergepolicy, policymerge
from trimtab.mergeauthority import Accounts, MergeAuthorityError, Pr, PolicyRoute
from trimtab.mergepolicy import Judgement

MERGER = tp.MERGER
WHO = replace(tm.WHO, policy_merger=MERGER)
FEATURE = tm.FEATURE_REF
GOOD = PolicyRoute(Judgement((), True, (1,), True), False)


def unreadable():
    """A policy read that fails, as git failing would: the decision must not make it unless the merger carries the PR."""
    raise MergeAuthorityError("git cannot answer")
EVENTS = tp.EVENTS


def decided(*reviews, policy=lambda: GOOD, head_ref=FEATURE, who=WHO, route=lambda: tm.OPEN_ROUTE, runs=(), **kwargs):
    ordered = [r if r.id else replace(r, id=i) for i, r in enumerate(reviews, start=1)]
    return mergeauthority.decide(tm.pr(head_ref, **kwargs), who, ["docs/guide.md"], False, ordered, list(runs), route,
                                 policy)


class TheDecision(unittest.TestCase):
    def test_the_mergers_approval_passes_a_pr_the_policy_allows(self):
        self.assertEqual(decided(tm.review(MERGER)), mergeauthority.Result(MERGER, ()))

    def test_a_problem_the_policy_names_refuses(self):
        held = PolicyRoute(Judgement(("the PR changes an admin-only path: x",), False, (), True), False)

        result = decided(tm.review(MERGER), policy=lambda: held)

        self.assertEqual(result.problems, ("merge policy: the PR changes an admin-only path: x",))

    def test_a_policy_that_was_not_read_refuses(self):
        result = decided(tm.review(MERGER), policy=lambda: None)

        self.assertEqual(result.problems, ("merge policy: the policy was not read",))

    def test_a_policy_that_cannot_be_read_never_stops_the_admin(self):
        self.assertEqual(decided(tm.review(tm.ADMIN), policy=unreadable).approved_by, tm.ADMIN)

    def test_a_policy_that_cannot_be_read_does_not_turn_no_approval_into_an_error(self):
        result = decided(policy=unreadable)

        self.assertEqual(len(result.problems), 1)

    def test_a_policy_that_cannot_be_read_is_an_error_when_the_merger_carries_the_pr(self):
        with self.assertRaises(MergeAuthorityError):
            decided(tm.review(MERGER), policy=unreadable)

    def test_the_admins_approval_wins_when_both_approved(self):
        self.assertEqual(decided(tm.review(MERGER), tm.review(tm.ADMIN)).approved_by, tm.ADMIN)

    def test_the_mergers_approval_does_not_count_on_a_plan_branch(self):
        result = decided(tm.review(MERGER), head_ref=tm.PLAN_REF, policy=unreadable, runs=tm.PASSED)

        self.assertIn("no approval from", result.problems[0])
        self.assertNotIn(MERGER, result.problems[0])

    def test_a_change_request_from_the_merger_does_not_void_a_plan_runs_approval(self):
        result = decided(tm.review(tm.APPROVER), tm.review(MERGER, "CHANGES_REQUESTED"), head_ref=tm.PLAN_REF,
                         runs=tm.PASSED)

        self.assertEqual(result, mergeauthority.Result(tm.APPROVER, ()))

    def test_the_mergers_approval_does_not_count_with_no_merger_configured(self):
        result = decided(tm.review(MERGER), who=tm.WHO)

        self.assertIn("so only the admin's counts", result.problems[0])

    def test_a_change_request_from_the_merger_voids_the_admins_approval(self):
        result = decided(tm.review(tm.ADMIN), tm.review(MERGER, "CHANGES_REQUESTED"))

        self.assertIn(f"{MERGER} requested changes", result.problems[0])

    def test_an_approval_of_an_earlier_commit_does_not_count(self):
        result = decided(tm.review(MERGER, commit=tm.EARLIER))

        self.assertIn(f"{MERGER} approved an earlier commit", result.problems[0])

    def test_a_fork_head_is_refused(self):
        result = decided(tm.review(MERGER), head_repo=tm.FORK)

        self.assertEqual(len(result.problems), 1)
        self.assertIn("not this repository", result.problems[0])

    def test_a_base_other_than_the_default_branch_is_refused(self):
        result = decided(tm.review(MERGER), base_ref="release")

        self.assertEqual(len(result.problems), 1)
        self.assertIn("not the default branch", result.problems[0])

    def test_a_pr_the_agent_did_not_open_is_refused_under_the_policy_routes_name(self):
        result = decided(tm.review(MERGER), route=lambda: replace(tm.OPEN_ROUTE, author=tm.OTHER_APP))

        self.assertEqual(len(result.problems), 1)
        self.assertTrue(result.problems[0].startswith("policy route closed: the PR was opened by"))

    def test_no_agent_login_closes_the_route(self):
        result = decided(tm.review(MERGER), who=Accounts(tm.ADMIN, tm.APPROVER, "", MERGER))

        self.assertEqual(result.problems, ("no agent login is configured, so the policy route is closed",))

    def test_a_checker_in_the_tree_closes_the_route(self):
        held = PolicyRoute(Judgement((), True, (1,), True), True)

        result = decided(tm.review(MERGER), policy=lambda: held)

        self.assertEqual(result.problems, ("policy route closed: the repository runs its checker from its own tree",))

    def test_facts_that_were_not_read_close_the_route(self):
        result = decided(tm.review(MERGER), route=lambda: None)

        self.assertEqual(result.problems, ("the policy route's facts were not read",))

    def test_a_dismissal_of_the_admins_review_closes_the_route(self):
        result = decided(tm.review(tm.ADMIN, "DISMISSED"), tm.review(MERGER))

        self.assertTrue(any("last review was dismissed" in p for p in result.problems), result.problems)

    def test_a_push_by_another_account_closes_the_route(self):
        pushed = replace(tm.OPEN_ROUTE, activities=(
            tm.Activity(1, "branch_creation", tm.AGENT, tm.NO_COMMIT, tm.EARLIER),
            tm.Activity(2, "push", tm.ADMIN, tm.EARLIER, tm.HEAD)))

        result = decided(tm.review(MERGER), route=lambda: pushed)

        self.assertTrue(any(f"{tm.ADMIN} pushed" in p for p in result.problems), result.problems)


class TheAccounts(unittest.TestCase):
    def test_a_merger_is_kept(self):
        self.assertEqual(mergeauthority.accounts(tm.ADMIN, tm.APPROVER, tm.AGENT, f" {MERGER} ").policy_merger, MERGER)

    def test_no_merger_is_the_empty_login(self):
        self.assertEqual(mergeauthority.accounts(tm.ADMIN, tm.APPROVER, tm.AGENT).policy_merger, "")

    # The shared login is an App's, so only the collision, not the App-name check, can refuse it.
    SHARED = "shared-app[bot]"
    OTHER_CASE = "SHARED-APP[bot]"  # the same login in GitHub's eyes; the suffix stays lower case

    def test_a_merger_that_is_also_the_admin_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            mergeauthority.accounts(self.SHARED, tm.APPROVER, tm.AGENT, self.OTHER_CASE)

    def test_a_merger_that_is_also_the_approver_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            mergeauthority.accounts(tm.ADMIN, self.SHARED, tm.AGENT, self.OTHER_CASE)

    def test_a_merger_that_is_also_the_agent_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            mergeauthority.accounts(tm.ADMIN, tm.APPROVER, self.SHARED, self.OTHER_CASE)

    def test_a_merger_that_is_nobody_else_is_kept_beside_other_apps(self):
        who = mergeauthority.accounts("one[bot]", "two[bot]", "three[bot]", "four[bot]")

        self.assertEqual(who.policy_merger, "four[bot]")

    def test_a_merger_login_without_the_bot_suffix_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            mergeauthority.accounts(tm.ADMIN, tm.APPROVER, tm.AGENT, "some-person")

    def test_a_merger_login_that_is_no_app_name_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            mergeauthority.accounts(tm.ADMIN, tm.APPROVER, tm.AGENT, "not an app!")


class PolicyRepository(tm.GitRepository):
    """A base holding the policy and an exclusion list, and a feature branch of the agent's that edits a doc."""

    def setUp(self):
        super().setUp()
        tm.git(self.repo, "switch", "-q", tm.DEFAULT)
        self.write(mergepolicy.POLICY_PATH, tp.POLICY)
        self.write(tp.TheCodeOwners.PATH, tp.TheCodeOwners.LIST)
        self.base = self.commit("policy")
        tm.git(self.repo, "switch", "-q", "-c", FEATURE)
        self.write("docs/guide.md", "words\n")
        self.head = self.commit("docs")

    def answers(self, reviewer=MERGER, head=None):
        head = head or self.head
        rows = [tm.activity_row(2, "push", tm.EARLIER, head, ref=FEATURE),
                tm.activity_row(1, "branch_creation", tm.NO_COMMIT, tm.EARLIER, ref=FEATURE)]
        return {**tm.route_answers(head), tm.ACTIVITY_PATH: json.dumps(rows),
                tm.REVIEWS_PATH: json.dumps([tm.review_row(1, reviewer, commit=head)])}

    def rebase_on(self, **files):
        """Replace the base with a commit holding `files` (None deletes), and the branch on top of it."""
        tm.git(self.repo, "switch", "-q", tm.DEFAULT)
        for path, text in files.items():
            if text is None:
                tm.git(self.repo, "rm", "-q", "-f", path)
            else:
                self.write(path, text)
        self.base = self.commit("base")
        tm.git(self.repo, "switch", "-q", "-C", FEATURE)
        self.write("docs/guide.md", "words\n")
        self.head = self.commit("docs")


class TheJobChecksTheDiffAgainstThePolicy(PolicyRepository):
    def check(self, who=WHO, answers=None, head_ref=FEATURE, head=None):
        the_pr = Pr(repository=tm.REPOSITORY, head_repo=tm.REPOSITORY, head_ref=head_ref, head=head or self.head,
                    base_ref=tm.DEFAULT, default_branch=tm.DEFAULT)
        return mergeauthority.check(str(self.repo), the_pr, tm.NUMBER, self.base, who,
                                    run=FakeGh(answers or self.answers()), workflows=tm.WORKFLOW_PAIRS)

    def test_a_docs_pr_the_merger_approved_passes(self):
        self.assertEqual(self.check(), mergeauthority.Result(MERGER, ()))

    def test_the_same_pr_fails_when_no_merger_is_configured(self):
        self.assertIn("so only the admin's counts", self.check(who=tm.WHO).problems[0])

    def test_a_broken_policy_at_the_base_never_stops_the_admins_approval(self):
        self.rebase_on(**{mergepolicy.POLICY_PATH: "rules: ["})

        result = self.check(answers=self.answers(reviewer=tm.ADMIN))

        self.assertEqual(result, mergeauthority.Result(tm.ADMIN, ()))

    def test_no_policy_at_the_base_never_stops_the_admins_approval(self):
        self.rebase_on(**{mergepolicy.POLICY_PATH: None})

        result = self.check(answers=self.answers(reviewer=tm.ADMIN))

        self.assertEqual(result, mergeauthority.Result(tm.ADMIN, ()))

    def test_a_path_the_policy_does_not_allow_is_refused(self):
        self.write("src/app.py", "x = 9\n")
        head = self.commit("code")

        result = self.check(answers=self.answers(head=head), head=head)

        self.assertEqual(len(result.problems), 1)
        self.assertIn("no allow rule", result.problems[0])

    def test_a_path_codeowners_owns_is_refused(self):
        self.write("docs/adr/records.md", "an ADR\n")
        head = self.commit("adr")

        result = self.check(answers=self.answers(head=head), head=head)

        self.assertTrue(any("ADR or a plan" in p for p in result.problems), result.problems)

    def test_an_admin_only_path_is_refused(self):
        self.write(".github/workflows/ci.yml", "on: push\n")
        head = self.commit("workflow")

        result = self.check(answers=self.answers(head=head), head=head)

        self.assertTrue(any("admin-only" in p for p in result.problems), result.problems)

    def test_a_base_without_an_approvals_file_is_refused(self):
        self.rebase_on(**{mergepolicy.POLICY_PATH: None})

        result = self.check(answers=self.answers())

        self.assertEqual(result.problems[0], f"merge policy: no {mergepolicy.POLICY_PATH} at the base commit")

    def test_a_policy_not_armed_is_refused(self):
        self.rebase_on(**{mergepolicy.POLICY_PATH: tp.dump(tp.document(mode="observe"))})

        result = self.check(answers=self.answers())

        self.assertEqual(len(result.problems), 1)
        self.assertIn("is not armed", result.problems[0])

    def test_another_approvals_file_at_the_base_is_refused(self):
        self.rebase_on(**{".claude/approvals.yml": tp.POLICY})

        result = self.check(answers=self.answers())

        self.assertIn("another approvals file", result.problems[0])

    def test_the_policy_in_the_prs_own_head_is_never_read(self):
        wider = tp.document(tp.ALLOW, {**tp.ALLOW, "paths": ["src/**"]}, tp.CATCH_ALL)
        self.write(mergepolicy.POLICY_PATH, tp.dump(wider))
        self.write("src/app.py", "x = 9\n")
        head = self.commit("widen")

        result = self.check(answers=self.answers(head=head), head=head)

        self.assertTrue(any("no allow rule" in p for p in result.problems), result.problems)
        self.assertTrue(any("admin-only" in p for p in result.problems), result.problems)

    def test_a_diff_git_cannot_read_is_an_error_when_the_merger_carries_the_pr(self):
        unknown = "d" * 40

        with self.assertRaises(MergeAuthorityError):
            self.check(answers=self.answers(head=unknown), head=unknown)

    def test_a_base_that_cannot_be_read_is_an_error(self):
        self.base = "d" * 40

        with self.assertRaises(MergeAuthorityError):
            self.check()

    def test_a_broken_ruleset_closes_the_route(self):
        answers = self.answers()
        answers[tm.RULES_PATH] = json.dumps(tm.rule_rows(settings=()))

        result = self.check(answers=answers)

        self.assertTrue(any(p.startswith("policy route closed:") for p in result.problems), result.problems)


def pulled(sha, **fields):
    return json.dumps({**tm.pull_row(sha, head_ref=FEATURE), "auto_merge": None, **fields})


class TheMergerChecksBeforeItMerges(PolicyRepository):
    def setUp(self):
        super().setUp()
        self.set_answers()

    def set_answers(self, head=None):
        head = head or self.head
        self.served = {**self.answers(head=head), tm.PULL_PATH: pulled(head), tm.BRANCH_PATH: tm.tip_row(self.base),
                       EVENTS: "[]"}

    def acted(self, who=WHO, gh=None, gates=tm.GATES, head=None, now=tp.NOW, **kwargs):
        gh = gh or FakeGh(self.served)
        self.gh = gh
        return policymerge.check_policy_merge(str(self.repo), tm.REPOSITORY, tm.NUMBER, self.base, head or self.head,
                                              who, gates, now, run=gh, workflows=tm.WORKFLOW_PAIRS, **kwargs)

    def assert_refused(self, says, alone=True, **kwargs):
        result = self.acted(**kwargs)

        self.assertEqual(result.verdict, mergeauthority.REFUSE, result)
        self.assertTrue(any(says in p for p in result.problems), result.problems)
        if alone:
            self.assertEqual(len(result.problems), 1, result.problems)

    def test_every_guard_satisfied_lets_the_merger_go(self):
        result = self.acted()

        self.assertEqual(result, policymerge.PolicyMergeResult(mergeauthority.ACT, (), (1,), 0, True, True))

    def test_a_merged_pr_is_a_noop_before_anything_else_is_read(self):
        self.served[tm.PULL_PATH] = pulled(self.head, merged=True, state="closed")

        result = self.acted()

        self.assertEqual((result.verdict, [path_of(a) for a in self.gh.argvs()]), (mergeauthority.NOOP, [tm.PULL_PATH]))

    def test_a_draft_is_refused_before_anything_else_is_read(self):
        self.served[tm.PULL_PATH] = pulled(self.head, draft=True)

        self.assert_refused("a draft")

        self.assertEqual(len(self.gh.calls), 1)

    def test_a_closed_pr_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, state="closed")

        self.assert_refused("closed")

    def test_a_blocking_label_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, labels=[{"name": "plan:blocked"}])

        self.assert_refused("plan:blocked")

    def test_a_head_other_than_the_one_pinned_is_refused(self):
        self.served[tm.PULL_PATH] = pulled("e" * 40)

        self.assert_refused("is not the PR's head")

    def test_a_plan_runs_pr_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, head={"sha": self.head, "ref": tm.PLAN_REF,
                                                            "repo": {"full_name": tm.REPOSITORY}})

        self.assert_refused("never merges a plan run's PR")

    def test_a_fork_head_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, head={"sha": self.head, "ref": FEATURE,
                                                            "repo": {"full_name": tm.FORK}})

        self.assert_refused("not this repository")

    def test_a_base_other_than_the_default_branch_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, base={"ref": "release", "repo": {"default_branch": tm.DEFAULT}})

        self.assert_refused("not the default branch")

    def test_github_auto_merge_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, auto_merge={"merge_method": "squash"})

        self.assert_refused("auto-merge is on")

    def test_no_approval_from_the_merger_is_refused(self):
        self.served[tm.REVIEWS_PATH] = json.dumps([tm.review_row(1, tm.ADMIN, commit=self.head)])

        self.assert_refused(f"no approval from {MERGER}")

    def test_an_approval_of_an_earlier_commit_is_refused(self):
        self.served[tm.REVIEWS_PATH] = json.dumps([tm.review_row(1, MERGER, commit=tm.EARLIER)])

        self.assert_refused(f"no approval from {MERGER}")

    def test_a_change_request_from_the_admin_is_refused(self):
        self.served[tm.REVIEWS_PATH] = json.dumps([tm.review_row(1, MERGER, commit=self.head),
                                                   tm.review_row(2, tm.ADMIN, "CHANGES_REQUESTED", self.head)])

        self.assert_refused(f"{tm.ADMIN} requested changes")

    def test_a_path_the_policy_does_not_allow_is_refused(self):
        self.write("src/app.py", "x = 9\n")
        head = self.commit("code")
        self.set_answers(head)

        self.assert_refused("merge policy: the PR changes a path no allow rule", head=head)

    def test_a_policy_not_armed_is_refused_and_reports_it_would_have_passed(self):
        self.rebase_on(**{mergepolicy.POLICY_PATH: tp.dump(tp.document(mode="observe"))})
        self.set_answers()

        result = self.acted()

        self.assertEqual((result.verdict, result.armed, result.would_pass), (mergeauthority.REFUSE, False, True))
        self.assertIn("is not armed", result.problems[0])

    def test_auto_merge_is_read_as_required(self):
        body = json.loads(self.served[tm.PULL_PATH])
        del body["auto_merge"]
        self.served[tm.PULL_PATH] = json.dumps(body)

        with self.assertRaises(MergeAuthorityError):
            self.acted()

    def test_an_auto_merge_that_is_neither_null_nor_an_object_is_an_error(self):
        self.served[tm.PULL_PATH] = pulled(self.head, auto_merge="yes")

        with self.assertRaises(MergeAuthorityError):
            self.acted()

    def test_a_required_check_that_has_not_passed_is_refused(self):
        rows = [tm.check_row(i, c, a, "failure" if c == "merge-authority" else "success")
                for i, (c, a) in enumerate(tm.REQUIRED.items(), 1)]
        self.served[f"repos/{tm.REPOSITORY}/commits/{self.head}/check-runs"] = json.dumps({"check_runs": rows})

        self.assert_refused("required check merge-authority's latest run has not passed")

    def test_a_pr_the_agent_did_not_open_is_refused(self):
        self.served[tm.PULL_PATH] = pulled(self.head, user={"login": tm.APPROVER})

        self.assert_refused("policy route closed: the PR was opened by")

    def test_a_default_branch_that_moved_is_refused(self):
        self.served[tm.BRANCH_PATH] = tm.tip_row("e" * 40)

        self.assert_refused("is not the default branch's tip")

    def test_twenty_merges_in_the_window_refuse_the_next(self):
        self.served[EVENTS] = json.dumps([tp.merged(m) for m in range(1, mergepolicy.MERGE_LIMIT + 1)])

        result = self.acted()

        self.assertEqual((result.verdict, result.count), (mergeauthority.REFUSE, 20))
        self.assertIn("the limit is 20", result.problems[0])

    def test_nineteen_merges_leave_room_for_one_more(self):
        self.served[EVENTS] = json.dumps([tp.merged(m) for m in range(1, mergepolicy.MERGE_LIMIT)])

        result = self.acted()

        self.assertEqual((result.verdict, result.count), (mergeauthority.ACT, 19))

    def test_another_accounts_merges_do_not_spend_the_allowance(self):
        self.served[EVENTS] = json.dumps([tp.merged(m, "someone-else") for m in range(1, 40)])

        self.assertEqual(self.acted().count, 0)

    def test_a_merge_count_that_cannot_be_read_is_an_error(self):
        self.served[EVENTS] = json.dumps({"message": "Server Error"})

        with self.assertRaises(MergeAuthorityError):
            self.acted()

    def test_a_pr_that_moves_while_it_is_judged_is_refused(self):
        self.served[tm.PULL_PATH] = [pulled(self.head), pulled("e" * 40)]

        self.assert_refused("changed while it was judged")

    def test_a_pr_merged_while_it_is_judged_is_a_noop(self):
        self.served[tm.PULL_PATH] = [pulled(self.head), pulled(self.head, merged=True, state="closed")]

        self.assertEqual(self.acted().verdict, mergeauthority.NOOP)

    def test_the_tip_is_read_after_the_facts_and_the_count_after_the_tip(self):
        self.acted()

        paths = [path_of(a) for a in self.gh.argvs()]
        self.assertLess(paths.index(tm.RULES_PATH), paths.index(tm.BRANCH_PATH))
        self.assertLess(paths.index(tm.BRANCH_PATH), paths.index(EVENTS))
        self.assertEqual(paths[-1], tm.PULL_PATH)

    def refused_before_any_call(self, **changes):
        arguments = {"repo": str(self.repo), "repository": tm.REPOSITORY, "number": tm.NUMBER, "base": self.base,
                     "head": self.head, **changes}
        gh = FakeGh(self.served)

        with self.assertRaises(MergeAuthorityError):
            policymerge.check_policy_merge(arguments["repo"], arguments["repository"], arguments["number"],
                                           arguments["base"], arguments["head"], WHO, tm.GATES, tp.NOW, run=gh)
        self.assertEqual(gh.calls, [])

    def test_a_base_that_is_not_a_sha_is_an_error_before_any_call(self):
        self.refused_before_any_call(base="zz")

    def test_a_repository_that_is_not_owner_and_name_is_an_error_before_any_call(self):
        self.refused_before_any_call(repository="not-a-repository")

    def test_a_repository_with_a_dot_dot_segment_is_an_error_before_any_call(self):
        self.refused_before_any_call(repository="owner/..")

    def test_a_pr_number_below_one_is_an_error_before_any_call(self):
        self.refused_before_any_call(number=0)

    def test_no_merger_login_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            self.acted(who=tm.WHO)

    def test_no_agent_login_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            self.acted(who=Accounts(tm.ADMIN, tm.APPROVER, "", MERGER))

    def test_no_gate_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            self.acted(gates=[])

    def test_a_head_that_is_not_a_sha_is_an_error_before_any_call(self):
        gh = FakeGh(self.served)

        with self.assertRaises(MergeAuthorityError):
            self.acted(gh=gh, head="HEAD")
        self.assertEqual(gh.calls, [])

    def test_a_clock_with_no_timezone_is_an_error(self):
        with self.assertRaises(MergeAuthorityError):
            self.acted(now=tp.NOW.replace(tzinfo=None))

    def test_the_log_line_names_the_verdict_and_nothing_secret(self):
        result = self.acted()

        line = json.loads(policymerge.log_line(result, tm.REPOSITORY, tm.NUMBER, self.head, "12345"))

        self.assertEqual({k: line[k] for k in ("event", "pr", "head", "verdict", "armed", "rules", "count", "limit",
                                               "run")},
                         {"event": "policy-merge", "pr": tm.NUMBER, "head": self.head, "verdict": "act",
                          "armed": True, "rules": [1], "count": 0, "limit": 20, "run": "12345"})

    def test_a_refusal_is_logged_with_its_reasons(self):
        self.served[tm.PULL_PATH] = pulled(self.head, draft=True)

        line = json.loads(policymerge.log_line(self.acted(), tm.REPOSITORY, tm.NUMBER, self.head))

        self.assertEqual((line["verdict"], line["problems"]), ("refuse", ["the PR is a draft"]))


class TheCommandLine(PolicyRepository):
    def fake_gh(self, answers):
        bin_dir = tm.Path(self.tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        gh = bin_dir / "gh"
        gh.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                      "print(json.loads(os.environ['FAKE_ANSWERS'])[sys.argv[4].split('?')[0]])\n", encoding="utf-8")
        gh.chmod(0o755)
        return {**self.env, "PATH": f"{bin_dir}{os.pathsep}{self.env['PATH']}", "FAKE_ANSWERS": json.dumps(answers)}

    def merge_args(self, *extra):
        return [str(tm.TRIMTAB), "check-policy-merge", "--repo", str(self.repo), "--repository", tm.REPOSITORY,
                "--pr", str(tm.NUMBER), "--head", self.head, "--base", self.base, "--admin", tm.ADMIN, "--approver",
                tm.APPROVER, "--agent", tm.AGENT, "--policy-merger", MERGER, *[a for g in tm.GATES
                                                                            for a in ("--gate", g)],
                *tm.JOB_ARGS, *extra]

    def served(self, **changes):
        return {**self.answers(), tm.PULL_PATH: pulled(self.head), tm.BRANCH_PATH: tm.tip_row(self.base),
                EVENTS: "[]", **changes}

    def test_the_merger_command_prints_verdict_act_and_one_log_line(self):
        done = cli_fixture.run(self.merge_args(), capture_output=True, text=True, env=self.fake_gh(self.served()))

        self.assertEqual((done.returncode, done.stdout.strip()), (0, "verdict=act"), done.stderr)
        self.assertEqual(json.loads(done.stderr.strip().splitlines()[-1])["event"], "policy-merge")

    def test_the_merger_command_exits_1_and_prints_verdict_refuse(self):
        answers = self.served(**{tm.REVIEWS_PATH: json.dumps([])})

        done = cli_fixture.run(self.merge_args(), capture_output=True, text=True, env=self.fake_gh(answers))

        self.assertEqual((done.returncode, done.stdout.strip()), (1, "verdict=refuse"), done.stderr)

    def test_the_merger_command_exits_0_and_prints_verdict_noop_for_a_merged_pr(self):
        answers = self.served(**{tm.PULL_PATH: pulled(self.head, merged=True, state="closed")})

        done = cli_fixture.run(self.merge_args(), capture_output=True, text=True, env=self.fake_gh(answers))

        self.assertEqual((done.returncode, done.stdout.strip()), (0, "verdict=noop"), done.stderr)

    def test_the_merger_command_exits_2_on_a_read_that_fails(self):
        answers = self.served(**{EVENTS: json.dumps({"message": "no"})})

        done = cli_fixture.run(self.merge_args(), capture_output=True, text=True, env=self.fake_gh(answers))

        self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)

    def test_the_merger_command_needs_a_merger_login(self):
        args = [a for a in self.merge_args() if a != MERGER and a != "--policy-merger"]

        done = subprocess.run(args, capture_output=True, text=True, env=self.fake_gh(self.served()))

        self.assertEqual(done.returncode, 2, done.stderr)

    def check_args(self, *extra):
        return [str(tm.TRIMTAB), "check-merge-authority", "--repo", str(self.repo), "--repository", tm.REPOSITORY,
                "--pr", str(tm.NUMBER), "--base", self.base, "--head", self.head, "--head-ref", FEATURE,
                "--head-repo", tm.REPOSITORY, "--base-ref", tm.DEFAULT, "--default-branch", tm.DEFAULT,
                "--admin", tm.ADMIN, "--approver", tm.APPROVER, "--agent", tm.AGENT, *tm.JOB_ARGS, *extra]

    def test_the_job_passes_a_docs_pr_on_the_mergers_approval(self):
        done = subprocess.run(self.check_args("--policy-merger", MERGER), capture_output=True, text=True,
                              env=self.fake_gh(self.answers()))

        self.assertEqual((done.returncode, f"approved by {MERGER}" in done.stdout), (0, True), done.stderr)

    def test_the_job_without_a_merger_login_fails_the_same_pr(self):
        done = subprocess.run(self.check_args(), capture_output=True, text=True, env=self.fake_gh(self.answers()))

        self.assertEqual(done.returncode, 1, done.stderr)

    def test_the_job_exits_2_on_a_merger_login_that_is_no_app_name(self):
        done = subprocess.run(self.check_args("--policy-merger", "not an app!"), capture_output=True, text=True,
                              env=self.fake_gh(self.answers()))

        self.assertEqual(done.returncode, 2, done.stderr)


if __name__ == "__main__":
    unittest.main()
