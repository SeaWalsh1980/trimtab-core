"""The review loop's recorders, end to end through the real hooks (ADR 0104 decisions 5-6, ADR 0105)."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hook_fixture import without_hook_overrides
from trimtab import reviewround
from trimtab.adapters import guard_github
from trimtab.adapters import review_round_record as rrr
from trimtab.enforcement import guardgate
from trimtab.reviewround_ledger import Ledger, session_hash

ROOT = Path(__file__).resolve().parents[2]
GUARD_GITHUB = ROOT / "hooks" / "guard-github.sh"
GUARD_PATHS = ROOT / "hooks" / "guard-paths.sh"
SESSION = "session-under-test"
REPO, BRANCH = "owner/proj", "feat/x"
FIXED_TIME = "2026-12-20T10:00:00+00:00"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def block(*rows):
    return "\n".join((reviewround.OPEN, *reviewround.HEADER, *rows, reviewround.CLOSE)) + "\n"


ROW = "| high | a.py | 1 | naming | ENG-1 | pre-existing | The name says little. | Name it for what it holds. |"


class Checkout(unittest.TestCase):
    """A checkout with one GitHub origin on a feature branch, and a private config directory."""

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
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.config = top / "config"
        self.config.mkdir(mode=0o700)
        self.env = without_hook_overrides()
        self.env["CLAUDE_CONFIG_DIR"] = str(self.config)
        self.ledger = Ledger(self.config, REPO, BRANCH, clock=lambda: FIXED_TIME)


class CallRecorder(Checkout):
    """guard-github records each `trimtab review-round` call with the session and the head."""

    def hook(self, command, cwd=None, session=SESSION):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                   "cwd": str(cwd or self.repo), "tool_use_id": "toolu_0001"}
        if session is not None:
            payload["session_id"] = session
        return subprocess.run([str(GUARD_GITHUB)], input=json.dumps(payload), capture_output=True, text=True,
                              env=self.env, timeout=60)

    def calls(self):
        return [(e["session"], e["head"]) for e in self.ledger.session_events() if e["type"] == "call"]

    def test_a_review_round_call_is_recorded_for_the_session_on_the_head(self):
        done = self.hook("trimtab review-round verdict --repo owner/proj")

        self.assertEqual((done.returncode, self.calls()), (0, [(session_hash(SESSION), self.head)]))

    def test_a_call_by_path_with_options_first_is_recorded(self):
        done = self.hook("~/.claude/bin/trimtab --quiet review-round verdict")

        self.assertEqual((done.returncode, len(self.calls())), (0, 1))

    def test_a_repeated_call_on_the_same_head_is_recorded_once(self):
        self.hook("trimtab review-round verdict")
        self.hook("trimtab review-round verdict")

        self.assertEqual(len(self.calls()), 1)

    def test_another_trimtab_command_records_nothing(self):
        done = self.hook("trimtab review-triage --base main --head HEAD")

        self.assertEqual((done.returncode, self.calls()), (0, []))

    def test_a_command_that_only_mentions_review_round_records_nothing(self):
        done = self.hook("echo 'see trimtab review-round in the ADR'")

        self.assertEqual((done.returncode, self.calls()), (0, []))

    def test_a_call_after_a_directory_change_records_nothing(self):
        done = self.hook("cd /tmp && trimtab review-round verdict")

        self.assertEqual((done.returncode, self.calls()), (0, []))

    def test_a_checkout_with_no_github_remote_records_nothing(self):
        git(self.repo, "remote", "set-url", "origin", "/srv/git/proj")

        done = self.hook("trimtab review-round verdict")

        self.assertEqual((done.returncode, (self.config / "guard-state").exists()), (0, False))

    def test_a_call_without_a_session_id_is_refused(self):
        done = self.hook("trimtab review-round verdict", session=None)

        self.assertEqual((done.returncode, "could not be recorded" in done.stderr), (2, True))

    def test_a_ledger_that_cannot_be_written_refuses_the_call(self):
        (self.config / "guard-state").mkdir(mode=0o700)
        (self.config / "guard-state" / "review-rounds").write_text("not a directory\n")

        done = self.hook("trimtab review-round verdict")

        self.assertEqual((done.returncode, "could not be recorded" in done.stderr), (2, True))

    def submit(self, body, skill="code-review", name="findings.md"):
        (self.repo / name).write_text(body)
        return self.hook(f"trimtab review-round submit --skill {skill} --file {name}")

    def submitted(self):
        rounds = self.ledger.rounds()
        return {e["skill"]: e["items"] for e in rounds[-1] if e["type"] == "findings"} if rounds else {}

    def test_a_submission_records_the_passs_findings_keyed_at_the_head(self):
        self.ledger.triage(self.head)

        done = self.submit(block(ROW))

        items = self.submitted()["code-review"]
        self.assertEqual((done.returncode, [(i["path"], i["line"], i["severity"]) for i in items]),
                         (0, [("a.py", 1, "high")]))

    def test_a_submission_records_where_each_finding_came_from(self):
        self.ledger.triage(self.head)

        self.submit(block(ROW))

        self.assertEqual([f["origin"] for f in self.submitted()["code-review"]], ["pre-existing"])

    def test_an_empty_submission_records_a_pass_that_found_nothing(self):
        self.ledger.triage(self.head)

        done = self.submit(block())

        self.assertEqual((done.returncode, self.submitted()), (0, {"code-review": []}))

    def test_the_same_submission_twice_is_recorded_once(self):
        self.ledger.triage(self.head)
        self.submit(block(ROW))

        again = self.submit(block(ROW))

        self.assertEqual((again.returncode, len(self.submitted()["code-review"])), (0, 1))

    def test_a_different_second_submission_for_the_pass_is_refused(self):
        self.ledger.triage(self.head)
        self.submit(block(ROW))

        other = self.submit(block())

        self.assertEqual((other.returncode, "already submitted" in other.stderr), (2, True))

    def test_a_submission_with_no_round_open_is_refused(self):
        done = self.submit(block(ROW))

        self.assertEqual((done.returncode, "no round is open" in done.stderr), (2, True))

    def test_a_finding_on_a_line_the_head_does_not_have_is_refused(self):
        self.ledger.triage(self.head)

        done = self.submit(block(ROW.replace("| 1 |", "| 9 |")))

        self.assertEqual((done.returncode, self.submitted()), (2, {}))

    def test_a_submission_that_is_not_one_block_is_refused(self):
        self.ledger.triage(self.head)

        done = self.submit("no block here\n")

        self.assertEqual((done.returncode, self.submitted()), (2, {}))

    def test_a_finding_citing_a_projects_multi_part_rule_is_recorded(self):
        self.ledger.triage(self.head)

        done = self.submit(block(ROW.replace("ENG-1", "CT-LOGGING-AND-PII-3")))

        self.assertEqual((done.returncode, [i["rule"] for i in self.submitted()["code-review"]]),
                         (0, ["CT-LOGGING-AND-PII-3"]), done.stderr)

    def test_a_malformed_submission_says_no_findings_were_recorded_and_may_be_corrected(self):
        self.ledger.triage(self.head)

        bad = self.submit(block(ROW.replace("ENG-1", "eng-1")))
        fixed = self.submit(block(ROW))

        self.assertEqual((bad.returncode, fixed.returncode, len(self.submitted()["code-review"])), (2, 0, 1))
        for part in ("code-review", "row 1", "rule 'eng-1'", "No findings were recorded", "submit it again",
                     "named again, stop"):
            self.assertIn(part, bad.stderr)
        self.assertNotIn("if it fails again, stop", bad.stderr)

    def test_a_malformed_file_after_a_recorded_one_is_not_offered_a_correction(self):
        self.ledger.triage(self.head)
        self.submit(block(ROW))

        bad = self.submit(block(ROW.replace("ENG-1", "eng-1")))
        other = self.submit(block())

        self.assertEqual((bad.returncode, other.returncode, len(self.submitted()["code-review"])), (2, 2, 1))
        for refused in (bad, other):
            for part in ("already submitted", "stop and report"):
                self.assertIn(part, refused.stderr)
            for part in ("submit it again", "Run it again"):
                self.assertNotIn(part, refused.stderr)

    def test_what_a_pass_says_is_not_the_sessions_to_correct(self):
        self.ledger.triage(self.head)
        cases = {"a line the head lacks": (ROW.replace("| 1 |", "| 9 |"),),
                 "two severities": (ROW, ROW.replace("| high |", "| low |")),
                 "two origins": (ROW, ROW.replace("pre-existing", "introduced")),
                 "a severity of its own": (ROW.replace("| high |", "| blocker |"),),
                 "too many rows": (ROW,) * (reviewround.MAX_ROWS + 1)}
        for name, rows in cases.items():
            with self.subTest(name):
                done = self.submit(block(*rows))

                self.assertEqual((done.returncode, self.submitted()), (2, {}))
                for part in ("No findings were recorded", "stop and report"):
                    self.assertIn(part, done.stderr)
                for part in ("submit it again", "Run it again"):
                    self.assertNotIn(part, done.stderr)

    def test_another_passs_submission_leaves_a_malformed_file_open_to_correction(self):
        self.ledger.triage(self.head)
        self.submit(block(ROW))

        bad = self.submit(block(ROW.replace("ENG-1", "eng-1")), skill="trimtab-review")
        fixed = self.submit(block(ROW), skill="trimtab-review")

        self.assertEqual((bad.returncode, "submit it again" in bad.stderr, fixed.returncode), (2, True, 0))

    def test_a_submission_on_an_earlier_head_does_not_stand_on_this_one(self):
        self.ledger.triage(self.head)
        self.submit(block(ROW))
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "fix")

        bad = self.submit(block(ROW.replace("ENG-1", "eng-1")))

        self.assertEqual((bad.returncode, "already submitted" in bad.stderr, "submit it again" in bad.stderr),
                         (2, False, True))

    def test_two_different_files_for_one_pass_in_a_command_record_neither(self):
        self.ledger.triage(self.head)
        (self.repo / "one.md").write_text(block(ROW))
        (self.repo / "two.md").write_text(block())
        submit = "trimtab review-round submit --skill code-review --file"

        done = self.hook(f"bash -c '{submit} one.md; {submit} two.md'")

        self.assertEqual((done.returncode, self.submitted()), (2, {}))
        for part in ("two different", "No findings were recorded", "stop and report"):
            self.assertIn(part, done.stderr)

    def test_a_pass_name_the_ledger_cannot_hold_leaves_the_commands_other_file_unrecorded(self):
        self.ledger.triage(self.head)
        (self.repo / "good.md").write_text(block(ROW))
        submit = "trimtab review-round submit --file good.md --skill"

        done = self.hook(f"bash -c '{submit} code-review; {submit} no/such'")

        self.assertEqual((done.returncode, self.submitted()), (2, {}))

    def test_a_malformed_file_with_no_round_open_is_refused_by_what_is_wrong_with_it(self):
        done = self.submit(block(ROW.replace("ENG-1", "eng-1")))

        self.assertEqual((done.returncode, "rule 'eng-1'" in done.stderr, self.ledger.rounds()), (2, True, []))

    def test_one_malformed_file_among_several_records_none_of_them(self):
        self.ledger.triage(self.head)
        (self.repo / "good.md").write_text(block(ROW))
        (self.repo / "bad.md").write_text(block(ROW.replace("ENG-1", "eng-1")))
        submit = "trimtab review-round submit --skill"

        done = self.hook(f"bash -c '{submit} code-review --file good.md; {submit} trimtab-review --file bad.md'")

        self.assertEqual((done.returncode, self.submitted()), (2, {}))
        self.assertIn("trimtab-review", done.stderr)

    def test_a_submission_after_another_part_of_the_command_is_refused(self):
        self.ledger.triage(self.head)
        (self.repo / "findings.md").write_text(block(ROW))

        done = self.hook("touch other.md && trimtab review-round submit --skill code-review --file findings.md")

        self.assertEqual((done.returncode, "only part" in done.stderr, self.submitted()), (2, True, {}))

    def test_a_submission_with_its_options_before_the_action_is_recorded(self):
        self.ledger.triage(self.head)
        (self.repo / "findings.md").write_text(block(ROW))

        done = self.hook("trimtab review-round --skill code-review --file findings.md submit")

        self.assertEqual((done.returncode, len(self.submitted()["code-review"])), (0, 1))

    def test_a_submission_naming_a_head_is_refused(self):
        self.ledger.triage(self.head)
        (self.repo / "findings.md").write_text(block(ROW))

        done = self.hook(f"trimtab review-round submit --skill code-review --file findings.md --head {self.head}")

        self.assertEqual((done.returncode, self.submitted()), (2, {}))

    def test_a_finding_on_a_file_that_is_not_utf8_is_recorded(self):
        (self.repo / "l.py").write_bytes(b"caf\xe9 = 1\n")
        git(self.repo, "add", "l.py")
        git(self.repo, "commit", "-qm", "latin-1")
        head = git(self.repo, "rev-parse", "HEAD")
        self.ledger.triage(head)
        (self.repo / "findings.md").write_text(block(ROW.replace("a.py", "l.py")))

        done = self.hook("trimtab review-round submit --skill code-review --file findings.md")

        self.assertEqual((done.returncode, len(self.submitted()["code-review"])), (0, 1))

    def test_a_call_after_a_directory_change_says_it_does_not_count(self):
        done = self.hook("cd /tmp && trimtab review-round verdict")

        self.assertIn("does not count", done.stdout + done.stderr)

    def test_a_submission_naming_its_pass_by_an_expansion_is_refused(self):
        self.ledger.triage(self.head)
        (self.repo / "findings.md").write_text(block(ROW))

        done = self.hook("trimtab review-round submit --skill $PASS --file findings.md")

        self.assertEqual((done.returncode, self.submitted()), (2, {}))

    def test_asking_a_review_round_action_for_help_passes_and_records_nothing(self):
        self.ledger.triage(self.head)
        (self.repo / "findings.md").write_text(block(ROW))

        for command in ("submit --help", "submit -h", "verdict --help",
                        "submit --skill code-review --file findings.md --help"):
            with self.subTest(command):
                done = self.hook(f"trimtab review-round {command}")

                self.assertEqual((done.returncode, done.stderr, self.calls(), self.submitted()), (0, "", [], {}))

    def test_a_submission_without_a_file_is_refused(self):
        self.ledger.triage(self.head)

        done = self.hook("trimtab review-round submit --skill code-review")

        self.assertEqual((done.returncode, "needs --skill and --file" in done.stderr), (2, True))

    def test_a_quoted_here_document_that_only_mentions_a_submission_passes(self):
        self.ledger.triage(self.head)
        line = "trimtab review-round submit --skill code-review --file findings.md"
        (self.repo / "findings.md").write_text(block(ROW))

        for command in ("python3 - <<'E'\ns = \"the guard refused `trimtab review-round submit` twice\"\nE",
                        f"cat > notes.md <<'E'\n{line}\nE", f"cat > notes.md <<'E'\n{line}\nE\ngit status"):
            with self.subTest(command):
                done = self.hook(command)

                self.assertEqual((done.returncode, done.stderr, self.calls(), self.submitted()), (0, "", [], {}))

    def test_a_submission_the_shell_runs_in_or_beside_a_here_document_is_refused(self):
        self.ledger.triage(self.head)
        line = "trimtab review-round submit --skill code-review --file findings.md"
        (self.repo / "findings.md").write_text(block(ROW))

        for command in (f"bash <<'E'\n{line}\nE", f"cat <<'E' | sh\n{line}\nE", f"cat > n.md <<'E'\ntext\nE\n{line}",
                        f"cat > n.md <<E\n$({line})\nE", f"cat > n.md <<E\n`{line}`\nE",
                        f"eval \"$(cat <<'E'\n{line}\nE\n)\""):
            with self.subTest(command):
                done = self.hook(command)

                self.assertEqual((done.returncode, self.submitted()), (2, {}))


class PlanBranch(Checkout):
    """A plan run's loop is recorded like any other branch's (ADR 0105 Amendment 1). The recorders are called in
    process with E21's gate standing passed: the gate has tests of its own (test_plan_gate)."""

    def setUp(self):
        super().setUp()
        branch = "plan/0001-x/item-01-part1"
        git(self.repo, "switch", "-qc", branch)
        self.ledger = Ledger(self.config, REPO, branch, clock=lambda: FIXED_TIME)
        for patch in (mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)}),
                      mock.patch.object(guardgate, "holds", lambda *a, **kw: True)):
            patch.start()
            self.addCleanup(patch.stop)

    def skill(self, name, event):
        return rrr.decide({"hook_event_name": event, "tool_name": "Skill", "tool_input": {"skill": name},
                           "cwd": str(self.repo), "session_id": SESSION}, self.config)

    def submit(self):
        (self.repo / "findings.md").write_text(block(ROW))
        return guard_github.decide({"tool_name": "Bash", "cwd": str(self.repo), "session_id": SESSION, "tool_input": {
            "command": "trimtab review-round submit --skill code-review --file findings.md"}})

    def test_a_round_its_pass_and_its_submission_are_recorded(self):
        opened = self.skill("review-triage", "PreToolUse")
        passed = self.skill("code-review", "PostToolUse")
        submitted = self.submit()

        self.assertEqual((opened, passed, submitted), ((0, ""), (0, ""), (0, "")))
        self.assertEqual([[(e["type"], e.get("skill"), e["head"]) for e in r] for r in self.ledger.rounds()],
                         [[("triage", None, self.head), ("pass", "code-review", self.head),
                           ("findings", "code-review", self.head)]])
        self.assertEqual([(e["type"], e["session"]) for e in self.ledger.session_events()],
                         [("call", session_hash(SESSION))])

    def test_a_submission_with_no_round_open_says_to_run_triage(self):
        code, message = self.submit()

        self.assertEqual((code, "run /review-triage first" in message), (2, True))

    def test_another_sessions_loop_is_refused_before_a_round_opens(self):
        self.ledger.triage(self.head)
        self.ledger.call("an-earlier-session", self.head)
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "fix")

        code, message = self.skill("review-triage", "PreToolUse")

        self.assertEqual((code, len(self.ledger.rounds())), (2, 1))
        for part in ("another session", "verdict", "No round was opened", "report"):
            self.assertIn(part, message)

    def test_another_sessions_call_on_this_head_is_refused_before_the_first_round(self):
        self.ledger.call("an-earlier-session", self.head)

        self.assertEqual((self.skill("review-triage", "PreToolUse")[0], self.ledger.rounds()), (2, []))

    def test_a_triage_that_names_no_session_is_refused_before_a_round_opens(self):
        code, _ = rrr.decide({"hook_event_name": "PreToolUse", "tool_name": "Skill",
                              "tool_input": {"skill": "review-triage"}, "cwd": str(self.repo)}, self.config)

        self.assertEqual((code, self.ledger.rounds()), (2, []))

    def test_the_loops_own_session_opens_its_next_round(self):
        self.skill("review-triage", "PreToolUse")
        self.ledger.call(SESSION, self.head)
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "fix")

        self.assertEqual((self.skill("review-triage", "PreToolUse"), len(self.ledger.rounds())), ((0, ""), 2))

    def test_another_sessions_call_off_the_loops_heads_does_not_refuse_it(self):
        self.ledger.call("an-earlier-session", "9" * 40)

        self.assertEqual(self.skill("review-triage", "PreToolUse"), (0, ""))

    def test_the_plan_runs_own_ledger_is_not_written(self):
        self.skill("review-triage", "PreToolUse")
        self.skill("code-review", "PostToolUse")

        self.assertEqual([p.name for p in (self.config / "guard-state").glob("*")], ["review-rounds"])


class SkillRecorder(Checkout):
    """guard-paths on the Skill tool: review-triage opens a round, and a skill completing on its head is a
    pass (ADR 0105 B2)."""

    def hook(self, skill, event, response=None, cwd=None):
        payload = {"hook_event_name": event, "tool_name": "Skill", "tool_input": {"skill": skill},
                   "cwd": str(self.repo) if cwd is None else cwd, "session_id": SESSION, "tool_use_id": "toolu_0001"}
        if response is not None:
            payload["tool_response"] = response
        return subprocess.run([str(GUARD_PATHS)], input=json.dumps(payload), capture_output=True, text=True,
                              env=self.env, timeout=60)

    def rounds(self):
        return [[(e["type"], e.get("skill")) for e in r] for r in self.ledger.rounds()]

    def test_review_triage_opens_a_round_on_the_head(self):
        done = self.hook("review-triage", "PreToolUse")

        self.assertEqual((done.returncode, self.rounds()), (0, [[("triage", None)]]))

    def test_a_skill_completing_on_an_open_rounds_head_is_a_pass_under_its_full_name(self):
        self.hook("review-triage", "PreToolUse")

        done = self.hook("code-review:code-review high", "PostToolUse")

        self.assertEqual((done.returncode, self.rounds()[0][1:]), (0, [("pass", "code-review:code-review")]))

    def test_a_skill_with_no_round_open_records_nothing(self):
        done = self.hook("code-review", "PostToolUse")

        self.assertEqual((done.returncode, self.rounds()), (0, []))

    def test_a_skill_that_failed_records_no_pass(self):
        self.hook("review-triage", "PreToolUse")

        self.hook("code-review", "PostToolUse", response={"is_error": True})

        self.assertEqual(self.rounds(), [[("triage", None)]])

    def test_a_new_head_opens_the_next_round(self):
        self.hook("review-triage", "PreToolUse")
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "fix")

        self.hook("review-triage", "PreToolUse")

        self.assertEqual(len(self.rounds()), 2)

    def test_off_a_plan_branch_a_second_session_may_still_review_to_report_only(self):
        self.ledger.triage(self.head)
        self.ledger.call("an-earlier-session", self.head)

        self.assertEqual(self.hook("review-triage", "PreToolUse").returncode, 0)

    def test_an_eleventh_round_is_refused(self):
        for n in range(10):
            self.ledger.triage(f"{n + 1:040x}")

        done = self.hook("review-triage", "PreToolUse")

        self.assertEqual((done.returncode, "eleventh" in done.stderr), (2, True))

    def test_a_skill_completing_after_the_head_moved_records_no_pass(self):
        self.hook("review-triage", "PreToolUse")
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "fix")

        done = self.hook("code-review", "PostToolUse")

        self.assertEqual((done.returncode, self.rounds()), (0, [[("triage", None)]]))

    def test_review_triage_under_a_plugin_prefix_opens_a_round(self):
        done = self.hook("trimtab:review-triage", "PreToolUse")

        self.assertEqual((done.returncode, self.rounds()), (0, [[("triage", None)]]))

    def test_a_skill_whose_result_says_iserror_records_no_pass(self):
        self.hook("review-triage", "PreToolUse")

        self.hook("code-review", "PostToolUse", response={"isError": True})

        self.assertEqual(self.rounds(), [[("triage", None)]])

    def test_a_skill_whose_result_carries_an_error_records_no_pass(self):
        self.hook("review-triage", "PreToolUse")

        self.hook("code-review", "PostToolUse", response={"error": "the skill could not run"})

        self.assertEqual(self.rounds(), [[("triage", None)]])

    def test_a_review_step_with_a_relative_cwd_is_refused(self):
        done = self.hook("review-triage", "PreToolUse", cwd="work")

        self.assertEqual((done.returncode, "cannot be read" in done.stderr, self.rounds()), (2, True, []))


class RecorderEntryPoint(Checkout):
    """The recorder as guard-paths runs it (`run_module.py`, `-I -S -B`): input it cannot read blocks the call
    (fail closed, ADR 0001)."""

    def run_recorder(self, stdin):
        return subprocess.run(["python3", "-I", "-S", "-B", str(ROOT / "hooks" / "run_module.py"), str(ROOT),
                               "trimtab.adapters.review_round_record"], input=stdin, capture_output=True, text=True,
                              env=self.env, timeout=60)

    def test_input_that_is_not_json_is_blocked(self):
        done = self.run_recorder("{not json")

        self.assertEqual((done.returncode, "could not be read" in done.stderr), (2, True))

    def test_a_payload_that_is_not_an_object_is_blocked(self):
        done = self.run_recorder(json.dumps(["Skill"]))

        self.assertEqual((done.returncode, "could not be read" in done.stderr), (2, True))

    def test_a_skill_call_whose_input_is_not_an_object_is_blocked(self):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Skill", "tool_input": ["review-triage"],
                   "cwd": str(self.repo), "session_id": SESSION}

        done = self.run_recorder(json.dumps(payload))

        self.assertEqual((done.returncode, "could not be read" in done.stderr), (2, True))

    def test_a_readable_call_outside_the_loop_is_allowed(self):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "true"}}

        done = self.run_recorder(json.dumps(payload))

        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
