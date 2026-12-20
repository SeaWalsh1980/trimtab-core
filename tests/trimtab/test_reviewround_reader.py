"""`trimtab review-round` end to end on a real repository and a real ledger (ADR 0104). The ledger is written
here through its own API, as the hooks of PR B will write it; the command only reads it."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from test_enforcement_tools import git
from test_scrub import isolate_git
from trimtab import cli
from trimtab.reviewround_ledger import Ledger

REPO, BRANCH = "owner/proj", "feat/x"
SESSION = "session-a"
FLOOR = ("code-review", "trimtab-review", "security-review")
NOW = "2026-12-20T10:00:00+00:00"


def commit(repo: Path, name: str, text: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


class Command(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        isolate_git(self, root)
        self.cfg = root / "config"
        self.cfg.mkdir(mode=0o700)
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.cfg)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        commit(self.repo, "app/base.py", "x = 1\n")
        git(self.repo, "switch", "-q", "-c", BRANCH)
        self.head = commit(self.repo, "app/x.py", "def f():\n    return 1\n")
        self.ledger = Ledger(self.cfg, REPO, BRANCH, clock=lambda: NOW)

    def run_cli(self, action: str, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.chdir(self.repo), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["review-round", action, "--repo", REPO, "--base", "main", *extra])
        return code, out.getvalue(), err.getvalue()

    def verdict(self) -> dict:
        code, out, err = self.run_cli("verdict")
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def bind(self, *commits: str, head: str | None = None) -> None:
        for c in commits or (self.head,):
            self.ledger.commit(c, SESSION)
        self.ledger.call(SESSION, head or self.head)

    def full_round(self, head: str, passes=FLOOR, findings=None) -> None:
        self.ledger.triage(head)
        for skill in passes:
            self.ledger.review_pass(head, skill)
            self.ledger.findings(head, skill, f"{FLOOR.index(skill) + 1:064x}", (findings or {}).get(skill, []))


class Status(Command):
    def test_status_reports_the_loop_not_enforced_until_the_recorders_land(self):
        code, out, _ = self.run_cli("status")

        report = json.loads(out)
        self.assertEqual((code, report["enforced"]), (1, False))
        self.assertTrue(any("PR B" in p for p in report["problems"]))

    def test_status_names_each_hook_that_is_not_registered(self):
        _, out, _ = self.run_cli("status")

        problems = json.loads(out)["problems"]
        self.assertTrue(any("guard-paths.sh is not registered for PostToolUse Skill" in p for p in problems))


class Verdicts(Command):
    def test_a_bound_change_with_no_round_asks_for_round_one(self):
        self.bind()

        v = self.verdict()

        self.assertEqual((v["verdict"], v["round"]), ("review", 1))

    def test_with_no_session_call_the_loop_only_reports(self):
        v = self.verdict()

        self.assertEqual(v["verdict"], "stop")
        self.assertIn("report only", v["reason"])

    def test_a_commit_no_recorder_saw_stops_the_loop(self):
        self.ledger.call(SESSION, self.head)

        v = self.verdict()

        self.assertEqual(v["verdict"], "stop")
        self.assertIn(self.head[:12], v["reason"])

    def test_a_round_where_every_floor_pass_found_nothing_is_done(self):
        self.bind()
        self.full_round(self.head)

        self.assertEqual(self.verdict()["verdict"], "done")

    def test_a_pass_triage_selects_but_never_ran_keeps_the_round_open(self):
        self.bind()
        self.full_round(self.head, passes=("code-review", "trimtab-review"))

        v = self.verdict()

        self.assertEqual((v["verdict"], v["missing"]), ("review", ["security-review"]))

    def test_a_finding_on_an_added_line_is_listed_to_fix(self):
        self.bind()
        item = {"severity": "high", "path": "app/x.py", "line": 2, "category": "naming", "rule": "-",
                "key": "a" * 64, "text": "Return says nothing.", "fix": "Name it."}
        self.full_round(self.head, findings={"code-review": [item]})

        v = self.verdict()

        self.assertEqual((v["verdict"], [f["line"] for f in v["fix"]]), ("fix", [2]))

    def test_a_ledger_that_cannot_be_read_decides_nothing(self):
        self.bind()
        self.full_round(self.head)
        os.chmod(self.ledger.root / "round-01.jsonl", 0o644)

        code, out, err = self.run_cli("verdict")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("nothing is decided", err)


class Fixes(Command):
    def test_a_fix_outside_the_changes_files_is_a_breach_and_stops(self):
        first = self.head
        self.full_round(first, findings={"code-review": [
            {"severity": "high", "path": "app/x.py", "line": 2, "category": "naming", "rule": "-",
             "key": "a" * 64, "text": "Return says nothing.", "fix": "Name it."}]})
        second = commit(self.repo, "app/base.py", "x = 2\n")
        self.bind(first, second, head=second)

        code, out, _ = self.run_cli("check-fixes")
        v = self.verdict()

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["breaches"], ["edits outside the change's files and their tests: app/base.py"])
        self.assertEqual(v["verdict"], "stop")

    def test_a_fix_inside_the_changes_files_is_no_breach(self):
        first = self.head
        self.full_round(first)
        commit(self.repo, "app/x.py", "def f():\n    return 2\n")

        _, out, _ = self.run_cli("check-fixes")

        self.assertEqual(json.loads(out)["breaches"], [])


class Comment(Command):
    def test_the_comment_opens_with_its_marker_and_names_the_head(self):
        self.full_round(self.head)

        code, out, _ = self.run_cli("comment")

        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("<!-- trimtab-review-round v1 -->"))
        self.assertIn(self.head, out)


if __name__ == "__main__":
    unittest.main()
