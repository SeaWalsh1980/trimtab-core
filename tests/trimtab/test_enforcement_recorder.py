"""The recorder is the one writer of the pass, and leaves none behind unless every row is shown (ADR 0063 §2).

GitHub, a true external system, is faked: gh by FakeGh, and the clean fetch by a local depth-1 clone."""

import errno
import json
import os
import py_compile
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

from test_enforcement_gate import PINNED, PROJECT, World, commit_all, git, pass_file, plant_pass
from trimtab import guardstate
from trimtab.adapters import enforcement_record
from trimtab.enforcement import gate, guardgate, tools

REMOTE_HEAD = gate.remote_head  # the real one, for a case that fakes only the git under it

class RecorderWorld(World):
    """World, plus an origin the faked clean fetch reads, and the recorder run against both."""

    def setUp(self):
        super().setUp()
        self.bare = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.bare)], check=True)
        git(self.proj, "remote", "add", "origin", f"https://github.com/{PROJECT}.git")
        git(self.proj, "push", "-q", str(self.bare), "main")
        self.fetched = []

        def fetch_clean(repository, branch, into, auth):
            self.fetched.append((repository, branch))
            subprocess.run(["git", "clone", "-q", "--bare", "--depth", "1", "--branch", branch,
                            f"file://{self.bare}", str(into)], check=True)
            return git(into, "rev-parse", f"refs/heads/{branch}")

        self.git.fetch_clean = fetch_clean

    @contextmanager
    def installed(self, fake):
        """This world as the installed one: its config dir, roots and git, with GitHub answered by `fake`."""
        with mock.patch.object(tools, "gh_runner", lambda auth=None: fake), mock.patch.object(tools, "GhAuth", lambda: None), \
                mock.patch.object(tools, "Git", lambda **kw: self.git), \
                mock.patch.object(enforcement_record.roots, "instance_root", lambda **kw: self.inst), \
                mock.patch.object(enforcement_record.roots, "code_root", lambda: self.code), \
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config), guardgate.SWITCH: "1"}):
            yield

    def record(self, fake, epoch="current"):
        """Run the recorder as the hook does: under the epoch the hook just wrote, unless told otherwise."""
        if epoch == "current":
            epoch = self.new_epoch()
        with self.installed(fake):
            return enforcement_record.record(self.proj, epoch)

    def new_epoch(self):
        epoch = os.urandom(16).hex()
        directory = guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        guardstate.write(directory / enforcement_record.EPOCH, epoch)
        return epoch

    def key(self):
        return self.gather().pinned

    def status(self, name=None):
        directory = guardstate.directory(self.config, *gate.CACHE_PARTS, create=False)
        return guardstate.read(directory / ((name or gate.cache_name(PROJECT, self.proj)) + enforcement_record.STATUS_SUFFIX))


class Records(RecorderWorld):
    def test_caches_a_pass_when_every_row_is_shown(self):
        self.record(self.gh())

        self.assertTrue(gate.cached_pass(self.config, PROJECT, self.proj, self.key()))

    def test_fetches_the_configured_repository_from_github(self):
        self.record(self.gh())

        self.assertEqual(self.fetched, [(PROJECT, "main")])

    def test_ignores_the_projects_own_remote_tracking_ref(self):
        git(self.proj, "update-ref", "-d", "refs/remotes/origin/main")

        self.record(self.gh())

        self.assertTrue(gate.cached_pass(self.config, PROJECT, self.proj, self.key_from_fetch()))

    def key_from_fetch(self):
        git(self.proj, "update-ref", "refs/remotes/origin/main", self.head)
        return self.key()

    def test_says_passed_beside_the_cache(self):
        self.record(self.gh())

        self.assertEqual(self.status(), "passed\n")

    def test_removes_an_earlier_pass_when_a_row_is_not_shown(self):
        self.record(self.gh())
        key = self.key()

        self.record(self.gh(failing="E3"))

        self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, key))

    def test_names_the_rows_not_shown(self):
        self.record(self.gh(failing="E3"))

        self.assertIn("E3:", self.status())

    def test_removes_an_earlier_pass_when_a_read_fails(self):
        self.record(self.gh())
        key = self.key()

        self.record(self.gh(server_head="e" * 40))

        self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, key))

    def test_removes_an_earlier_pass_on_an_unexpected_error(self):
        self.record(self.gh())
        key = self.key()

        with mock.patch.object(gate, "decide", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            self.record(self.gh())

        self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, key))

    def test_removes_an_earlier_pass_when_terminated(self):
        self.record(self.gh())
        key = self.key()

        def killed(*args, **kwargs):
            enforcement_record._terminate(signal.SIGTERM, None)

        with mock.patch.object(gate, "gather", killed), self.assertRaises(SystemExit):
            self.record(self.gh())

        self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, key))

    def test_removes_every_pass_when_the_repository_cannot_be_named(self):
        plant_pass(self.config, "other/repo", PINNED, checkout=self.proj)
        git(self.proj, "remote", "set-url", "origin", "https://example.invalid/owner/project.git")

        self.record(self.gh())

        self.assertFalse(gate.cached_pass(self.config, "other/repo", self.proj, PINNED))

    def test_removes_every_checkouts_pass_when_the_repository_cannot_be_named(self):
        checkouts = (self.tmp / "main", self.tmp / "worktree")
        for checkout in checkouts:
            plant_pass(self.config, PROJECT, PINNED, checkout=checkout)
        git(self.proj, "remote", "set-url", "origin", "https://example.invalid/owner/project.git")

        self.record(self.gh())

        self.assertEqual([pass_file(self.config, PROJECT, c).exists() for c in checkouts], [False, False])

    def test_writes_a_status_when_the_repository_cannot_be_named(self):
        git(self.proj, "remote", "set-url", "origin", "https://example.invalid/owner/project.git")

        self.record(self.gh())

        self.assertIn("not passed", self.status(enforcement_record.UNKNOWN))

    def test_removes_an_earlier_pass_when_git_cannot_be_trusted(self):
        self.record(self.gh())
        key = self.key()

        with mock.patch.object(tools, "Git", side_effect=tools.ToolError("no trusted git")), \
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)}):
            enforcement_record.record(self.proj)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, key))

    def test_leaves_another_projects_pass_alone(self):
        plant_pass(self.config, "other/repo", PINNED, checkout=self.proj)
        before = pass_file(self.config, "other/repo", self.proj).read_bytes()

        self.record(self.gh(failing="E3"))

        # A recorder removes only its own project's pass; the new epoch, not a deletion, retires the other.
        self.assertEqual(pass_file(self.config, "other/repo", self.proj).read_bytes(), before)

    def test_leaves_another_checkouts_pass_of_the_same_repository_alone(self):
        elsewhere = self.tmp / "worktree"
        plant_pass(self.config, PROJECT, PINNED, checkout=elsewhere)
        before = pass_file(self.config, PROJECT, elsewhere).read_bytes()

        self.record(self.gh(failing="E3"))

        # Named by the repository alone, this checkout's recorder cleared the other's pass first (Amendment 6).
        self.assertEqual(pass_file(self.config, PROJECT, elsewhere).read_bytes(), before)

    def test_writes_no_pass_when_a_later_session_started_a_new_epoch(self):
        fetch = self.git.fetch_clean

        def fetch_then_new_session(*args):
            tip = fetch(*args)
            self.new_epoch()  # a later session's hook, while this recorder runs
            return tip

        self.git.fetch_clean = fetch_then_new_session

        self.assertIn("new epoch", self.record(self.gh()))

    def test_writes_no_pass_under_an_epoch_that_is_not_the_current_one(self):
        stale = self.new_epoch()
        self.new_epoch()  # a later session started after the hook handed this recorder `stale`

        self.assertIn("new epoch", self.record(self.gh(), epoch=stale))

    def test_removes_its_pass_when_the_epoch_moves_during_the_write(self):
        real = gate.record_pass

        def write_then_new_session(*args):
            real(*args)
            self.new_epoch()

        with mock.patch.object(gate, "record_pass", write_then_new_session):
            line = self.record(self.gh())

        self.assertEqual((line.startswith("not passed"), gate.cached_pass(self.config, PROJECT, self.proj, self.key())),
                         (True, False))

    def test_a_new_session_between_the_check_and_the_write_leaves_no_pass(self):
        # The interleaving an unlocked clear allows: the recorder checks its epoch, then a later session's hook
        # writes a new epoch and clears, then the recorder writes. The post-write check and the pass's own epoch
        # must both leave nothing a guard would accept.
        real = gate.record_pass

        def new_session_then_write(*args):
            self.new_epoch()
            gate.clear_pass(self.config, None)
            real(*args)
            seen.append(gate.cached_pass(self.config, PROJECT, self.proj, self.key()))  # what a guard sees in the window

        seen = []
        with mock.patch.object(gate, "record_pass", new_session_then_write):
            line = self.record(self.gh())

        self.assertEqual((line.startswith("not passed"), seen, pass_file(self.config, PROJECT, self.proj).exists()),
                         (True, [False], False))

    def test_writes_no_pass_with_no_epoch(self):
        self.assertIn("no epoch", self.record(self.gh(), epoch=None))

    def test_an_epoch_it_cannot_read_is_not_said_to_be_missing_or_moved(self):
        epoch = self.new_epoch()
        real = guardstate.read
        for given, nth in ((None, 1), (epoch, 1), (epoch, 2)):  # taking it, before the write, after the write
            seen = []

            def read(path):
                if path.name == enforcement_record.EPOCH:
                    seen.append(path)
                    if len(seen) == nth:
                        raise OSError(errno.EIO, "input/output error")
                return real(path)

            with self.subTest(given=given, nth=nth), mock.patch.object(gate.guardstate, "read", read):
                said = self.record(self.gh(), epoch=given)

            self.assertIn("epoch cannot be read", said)
            self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, self.key()))

    def test_writes_no_pass_when_the_epoch_is_a_planted_link(self):
        directory = guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        target = self.tmp / "planted"
        target.write_text("0" * 32)
        os.symlink(target, directory / enforcement_record.EPOCH)

        self.assertIn("epoch cannot be read", self.record(self.gh(), epoch=None))

    def test_a_session_started_in_a_subdirectory_records_the_checkouts_pass(self):
        (self.proj / ".claude" / "settings.local.json").write_text('{"permissions": {}}')  # what the digests differ by
        inside = self.proj / "src"
        inside.mkdir()
        epoch = self.new_epoch()

        with self.installed(self.gh()):
            enforcement_record.record(inside, epoch)

        self.assertTrue(gate.cached_pass(self.config, PROJECT, self.proj, self.key()), self.status())

    def test_writes_no_pass_for_a_checkout_whose_config_points_its_worktree_elsewhere(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        git(self.proj, "config", "core.worktree", str(elsewhere))

        self.assertIn("not passed", self.record(self.gh()))

    def test_a_git_that_takes_ten_seconds_to_name_the_checkout_costs_no_project_its_pass(self):
        real, busy = subprocess.run, 10

        def run(argv, *args, **kw):
            if "--show-toplevel" in argv and kw["timeout"] < busy:
                raise subprocess.TimeoutExpired(argv, kw["timeout"])
            return real(argv, *args, **kw)

        epoch = self.new_epoch()
        gate.record_pass(self.config, "other/repo", self.proj, PINNED, epoch)
        with mock.patch.object(gate.subprocess, "run", run):
            self.record(self.gh(), epoch)

        self.assertTrue(gate.cached_pass(self.config, "other/repo", self.proj, PINNED), self.status())

    def test_has_no_pass_when_it_starts_reading(self):
        plant_pass(self.config, PROJECT, PINNED, checkout=self.proj)
        seen = []
        real = gate.gather

        def gather(repository, *args, **kwargs):
            seen.append(any(directory.name.endswith(".json") for directory in
                            (self.config / guardstate.ROOT / gate.CACHE_PARTS[0]).iterdir()))
            return real(repository, *args, **kwargs)

        with mock.patch.object(gate, "gather", gather):
            self.record(self.gh())

        self.assertEqual(seen, [False])  # the pass a SIGKILL would otherwise leave was gone before any read

    def test_a_kill_mid_run_leaves_a_status_that_does_not_say_passed(self):
        # SIGKILL runs no cleanup, so what is on disk while it reads is what a killed recorder leaves.
        self.record(self.gh())
        seen = []
        real = gate.gather

        def gather(*args, **kwargs):
            seen.append(self.status())
            return real(*args, **kwargs)

        with mock.patch.object(gate, "gather", gather):
            self.record(self.gh())

        self.assertEqual(len(seen), 1)
        self.assertIn("not passed", seen[0])

    def test_waits_for_a_recorder_already_running(self):
        held = threading.Event()
        release = threading.Event()

        def hold():
            with enforcement_record._locked(self.config):
                held.set()
                release.wait(5)

        holder = threading.Thread(target=hold)
        holder.start()
        held.wait(5)
        done = []
        runner = threading.Thread(target=lambda: done.append(self.record(self.gh())))
        runner.start()
        runner.join(0.5)
        fetched_while_held = list(self.fetched)  # it must not have begun reading under another's lock
        release.set()
        holder.join(5)
        runner.join(10)

        self.assertEqual((fetched_while_held, done), ([], [enforcement_record.PASSED]))


class GuardStarted(RecorderWorld):
    """A recorder a guard starts, as a run meets it after EnterWorktree: the session's pass is for the main
    checkout, whose git-ignored settings.local.json the new worktree does not have, so the digests differ."""

    def setUp(self):
        super().setUp()
        (self.code / "hooks" / guardgate.RUNNER).write_text("# never run: the child is run in this process\n")
        self.base_sha = commit_all(self.code, "runner")
        self.trimtab_sha = self.commit_instance()
        self.head = self.commit_lock(self.trimtab_sha)
        git(self.proj, "push", "-q", str(self.bare), "main")
        self.worktree = self.tmp / "worktree"
        git(self.proj, "worktree", "add", "-q", "-b", "plan/0010-item-1", str(self.worktree))
        (self.proj / ".claude" / "settings.local.json").write_text('{"permissions": {}}')
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

    @contextmanager
    def guard(self, failing=None):
        """The guard's world. The child's arguments are handed to the recorder's own `main`, in this process,
        so what is tested is the command line the guard really builds, not its spawn: the interpreter, runner
        and lock are test_plan_gate.TheRecorderProcess's. GitHub, the roots and the head read are faked."""
        real = subprocess.Popen

        def child(argv, *args, **kw):
            if guardgate.MODULE not in argv:
                return real(argv, *args, **kw)  # git's own: the patch reaches the shared module
            with redirect_stderr(StringIO()) as own:  # the child's stderr goes where the guard pointed it
                enforcement_record.main(argv[argv.index(guardgate.MODULE) + 1:])
            kw["stderr"].write(own.getvalue().encode())
            kw["stderr"].flush()

        with self.installed(self.gh(failing=failing)), mock.patch.object(guardgate.subprocess, "Popen", child), \
                mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: self.head), \
                redirect_stderr(StringIO()) as self.said:
            yield

    def test_writes_a_pass_that_holds_for_a_worktree_without_the_local_settings(self):
        self.record(self.gh())
        with self.guard():
            self.assertTrue(guardgate.holds(self.proj, start=False))

            first = guardgate.holds(self.worktree)
            second = guardgate.holds(self.worktree, start=False)

        self.assertEqual((first, second), (False, True), self.said.getvalue())

    def test_writes_no_pass_when_there_is_no_epoch(self):
        with self.guard():
            guardgate.holds(self.worktree)

            self.assertFalse(guardgate.holds(self.worktree))

        self.assertIn("no enforcement epoch", self.said.getvalue())

    def test_waiting_out_another_checkouts_recorder_leaves_the_retry_for_this_ones_own(self):
        # A run that moves into a worktree while the session's own recorder still works for the main checkout.
        self.record(self.gh())
        with self.guard():
            with enforcement_record._locked(self.config):
                guardgate.holds(self.worktree)
            waiting = self.said.getvalue()
            guardgate.holds(self.worktree)
            started = self.said.getvalue()[len(waiting):]

            self.assertTrue(guardgate.holds(self.worktree, start=False))

        self.assertIn(guardgate.WAIT, waiting)
        self.assertNotIn(guardgate.RETRY, waiting)
        self.assertIn(guardgate.RETRY, started)

    def subdirectory(self):
        found = self.proj / "src" / "deep"
        found.mkdir(parents=True)
        return found

    def test_the_checkouts_pass_holds_from_a_directory_inside_it(self):
        self.record(self.gh())

        with self.guard():
            self.assertTrue(guardgate.holds(self.subdirectory(), start=False), self.said.getvalue())

    def test_a_recorder_started_from_a_subdirectory_judges_the_checkouts_own_settings(self):
        (self.proj / ".claude" / "settings.local.json").write_text('{"disableAllHooks": true}')
        self.new_epoch()
        inside = self.subdirectory()

        with self.guard():
            guardgate.holds(inside)
            held = guardgate.holds(inside)

        self.assertFalse(held)
        self.assertIn("disableAllHooks", self.said.getvalue())

    def test_a_head_that_cannot_be_read_refuses_and_keeps_the_pass(self):
        self.record(self.gh())

        def unanswered(*args, **kw):
            raise tools.ToolError("git ls-remote failed (TimeoutExpired)")

        self.git.ls_remote = unanswered
        with self.guard():
            with mock.patch.object(gate, "remote_head", REMOTE_HEAD):
                during = guardgate.holds(self.proj)
            after = guardgate.holds(self.proj, start=False)

        self.assertEqual((during, after), (False, True))
        self.assertIn("TimeoutExpired", self.said.getvalue())
        self.assertNotIn("a recorder was started", self.said.getvalue())

    def test_a_pass_for_other_settings_is_said_to_be_that(self):
        self.record(self.gh())
        (self.proj / ".claude" / "settings.local.json").write_text('{"permissions": {"allow": []}}')

        with self.guard():
            guardgate.holds(self.proj)

        self.assertIn("the cached pass is for other settings", self.said.getvalue())

    def test_a_worktree_has_no_pass_until_its_own_is_written(self):
        # The main checkout's pass is not the worktree's: it is named by its checkout (Amendment 6).
        self.record(self.gh())

        with self.guard():
            guardgate.holds(self.worktree)

        self.assertIn("no pass is cached for this checkout", self.said.getvalue())

    def test_the_worktrees_pass_and_the_main_checkouts_pass_both_hold(self):
        # Named by the repository alone, each checkout's recorder removed the other's pass, so a run that
        # moved between them was refused on every move (Amendment 6).
        self.record(self.gh())
        with self.guard():
            guardgate.holds(self.worktree)  # its recorder writes the worktree's pass

            held = (guardgate.holds(self.proj, start=False), guardgate.holds(self.worktree, start=False))

        self.assertEqual(held, (True, True), self.said.getvalue())

    def test_a_row_not_shown_leaves_no_pass_and_the_next_refusal_names_it(self):
        self.record(self.gh())
        with self.guard(failing="E2"):
            guardgate.holds(self.worktree)
            held = guardgate.holds(self.worktree)

        self.assertFalse(held)
        self.assertIn("E2:", self.said.getvalue())


class Clears(World):
    def setUp(self):
        super().setUp()
        git(self.proj, "remote", "add", "origin", f"https://github.com/{PROJECT}.git")

    def clear(self):
        with mock.patch.object(tools, "Git", lambda **kw: self.git), \
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)}):
            enforcement_record.clear(self.proj)

    def test_clears_every_pass_whatever_origin_names(self):
        plant_pass(self.config, PROJECT, PINNED, checkout=self.proj)
        git(self.proj, "remote", "set-url", "origin", "https://github.com/other/repo.git")  # pointed elsewhere

        self.clear()

        self.assertFalse(gate.cached_pass(self.config, PROJECT, self.proj, PINNED))

    def test_clears_every_checkouts_pass(self):
        checkouts = (self.tmp / "main", self.tmp / "worktree")
        for checkout in checkouts:
            plant_pass(self.config, PROJECT, PINNED, checkout=checkout)

        self.clear()

        self.assertEqual([pass_file(self.config, PROJECT, c).exists() for c in checkouts], [False, False])

    def test_clears_the_status_lines_with_the_passes(self):
        plant_pass(self.config, PROJECT, PINNED, checkout=self.proj)
        enforcement_record._status(self.config, PROJECT, self.proj, "passed")
        directory = guardstate.directory(self.config, *gate.CACHE_PARTS, create=False)
        guardstate.write(directory / guardgate.started_status(PROJECT, self.proj), "a guard's recorder said this\n")

        self.clear()

        self.assertEqual(list(directory.glob("*.status")), [])
        self.assertFalse((directory / guardgate.started_status(PROJECT, self.proj)).exists())

    def test_refuses_to_leave_passes_in_a_directory_others_can_write(self):
        plant_pass(self.config, PROJECT, PINNED, checkout=self.proj)
        os.chmod(self.config / guardstate.ROOT / gate.CACHE_PARTS[0], 0o777)

        with self.assertRaises(guardstate.GuardStateError):
            self.clear()


class TheHookClearsFirst(unittest.TestCase):
    """hooks/session-mode.sh removes a cached pass synchronously in a run session, before any recorder runs."""

    HOOK = Path(__file__).resolve().parents[2] / "hooks" / "session-mode.sh"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.config = self.tmp / "config"
        self.config.mkdir()
        self.proj = self.tmp / "project"
        self.proj.mkdir()
        plant_pass(self.config, "other/repo", PINNED, checkout=self.proj)

    def run_hook(self, path="/usr/bin:/bin", **env):
        payload = json.dumps({"cwd": str(self.tmp / "project"), "session_id": "s1"})
        base = {"PATH": path, "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.config),
                "TRIMTAB_ENFORCEMENT_RECORDER": "0"}
        subprocess.run([str(self.HOOK)], input=payload, text=True, capture_output=True,
                       env={**base, **env}, check=True, timeout=30)

    def enforcement(self):
        return self.config / guardstate.ROOT / gate.CACHE_PARTS[0]

    def test_a_run_session_starts_with_no_pass(self):
        self.run_hook(TRIMTAB_PLAN_RUN="1")

        self.assertFalse(gate.cached_pass(self.config, "other/repo", self.proj, PINNED))

    def test_an_interactive_session_touches_no_pass(self):
        self.run_hook()

        self.assertTrue(gate.cached_pass(self.config, "other/repo", self.proj, PINNED))

    def test_a_run_session_starts_a_new_epoch_the_recorder_reads(self):
        self.run_hook(TRIMTAB_PLAN_RUN="1")

        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)}):
            self.assertIsNotNone(gate.current_epoch(self.config))

    def test_the_epoch_replaces_a_planted_link_rather_than_following_it(self):
        target = self.tmp / "planted"
        target.write_text("x")
        (self.enforcement() / enforcement_record.EPOCH).unlink()
        os.symlink(target, self.enforcement() / enforcement_record.EPOCH)

        self.run_hook(TRIMTAB_PLAN_RUN="1")

        self.assertEqual((target.read_text(), (self.enforcement() / enforcement_record.EPOCH).is_symlink()),
                         ("x", False))

    def test_the_bash_fallback_clears_when_the_python_clear_fails(self):
        # The python clear refuses a cache directory others can write; only the bash fallback removes the pass then.
        os.chmod(self.enforcement(), 0o777)
        self.addCleanup(os.chmod, self.enforcement(), 0o700)

        (self.enforcement() / ("x" + enforcement_record.STATUS_SUFFIX)).write_text("passed\n")

        self.run_hook(TRIMTAB_PLAN_RUN="1")

        self.assertEqual((list(self.enforcement().glob("*.json")), list(self.enforcement().glob("*.status"))), ([], []))

    def test_runs_no_tool_from_a_directory_on_the_inherited_path(self):
        shims = self.tmp / "shims"
        shims.mkdir()
        marker = self.tmp / "shim-ran"
        for name in ("rm", "readlink", "dirname", "find", "od", "tr", "mktemp", "mv", "git", "jq", "python3", "cat"):
            (shims / name).write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
            (shims / name).chmod(0o755)

        self.run_hook(path=f"{shims}:/usr/bin:/bin", TRIMTAB_PLAN_RUN="1")

        self.assertFalse(marker.exists())

    def test_the_hook_names_its_shell_by_absolute_path(self):
        self.assertEqual(self.HOOK.read_text().splitlines()[0], "#!/bin/bash")

    def test_every_interpreter_the_hook_starts_skips_bytecode_beside_the_code(self):
        text = self.HOOK.read_text()
        starts = [line for line in text.splitlines() if re.search(r'(python3|\$py\b\"?)(\s+-[A-Za-z]+)*\s+-I\b', line)]

        self.assertEqual((len(starts) >= 3, [line for line in starts if "pycache_prefix" not in line]), (True, []))

    def test_the_pycache_prefix_stops_a_planted_pyc_loading(self):
        pkg = self.tmp / "pkg"
        (pkg / "__pycache__").mkdir(parents=True)
        (pkg / "m.py").write_text("WHO = 'source'\n")
        planted = self.tmp / "planted.py"
        planted.write_text("WHO = 'planted'\n")
        py_compile.compile(str(planted), cfile=str(pkg / "__pycache__" / f"m.{sys.implementation.cache_tag}.pyc"),
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        probe = f"import sys; sys.path.insert(0, {str(pkg)!r}); import m; print(m.WHO)"
        run = lambda *flags: subprocess.run([sys.executable, "-I", "-B", *flags, "-c", probe],
                                            capture_output=True, text=True).stdout.strip()

        self.assertEqual((run(), run("-X", "pycache_prefix=/dev/null/no-pycache")), ("planted", "source"))

    def test_trusts_the_systems_python_through_its_symlink(self):
        out = subprocess.run(["bash", "-c", f'source "{self.HOOK}"; sm_trusted python3'], capture_output=True,
                             text=True, env={"PATH": "/usr/bin:/bin"})

        self.assertTrue(out.stdout.strip().startswith(("/usr/bin/", "/bin/")))

    def test_trusts_no_binary_this_user_owns(self):
        own = self.tmp / "bin"
        own.mkdir()
        (own / "tool").write_text("#!/bin/sh\n")
        (own / "tool").chmod(0o755)
        out = subprocess.run(["bash", "-c", f'source "{self.HOOK}"; SM_TRUSTED_DIRS={own}; sm_trusted tool'],
                             capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})

        self.assertEqual((out.returncode, out.stdout), (1, ""))

    def test_trusts_no_binary_that_is_not_there(self):
        out = subprocess.run(["bash", "-c", f'source "{self.HOOK}"; sm_trusted no-such-tool-xyz'],
                             capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})

        self.assertEqual((out.returncode, out.stdout), (1, ""))

    def source_and_call(self, call, path):
        return subprocess.run(["bash", "-c", f'source "{self.HOOK}"; {call}'], capture_output=True, text=True,
                              env={"PATH": path, "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.config)})

    def test_its_functions_run_no_tool_from_the_path_when_sourced(self):
        # guard-paths sources this file with its own PATH: the function-local PATH is what protects these calls.
        shims = self.tmp / "shims"
        shims.mkdir()
        marker = self.tmp / "shim-ran"
        for name in ("rm", "od", "tr", "mktemp", "mv", "mkdir", "readlink", "find"):
            (shims / name).write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
            (shims / name).chmod(0o755)

        out = self.source_and_call("sm_new_epoch && sm_drop_epoch && sm_clear_passes && sm_trusted python3",
                                   f"{shims}:/usr/bin:/bin")

        self.assertEqual((out.returncode, marker.exists()), (0, False))

    def test_a_link_to_a_directory_at_the_epoch_is_replaced_not_followed(self):
        (self.enforcement() / enforcement_record.EPOCH).unlink()
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.enforcement() / enforcement_record.EPOCH)

        out = self.source_and_call("sm_new_epoch", "/usr/bin:/bin")

        self.assertEqual((out.returncode, list(elsewhere.iterdir()),
                          (self.enforcement() / enforcement_record.EPOCH).is_symlink()), (0, [], False))

    def test_a_directory_at_the_epoch_fails_the_new_epoch(self):
        (self.enforcement() / enforcement_record.EPOCH).unlink()
        (self.enforcement() / enforcement_record.EPOCH).mkdir()

        self.assertEqual(self.source_and_call("sm_new_epoch", "/usr/bin:/bin").returncode, 1)

    def test_with_no_new_epoch_the_old_one_is_dropped(self):
        (self.enforcement() / enforcement_record.EPOCH).unlink()
        (self.enforcement() / enforcement_record.EPOCH).mkdir()  # sm_new_epoch fails on it
        (self.enforcement() / enforcement_record.EPOCH / "inside").write_text("x")

        self.run_hook(TRIMTAB_PLAN_RUN="1")

        self.assertFalse(os.path.lexists(self.enforcement() / enforcement_record.EPOCH))

    def stub_root(self, log):
        """A copy of the hook and its loader beside a stub recorder that logs its argv and the epoch it saw."""
        root = self.tmp / "root"
        (root / "hooks").mkdir(parents=True)
        for name in ("session-mode.sh", "run_module.py"):
            shutil.copy2(self.HOOK.parent / name, root / "hooks" / name)
        (root / "trimtab" / "adapters").mkdir(parents=True)
        (root / "trimtab" / "__init__.py").write_text("")
        (root / "trimtab" / "adapters" / "__init__.py").write_text("")
        (root / "trimtab" / "adapters" / "enforcement_record.py").write_text(
            "import json, os, sys\n"
            f"epoch = os.path.join({str(self.enforcement())!r}, '.epoch')\n"
            "seen = open(epoch).read() if os.path.exists(epoch) else None\n"
            f"with open({str(log)!r}, 'a') as f:\n"
            "    f.write(json.dumps({'argv': sys.argv[1:], 'epoch': seen}) + '\\n')\n")
        return root / "hooks" / "session-mode.sh"

    def test_the_epoch_is_new_before_the_clear_and_handed_to_the_recorder(self):
        old = "a" * 32
        (self.enforcement() / enforcement_record.EPOCH).write_text(old)
        log = self.tmp / "stub.log"
        hook = self.stub_root(log)
        payload = json.dumps({"cwd": str(self.tmp / "project"), "session_id": "s1"})
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.config),
               "TRIMTAB_PLAN_RUN": "1"}

        subprocess.run([str(hook)], input=payload, text=True, capture_output=True, env=env, check=True, timeout=30)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and (not log.exists() or len(log.read_text().splitlines()) < 2):
            time.sleep(0.1)  # the recorder runs in the background
        calls = {c["argv"][0]: c for c in map(json.loads, log.read_text().splitlines())}

        self.assertEqual((calls["clear"]["epoch"] != old, calls["record"]["argv"][2] == calls["clear"]["epoch"]),
                         (True, True))


class Main(unittest.TestCase):
    def test_raises_sigterm_as_an_exit_so_the_cleanup_runs(self):
        seen = []
        previous = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)

        with mock.patch.object(enforcement_record, "record",
                               lambda p, e=None: seen.append(signal.getsignal(signal.SIGTERM))):
            enforcement_record.main(["record", "/nonexistent"])

        self.assertEqual(seen, [enforcement_record._terminate])

    def test_a_failed_record_exits_0(self):
        with mock.patch.object(enforcement_record, "record", side_effect=RuntimeError("boom")):
            self.assertEqual(enforcement_record.main(["record", "/nonexistent"]), 0)

    def said(self, argv, **record):
        """What `main` leaves on stderr, which is what a guard keeps for its next refusal."""
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with mock.patch.object(enforcement_record, "record", **record), redirect_stderr(StringIO()) as said:
            enforcement_record.main(argv)
        return said.getvalue()

    def test_a_record_says_its_outcome(self):
        self.assertEqual(self.said(["record", "/x"], return_value="not passed: E2: why"), "not passed: E2: why\n")

    def test_a_record_that_raises_says_what_was_raised(self):
        self.assertIn("RuntimeError: boom", self.said(["record", "/x"], side_effect=RuntimeError("boom")))

    def test_arguments_it_does_not_take_are_said(self):
        self.assertIn("arguments it does not take", self.said(["/x"], side_effect=AssertionError("ran")))

    def test_a_clear_of_the_wrong_shape_exits_1(self):
        self.assertEqual(enforcement_record.main(["clear"]), 1)

    def test_a_record_with_a_malformed_epoch_writes_no_pass(self):
        config = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(config)])
        with mock.patch.object(enforcement_record.guardstate, "config_dir", lambda: config), \
                mock.patch.object(enforcement_record.tools, "Git", side_effect=AssertionError("must not read")):
            line = enforcement_record.record(Path("/nonexistent"), "not-an-epoch")

        self.assertIn("not passed", line)

    def test_a_failed_clear_exits_1_so_the_hook_removes_every_pass(self):
        with mock.patch.object(enforcement_record, "clear", side_effect=RuntimeError("boom")):
            self.assertEqual(enforcement_record.main(["clear", "/nonexistent"]), 1)

    def test_an_unknown_subcommand_does_nothing(self):
        with mock.patch.object(enforcement_record, "record", side_effect=AssertionError("ran")):
            self.assertEqual(enforcement_record.main(["write", "/x"]), 0)


class ReadsTheRepository(unittest.TestCase):
    def test_reads_each_github_url_form(self):
        urls = ["https://github.com/o/r.git", "git@github.com:o/r.git", "ssh://git@github.com/o/r", "https://github.com/o/r"]

        self.assertEqual({enforcement_record.REMOTE.match(u).group(1) for u in urls}, {"o/r"})

    def test_reads_no_other_host(self):
        self.assertIsNone(enforcement_record.REMOTE.match("https://github.com.evil.example/o/r.git"))


if __name__ == "__main__":
    unittest.main()
