"""A default branch that moved on the server locks no run: the report still shows the rows, and a pass leaves the
checkout's own `origin/<default>` at the server's head, so E13 can be judged (ADR 0063 Amendment 8).

GitHub is faked by a bare repository on disk; the checkout, git and the recorder are real."""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from gh_fake import path_of
from test_enforcement_gate import PROJECT, commit_all, git
from test_enforcement_recorder import RecorderWorld
from trimtab import cli, instance, planfacts
from trimtab.adapters import enforcement_record, plan_gate
from trimtab.capture.ghapi import GhApi
from trimtab.enforcement import gate, tools
from trimtab.planrows import FactsError

TRACKING = "refs/remotes/origin/main"


def contents(path):
    """Every file at or under `path`, with its bytes."""
    found = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    return {str(p): p.read_bytes() for p in found}


class Stale(RecorderWorld):
    """A pull request merged on the server after the checkout last fetched: it holds none of the merge's objects."""

    def setUp(self):
        super().setUp()
        self.old, self.server = self.head, None
        self.head = self.merge_elsewhere("merged")
        (self.inst / "rules").mkdir()
        quick = mock.patch.object(enforcement_record, "RETRY_SECONDS", 0)
        quick.start()
        self.addCleanup(quick.stop)

    def merge_elsewhere(self, name):
        other = self.tmp / f"other-{name}"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(other)], check=True)
        (other / name).write_text(name + "\n")
        head = commit_all(other, name)
        git(other, "push", "-q", "origin", "main")
        return head

    def tracking(self):
        return git(self.proj, "rev-parse", TRACKING)

    def github(self, argv, stdin):
        """gh, on a server that moves: the head is as it is when asked for, and the runs read next are that head's."""
        if path_of(argv).endswith("/branches/main") or self.server is None:
            self.server = self.gh()
        return self.server(argv, stdin)

    def during_the_fetch(self, act):
        """Run `act` once, after the checkout's ref was read and before the fetch that brings it up to date. The
        clean fetch is faked, so only that one asks for a remote."""
        served, calls = tools.github_remote, []

        def remote(repository, auth):
            calls.append(repository)
            if len(calls) == 1:
                act()
            return served(repository, auth)

        patched = mock.patch.object(tools, "github_remote", remote)
        patched.start()
        self.addCleanup(patched.stop)

    def after_the_clean_fetch(self, act):
        fetch = self.git.fetch_clean

        def then(*args):
            tip = fetch(*args)
            act()
            return tip

        self.git.fetch_clean = then

    def has_a_pass(self):
        return gate._read_body(self.config, PROJECT, self.proj) is not None


class TheReport(Stale):
    def report(self, fake):
        out, err = StringIO(), StringIO()
        with self.installed(fake), redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check-enforcement", "--repository", PROJECT, "--repo", str(self.proj),
                             "--instance", str(self.inst)])
        return code, out.getvalue(), err.getvalue()

    def report_with_scratch(self, fake):
        scratch = self.tmp / "scratch"
        scratch.mkdir()
        with mock.patch.object(tempfile, "tempdir", str(scratch)):
            found = self.report(fake)
        return (*found, list(scratch.iterdir()))

    def test_shows_every_row(self):
        code, out, err = self.report(self.gh())

        self.assertEqual((code, out.count(" shown"), err), (0, 23, ""))

    def test_names_the_row_that_is_not_shown(self):
        code, out, _ = self.report(self.gh(failing="E3"))

        self.assertEqual(code, 1)
        self.assertIn("E3 not shown", out)

    def test_changes_no_ref_and_leaves_no_scratch(self):
        before = git(self.proj, "for-each-ref")

        code, _, _, left = self.report_with_scratch(self.gh())

        self.assertEqual((code, git(self.proj, "for-each-ref"), left), (0, before, []))

    def test_a_failed_fetch_vouches_for_nothing_and_leaves_no_scratch(self):
        def gone(*_args):
            raise tools.ToolError("the server is gone")

        self.git.fetch_clean = gone

        code, out, err, left = self.report_with_scratch(self.gh())

        self.assertEqual((code, out, left), (2, "", []))
        self.assertIn("the server is gone; nothing is vouched for", err)

    def test_ends_by_itself_before_the_call_that_runs_it_is_cut_off(self):
        def stalled(*_args):
            time.sleep(5)
            raise tools.ToolError("nothing stopped the stalled fetch")

        self.git.fetch_clean = stalled

        with mock.patch.object(cli, "REPORT_SECONDS", 1):
            code, out, err, left = self.report_with_scratch(self.gh())

        self.assertEqual((code, out, left), (2, "", []))
        self.assertIn("did not finish within 1 s", err)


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
        between, self.head = self.head, self.merge_elsewhere("next")

        self.record(self.gh())

        self.assertEqual(git(self.proj, "rev-list", TRACKING).splitlines(), [self.head, between, self.old])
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
        git(forged, "update-ref", "refs/heads/main", self.old)  # so a fetch that follows the rewrite is refused
        for key, value in (("core.hooksPath", str(planted)), ("core.fsmonitor", command),
                           ("core.sshCommand", command), ("core.alternateRefsCommand", command),
                           ("credential.helper", "!" + command), ("remote.origin.uploadpack", command),
                           (f"url.file://{forged}.insteadOf", f"file://{self.bare}"),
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

    def test_replaces_a_link_to_a_branch_that_is_already_at_the_head(self):
        git(self.proj, "fetch", "-q", str(self.bare), "main:refs/heads/ahead")
        git(self.proj, "symbolic-ref", TRACKING, "refs/heads/ahead")

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

        linked = subprocess.run(["git", "-C", str(self.proj), "symbolic-ref", "-q", TRACKING], capture_output=True)
        self.assertEqual(linked.returncode, 1)  # a link would follow the session's branch while the pass holds

    def test_needs_no_second_fetch_where_the_checkout_is_current(self):
        git(self.proj, "fetch", "-q", str(self.bare), f"main:{TRACKING}")
        self.after_the_clean_fetch(lambda: setattr(self, "bare", self.tmp / "gone.git"))

        self.assertEqual(self.record(self.gh()), "passed")

    def test_is_written_after_a_merge_between_the_two_fetches(self):
        merges = iter(["later"])

        def merge_once():
            for name in merges:
                self.head = self.merge_elsewhere(name)

        self.after_the_clean_fetch(merge_once)

        self.assertEqual((self.record(self.github), self.tracking()), ("passed", self.head))

    def test_is_written_where_something_else_fetched_the_same_head_meanwhile(self):
        self.during_the_fetch(lambda: git(self.proj, "fetch", "-q", str(self.bare), f"main:{TRACKING}"))

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

    def test_offers_the_server_the_old_head_and_no_other_ref(self):
        git(self.proj, "checkout", "-q", "-b", "private")
        (self.proj / "private").write_text("x\n")
        private = commit_all(self.proj, "private")
        trace, served = self.tmp / "packets", tools.github_remote
        with mock.patch.object(tools, "github_remote", lambda *a: served(*a)._replace(
                env={"GIT_TRACE_PACKET": str(trace)})):
            self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

        said = trace.read_text()
        self.assertIn(f"have {self.old}", said)
        self.assertNotIn(private, said)

    def test_logs_the_move_under_no_name_the_checkout_chose(self):
        for key in ("user.name", "committer.name"):
            git(self.proj, "config", key, "x; planted; #")

        self.record(self.gh())

        last = (self.proj / ".git" / "logs" / TRACKING).read_text().splitlines()[-1]
        self.assertIn(self.head, last)
        self.assertNotIn("planted", last)


class NoPass(Stale):
    """Where the checkout cannot be brought to the server's head, there is no pass and the ref stays as it was."""

    def refused(self, line, why):
        self.assertTrue(line.startswith("not passed"), line)
        self.assertIn(why, line)
        self.assertEqual((self.has_a_pass(), self.tracking()), (False, self.old))

    def test_when_the_server_keeps_moving(self):
        names = iter(f"later-{n}" for n in range(9))

        def merge():
            self.head = self.merge_elsewhere(next(names))

        self.after_the_clean_fetch(merge)

        self.refused(self.record(self.github), "not the head")

    def test_when_the_fetch_fails(self):
        served = self.bare

        def clean(repository, branch, into, auth):  # the clean fetch answers each time; the server is then gone
            subprocess.run(["git", "clone", "-q", "--bare", "--depth", "1", f"file://{served}", str(into)], check=True)
            self.bare = self.tmp / "gone.git"
            return git(into, "rev-parse", f"refs/heads/{branch}")

        self.git.fetch_clean = clean

        line = self.record(self.gh())

        self.refused(line, "git fetch")
        self.assertIn("gone.git", line)

    def test_when_the_ref_was_moved_elsewhere_during_the_fetch(self):
        (self.proj / "own").write_text("x\n")
        own = commit_all(self.proj, "own")
        self.during_the_fetch(lambda: git(self.proj, "update-ref", TRACKING, own))

        self.assertTrue(self.record(self.gh()).startswith("not passed"))
        self.assertEqual((self.has_a_pass(), self.tracking()), (False, own))

    def test_when_the_ref_appeared_during_the_fetch(self):
        git(self.proj, "update-ref", "-d", TRACKING)
        self.during_the_fetch(lambda: git(self.proj, "update-ref", TRACKING, self.old))

        self.refused(self.record(self.gh()), "update-ref")

    def test_when_only_a_ref_below_the_name_is_at_the_head(self):
        git(self.proj, "fetch", "-q", str(self.bare), "main:refs/heads/ahead")
        git(self.proj, "update-ref", "-d", TRACKING)
        git(self.proj, "update-ref", TRACKING + "/x", self.head)

        self.assertTrue(self.record(self.gh()).startswith("not passed"))
        self.assertFalse(self.has_a_pass())

    def test_when_git_would_split_the_checkouts_path(self):
        for name in ("a:b", 'a"b'):
            with self.subTest(name):
                moved = self.tmp / name
                shutil.move(self.proj, moved)
                self.proj = moved

                self.refused(self.record(self.gh()), "object directory")

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_when_the_objects_cannot_be_written(self):
        packs = self.proj / ".git" / "objects" / "pack"
        packs.chmod(0o500)
        self.addCleanup(packs.chmod, 0o700)

        self.refused(self.record(self.gh()), "index-pack")

    def test_when_the_config_names_a_hook_of_its_own(self):
        # git 2.54 runs these, and core.hooksPath does not reach them.
        git(self.proj, "config", "hook.x.event", "reference-transaction")
        git(self.proj, "config", "hook.x.command", "true")

        self.refused(self.record(self.gh()), "hook")

    def test_when_the_refs_are_not_kept_in_files(self):
        shutil.rmtree(self.proj / ".git" / "logs")  # git 2.47 migrates no reflog
        done = subprocess.run(["git", "-C", str(self.proj), "refs", "migrate", "--ref-format=reftable"],
                              capture_output=True)
        if done.returncode:
            self.skipTest("this git cannot make a reftable repository")

        self.refused(self.record(self.gh()), "reftable")

    def test_when_the_log_is_another_file_under_a_second_name(self):
        log, other = self.proj / ".git" / "logs" / TRACKING, self.tmp / "other"
        other.write_text("kept\n")
        log.unlink()
        os.link(other, log)

        self.refused(self.record(self.gh()), "logs")

        self.assertEqual(other.read_text(), "kept\n")

    def test_when_a_path_git_would_write_is_a_link(self):
        # Each would take the recorder's write outside the checkout, or to another ref.
        for path in ("logs/" + TRACKING, "logs/refs/remotes/origin", "logs", "refs/remotes/origin", "objects",
                     "objects/pack"):
            with self.subTest(path):
                inside, outside = self.proj / ".git" / path, self.tmp / "outside" / path
                outside.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(inside, outside)
                inside.symlink_to(outside)
                before = contents(outside)

                try:
                    self.refused(self.record(self.gh()), "is a link")
                    self.assertEqual(contents(outside), before)
                finally:
                    inside.unlink()
                    shutil.move(outside, inside)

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
