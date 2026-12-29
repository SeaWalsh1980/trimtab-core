"""A default branch that moved on the server locks no run: the report still shows the rows, and a pass leaves the
checkout's own `origin/<default>` at the server's head, so E13 can be judged (ADR 0063 Amendment 8).

GitHub is faked by a bare repository on disk; the checkout, git and the recorder are real."""

import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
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
from trimtab.enforcement import gate, placing, tools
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

    def move_the_checkout(self, name):
        moved = self.tmp / name
        shutil.move(self.proj, moved)
        self.proj = moved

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

    def test_cleans_up_when_it_is_told_to_end(self):
        for told in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(told.name):
                reached = []
                self.addCleanup(signal.signal, told, signal.signal(told, lambda *_: reached.append(told)))

                def stalled(*_args, told=told):
                    os.kill(os.getpid(), told)
                    raise tools.ToolError("the signal ended nothing")

                self.git.fetch_clean = stalled
                scratch = self.tmp / f"scratch-{told.name}"
                scratch.mkdir()

                with mock.patch.object(tempfile, "tempdir", str(scratch)), self.assertRaises(SystemExit) as ended:
                    self.report(self.gh())

                self.assertEqual((ended.exception.code, list(scratch.iterdir()), reached), (128 + told, [], []))
                os.kill(os.getpid(), told)
                self.assertEqual(reached, [told])  # what was there before the report is back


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

    def test_reaches_a_worktree_linked_by_relative_paths(self):  # as git 2.48 can write them
        linked = self.tmp / "linked"
        git(self.proj, "worktree", "add", "-q", str(linked), "-b", "part")
        (linked / ".git").write_text(f"gitdir: ../{self.proj.name}/.git/worktrees/linked\n")
        (self.proj / ".git" / "worktrees" / "linked" / "gitdir").write_text("../../../../linked/.git\n")
        epoch = self.new_epoch()

        with self.installed(self.gh()):
            line = enforcement_record.record(linked, epoch)

        self.assertEqual((line, git(linked, "rev-parse", TRACKING)), ("passed", self.head))

    @unittest.skipIf(os.geteuid() == 0, "root lists anything")
    def test_is_written_where_a_directory_above_may_be_entered_and_not_listed(self):
        outer = self.tmp / "outer"
        outer.mkdir()
        self.move_the_checkout("outer/project")
        outer.chmod(0o311)
        self.addCleanup(outer.chmod, 0o700)

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

    def test_reaches_a_default_branch_with_a_slash_in_its_name(self):
        git(self.tmp / "other-merged", "push", "-q", str(self.bare), "main:release/v2")

        with self.installed(self.gh()):
            self.git.track(self.proj.resolve(), PROJECT, "release/v2", self.head, self.tmp / "track.git", tools.GhAuth)

        self.assertEqual(git(self.proj, "rev-parse", "refs/remotes/origin/release/v2"), self.head)

    def test_is_written_where_an_empty_directory_has_the_refs_name(self):  # git removes one too
        git(self.proj, "update-ref", "-d", TRACKING)
        (self.proj / ".git" / TRACKING).mkdir(parents=True)

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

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
        for key, value in (("hook.x.event", "reference-transaction"), ("hook.x.command", command),  # git 2.54
                           ("core.hooksPath", str(planted)), ("core.fsmonitor", command),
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

    def test_is_written_whatever_the_checkouts_path_holds(self):
        for name in ("a:b", 'a"b', "a\\b", os.fsdecode(b"\xff")):  # git splits a list of paths on a colon
            with self.subTest(ascii(name)):
                git(self.proj, "update-ref", TRACKING, self.old)
                self.move_the_checkout(name)

                self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

    def test_is_written_after_a_server_that_did_not_answer_once(self):
        real, said = self.bare, []

        def goes_and_comes_back():
            said.append(self.status())
            self.bare = real if len(said) == 2 else self.tmp / "gone.git"

        fetch = self.git.fetch_clean

        def clean(*args):
            self.bare = real
            tip = fetch(*args)
            goes_and_comes_back()
            return tip

        self.git.fetch_clean = clean

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

        # What a recorder killed during its second try leaves behind.
        self.assertIn("gone.git", said[1])
        self.assertIn("trying once more", said[1])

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

    def test_writes_no_log_so_a_linked_one_takes_nothing_outside(self):
        git(self.proj, "worktree", "add", "-q", str(self.tmp / "linked"), "-b", "part")
        for name in ("logs/" + TRACKING, "logs/HEAD", "worktrees/linked/logs/HEAD"):
            with self.subTest(name):
                git(self.proj, "update-ref", TRACKING, self.old)
                log, other = self.proj / ".git" / name, self.tmp / "other"
                shutil.move(log, other)
                log.symlink_to(other)
                before = other.read_text()
                where = self.tmp / "linked" if name.startswith("worktrees") else self.proj

                with self.installed(self.gh()):
                    line = enforcement_record.record(where, self.new_epoch())

                self.assertEqual((line, self.tracking(), other.read_text()), ("passed", self.head, before))
                log.unlink()
                shutil.move(other, log)

    def test_is_written_where_the_refs_are_packed(self):
        git(self.proj, "pack-refs", "--all", "--prune")

        self.assertEqual((self.record(self.gh()), self.tracking()), ("passed", self.head))

    def test_leaves_only_whole_packs_and_refs_behind(self):
        self.record(self.gh())

        packs = [p.name for p in (self.proj / ".git" / "objects" / "pack").iterdir()]
        self.assertTrue(packs)
        self.assertEqual([p for p in packs if not re.fullmatch(r"pack-[0-9a-f]{40}\.(pack|idx|rev)", p)], [])
        self.assertEqual([p.name for p in (self.proj / ".git" / "refs" / "remotes" / "origin").iterdir()], ["main"])


class NoPass(Stale):
    """Where the checkout cannot be brought to the server's head, there is no pass and the ref stays as it was."""

    def refused(self, line, why):
        self.assertTrue(line.startswith("not passed"), line)
        self.assertIn(why, line)
        self.assertEqual((self.has_a_pass(), self.tracking()), (False, self.old))

    def test_when_the_server_keeps_moving(self):
        merged = []

        def merge():
            merged.append(f"later-{len(merged)}")
            self.head = self.merge_elsewhere(merged[-1])

        self.after_the_clean_fetch(merge)

        self.refused(self.record(self.github), "not the head")
        self.assertEqual(len(merged), 2)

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

        self.refused(self.record(self.gh()), "moved")

    def test_when_only_a_ref_below_the_name_is_at_the_head(self):
        git(self.proj, "fetch", "-q", str(self.bare), "main:refs/heads/ahead")
        git(self.proj, "update-ref", "-d", TRACKING)
        git(self.proj, "update-ref", TRACKING + "/x", self.head)

        for packed in (False, True):
            with self.subTest(packed=packed):
                if packed:
                    git(self.proj, "pack-refs", "--all", "--prune")

                self.assertTrue(self.record(self.gh()).startswith("not passed"))
                self.assertFalse(self.has_a_pass())

    def test_when_a_ref_above_the_name_is_there(self):
        # git keeps no ref both above and below another; these are packed, so no directory shows the clash.
        other = self.tmp / "other-merged"
        git(other, "push", "-q", "origin", "main:release/v2")
        for above, branch in (("refs/remotes/origin/release", "release/v2"), ("refs/remotes/origin", "main")):
            with self.subTest(above):
                git(self.proj, "update-ref", "-d", TRACKING)
                git(self.proj, "update-ref", above, self.old)
                git(self.proj, "pack-refs", "--all", "--prune")

                with self.installed(self.gh()), self.assertRaisesRegex(tools.ToolError, "moved"):
                    self.git.track(self.proj.resolve(), PROJECT, branch, self.head, self.tmp / f"{branch[:4]}.git",
                                   tools.GhAuth)

                git(self.proj, "update-ref", "-d", above)

    def test_when_another_git_holds_the_ref(self):
        lock = self.proj / ".git" / (TRACKING + ".lock")
        lock.write_text("")

        self.refused(self.record(self.gh()), "main.lock")

        self.assertTrue(lock.exists())  # it is that git's to remove

    def test_when_the_git_directory_is_not_the_checkouts_own(self):
        real, elsewhere = self.proj / ".git", self.tmp / "elsewhere"
        shutil.copytree(real, elsewhere)
        spaced = self.proj / ".gd "  # git keeps the space, and a careless reader drops it
        shutil.copytree(real, spaced)
        shutil.copytree(real, self.proj / ".gd")
        shutil.move(real, self.tmp / "kept")
        before = contents(elsewhere)
        for name, plant in (("a link", lambda: real.symlink_to(elsewhere)),
                            ("a file", lambda: real.write_text(f"gitdir: {elsewhere}\n")),
                            ("a name ending in a space", lambda: real.write_text(f"gitdir: {spaced}\n"))):
            with self.subTest(name):
                plant()

                self.refused(self.record(self.gh()), "git directory")

                real.unlink()
        self.assertEqual(contents(elsewhere), before)
        shutil.move(self.tmp / "kept", real)
        (real / "commondir").write_text(str(elsewhere) + "\n")

        self.refused(self.record(self.gh()), "git directory")
        self.assertEqual(contents(elsewhere), before)

    def test_when_the_git_directory_is_another_repositorys_worktree(self):
        other = self.tmp / "theirs"
        shutil.copytree(self.proj, other)
        git(other, "worktree", "add", "-q", str(self.tmp / "their-worktree"), "-b", "theirs")
        before = contents(other / ".git")
        shutil.rmtree(self.proj / ".git")
        (self.proj / ".git").write_text(f"gitdir: {other}/.git/worktrees/their-worktree\n")

        line = self.record(self.gh())

        self.assertIn("does not name this checkout", line)
        self.assertEqual((self.has_a_pass(), contents(other / ".git")), (False, before))

    def test_when_a_directory_above_the_checkout_becomes_a_link(self):
        # A worktree inside a session's own checkout has parents the session can move.
        theirs = self.tmp / "theirs" / "victim"
        shutil.copytree(self.proj, theirs)
        kept = contents(theirs / ".git")
        for name, when in (("before", self.after_the_clean_fetch), ("during", self.during_the_fetch)):
            with self.subTest(name):
                outer = self.tmp / f"outer-{name}"
                git(self.proj, "worktree", "add", "-q", str(outer / "victim"), "-b", name)

                def swap(outer=outer):
                    if not outer.is_symlink():
                        shutil.move(outer, self.tmp / f"aside-{outer.name}")
                        outer.symlink_to(theirs.parent)

                when(swap)
                epoch = self.new_epoch()
                with self.installed(self.gh()):
                    line = enforcement_record.record(outer / "victim", epoch)

                self.refused(line, "is a link")
                self.assertEqual(contents(theirs / ".git"), kept)

    def test_when_a_link_stands_where_another_repository_had_a_worktree(self):
        other, gone = self.tmp / "theirs", self.tmp / "gone"
        shutil.copytree(self.proj, other)
        git(other, "worktree", "add", "-q", str(gone), "-b", "theirs")
        shutil.rmtree(gone)
        gone.symlink_to(self.proj)
        shutil.rmtree(self.proj / ".git")
        (self.proj / ".git").write_text(f"gitdir: {other}/.git/worktrees/gone\n")
        kept = contents(other / ".git")

        self.assertIn("does not name this checkout", self.record(self.gh()))

        self.assertEqual((self.has_a_pass(), contents(other / ".git")), (False, kept))

    def test_and_the_reason_is_kept_for_a_checkout_whose_path_is_not_text(self):
        self.move_the_checkout(os.fsdecode(b"\xff"))
        (self.proj / ".git" / "shallow").write_text(self.old + "\n")

        self.refused(self.record(self.gh()), "shallow")

        self.assertIn("shallow", self.status())

    def test_when_a_link_is_planted_in_a_checkout_whose_path_is_not_text(self):
        self.move_the_checkout(os.fsdecode(b"\xff"))
        inside, outside = self.proj / ".git" / "objects" / "pack", self.tmp / "outside"
        shutil.move(inside, outside)
        inside.symlink_to(outside)
        git(self.proj, "update-ref", "-d", TRACKING)

        self.assertIn("is a link", self.record(self.gh()))

        self.assertEqual((self.has_a_pass(), contents(outside)), (False, {}))

    def test_when_a_later_session_starts_before_the_checkout_is_touched(self):
        self.after_the_clean_fetch(self.new_epoch)

        self.refused(self.record(self.gh()), "new epoch")

    def test_when_a_later_session_starts_while_the_fetch_fails(self):
        tries = []
        self.after_the_clean_fetch(lambda: tries.append(1))

        def later_session():
            self.new_epoch()
            self.bare = self.tmp / "gone.git"

        self.during_the_fetch(later_session)

        self.refused(self.record(self.gh()), "new epoch")

        self.assertEqual(len(tries), 1)  # the later session's recorder is waiting for this one

    def test_when_too_little_time_is_left_for_a_second_try(self):
        tries = []
        self.after_the_clean_fetch(lambda: tries.append(setattr(self, "bare", self.tmp / "gone.git")))

        with mock.patch.object(enforcement_record, "RETRY_WITHIN", -1):
            self.refused(self.record(self.gh()), "gone.git")

        self.assertEqual(len(tries), 1)

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_when_the_objects_cannot_be_written(self):
        packs = self.proj / ".git" / "objects" / "pack"
        packs.chmod(0o500)
        self.addCleanup(packs.chmod, 0o700)

        self.refused(self.record(self.gh()), "objects/pack")

    def test_when_the_refs_are_not_kept_in_files(self):
        shutil.rmtree(self.proj / ".git" / "logs")  # git 2.47 migrates no reflog
        done = subprocess.run(["git", "-C", str(self.proj), "refs", "migrate", "--ref-format=reftable"],
                              capture_output=True)
        if done.returncode:
            self.skipTest("this git cannot make a reftable repository")

        self.refused(self.record(self.gh()), "reftable")

    def test_when_a_directory_it_would_write_in_is_a_link(self):
        # Each would take the recorder's write outside the checkout, or to another ref.
        for path in ("refs/remotes/origin", "refs/remotes", "objects", "objects/pack"):
            with self.subTest(path):
                inside, outside = self.proj / ".git" / path, self.tmp / path.replace("/", "-")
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


class PlacesWhatItHoldsOpen(Stale):
    """A session's own process may swap a directory for a link at any moment, so nothing is opened by path twice."""

    def test_a_directory_swapped_for_a_link_takes_the_ref_nowhere_else(self):
        origin, aside = self.proj / ".git" / "refs" / "remotes" / "origin", self.tmp / "aside"

        def swapped_now():
            shutil.move(origin, aside)
            origin.symlink_to("../heads")
            return True

        with placing.common_directory(self.proj.resolve()) as common:
            placing.move_ref(common, TRACKING, self.head, swapped_now)

        self.assertEqual(git(self.proj, "rev-parse", "refs/heads/main"), self.old)
        self.assertEqual((aside / "main").read_text(), self.head + "\n")


class LeavesNothingBehind(Stale):
    def test_a_pack_that_cannot_be_completed_is_taken_back(self):
        source = self.tmp / "source.git"
        subprocess.run(["git", "clone", "-q", "--bare", f"file://{self.bare}", str(source)], check=True)
        packs = source / "objects" / "pack"
        pack, index = next(packs.glob("*.pack")).stat().st_size, next(packs.glob("*.idx")).stat().st_size
        self.assertLess(pack, index)  # so the limit below lets the pack through and stops its index
        before, limits = contents(self.proj / ".git"), resource.getrlimit(resource.RLIMIT_FSIZE)

        with placing.common_directory(self.proj.resolve()) as common, self.assertRaises(placing.PlaceError):
            resource.setrlimit(resource.RLIMIT_FSIZE, (index - 1, limits[1]))
            try:
                placing.add_packs(common, packs)
            finally:
                resource.setrlimit(resource.RLIMIT_FSIZE, limits)

        self.assertEqual(contents(self.proj / ".git"), before)

    def test_a_pointer_that_is_no_file_or_no_path_refuses_and_closes_everything(self):
        dot_git, kept = self.proj / ".git", self.tmp / "kept"
        (dot_git / "commondir").mkdir()

        def refuses(why):
            held = len(os.listdir("/proc/self/fd"))
            with self.assertRaisesRegex(placing.PlaceError, why), placing.common_directory(self.proj.resolve()):
                pass
            self.assertEqual(len(os.listdir("/proc/self/fd")), held)

        refuses("not a file")
        shutil.move(dot_git, kept)
        dot_git.write_bytes(b"gitdir: a\0b\n")
        refuses("not a path")
        deep = self.tmp
        for _ in range(900):
            deep = deep / "d"
            deep.mkdir()
        dot_git.write_text(f"gitdir: {deep}\n")
        refuses("does not name this checkout")

    def test_a_fetch_that_is_cut_off_takes_what_it_started_with_it(self):
        held = self.proj / ".git" / "objects" / self.head[:2]
        held.mkdir(exist_ok=True)
        os.mkfifo(held / self.head[2:])  # git waits for ever on this object

        def left():
            found = []
            for process in Path("/proc").glob("[0-9]*"):
                try:
                    given = (process / "environ").read_bytes()
                except OSError:
                    continue
                if b"GIT_ALTERNATE_OBJECT_DIRECTORIES=" in given and os.fsencode(self.proj) in given:
                    found.append(int(process.name))
            return found

        def end_them():
            for pid in left():
                os.kill(pid, signal.SIGKILL)

        self.addCleanup(end_them)
        with self.installed(self.gh()), mock.patch.object(tools, "FETCH_TIMEOUT_SECONDS", 1), \
                self.assertRaisesRegex(tools.FetchError, "TimeoutExpired"):
            self.git.track(self.proj, PROJECT, "main", self.head, self.tmp / "track.git", tools.GhAuth)

        deadline = time.monotonic() + 5
        while left() and time.monotonic() < deadline:  # a killed process takes a moment to go
            time.sleep(0.05)
        self.assertEqual(left(), [])


class WithoutLinuxsOwnFlag(unittest.TestCase):
    def test_the_command_line_and_the_walk_still_work(self):  # macOS has no O_PATH
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q", str(top)], check=True)
            code = ("import os, sys; from pathlib import Path; del os.O_PATH; import trimtab.cli; "
                    "from trimtab.enforcement import placing\n"
                    "with placing.common_directory(Path(sys.argv[1])): print('held')")

            done = subprocess.run([sys.executable, "-c", code, str(top)], capture_output=True, text=True,
                                  cwd=Path(cli.__file__).parents[1])

        self.assertEqual((done.returncode, done.stdout), (0, "held\n"), done.stderr)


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
