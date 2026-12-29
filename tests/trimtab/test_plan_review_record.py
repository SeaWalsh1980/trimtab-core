"""E11's review recorder and E23's eleventh-round refusal (ADR 0063 §5), through guard-paths' branch.

The adapter is tested on payloads, with a fake of this codebase's own `PlanSupport`; the hook's own
branch is tested by running `hooks/guard-paths.sh` with a Skill payload.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import plan_fixture
from hook_fixture import without_hook_overrides
from test_planchecks import BRANCH, FakeFacts, H1, PLAN, selection
from trimtab import planledger, roots
from trimtab.adapters import plan_review_record as recorder

ALLOW, BLOCK = recorder.ALLOW, recorder.BLOCK
CWD = "/work"


def setUpModule():
    plan_fixture.set_up()


def tearDownModule():
    plan_fixture.tear_down()


class Support:
    def __init__(self, facts, branch=None, head=H1, plan_run=True, unreadable=False):
        self._unreadable = unreadable
        branch = branch or BRANCH
        self.facts, self.cwd, self.plan_run = facts, Path(CWD), plan_run
        self._branch, self._head = branch, head

    def head_branch(self, cwd=None):
        return self._branch

    def branch_unreadable(self, cwd=None):
        return self._unreadable

    def head_sha(self, cwd=None):
        return self._head


def payload(event="PostToolUse", skill="code-review", tool="Skill", cwd=CWD):
    return {"hook_event_name": event, "tool_name": tool, "tool_input": {"skill": skill}, "cwd": cwd}


class Recorder(unittest.TestCase):
    def setUp(self):
        # A part of this test's own: `plan_fixture`'s ledger is one file per process, and tests that
        # share it read each other's rounds (TST-1 forbids order dependence).
        self.branch, self._ledger = plan_fixture.own_part(self)

    def ledger(self):
        return self._ledger

    def support(self, facts, **kw):
        kw.setdefault("branch", self.branch)
        return Support(facts, **kw)

    def test_a_completed_pass_on_a_plan_branch_is_recorded_with_the_checkouts_head(self):
        code, _ = recorder.decide(payload(), self.support(FakeFacts(open_pr=None)))

        self.assertEqual(code, ALLOW)
        self.assertEqual([(e["type"], e["head"], e["pass"], e["before_draft"])
                          for e in self.ledger().events() if e["type"] == "round"][-1:],
                         [("round", H1, "code-review", True)])

    def recorded(self):
        return [e["pass"] for e in self.ledger().events() if e["type"] == "round"]

    def test_a_selected_pass_outside_the_fixed_three_is_recorded_by_its_full_name(self):
        facts = FakeFacts(open_pr=None, triage={H1: selection("agent-skills:documentation-and-adrs", "code-review")})

        for spelt in ("/agent-skills:documentation-and-adrs", "code-review:code-review ultra"):
            self.assertEqual(recorder.decide(payload(skill=spelt), self.support(facts))[0], ALLOW)

        self.assertEqual(self.recorded(), ["agent-skills:documentation-and-adrs", "code-review:code-review"])

    def test_a_skill_triage_does_not_select_is_no_pass(self):
        facts = FakeFacts(open_pr=None, triage={H1: selection("code-review")})

        for spelt in ("ship", "security-review", "mattpocock-skills:code-review"):
            with self.subTest(spelt):
                self.assertEqual(recorder.decide(payload(skill=spelt), self.support(facts)), (ALLOW, ""))

        self.assertEqual(self.recorded(), [])

    def test_a_substitute_for_a_selected_row_is_recorded(self):
        facts = FakeFacts(open_pr=None, triage={H1: selection("a", any_of=("b",))})

        recorder.decide(payload(skill="b"), self.support(facts))

        self.assertEqual(self.recorded(), ["b"])

    def test_a_failed_triage_adds_no_pass_of_its_own(self):
        facts = FakeFacts(open_pr=None, triage={H1: selection("reliability-patterns", failed="an unmapped file")})

        for spelt in ("security-review", "reliability-patterns"):
            recorder.decide(payload(skill=spelt), self.support(facts))

        self.assertEqual(self.recorded(), ["reliability-patterns"])

    def test_a_selection_that_cannot_be_recomputed_blocks(self):
        code, _ = recorder.decide(payload(), self.support(FakeFacts(open_pr=None, raises="triage")))

        self.assertEqual((code, self.recorded()), (BLOCK, []))

    def test_a_skill_the_triage_table_never_names_needs_no_selection(self):
        facts = FakeFacts(open_pr=None, raises="triage", possible=frozenset({"code-review", "reliability-patterns"}))

        self.assertEqual(recorder.decide(payload(skill="plan-item"), self.support(facts)), (ALLOW, ""))
        for named in ("reliability-patterns", "code-review:code-review"):
            with self.subTest(named):
                self.assertEqual(recorder.decide(payload(skill=named), self.support(facts))[0], BLOCK)

    def test_a_round_after_the_pr_opened_is_not_a_pre_draft_round(self):
        code, _ = recorder.decide(payload(skill="security-review"), self.support(FakeFacts()))

        self.assertEqual(code, ALLOW)
        self.assertEqual([e["before_draft"] for e in self.ledger().events()
                          if e["type"] == "round" and e["pass"] == "security-review"][-1:], [False])

    def test_a_pass_whose_own_result_says_it_errored_records_no_round(self):
        before = len(self.ledger().events())

        for answer in ({"is_error": True}, {"isError": True}, {"error": "boom"}):
            with self.subTest(answer=answer):
                load = {**payload(), "tool_response": answer}

                code, _ = recorder.decide(load, self.support(FakeFacts(open_pr=None)))

                self.assertEqual((code, len(self.ledger().events())), (ALLOW, before))

    def test_a_result_that_says_nothing_about_an_error_still_records(self):
        load = {**payload(), "tool_response": {"content": "done"}}

        code, _ = recorder.decide(load, self.support(FakeFacts(open_pr=None)))

        self.assertEqual(code, ALLOW)
        self.assertTrue([e for e in self.ledger().events() if e["type"] == "round"])

    def test_a_pass_on_another_branch_records_nothing(self):
        before = len(self.ledger().events())

        code, _ = recorder.decide(payload(), self.support(FakeFacts(), branch="feat/x"))

        self.assertEqual((code, len(self.ledger().events())), (ALLOW, before))

    def test_a_call_that_is_not_a_review_pass_reads_nothing(self):
        for load in (payload(skill="ship"), payload(tool="Bash"), payload(event="SessionStart")):
            with self.subTest(load=load):
                self.assertEqual(recorder.decide(load, self.support(FakeFacts()))[0], ALLOW)

    def test_a_checkout_the_recorder_cannot_read_blocks(self):
        code, message = recorder.decide(payload(cwd="relative"), self.support(FakeFacts()))

        self.assertEqual(code, BLOCK)
        self.assertIn("checkout", message)

    def test_a_detached_head_has_no_plan_part_to_count_a_round_for(self):
        sup = self.support(FakeFacts(open_pr=None), branch=None, unreadable=False)
        sup._branch = None

        self.assertEqual(recorder.decide(payload(), sup)[0], ALLOW)

    def test_a_branch_a_failing_git_cannot_name_blocks_the_round(self):
        sup = self.support(FakeFacts(open_pr=None), unreadable=True)
        sup._branch = None

        code, message = recorder.decide(payload(), sup)

        self.assertEqual(code, BLOCK)
        self.assertIn("cannot be read", message)

    def test_a_head_that_cannot_be_read_blocks(self):
        code, message = recorder.decide(payload(), self.support(FakeFacts(), head=None))

        self.assertEqual(code, BLOCK)
        self.assertIn("E11", message)

    def test_a_failed_fact_read_blocks_rather_than_recording_a_round(self):
        code, message = recorder.decide(payload(), self.support(FakeFacts(raises="open_pr")))

        self.assertEqual(code, BLOCK)
        self.assertIn("ADR 0063", message)

    def test_a_skill_that_is_no_pass_still_runs_once_ten_rounds_are_used(self):
        for n in range(10):
            self.ledger().round(f"{n}" * 40, "code-review", before_draft=True)

        code, _ = recorder.decide(payload(event="PreToolUse", skill="plan-item"),
                                  self.support(FakeFacts(open_pr=None), head="a" * 40))

        self.assertEqual(code, ALLOW)

    def test_a_moved_local_default_branch_does_not_hide_an_eleventh_round(self):
        for n in range(10):
            self.ledger().round(f"{n}" * 40, "code-review", before_draft=True)
        head = "a" * 40
        facts = FakeFacts(open_pr=None, triage={head: selection("reliability-patterns")},
                          local_triage={head: selection("code-review")})

        code, message = recorder.decide(payload(event="PreToolUse", skill="reliability-patterns"),
                                        self.support(facts, head=head))

        self.assertEqual(code, BLOCK)
        self.assertIn("E23", message)

    def test_an_eleventh_pre_draft_round_refuses_at_its_first_pass(self):
        ledger = self.ledger()
        for n in range(10):
            ledger.round(f"{n}" * 40, "code-review", before_draft=True)

        # A head of its own, so this test does not read a round another test recorded.
        code, message = recorder.decide(payload(event="PreToolUse"),
                                        self.support(FakeFacts(open_pr=None), head="a" * 40))

        self.assertEqual(code, BLOCK)
        self.assertIn("E23", message)


class TheHookBranch(unittest.TestCase):
    """hooks/guard-paths.sh hands a Skill call to the recorder and nothing else."""

    def run_hook(self, load):
        hook = roots.code_root() / "hooks" / "guard-paths.sh"
        return subprocess.run(["bash", str(hook)], input=json.dumps(load), capture_output=True, text=True,
                              env=without_hook_overrides())

    def test_a_skill_call_on_no_plan_branch_passes_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "Skill",
                                  "tool_input": {"skill": "code-review"}, "cwd": tmp})

        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_skill_call_that_is_not_a_review_pass_passes_through(self):
        done = self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "Skill",
                              "tool_input": {"skill": "ship"}, "cwd": "/"})

        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_skill_call_whose_checkout_cannot_be_read_blocks(self):
        done = self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "Skill",
                              "tool_input": {"skill": "code-review"}, "cwd": "nowhere"})

        self.assertEqual(done.returncode, 2)
        self.assertIn("guard-paths", done.stderr)

    def test_an_operators_override_in_the_environment_does_not_lift_the_block(self):
        # The operator's shell exports HOOK_ALLOW_* before claude launches; the suite must not inherit it.
        with mock.patch.dict("os.environ", {"HOOK_ALLOW_PATHS": "1", "HOOK_ALLOW_HARNESS": "1"}):
            done = self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "Skill",
                                  "tool_input": {"skill": "code-review"}, "cwd": "nowhere"})

        self.assertEqual(done.returncode, 2)
        self.assertIn("guard-paths", done.stderr)


if __name__ == "__main__":
    unittest.main()
