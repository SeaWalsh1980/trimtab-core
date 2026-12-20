"""The review loop's recorders, end to end through the real hooks (ADR 0104 decisions 5-6, ADR 0105)."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from hook_fixture import without_hook_overrides
from trimtab.reviewround_ledger import Ledger, session_hash

ROOT = Path(__file__).resolve().parents[2]
GUARD_GITHUB = ROOT / "hooks" / "guard-github.sh"
SESSION = "session-under-test"
REPO, BRANCH = "owner/proj", "feat/x"
FIXED_TIME = "2026-12-20T10:00:00+00:00"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class CallRecorder(unittest.TestCase):
    """guard-github records each `trimtab review-round` call with the session and the head."""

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


if __name__ == "__main__":
    unittest.main()
