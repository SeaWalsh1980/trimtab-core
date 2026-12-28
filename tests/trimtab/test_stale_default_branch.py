"""A default branch that moved on the server locks no run: the report still shows the rows, and a pass leaves the
checkout's own `origin/<default>` at the server's head, so E13 can be judged (ADR 0063 Amendment 8).

GitHub is faked by a bare repository on disk; the checkout, git and the recorder are real."""

import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from test_enforcement_gate import PROJECT, commit_all, git
from test_enforcement_recorder import RecorderWorld
from trimtab import cli, instance, planfacts
from trimtab.adapters import enforcement_record, plan_gate
from trimtab.capture.ghapi import GhApi
from trimtab.enforcement import gate, tools
from trimtab.planrows import FactsError

TRACKING = "refs/remotes/origin/main"


class Stale(RecorderWorld):
    """A pull request merged on the server after the checkout last fetched: it holds none of the merge's objects."""

    def setUp(self):
        super().setUp()
        self.old = self.head
        self.head = self.merge_elsewhere("merged")
        (self.inst / "rules").mkdir()

    def merge_elsewhere(self, name):
        other = self.tmp / f"other-{name}"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(other)], check=True)
        (other / name).write_text(name + "\n")
        head = commit_all(other, name)
        git(other, "push", "-q", "origin", "main")
        return head

    def tracking(self):
        return git(self.proj, "rev-parse", TRACKING)

    def has_a_pass(self):
        return gate._read_body(self.config, PROJECT, self.proj) is not None


class TheReport(Stale):
    def report(self, fake):
        out, err = StringIO(), StringIO()
        with self.installed(fake), redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check-enforcement", "--repository", PROJECT, "--repo", str(self.proj),
                             "--instance", str(self.inst)])
        return code, out.getvalue(), err.getvalue()

    def test_shows_every_row(self):
        code, out, err = self.report(self.gh())

        self.assertEqual((code, out.count(" shown"), err), (0, 23, ""))

    def test_names_the_row_that_is_not_shown(self):
        code, out, _ = self.report(self.gh(failing="E3"))

        self.assertEqual(code, 1)
        self.assertIn("E3 not shown", out)

    def test_changes_no_ref_and_leaves_no_scratch(self):
        scratch = self.tmp / "scratch"
        scratch.mkdir()
        before = git(self.proj, "for-each-ref")

        with mock.patch.object(tempfile, "tempdir", str(scratch)):
            self.report(self.gh())

        self.assertEqual((git(self.proj, "for-each-ref"), list(scratch.iterdir())), (before, []))


class ThePass(Stale):
    def facts(self):
        held = instance.parse(json.loads((self.inst / "instance.json").read_text()))
        return planfacts.GitHubFacts(PROJECT, GhApi(self.gh()), self.git, self.proj, held)

    def test_leaves_e13_a_default_branch_it_can_judge(self):
        with self.assertRaises(FactsError):  # the lock: a run may not fetch, and E13 refuses until something does
            self.facts().default_sha()

        self.assertEqual(self.record(self.gh()), "passed")

        self.assertEqual(self.facts().default_sha(), self.head)
        self.assertEqual(self.facts().merge_base_of("HEAD"), self.old)

    def test_holds_the_whole_history_of_the_new_head(self):
        self.record(self.gh())

        self.assertEqual(git(self.proj, "rev-list", TRACKING).splitlines(), [self.head, self.old])
        git(self.proj, "fsck", "--full", "--strict")

    def test_moves_nothing_else_in_the_checkout(self):
        def rest():
            refs = [r for r in git(self.proj, "for-each-ref").splitlines() if TRACKING not in r]
            return refs, git(self.proj, "rev-parse", "HEAD"), git(self.proj, "status", "--porcelain")

        before = rest()
        self.record(self.gh())

        self.assertEqual((rest(), self.tracking()), (before, self.head))

    def test_reaches_the_ref_of_a_linked_worktree(self):
        linked = self.tmp / "linked"
        git(self.proj, "worktree", "add", "-q", str(linked), "-b", "part")
        epoch = self.new_epoch()

        with self.installed(self.gh()):
            line = enforcement_record.record(linked, epoch)

        self.assertEqual((line, git(linked, "rev-parse", TRACKING)), ("passed", self.head))

    def test_is_written_for_a_checkout_never_fetched(self):
        git(self.proj, "update-ref", "-d", TRACKING)

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

    def test_is_written_where_the_objects_are_there_and_only_the_ref_is_behind(self):
        git(self.proj, "fetch", "-q", str(self.bare), "main")

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

    def test_runs_nothing_and_follows_nothing_the_checkouts_config_names(self):
        marker, planted = self.tmp / "ran", self.tmp / "planted"
        planted.mkdir()
        for name in ("reference-transaction", "command"):
            (planted / name).write_text(f"#!/bin/sh\necho {name} >> {marker}\n")
            (planted / name).chmod(0o755)
        command = str(planted / "command")
        forged = self.tmp / "forged.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.bare), str(forged)], check=True)
        for key, value in (("core.hooksPath", str(planted)), ("core.fsmonitor", command),
                           ("core.sshCommand", command), ("core.alternateRefsCommand", command),
                           ("credential.helper", "!" + command), ("remote.origin.uploadpack", command),
                           (f"url.{forged}.insteadOf", str(self.bare)),
                           ("url.ext::" + command + " .insteadOf", "file://")):
            git(self.proj, "config", key, value)
        git(self.proj, "update-ref", "refs/heads/control", "HEAD")
        self.assertTrue(marker.exists())  # the control: git without the pins runs the planted hook
        marker.unlink()

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

        self.assertFalse(marker.exists())

    def test_does_not_move_a_branch_the_ref_was_pointed_at(self):
        git(self.proj, "symbolic-ref", TRACKING, "refs/heads/main")

        self.record(self.gh())

        self.assertEqual((git(self.proj, "rev-parse", "refs/heads/main"), self.tracking()), (self.old, self.head))


class NoPass(Stale):
    """Where the checkout cannot be brought to the server's head, there is no pass and the ref stays as it was."""

    def refused(self, line, why):
        self.assertTrue(line.startswith("not passed"), line)
        self.assertIn(why, line)
        self.assertEqual((self.has_a_pass(), self.tracking()), (False, self.old))

    def test_when_the_server_moved_again_after_the_rows_were_read(self):
        fetch = self.git.fetch_clean

        def then_another_merge(*args):
            tip = fetch(*args)
            self.merge_elsewhere("later")
            return tip

        self.git.fetch_clean = then_another_merge

        self.refused(self.record(self.gh()), "not the head")

    def test_when_the_fetch_fails(self):
        with mock.patch.object(self, "bare", self.tmp / "gone.git"):
            fetch, self.git.fetch_clean = self.git.fetch_clean, self.from_the_real_origin(self.bare)
            self.refused(self.record(self.gh()), "git fetch")
            self.git.fetch_clean = fetch

    def from_the_real_origin(self, _gone):
        def fetch(repository, branch, into, auth):
            subprocess.run(["git", "clone", "-q", "--bare", "--depth", "1", f"file://{self.tmp / 'origin.git'}",
                            str(into)], check=True)
            return git(into, "rev-parse", f"refs/heads/{branch}")
        return fetch

    def test_when_the_checkout_is_shallow(self):
        (self.proj / ".git" / "shallow").write_text(self.old + "\n")

        self.refused(self.record(self.gh()), "shallow")

    def test_when_a_row_is_not_shown(self):
        self.refused(self.record(self.gh(failing="E3")), "E3")


class StillRefused(unittest.TestCase):
    def test_a_run_may_not_fetch_while_the_gate_fails(self):
        for command in ("git fetch origin", "git fetch", "git -C . fetch origin main"):
            with self.subTest(command):
                code, message = plan_gate.decide({"tool_name": "Bash", "cwd": os.getcwd(),
                                                  "tool_input": {"command": command}}, holds=lambda _where: False)

                self.assertEqual(code, plan_gate.BLOCK)
                self.assertIn("E21", message)


if __name__ == "__main__":
    unittest.main()
