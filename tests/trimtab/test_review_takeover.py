"""`trimtab review-round resume`: who may take over a stopped plan run's review loop (ADR 0115).

GitHub, a true external system, is faked. The repository, the ledgers and the guard are real; E13's own conditions are
test_planacts' and the stop's are test_planlabels', so here each is made to pass or fail once."""

import json
import os
import subprocess
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import test_planinflight as tpi
import test_planlabels as tpl
from gh_fake import FakeGh
from instance_fixture import make_instance
from plan_fixture import KEYS
from test_planchecks import AGENT, FakeFacts
from test_review_round_record import FIXED_TIME, GUARD_GITHUB, REPO, Checkout, git
from trimtab import mergeauthority, planledger, planreview, planscope, reviewround
from trimtab.adapters import guard_github, review_takeover
from trimtab.adapters import review_round_record as rrr
from trimtab.enforcement import guardgate, tools
from trimtab.planguard import PlanSupport
from trimtab.reviewround_ledger import Ledger, session_hash

A, B = "session-a", "session-b"
PLAN = "0001-x"
BRANCH = f"plan/{PLAN}/item-01-part1"
BASE = "b" * 40
STOPPED_PR = 8
ADMIN = KEYS["accounts"]["admin"]
CLEARED = [tpl.event(1, "labeled", tpl.BLOCKED, AGENT), tpl.event(2, "unlabeled", tpl.BLOCKED, ADMIN)]


NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
SEEN = 10  # the repository's newest issue event when the check began; `tpl.event` adds 100 to an id


def github(events=CLEARED, labels=(), since=(), before=True):
    """`since`: the repository's issue events after the check began, newest first, as `tpl.event` rows."""
    path = f"repos/{REPO}/issues/{STOPPED_PR}"
    older = [tpl.event(SEEN, "labeled", tpl.BLOCKED, AGENT)] if before else []
    return FakeGh({path: tpl.issue(STOPPED_PR, labels), f"{path}/events": json.dumps(events),
                   f"repos/{REPO}/issues/events": json.dumps([*since, *older])})


class TakeoverCase(Checkout):
    """Session A ran the loop on a pushed plan branch and stopped; session B is a new plan run in the same checkout."""

    def setUp(self):
        super().setUp()
        git(self.repo, "switch", "-qc", BRANCH)
        root = make_instance(self.repo.parent)
        body = json.loads((root / "instance.json").read_text())
        (root / "instance.json").write_text(json.dumps({**body, **KEYS}))
        self.run_env = {**os.environ, "TRIMTAB_PLAN_RUN": "1", "TRIMTAB_INSTANCE": str(root),
                        "CLAUDE_CONFIG_DIR": str(self.config)}
        self.ledger = Ledger(self.config, REPO, BRANCH, clock=lambda: FIXED_TIME)
        self.start_loop()
        self.part = planledger.Ledger(self.config, REPO, PLAN, 1, 1, clock=lambda: FIXED_TIME)
        self.part.start(remote_branch_exists=False)
        self.part.push(BRANCH, BASE, self.head, run_env="1")
        self.gh, self.started, self.scope = github(), [], ()
        scope = planscope.Ref.PLAN
        for patch in (mock.patch.dict(os.environ, self.run_env),
                      mock.patch.object(guardgate, "holds", lambda *a, **kw: True),
                      mock.patch.object(planscope, "check", lambda *a, **kw: planscope.Result(scope, PLAN, self.scope)),
                      mock.patch.object(tools, "gh_runner", lambda auth=None: self.gh),
                      mock.patch.object(tools, "GhAuth", lambda environ=None: None),
                      mock.patch.object(review_takeover, "utc_now", lambda: NOW.isoformat()),
                      mock.patch.object(review_takeover, "_start", self.start)):
            patch.start()
            self.addCleanup(patch.stop)

    def start_loop(self):
        self.ledger.call(A, self.head)

    def start(self, path, *args):
        self.started.append(path)
        return len(self.started) > 1

    def checked(self, session=B, head=None, problems=(), age=60, pr=STOPPED_PR, failed=""):
        """Leave the result the background check would."""
        when = NOW - timedelta(seconds=age)
        review_takeover.save(review_takeover._result_path(self.config, REPO, BRANCH), session_hash(session),
                             head or self.head, review_takeover.Found(pr, SEEN + 100, tuple(problems), failed),
                             when.isoformat(timespec="seconds"))

    def facts(self, **kw):
        event = planreview.Activity(BASE, self.head, AGENT, FIXED_TIME)
        return FakeFacts(**{"branch_head": self.head, "branch_commits": (self.head,), "merge_base": BASE,
                            "activity": (event,), "push_commits": {(BASE, self.head): frozenset({self.head})}, **kw})

    def run_command(self, command="trimtab review-round resume", session=B, facts=None, environ=None):
        support = PlanSupport(self.repo, environ=environ or self.run_env, facts=facts or self.facts(),
                              session_id=session)
        return guard_github.decide({"tool_name": "Bash", "cwd": str(self.repo), "session_id": session,
                                    "tool_input": {"command": command}}, support)

    def takeovers(self):
        return [(e["session"], e["follows"], e["head"], e["rounds"]) for e in self.ledger.session_events()
                if e["type"] == "resume"]

    def refused(self, *says, **kw):
        code, message = self.run_command(**kw)
        self.assertEqual((code, self.takeovers()), (2, []), message)
        for text in says:
            self.assertIn(text, message)


class TakingOver(TakeoverCase):
    def test_a_resumed_run_takes_the_loop_over(self):
        self.ledger.triage(self.head)
        self.checked()

        self.assertEqual(self.run_command(), (0, ""))
        self.assertEqual(self.takeovers(), [(session_hash(B), session_hash(A), self.head, 1)])

    def test_triage_is_refused_before_the_takeover_and_runs_after_it(self):
        triage = {"hook_event_name": "PreToolUse", "tool_name": "Skill", "tool_input": {"skill": "review-triage"},
                  "cwd": str(self.repo), "session_id": B}
        before = rrr.decide(triage, self.config)
        self.checked()
        self.run_command()

        self.assertEqual((before[0], "trimtab review-round resume" in before[1]), (2, True))
        self.assertEqual(rrr.decide(triage, self.config), (0, ""))

    def test_the_first_attempt_starts_the_check_of_the_stop_and_is_refused(self):
        self.refused("in the background", "in about a minute")

    def test_an_attempt_while_the_check_runs_says_so(self):
        self.refused()

        self.refused("already", "in about a minute")

    def test_the_sessions_second_takeover_changes_nothing(self):
        self.checked()
        self.run_command()

        self.assertEqual((self.run_command(), len(self.takeovers())), ((0, ""), 1))

    def test_a_run_that_ended_without_a_stop_is_taken_over(self):
        self.checked(pr=None)

        self.assertEqual(self.run_command(), (0, ""))

    def test_other_events_since_the_check_do_not_refuse_it(self):
        self.gh = github(since=[tpl.event(SEEN + 2, "labeled", "bug", AGENT), tpl.event(SEEN + 1, "closed", "x", AGENT)])

        self.checked()

        self.assertEqual(self.run_command(), (0, ""))

    def test_a_result_is_good_for_ten_minutes(self):
        self.checked(age=600)

        self.assertEqual(self.run_command(), (0, ""))

    def test_the_replaced_session_cannot_take_the_loop_back(self):
        self.checked()
        self.run_command()
        self.checked(session=A)

        code, message = self.run_command(session=A)

        self.assertEqual((code, len(self.takeovers())), (2, 1))
        self.assertIn("start a new session", message)


class BeforeTheLoop(TakeoverCase):
    def start_loop(self):
        self.ledger.commit(self.head, A)

    def test_a_run_stopped_before_its_first_round_is_followed_by_its_commits(self):
        self.checked()

        self.assertEqual(self.run_command(), (0, ""))
        self.assertEqual([t[1] for t in self.takeovers()], [session_hash(A)])

    def test_every_earlier_run_that_left_commits_is_followed_at_once(self):
        self.ledger.commit("c" * 40, "session-c")
        self.checked()

        self.assertEqual(self.run_command(), (0, ""))
        self.assertEqual([t[1] for t in self.takeovers()], [session_hash("session-c"), session_hash(A)])

    def test_looking_before_anyone_owns_the_loop_does_not_make_the_looker_its_owner(self):
        self.assertEqual(self.run_command("trimtab review-round status"), (0, ""))

        self.assertEqual([e["type"] for e in self.ledger.session_events()], ["commit"])

    def test_the_guard_says_which_session_ran_a_pass(self):
        skill = {"tool_name": "Skill", "cwd": str(self.repo), "session_id": B}
        rrr.decide({**skill, "hook_event_name": "PreToolUse", "tool_input": {"skill": "review-triage"}}, self.config)
        rrr.decide({**skill, "hook_event_name": "PostToolUse", "tool_response": {},
                    "tool_input": {"skill": "code-review"}}, self.config)

        self.assertEqual(self.ledger.rounds()[0][1]["session"], session_hash(B))


class Looking(TakeoverCase):
    """On a plan branch, a session that does not own the loop neither joins nor ends it by looking (ADR 0115)."""

    def owner_still_bound(self):
        events = reviewround.session_events(self.ledger.session_events())
        found = reviewround.ownership(events, frozenset({self.head}))
        return (found.owner, found.conflict) == (session_hash(A), False)

    def test_status_passes_and_leaves_the_owner_alone(self):
        self.assertEqual(self.run_command("trimtab review-round status"), (0, ""))
        self.assertTrue(self.owner_still_bound())

    def test_the_other_actions_are_refused_naming_the_takeover(self):
        (self.repo / "findings.md").write_text("x")
        for action in ("verdict", "verdict --run", "comment", "check-fixes", "--decision status verdict",
                       "--unknown status verdict", "--branch $B status",
                       "submit --skill code-review --file findings.md"):
            with self.subTest(action):
                code, message = self.run_command(f"trimtab review-round {action}")

                self.assertEqual((code, "trimtab review-round resume" in message), (2, True), message)
                self.assertTrue(self.owner_still_bound())

    def test_the_owners_calls_are_recorded_as_before(self):
        self.ledger.commit(self.head, A)
        (self.repo / "b.py").write_text("two\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "work")
        before = len(self.ledger.session_events())

        self.assertEqual(self.run_command("trimtab review-round verdict", session=A), (0, ""))
        self.assertEqual(len(self.ledger.session_events()), before + 1)

    def test_after_the_takeover_the_new_owners_calls_are_recorded(self):
        self.checked()
        self.run_command()

        self.assertEqual(self.run_command("trimtab review-round verdict"), (0, ""))
        last = self.ledger.session_events()[-1]
        self.assertEqual((last["type"], last["session"]), ("call", session_hash(B)))

    def test_the_replaced_owner_is_refused_rather_than_ending_the_new_ones_loop(self):
        self.checked()
        self.run_command()

        self.assertEqual(self.run_command("trimtab review-round verdict", session=A)[0], 2)
        found = reviewround.ownership(reviewround.session_events(self.ledger.session_events()), frozenset({self.head}))
        self.assertEqual((found.owner, found.conflict), (session_hash(B), False))


class Refusals(TakeoverCase):
    """Each is refused, and the ledger holds no takeover."""

    def setUp(self):
        super().setUp()
        self.checked()

    def test_without_the_run_flag(self):
        self.refused("TRIMTAB_PLAN_RUN=1", environ={k: v for k, v in self.run_env.items() if k != "TRIMTAB_PLAN_RUN"})

    def test_off_a_plan_part_branch(self):
        git(self.repo, "switch", "-qc", "feat/other")

        self.refused("plan/<plan>/item-NN-partK")

    def test_where_the_enforcement_gate_does_not_hold(self):
        with mock.patch.object(guardgate, "holds", lambda *a, **kw: False):
            self.refused("E21")

    def test_where_another_account_pushed(self):
        stranger = planreview.Activity(BASE, self.head, "someone-else", FIXED_TIME)

        self.refused("E13", facts=self.facts(activity=(stranger,)))

    def test_where_the_diff_leaves_the_plans_scope(self):
        self.scope = ("src/x.py: outside",)

        self.refused("E13")

    def test_where_the_local_head_is_not_the_pushed_one(self):
        self.refused("not the pushed one", facts=self.facts(branch_head="d" * 40))

    def test_where_the_branch_is_not_on_the_remote(self):
        self.refused("not on the remote", facts=self.facts(branch_head=None))

    def test_where_a_read_of_the_branch_fails(self):
        self.refused(facts=self.facts(raises="branch_head"))

    def test_where_a_read_inside_e13_fails_it_says_to_run_it_once_more(self):
        for read in ("activity", "merge_base"):
            with self.subTest(read):
                code, message = self.run_command(facts=self.facts(raises=read))

                self.assertEqual((code, self.takeovers()), (2, []))
                self.assertIn("Run it once more", message)
                self.assertNotIn("another route", message)

    def test_where_the_stop_was_not_cleared_and_the_next_attempt_checks_again(self):
        self.checked(problems=["plan:blocked is still on PR #8"])

        self.refused("plan:blocked is still on PR #8")
        self.refused("in the background")

    def test_where_the_check_could_not_read_a_fact_it_says_to_try_again(self):
        self.checked(failed="SourceError: HTTP 502")

        self.refused("HTTP 502", "in about a minute")
        self.refused("in the background")

    def test_without_a_session_id(self):
        self.refused("no session id", session=None)

    def test_where_the_result_cannot_be_used(self):
        path = review_takeover._result_path(self.config, REPO, BRANCH)
        whole = json.loads(path.read_text())
        for change in ({"v": 2}, {"problems": "none"}, {"pr": "8"}, {"seen": None}, {"failed": 1}):
            with self.subTest(change):
                path.write_text(json.dumps({**whole, **change}))

                self.refused("in the background")

    def test_where_the_instance_names_no_admin(self):
        root = self.run_env["TRIMTAB_INSTANCE"]
        path = os.path.join(root, "instance.json")
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({**body, "accounts": {k: v for k, v in body["accounts"].items() if k != "admin"}}, f)

        self.refused()

    def test_where_the_result_is_for_another_session_head_or_time(self):
        for name, kw in (("session", {"session": A}), ("head", {"head": "d" * 40}), ("old", {"age": 601}),
                         ("future", {"age": -60})):
            with self.subTest(name):
                self.checked(**kw)
                self.refused("in the background")

    def test_where_the_result_cannot_be_read(self):
        review_takeover._result_path(self.config, REPO, BRANCH).write_text("{")

        self.refused("in the background")

    def test_where_the_stop_came_back_since_the_check(self):
        self.gh = github([*CLEARED, tpl.event(3, "labeled", tpl.BLOCKED, AGENT)], labels=(tpl.BLOCKED,))

        self.refused("plan:blocked is still on PR #8")

    def test_where_any_pr_was_stopped_since_the_check_even_if_the_label_is_gone(self):
        put, gone = (tpl.event(SEEN + 1, "labeled", tpl.BLOCKED, ADMIN),
                     tpl.event(SEEN + 2, "unlabeled", tpl.BLOCKED, AGENT))
        for name, pr, since in (("the run had been stopped before", STOPPED_PR, [put]), ("it had not", None, [put]),
                                ("set and removed", None, [gone, put])):
            with self.subTest(name):
                self.checked(pr=pr)
                self.gh = github(since=since)

                self.refused("in the background")

    def test_where_more_happened_since_the_check_than_one_read_shows(self):
        self.gh = github(since=[tpl.event(SEEN + 200 - n, "closed", "x", AGENT, tpl.at(59)) for n in range(100)], before=False)

        self.refused("in the background")

    def test_where_the_events_are_out_of_order_or_shape(self):
        for rows in ([tpl.event(SEEN + 1, "closed", "x", AGENT), tpl.event(SEEN + 2, "closed", "x", AGENT)], [{"id": "x"}]):
            with self.subTest(rows):
                self.gh = github(since=rows)

                self.refused("could not be read")

    def test_where_the_stops_standing_now_cannot_be_listed(self):
        self.checked(pr=None)
        self.gh = FakeGh(returncode=1, stderr="HTTP 502")

        self.refused("could not be read")

    def test_where_someone_else_cleared_the_stop(self):
        self.gh = github([CLEARED[0], tpl.event(2, "unlabeled", tpl.BLOCKED, AGENT)])

        self.refused("not the admin")

    def test_where_the_live_read_fails(self):
        self.gh = FakeGh(returncode=1, stderr="HTTP 502")

        self.refused("could not be read")

    def test_where_two_sessions_already_ran_the_loop(self):
        self.ledger.call("session-c", self.head)

        self.refused("more than one session")

    def test_beside_another_command(self):
        self.refused("only part", command="trimtab review-round resume && git status")

    def test_after_a_directory_change(self):
        self.refused(command=f"cd {self.repo} && trimtab review-round resume")

    def test_for_a_named_branch(self):
        self.refused("leave out --head", command="trimtab review-round resume --branch plan/0001-x/item-02-part1")


class TheBackgroundCheck(tpi.Inflight):
    """What it asks of GitHub and git, in the world `check-inflight`'s own tests use."""

    def setUp(self):
        super().setUp()
        root = make_instance(self.root)
        body = json.loads((root / "instance.json").read_text())
        accounts = {"admin": tpl.ADMIN, "agent": tpl.AGENT, "approver": tpl.APPROVER}
        (root / "instance.json").write_text(json.dumps({**body, "accounts": accounts}))
        self.environ = {**os.environ, "TRIMTAB_INSTANCE": str(root)}
        name = mergeauthority.ADMIN_VARIABLE
        self.answers[f"repos/{tpl.REPOSITORY}/actions/variables/{name}"] = json.dumps({"value": tpl.ADMIN})
        self.variable = f"repos/{tpl.REPOSITORY}/actions/variables/{name}"

    def check(self, branch=tpl.ITEM_REF, head=tpi.HEAD):
        with mock.patch.object(tools, "gh_runner", lambda auth=None: FakeGh(self.answers)), \
                mock.patch.object(tools, "GhAuth", lambda environ=None: None):
            return review_takeover.check(str(self.repo), tpl.REPOSITORY, branch, head, self.environ)

    def cleared(self):
        return [tpl.event(1, "labeled", tpl.BLOCKED, tpl.AGENT), tpl.event(2, "unlabeled", tpl.BLOCKED, tpl.ADMIN)]

    def test_a_cleared_stop_on_the_open_pr_passes_naming_it(self):
        self.open_pr(8, events=self.cleared())

        found = self.check()

        self.assertEqual((found.pr, found.problems, found.failed), (8, (), ""))
        self.assertGreater(found.seen, 0)

    def test_an_admin_the_repository_does_not_name_does_not_pass(self):
        self.open_pr(8, events=self.cleared())
        self.answers[self.variable] = json.dumps({"value": "someone-else"})

        self.assertTrue(self.check().problems)

    def test_a_branch_with_no_pr_passes_naming_the_pr_that_held_the_stop(self):
        self.put(tpl.PLAN_PR, self.cleared())
        self.push()

        self.assertEqual(self.check().pr, tpl.PLAN_PR)
        self.assertEqual(self.check().problems, ())

    def test_a_branch_with_no_pr_and_no_stop_passes_naming_none(self):
        self.push()

        self.assertEqual((self.check().pr, self.check().problems), (None, ()))

    def test_a_stop_still_on_the_pr_does_not_pass(self):
        self.open_pr(8, events=[tpl.event(1, "labeled", tpl.BLOCKED, tpl.AGENT)], labels=(tpl.BLOCKED,))

        self.assertIn("still on PR #8", self.check().problems[0])

    def test_another_head_or_branch_in_flight_does_not_pass(self):
        self.open_pr(8)

        for kw in ({"head": tpi.OTHER_HEAD}, {"branch": tpi.SECOND_REF}):
            with self.subTest(**kw):
                self.assertIn("in flight is resume pr 8", self.check(**kw).problems[0])

    def test_nothing_in_flight_does_not_pass(self):
        self.assertIn("nothing", self.check().problems[0])


class TheBackgroundProcess(Checkout):
    def test_it_leaves_its_outcome_for_the_session_that_started_it(self):
        git(self.repo, "switch", "-qc", BRANCH)
        environ = {**self.env, "TRIMTAB_INSTANCE": str(self.repo / "no-instance-here")}
        path = review_takeover._result_path(self.config, REPO, BRANCH)

        running = review_takeover._start(path, str(self.repo), BRANCH, self.head, session_hash(B), environ)
        again = review_takeover._start(path, str(self.repo), BRANCH, self.head, session_hash(B), environ)
        until = time.monotonic() + 30
        while not path.exists() and time.monotonic() < until:
            time.sleep(0.05)
        found = json.loads(path.read_text())

        self.assertEqual((running, again), (False, True))
        self.assertEqual((found["session"], found["head"], found["pr"]), (session_hash(B), self.head, None))
        self.assertEqual(found["problems"], [])
        self.assertIn("Instance", found["failed"])  # it got as far as the instance

    def test_one_that_cannot_start_says_why_in_its_log(self):
        path = review_takeover._result_path(self.config, REPO, BRANCH)
        git(self.repo, "switch", "-qc", "feat/other")

        review_takeover._start(path, str(self.repo), BRANCH, self.head, session_hash(B), self.env)
        log, until = review_takeover._log_path(path), time.monotonic() + 30
        while not (log.exists() and log.read_text()) and time.monotonic() < until:
            time.sleep(0.05)

        self.assertIn("not on", log.read_text())
        self.assertFalse(path.exists())

    def test_the_real_hook_can_decide_a_takeover(self):
        """The hook runs Python without site-packages, which the in-process tests cannot show."""
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": B, "cwd": str(self.repo),
                   "tool_input": {"command": "trimtab review-round resume"}}
        done = subprocess.run([str(GUARD_GITHUB)], input=json.dumps(payload), capture_output=True, text=True,
                              env=self.env, timeout=60)

        self.assertEqual(done.returncode, 2)
        self.assertIn("only the loop of a plan/<plan>/item-NN-partK branch", done.stderr)


if __name__ == "__main__":
    unittest.main()
