"""The ready review gate in guard-github (ADR 0105 decisions 1-3, 9 and 13).

GitHub and the installed reader are replaced by a fake (TST-2: GitHub is a true external system, and the
reader is the command the gate shells out to); git, the instance file and the ledger are real."""

import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from hook_fixture import without_hook_overrides
from trimtab.adapters import guard_github, review_gate
from trimtab.reviewround_ledger import Ledger, session_hash

REPO = "owner/proj"
BRANCH = "feature/x"
SESSION = "session-under-test"
DEFAULT_SHA = "d" * 40
MARKED_TITLE = review_gate.TITLE_PREFIX + "the change"
MARKED_BODY = f"Summary.\n\n{review_gate.BODY_LINE}\n"
ALLOW, BLOCK = guard_github.ALLOW, guard_github.BLOCK


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class FakeIO:
    """GitHub's PR and the reader's verdict, as the test sets them. The fake reader answers `done` only when
    asked against the default branch's head, as the real one judges a branch against its base."""

    def __init__(self, pull, verdict="done", error=None):
        self.pr, self.answer, self.error = pull, verdict, error

    def pull(self, repo, number, branch):
        if number is not None and number != self.pr.number:
            raise review_gate.GateError(f"{repo} has no PR #{number}")
        if number is None and branch != self.pr.head:
            raise review_gate.GateError(f"0 open PRs have the head {branch}")
        return self.pr

    def verdict(self, root, repo, branch, head, base):
        if self.error:
            raise review_gate.GateError(self.error)
        if self.answer == "done" and base == self.pr.default_sha:
            return {"verdict": "done", "head": head}
        return {"verdict": "fix", "head": head, "code": "fix", "reason": "a high finding to fix"}


class NoIO:
    def pull(self, *a):
        raise AssertionError("the gate asked GitHub")

    def verdict(self, *a):
        raise AssertionError("the gate ran the reader")


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name)
        self.repo = top / "work"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.py").write_text("one\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        git(self.repo, "remote", "add", "origin", f"https://github.com/{REPO}.git")
        git(self.repo, "switch", "-qc", BRANCH)
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "change")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.config = top / "config"
        self.config.mkdir(mode=0o700)
        self.instance = top / "instance"
        (self.instance / "rules").mkdir(parents=True)
        self.write_instance()
        self.env = without_hook_overrides()
        self.env.pop(review_gate.PLAN_RUN, None)
        self.env["TRIMTAB_INSTANCE"] = str(self.instance)
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_instance(self, **extra):
        (self.instance / "instance.json").write_text(json.dumps(
            {"schema_version": 1, "repo": "owner/instance", "base": {"repo": "owner/base", "sha": "0" * 40},
             **extra}))

    def pr(self, **kw):
        fields = {"number": 7, "head": BRANCH, "head_sha": self.head, "head_repo": REPO, "base": "main",
                  "title": "the change", "body": "Summary.", "default": "main", "default_sha": DEFAULT_SHA}
        return review_gate.Pull(**{**fields, **kw})

    def done(self, **kw):
        return FakeIO(self.pr(**kw))

    def not_done(self, **kw):
        return FakeIO(self.pr(**kw), verdict="fix")

    def decide(self, command, io, cwd=None, **env):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.repo),
                   "session_id": SESSION}
        return guard_github.decide(payload, gate_io=io, environ={**self.env, **env})

    def escape(self, io, **env):
        return self.decide("gh pr ready", io, **{review_gate.ESCAPE: "1", **env})

    def unreviewed_events(self):
        events = Ledger(self.config, REPO, BRANCH, clock=lambda: "x").session_events()
        return [(e["session"], e["head"]) for e in events if e["type"] == "unreviewed"]


class DraftsOpenFreely(Gate):
    def test_a_draft_pr_opens_without_a_review(self):
        code, _ = self.decide("gh pr create --draft --title t --body b", NoIO())

        self.assertEqual(code, ALLOW)

    def test_a_draft_opened_through_rest_opens_without_a_review(self):
        command = f"gh api -X POST repos/{REPO}/pulls -f head={BRANCH} -f base=main -f title=t -F draft=true"

        code, _ = self.decide(command, NoIO())

        self.assertEqual(code, ALLOW)

    def test_a_pr_that_is_not_a_draft_is_still_refused(self):
        code, _ = self.decide("gh pr create --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)

    def test_returning_a_pr_to_draft_is_not_judged(self):
        code, _ = self.decide("gh pr ready --undo", NoIO())

        self.assertEqual(code, ALLOW)


class Done(Gate):
    def test_a_pr_whose_pushed_head_the_loop_judged_done_is_marked_ready(self):
        code, _ = self.decide("gh pr ready", self.done())

        self.assertEqual(code, ALLOW)

    def test_a_pr_selected_by_number_is_marked_ready(self):
        code, _ = self.decide("gh pr ready 7", self.done())

        self.assertEqual(code, ALLOW)

    def test_a_verdict_judged_against_another_base_does_not_count(self):
        io = self.done(default_sha="e" * 40)
        io.pr = replace(io.pr, default_sha="e" * 40)
        io.verdict = lambda root, repo, branch, head, base: (
            {"verdict": "done", "head": head} if base == DEFAULT_SHA else {"verdict": "fix", "head": head})

        code, _ = self.decide("gh pr ready", io)

        self.assertEqual(code, BLOCK)

    def test_a_verdict_short_of_done_refuses_and_names_the_review_loop(self):
        code, why = self.decide("gh pr ready", self.not_done())

        self.assertEqual((code, "a high finding to fix" in why, "RVL-1" in why), (BLOCK, True, True))

    def test_a_done_verdict_on_another_head_refuses(self):
        io = self.done()
        io.verdict = lambda root, repo, branch, head, base: {"verdict": "done", "head": "e" * 40}

        code, _ = self.decide("gh pr ready", io)

        self.assertEqual(code, BLOCK)

    def test_a_reader_that_fails_refuses_as_a_gate_fault(self):
        code, why = self.decide("gh pr ready", FakeIO(self.pr(), error="reader crashed"))

        self.assertEqual((code, "fault in the review gate" in why), (BLOCK, True))

    def test_an_unpushed_head_refuses(self):
        code, why = self.decide("gh pr ready", self.done(head_sha="f" * 40))

        self.assertEqual((code, "push the branch" in why), (BLOCK, True))


class WhichPr(Gate):
    def test_a_pr_from_another_branch_refuses(self):
        code, _ = self.decide("gh pr ready 7", self.done(head="other"))

        self.assertEqual(code, BLOCK)

    def test_a_pr_from_another_owners_fork_refuses(self):
        code, _ = self.decide("gh pr ready 7", self.done(head_repo="fork/proj"))

        self.assertEqual(code, BLOCK)

    def test_a_pr_into_a_branch_other_than_the_default_refuses_and_says_to_ask(self):
        code, why = self.decide("gh pr ready", self.done(base="dev"))

        self.assertEqual((code, "ask the operator" in why), (BLOCK, True))

    def test_a_pr_in_another_repository_refuses(self):
        code, _ = self.decide("gh pr ready 7 -R other/proj", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_repository_given_before_the_subcommand_is_read(self):
        code, _ = self.decide("gh pr -R other/proj ready 7", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_repository_given_before_the_group_is_read(self):
        code, _ = self.decide("gh --repo=other/proj pr ready 7", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_pr_url_in_another_repository_refuses(self):
        code, _ = self.decide("gh pr ready https://github.com/other/proj/pull/7", NoIO())

        self.assertEqual(code, BLOCK)

    def test_the_origins_repository_in_another_case_is_accepted(self):
        code, _ = self.decide("gh pr ready 7 -R OWNER/Proj", self.done())

        self.assertEqual(code, ALLOW)

    def test_a_selector_the_shell_builds_refuses(self):
        code, _ = self.decide('gh pr ready "$N"', NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_ready_mark_after_a_cd_refuses(self):
        code, _ = self.decide(f"cd {self.repo} && gh pr ready", NoIO())

        self.assertEqual(code, BLOCK)

    def test_gh_repo_in_the_command_refuses(self):
        code, _ = self.decide("GH_REPO=other/proj gh pr ready 7", NoIO())

        self.assertEqual(code, BLOCK)

    def test_gh_repo_spelled_with_quotes_inside_env_refuses(self):
        code, _ = self.decide('env G""H_REPO=other/proj gh pr ready 7', NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_builtin_that_can_set_a_hidden_variable_refuses_beside_a_ready_mark(self):
        code, _ = self.decide('declare "$N=other/proj"; gh pr ready 7', NoIO())

        self.assertEqual(code, BLOCK)

    def test_gh_repo_in_the_environment_naming_another_repository_refuses(self):
        code, _ = self.decide("gh pr ready 7", NoIO(), GH_REPO="other/proj")

        self.assertEqual(code, BLOCK)

    def test_gh_host_in_the_environment_naming_another_host_refuses(self):
        code, _ = self.decide("gh pr ready 7", NoIO(), GH_HOST="ghe.example.invalid")

        self.assertEqual(code, BLOCK)

    def test_two_ready_marks_in_one_command_refuse(self):
        code, _ = self.decide("gh pr ready 7 && gh pr ready 8", NoIO())

        self.assertEqual(code, BLOCK)


class OneCommand(Gate):
    def test_a_ready_mark_after_another_command_refuses(self):
        code, why = self.decide("touch x && gh pr ready", NoIO())

        self.assertEqual((code, "command of its own" in why), (BLOCK, True))

    def test_a_ready_mark_beside_a_review_round_call_refuses(self):
        code, _ = self.decide("trimtab review-round verdict; gh pr ready", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_rest_edit_whose_method_the_shell_builds_is_judged(self):
        code, _ = self.decide(f'gh api -X "$M" repos/{REPO}/pulls/7 -F draft=false', self.not_done())

        self.assertEqual(code, BLOCK)


class OtherRoutes(Gate):
    def test_an_alias_that_marks_a_pr_ready_is_refused_when_defined(self):
        code, _ = self.decide("gh alias set rd 'pr ready 7'", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_shell_alias_that_marks_a_pr_ready_is_refused_when_defined(self):
        code, _ = self.decide("gh alias set rd '!gh pr ready 7'", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_ready_mark_inside_watch_text_refuses(self):
        code, _ = self.decide("watch 'gh pr ready 7'", NoIO())

        self.assertEqual(code, BLOCK)

    def test_the_graphql_mutation_refuses(self):
        command = ("gh api graphql -f query='mutation { markPullRequestReadyForReview(input: {pullRequestId: "
                   "\"x\"}) { clientMutationId } }'")

        code, _ = self.decide(command, NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_rest_edit_setting_draft_false_is_judged(self):
        command = f"gh api -X PATCH repos/{REPO}/pulls/7 -F draft=false"

        code, _ = self.decide(command, self.not_done())

        self.assertEqual(code, BLOCK)

    def test_a_rest_edit_setting_draft_false_on_a_done_head_passes(self):
        command = f"gh api -X PATCH repos/{REPO}/pulls/7 -F draft=false"

        code, _ = self.decide(command, self.done())

        self.assertEqual(code, ALLOW)

    def test_a_rest_edit_setting_draft_to_anything_but_true_is_judged(self):
        for value in ("0", "null", "-f draft=false", "-f draft=no"):
            flag = value if value.startswith("-") else f"-F draft={value}"
            with self.subTest(value=value):
                code, _ = self.decide(f"gh api -X PATCH repos/{REPO}/pulls/7 {flag}", self.not_done())

                self.assertEqual(code, BLOCK)

    def test_a_rest_edit_setting_draft_true_is_not_judged(self):
        code, _ = self.decide(f"gh api -X PATCH repos/{REPO}/pulls/7 -F draft=true", NoIO())

        self.assertEqual(code, ALLOW)

    def test_a_rest_edit_whose_draft_the_shell_builds_refuses(self):
        command = f'gh api -X PATCH repos/{REPO}/pulls/7 -F draft="$D"'

        code, _ = self.decide(command, NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_rest_edit_of_the_title_is_not_judged(self):
        command = f"gh api -X PATCH repos/{REPO}/pulls/7 -f title=t"

        code, _ = self.decide(command, NoIO())

        self.assertEqual(code, ALLOW)


class Exempt(Gate):
    def test_an_exempt_repository_is_marked_ready_without_asking_github(self):
        self.write_instance(review_loop={"exempt": [REPO]})

        code, _ = self.decide("gh pr ready 7", NoIO())

        self.assertEqual(code, ALLOW)

    def test_an_exempt_checkout_cannot_mark_ready_a_pr_in_another_repository(self):
        self.write_instance(review_loop={"exempt": [REPO]})

        code, _ = self.decide("gh pr ready 7 -R other/proj", NoIO())

        self.assertEqual(code, BLOCK)

    def test_an_instance_that_cannot_be_read_refuses(self):
        (self.instance / "instance.json").write_text("{")

        code, _ = self.decide("gh pr ready", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_checkout_with_no_github_origin_refuses(self):
        git(self.repo, "remote", "set-url", "origin", "https://example.invalid/owner/proj.git")

        code, _ = self.decide("gh pr ready", NoIO())

        self.assertEqual(code, BLOCK)


class PlanPr(Gate):
    """In a plan run the plan acts judge a plan/* PR's ready mark; outside one the gate judges it as any other."""

    PLAN = "plan/0001-x/item-01-part1"

    def test_a_plan_prs_ready_mark_in_a_plan_run_is_left_to_the_plan_acts(self):
        git(self.repo, "switch", "-qc", self.PLAN)
        io = FakeIO(self.pr(head=self.PLAN), verdict="fix")

        refused, _ = review_gate.judge([review_gate.Ready()], self.repo, SESSION, self.env, self.config, io,
                                       in_run=True)

        self.assertEqual(refused, "")

    def test_a_plan_prs_ready_mark_outside_a_run_needs_a_done_verdict(self):
        git(self.repo, "switch", "-qc", self.PLAN)
        io = FakeIO(self.pr(head=self.PLAN), verdict="fix")

        refused, _ = review_gate.judge([review_gate.Ready()], self.repo, SESSION, self.env, self.config, io)

        self.assertIn("verdict", refused)

    def test_a_non_plan_pr_from_a_plan_checkout_refuses(self):
        git(self.repo, "switch", "-qc", "plan/0001-x/item-01-part1")

        refused, _ = review_gate.judge([review_gate.Ready(number=7)], self.repo, SESSION, self.env,
                                       self.config, self.done())

        self.assertIn("not this checkout's branch", refused)


class Escape(Gate):
    def test_the_escape_marks_a_marked_pr_ready_and_records_it(self):
        code, note = self.escape(self.not_done(title=MARKED_TITLE, body=MARKED_BODY))

        self.assertEqual((code, review_gate.ESCAPE in note, self.unreviewed_events()),
                         (ALLOW, True, [(session_hash(SESSION), self.head)]))

    def test_the_escape_covers_a_reader_that_failed(self):
        code, _ = self.escape(FakeIO(self.pr(title=MARKED_TITLE, body=MARKED_BODY), error="reader crashed"))

        self.assertEqual(code, BLOCK)  # a gate fault is reported, never escaped

    def test_a_title_without_the_marker_refuses(self):
        code, why = self.escape(self.not_done(body=MARKED_BODY))

        self.assertEqual((code, "gh pr edit --title" in why, self.unreviewed_events()), (BLOCK, True, []))

    def test_a_body_without_the_line_refuses(self):
        code, why = self.escape(self.not_done(title=MARKED_TITLE))

        self.assertEqual((code, "gh pr edit --body" in why, self.unreviewed_events()), (BLOCK, True, []))

    def test_the_escape_does_not_apply_in_a_plan_run(self):
        code, why = self.escape(self.not_done(title=MARKED_TITLE, body=MARKED_BODY),
                                **{review_gate.PLAN_RUN: "1"})

        self.assertEqual((code, review_gate.ESCAPE in why, self.unreviewed_events()), (BLOCK, False, []))

    def test_an_escape_set_to_anything_but_1_does_not_apply(self):
        code, _ = self.escape(self.not_done(title=MARKED_TITLE, body=MARKED_BODY),
                              **{review_gate.ESCAPE: "true"})

        self.assertEqual(code, BLOCK)

    def test_the_escape_does_not_mark_ready_an_unpushed_head(self):
        code, _ = self.escape(self.not_done(title=MARKED_TITLE, body=MARKED_BODY, head_sha="f" * 40))

        self.assertEqual(code, BLOCK)

    def test_a_payload_without_a_session_id_refuses_and_records_nothing(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "gh pr ready"}, "cwd": str(self.repo)}

        code, _ = guard_github.decide(payload, gate_io=self.not_done(title=MARKED_TITLE, body=MARKED_BODY),
                                      environ={**self.env, review_gate.ESCAPE: "1"})

        self.assertEqual((code, self.unreviewed_events()), (BLOCK, []))

    def test_a_ledger_that_cannot_be_written_refuses(self):
        (self.config / "guard-state").write_text("not a directory")

        code, _ = self.escape(self.not_done(title=MARKED_TITLE, body=MARKED_BODY))

        self.assertEqual(code, BLOCK)


class GitHubReadFailures(unittest.TestCase):
    """The gate's own GitHub read: every answer it cannot use refuses (SEC-2.5). gh is a true external system,
    so its process is replaced (TST-2)."""

    def pull(self, returncode=0, stdout="", raises=None):
        done = mock.Mock(returncode=returncode, stdout=stdout)
        run = mock.patch("trimtab.adapters.review_gate.subprocess.run", side_effect=raises, return_value=done)
        with mock.patch("trimtab.adapters.review_gate.trusted", return_value="/usr/bin/gh"), run:
            return review_gate.IO().pull(REPO, 7, BRANCH)

    def test_a_timeout_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.pull(raises=subprocess.TimeoutExpired("gh", 1.5))

    def test_a_failed_gh_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.pull(returncode=1)

    def test_an_answer_that_is_not_json_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.pull(stdout="not json")

    def test_an_answer_with_no_data_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.pull(stdout=json.dumps({"data": None, "errors": [{"message": "x"}]}))

    def test_a_missing_pr_refuses(self):
        answer = {"data": {"repository": {"defaultBranchRef": {"name": "main", "target": {"oid": DEFAULT_SHA}},
                                          "pullRequest": None}}}
        with self.assertRaises(review_gate.GateError):
            self.pull(stdout=json.dumps(answer))

    def test_a_readable_answer_names_the_pr(self):
        pr = {"number": 7, "headRefName": BRANCH, "headRefOid": "a" * 40,
              "headRepository": {"nameWithOwner": REPO}, "baseRefName": "main", "title": "t", "body": None}
        answer = {"data": {"repository": {"defaultBranchRef": {"name": "main", "target": {"oid": DEFAULT_SHA}},
                                          "pullRequest": pr}}}

        found = self.pull(stdout=json.dumps(answer))

        self.assertEqual((found.head, found.head_sha, found.default_sha, found.body), (BRANCH, "a" * 40,
                                                                                         DEFAULT_SHA, ""))


class ReaderFailures(unittest.TestCase):
    """The gate's run of the reader: every answer it cannot use refuses."""

    def verdict(self, returncode=0, stdout="", raises=None):
        done = mock.Mock(returncode=returncode, stdout=stdout, stderr="boom")
        with mock.patch("trimtab.adapters.review_gate.subprocess.run", side_effect=raises, return_value=done):
            return review_gate.IO().verdict(Path("/nonexistent"), REPO, BRANCH, "a" * 40, DEFAULT_SHA)

    def test_a_timeout_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.verdict(raises=subprocess.TimeoutExpired("python3", 3.0))

    def test_a_failed_reader_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.verdict(returncode=2)

    def test_output_that_is_not_json_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.verdict(stdout="done")

    def test_json_that_is_not_an_object_refuses(self):
        with self.assertRaises(review_gate.GateError):
            self.verdict(stdout="[]")


class Reader(Gate):
    """The real subprocess the gate runs: the installed reader, isolated (-I), with fixed arguments."""

    def test_the_reader_subprocess_returns_the_verdict_for_the_head(self):
        os.environ["TRIMTAB_INSTANCE"] = str(self.instance)
        self.addCleanup(os.environ.pop, "TRIMTAB_INSTANCE", None)
        base = git(self.repo, "rev-parse", "main")

        v = review_gate.IO().verdict(self.repo, REPO, BRANCH, self.head, base)

        self.assertEqual((v["head"], v["verdict"]), (self.head, "stop"))  # no session call recorded yet


if __name__ == "__main__":
    unittest.main()
