"""E21: the guards obey the gate (ADR 0063 §3).

In a run session, unless the enforcement cache holds a pass for the current key, guard-paths refuses
every Edit, Write, MultiEdit and NotebookEdit and every Bash command except `trimtab check-enforcement`
as the whole command, and guard-github refuses everything that reaches GitHub. A guard that finds no
pass starts the recorder, at most one at a time.
"""

import errno
import fcntl
import json
import os
import signal
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

import plan_fixture
from instance_fixture import make_instance
from test_planchecks import BRANCH, H1
from trimtab import guardstate, roots
from trimtab.adapters import enforcement_record, guard_github, plan_gate
from trimtab.enforcement import gate, guardgate, tools

ALLOW, BLOCK = plan_gate.ALLOW, plan_gate.BLOCK
CWD = "/work"


def payload(tool="Write", command=None, cwd=CWD):
    found = {"tool_name": tool, "cwd": cwd, "tool_input": {}}
    if command is not None:
        found["tool_input"] = {"command": command}
    elif tool in plan_gate.WRITE_TOOLS:
        found["tool_input"] = {"file_path": "/work/src/a.py"}
    return found


class ReportsOnly(unittest.TestCase):
    """The one command a run may make while the gate fails: the installed bin/trimtab, by its path."""

    def setUp(self):
        self.code = roots.code_root()
        self.installed = (self.code / "bin" / "trimtab").resolve()

    def test_the_installed_binary_named_by_a_path_is_allowed(self):
        for command in (f"{self.installed} check-enforcement",
                        f"{self.installed} check-enforcement --repository owner/proj",
                        "bin/trimtab check-enforcement --repo ."):
            with self.subTest(command):
                self.assertTrue(plan_gate.reports_only(command, self.code))

    def test_only_the_subcommands_own_options_and_their_values_may_follow(self):
        for tail in ("--repository owner/proj", "--repo . --repository owner/proj", "--instance /x",
                     "--repository=owner/proj"):
            with self.subTest(tail):
                self.assertTrue(plan_gate.reports_only(f"{self.installed} check-enforcement {tail}", self.code))
        # --server is CI's, and bin/trimtab takes its programs from PATH there: a run may not name it.
        for tail in ("extra", "--bogus", "--repo", "--repo --server", "--server", "--server extra", "--server=1",
                     "--repo . --server", "-x",
                     "--serv", "--repository a b"):
            with self.subTest(tail):
                self.assertFalse(plan_gate.reports_only(f"{self.installed} check-enforcement {tail}",
                                                        self.code))

    def test_another_binary_of_the_same_name_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            planted = Path(tmp) / "trimtab"
            planted.write_text("#!/bin/sh\nexit 0\n")
            planted.chmod(0o755)

            for command in (f"{planted} check-enforcement", "./trimtab check-enforcement",
                            "trimtab check-enforcement"):
                with self.subTest(command):
                    self.assertFalse(plan_gate.reports_only(command, Path(tmp)))

    def test_a_name_bash_reads_differently_is_not_though_a_link_there_resolves_to_the_binary(self):
        # Each name, taken literally, is a link to the installed file; bash would look it up on PATH, expand
        # it or unquote it, and run something else.
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("trimtab", "~/trimtab", "~root/trimtab", "x=1/trimtab", "b*/trimtab", "b?/trimtab",
                         "[b]/trimtab", "{a,b}/trimtab", "#a/trimtab", "!a/trimtab"):
                link = Path(tmp) / name
                link.parent.mkdir(exist_ok=True)
                link.symlink_to(self.installed)
                for spelt in (name, f"'{name}'", f'"{name}"'):
                    with self.subTest(spelt):
                        self.assertFalse(plan_gate.reports_only(f"{spelt} check-enforcement", Path(tmp)))

    def test_the_installed_path_quoted_or_indented_is_not(self):
        # guard-paths drops the first word as typed, so the word judged must be exactly that text.
        for command in (f"'{self.installed}' check-enforcement", f'"{self.installed}" check-enforcement',
                        f" {self.installed} check-enforcement"):
            with self.subTest(command):
                self.assertFalse(plan_gate.reports_only(command, self.code))

    def test_an_argument_bash_would_not_read_as_typed_is_not(self):
        # `--repo {.,--server}` is one value here and two words to bash, the second of which keeps the caller's PATH.
        for value in ("{.,--server}", "?-server", "[-]-server", "*", "~", "!x", "'a b'", '"."', "a\\ --server", "#x"):
            for tail in (f"--repo {value}", f"--repo={value}"):
                with self.subTest(tail):
                    self.assertFalse(plan_gate.reports_only(f"{self.installed} check-enforcement {tail}", self.code))

    def test_a_carriage_return_after_the_subcommand_is_not(self):
        for tail in ("\r", "\r--repo ."):
            with self.subTest(tail):
                self.assertFalse(plan_gate.reports_only(f"{self.installed} check-enforcement{tail}", self.code))

    def test_anything_more_than_the_report_is_not(self):
        destructive = f"{self.installed} check-enforcement && " + "rm -" + "rf /"
        for command in (destructive, f"{self.installed} check-enforcement; echo hi",
                        f"{self.installed} registry", f"echo {self.installed} check-enforcement",
                        f"{self.installed}", f"{self.installed} check-enforcement $(touch /work/x)",
                        f"{self.installed} check-enforcement | tee out",
                        f"{self.installed} check-enforcement > out",
                        f"x=1 {self.installed} check-enforcement",
                        f"{self.installed} check-pr --body-file b"):
            with self.subTest(command):
                self.assertFalse(plan_gate.reports_only(command, self.code))


def stable_install():
    """Patches that fix the install digest, applied wherever a test arms a pass and wherever it checks one.

    The digest covers every file under `hooks/` and `trimtab/`, and a fresh checkout has no `__pycache__`:
    Python writes `.pyc` files as the test imports modules, so a digest taken before and after differs and a
    pass armed first never holds. CI failed on exactly that while the suite passed in a populated tree. The
    key's other elements (lock, base, head) stay real; the digest's own binding is tested in test_enforcement_gate."""
    return [mock.patch.object(gate, "snapshot", lambda *a, **kw: object()),
            mock.patch.object(gate, "install_digest", lambda install: "d" * 64)]


class RealGate:
    """A real enforcement cache, armed or not, so a case is decided by `guardgate.holds` itself.

    Nothing here stands in for the decision: a refusal comes from a config directory with no pass, and an
    allow from one holding a pass for the current key — which is what makes the manifest's mutation test
    bite for both halves of E21 (ADR 0063 §2, §3)."""

    REPOSITORY = "SeaWalsh1980/trimtab-core"

    def __init__(self, case, *, armed: bool):
        self.tmp = Path(tempfile.mkdtemp())
        case.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.config = self.tmp / "config"
        self.config.mkdir(mode=0o700)
        self.code = roots.code_root()
        self.instance = make_instance(self.tmp)
        self.head = "d" * 40
        self.armed = armed
        self.project = self.code if armed else self.tmp  # outside a checkout there is no origin: no pass
        self.pinned = ("e" * 40, gate.head_of(self.code))
        if armed:
            patches = stable_install()
            for patch in patches:
                patch.start()
            try:
                armed_key = gate.pinned_key(self.REPOSITORY, self.project, self.instance, self.code,
                                            self.config, head=self.head, pinned=self.pinned)
            finally:
                for patch in reversed(patches):
                    patch.stop()
            directory = gate.guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
            gate.guardstate.write(directory / gate.EPOCH, "f" * 32)
            gate.record_pass(self.config, self.REPOSITORY, self.project, armed_key, "f" * 32)

    def patches(self):
        env = {"CLAUDE_CONFIG_DIR": str(self.config), "TRIMTAB_INSTANCE": str(self.instance),
               "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/root")}
        out = [mock.patch.dict(os.environ, env, clear=True)]
        if self.armed:  # the one read that would go to the network
            out.append(mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: self.head))
            out.extend(stable_install())
        return out


class GuardPathsHalf(unittest.TestCase):
    def decide(self, load, holds=False):
        """`holds` says whether a real pass is armed; `guardgate.holds` itself then decides."""
        found = RealGate(self, armed=holds)
        load = {**load, "cwd": str(found.project)}
        patches = found.patches()
        for patch in patches:
            patch.start()
        try:
            return plan_gate.decide(load)
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_every_write_tool_is_refused_while_the_gate_fails(self):
        for tool in plan_gate.WRITE_TOOLS:
            with self.subTest(tool):
                code, message = self.decide(payload(tool=tool))

                self.assertEqual(code, BLOCK)
                self.assertIn("E21", message)

    def test_every_bash_command_but_the_report_is_refused(self):
        for command in ("ls", "git status", "cat README.md", "python3 -c pass"):
            with self.subTest(command):
                self.assertEqual(self.decide(payload(tool="Bash", command=command))[0], BLOCK)

        report = f"{(roots.code_root() / 'bin' / 'trimtab').resolve()} check-enforcement"
        self.assertEqual(self.decide(payload(tool="Bash", command=report,
                                             cwd=str(roots.code_root())))[0], plan_gate.REPORT)

    def test_a_passing_gate_allows_the_call(self):
        self.assertEqual(self.decide(payload(), holds=True)[0], ALLOW)
        self.assertEqual(self.decide(payload(tool="Bash", command="ls"), holds=True)[0], ALLOW)

    def test_a_tool_neither_the_row_nor_this_tightening_names_is_not_judged(self):
        for tool in ("Read", "Glob", "Grep", "WebFetch"):
            with self.subTest(tool):
                self.assertEqual(self.decide(payload(tool=tool))[0], ALLOW)

    def test_a_review_pass_is_refused_too_while_the_gate_fails(self):
        # Tighter than E21's own list: a round minted while the gate fails would count for E10, E11
        # and E23 (ADR 0063 Amendment 3).
        code, message = self.decide(payload(tool="Skill"))

        self.assertEqual(code, BLOCK)
        self.assertIn("E21", message)

    def test_a_review_pass_with_the_gate_passed_needs_no_resume_check(self):
        self.assertEqual(self.decide(payload(tool="Skill"), holds=True)[0], ALLOW)

    def test_a_call_whose_checkout_cannot_be_read_blocks(self):
        for cwd in ("relative", "", None):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.decide(payload(cwd=cwd))[0], BLOCK)

    def test_a_bash_command_that_is_not_a_string_blocks(self):
        load = {"tool_name": "Bash", "cwd": CWD, "tool_input": {"command": ["ls"]}}

        self.assertEqual(self.decide(load)[0], BLOCK)


class TheResumeCheckOnEveryWrite(unittest.TestCase):
    """E13 through the real `planacts.resume_ok`: the plan-run layer makes no write on a branch whose
    resume check has not passed for its head.

    Each case is judged by what the guard answers, never by which function it called (TST-2)."""

    def setUp(self):
        plan_fixture.set_up()
        self.addCleanup(plan_fixture.tear_down)
        self.branch, self.ledger = plan_fixture.own_part(self)

    NO_BRANCH = object()  # `branch=None` means "this test's own part"; this one means git named none

    def decide(self, load, branch=None, facts=None, scope_ok=True, unreadable=True, by_dir=None):
        from test_planchecks import AGENT, MB, FakeFacts
        from trimtab import planacts, planguard, planreview, planscope

        events = (planreview.Activity(MB, H1, AGENT, "2026-11-12T11:00:00Z"),)
        found = facts if facts is not None else FakeFacts(
            branch_commits=(H1,), activity=events, merge_base=MB,
            push_commits={(MB, H1): frozenset({H1})})
        named = None if branch is self.NO_BRANCH else (self.branch if branch is None else branch)

        class Stub:
            def __init__(self, where):
                self.cwd, self.facts, self.plan_run = where, found, True

            def head_branch(self, cwd=None):
                for prefix, found_branch in (by_dir or {}).items():
                    if str(cwd) == prefix or str(cwd).startswith(prefix + "/"):
                        return found_branch
                return named

            def branch_unreadable(self, cwd=None):
                return unreadable

        result = planscope.Result(planscope.Ref.PLAN, plan_fixture.PLAN,
                                  () if scope_ok else ("src/x.py: outside",))
        with mock.patch.object(plan_gate.planguard, "PlanSupport", Stub), \
                mock.patch.object(guardgate, "holds", lambda *a, **kw: True), \
                mock.patch.object(planacts.planscope, "check", lambda *a, **kw: result), \
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(plan_fixture._state["config"])}):
            return plan_gate.decide(load)

    def test_a_write_whose_history_the_ledger_vouches_for_is_allowed(self):
        self.ledger.push(self.branch, "a" * 40, H1, run_env="1")

        self.assertEqual(self.decide(payload())[0], ALLOW)

    def test_a_write_the_resume_check_refuses_is_refused(self):
        code, message = self.decide(payload())  # no ledger entry covers the branch's commit

        self.assertEqual(code, BLOCK)
        self.assertIn("E13", message)

    def test_a_diff_outside_the_plans_scope_refuses_the_write(self):
        self.ledger.push(self.branch, "a" * 40, H1, run_env="1")

        code, message = self.decide(payload(), scope_ok=False)

        self.assertEqual(code, BLOCK)
        self.assertIn("E13", message)

    def test_a_branch_that_is_not_a_plan_part_is_allowed_with_no_resume_read(self):
        from test_planchecks import FakeFacts

        self.assertEqual(self.decide(payload(), branch="feat/x", facts=FakeFacts(raises="activity"))[0],
                         ALLOW)

    def test_a_file_written_in_another_checkout_of_a_plan_branch_is_judged_there(self):
        # E13 followed `cwd` alone, so an Edit of a file in a worktree or sibling clone sitting on a plan
        # branch went unjudged while the session stood on another branch (CI review).
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        (tmp / "here").mkdir()
        (tmp / "other" / "src").mkdir(parents=True)
        load = {"tool_name": "Write", "cwd": str(tmp / "here"),
                "tool_input": {"file_path": str(tmp / "other" / "src" / "new.py")}}
        branches = {str(tmp / "here"): "main", str(tmp / "other"): self.branch}

        code, message = self.decide(load, by_dir=branches)  # nothing in the ledger covers that branch

        self.assertEqual(code, BLOCK)
        self.assertIn("E13", message)

    def test_a_file_in_the_sessions_own_checkout_is_judged_by_that_checkout(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        (tmp / "here" / "src").mkdir(parents=True)
        load = {"tool_name": "Edit", "cwd": str(tmp / "here"),
                "tool_input": {"file_path": str(tmp / "here" / "src" / "a.py")}}

        self.assertEqual(self.decide(load, by_dir={str(tmp / "here"): "main"})[0], ALLOW)

    def test_a_file_in_another_checkout_on_an_ordinary_branch_is_allowed(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(tmp)])
        (tmp / "here").mkdir()
        (tmp / "other").mkdir()
        load = {"tool_name": "Write", "cwd": str(tmp / "here"),
                "tool_input": {"file_path": str(tmp / "other" / "new.py")}}

        code, _ = self.decide(load, by_dir={str(tmp / "here"): "main", str(tmp / "other"): "feat/x"})

        self.assertEqual(code, ALLOW)

    def test_a_report_command_is_refused_when_the_payload_gives_no_usable_directory(self):
        # `reports_only` used to resolve it against the hook process's own directory first.
        report = f"{(roots.code_root() / 'bin' / 'trimtab').resolve()} check-enforcement"
        for cwd in ("relative", "", None):
            with self.subTest(cwd=cwd):
                load = {"tool_name": "Bash", "tool_input": {"command": report}, "cwd": cwd}

                self.assertEqual(self.decide(load)[0], BLOCK)

    def test_a_detached_head_is_no_plan_branch_and_judges_nothing(self):
        # CI checks a pull request out detached, and so does a bisect; refusing it would stop a run from
        # running even the command that switches back. File writes off a plan branch are guard-paths'
        # own refusal (ADR 0041), and a git that fails to answer still refuses, below.
        from test_planchecks import FakeFacts

        code, _ = self.decide(payload(), branch=self.NO_BRANCH, unreadable=False,
                              facts=FakeFacts(raises="activity"))

        self.assertEqual(code, ALLOW)

    def test_a_checkout_whose_branch_cannot_be_read_refuses_in_a_run(self):
        code, message = self.decide(payload(), branch=self.NO_BRANCH)

        self.assertEqual(code, BLOCK)
        self.assertIn("cannot be read", message)


OWN_PROJECT = object()  # the call names the project's own directory


class GuardGithubHalf(unittest.TestCase):
    def decide(self, command, holds=False, run=True, branch=BRANCH, where=OWN_PROJECT):
        from test_guard_github_plan_acts import GIT, HEAD_REF, PUSH_REF, answered_facts
        from trimtab import planguard

        answers = {**GIT, HEAD_REF: f"{branch}\n", PUSH_REF: f"refs/remotes/origin/{branch}\n"}

        def git(cwd, *args):
            return answers[args]

        found = RealGate(self, armed=holds)
        plan = planguard.PlanSupport(found.project, environ={"TRIMTAB_PLAN_RUN": "1"} if run else {},
                                     facts=answered_facts(), git=git)
        patches = found.patches()
        for patch in patches:
            patch.start()
        try:
            return guard_github.decide({"tool_name": "Bash",
                                        "cwd": str(found.project) if where is OWN_PROJECT else where,
                                        "tool_input": {"command": command}}, plan)
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_a_run_reaches_github_with_nothing_while_the_gate_fails(self):
        for command in ("gh pr view 7", "gh api repos/owner/proj", f"git push origin {BRANCH}"):
            with self.subTest(command):
                code, message = self.decide(command)

                self.assertEqual(code, guard_github.BLOCK)
                self.assertIn("E21", message)

    def test_an_interactive_session_is_not_this_rows_business(self):
        # No flag and no plan/* branch: a plan/* branch alone makes it a run (ADR 0041's signals).
        self.assertEqual(self.decide("gh pr view 7", run=False, branch="feature/x")[0],
                         guard_github.ALLOW)

    def test_a_plan_branch_without_the_flag_is_judged_as_a_run(self):
        code, message = self.decide("gh pr view 7", run=False)

        self.assertEqual(code, guard_github.BLOCK)
        self.assertIn("E21", message)

    def test_a_passing_gate_lets_the_rows_decide(self):
        self.assertEqual(self.decide("gh pr view 7", holds=True)[0], guard_github.ALLOW)

    def test_the_report_is_not_excepted_where_the_call_names_no_directory(self):
        # As guard-paths: a relative path must not be resolved against the hook process's own directory.
        code = roots.code_root()
        for where in ("relative", "", None):
            for command in ("bin/trimtab check-enforcement", f"{(code / 'bin/trimtab').resolve()} check-enforcement"):
                with self.subTest(where=where, command=command), \
                        mock.patch.object(guard_github.os, "getcwd", lambda: str(code)):
                    self.assertEqual(self.decide(command, where=where)[0], guard_github.BLOCK)


class TheRefusalsNextStep(unittest.TestCase):
    """A blocked run acts on the refusal's text alone, so what it says to do must be possible and right."""

    def messages(self):
        load = payload()
        _, paths = GuardPathsHalf.decide(self, load)
        _, github = GuardGithubHalf.decide(self, "gh pr view 7")
        return {"guard-paths": paths, "guard-github": github}

    def test_each_gives_each_verdict_its_own_action(self):
        # TheRecorderProcess shows that `holds` gives exactly one of the three for each cause.
        for guard, message in self.messages().items():
            with self.subTest(guard):
                stop, retry, wait = (message.split(f"`{verdict}`: ")[1].split(". ")[0]
                                     for verdict in (guardgate.STOP, guardgate.RETRY, guardgate.WAIT))

                self.assertTrue(stop.startswith("stop now"), stop)
                self.assertIn("check-enforcement", retry)
                self.assertTrue(retry.endswith("make the same call once more"), retry)
                self.assertIn("up to five times", wait)
                self.assertIn("does not use up the one retry", wait)

    def test_each_says_whose_name_to_give_where_none_is_shown(self):
        for guard, message in self.messages().items():
            with self.subTest(guard):
                self.assertIn("or this checkout's own if none is named", message)

    def test_each_says_which_verdict_wins_where_both_guards_refuse(self):
        for guard, message in self.messages().items():
            with self.subTest(guard):
                self.assertIn(f"`{guardgate.STOP}` wins over `{guardgate.WAIT}`, and that over `{guardgate.RETRY}`",
                              message)

    def test_each_gives_the_run_a_way_to_wait_that_is_not_refused(self):
        for guard, message in self.messages().items():
            with self.subTest(guard):
                self.assertIn("`sleep` is refused", message)

    def test_the_command_each_gives_is_the_one_the_gate_allows(self):
        for guard, message in self.messages().items():
            with self.subTest(guard):
                command = report_in(message)

                self.assertTrue(plan_gate.reports_only(command, Path("/")), command)
                self.assertIn("--repository ", command)

    def test_each_ends_in_stopping_whatever_the_report_says(self):
        for guard, message in self.messages().items():
            with self.subTest(guard):
                last = message[message.index("Refused again after that: stop"):]

                self.assertIn("even if it shows every row", last)
                self.assertNotIn("git fetch", last)  # the report fetches for itself (Amendment 8)

    def test_with_no_report_command_the_next_step_still_ends_in_stopping(self):
        for report in (None, Path("/a base/bin/trimtab")):  # the second is a path the gate would refuse
            with self.subTest(report), mock.patch.object(guardgate, "installed_report", lambda: report):
                message = guardgate.next_steps("HOOK_ALLOW_X")

                self.assertNotIn("check-enforcement", message)
                self.assertIn("Refused again after that: stop", message)

    def test_each_names_the_narrowest_override_of_its_own_half(self):
        found = self.messages()

        self.assertIn("HOOK_ALLOW_HARNESS=1", found["guard-paths"])  # HOOK_ALLOW_PATHS lifts the deny lists too
        self.assertNotIn("HOOK_ALLOW_PATHS", found["guard-paths"])
        self.assertIn("HOOK_ALLOW_GITHUB=1", found["guard-github"])

    def test_each_says_what_else_its_override_lifts(self):
        found = self.messages()

        for lifted in ("the write allowlist", "harness files", "the plan's write scope", "the resume check (E13)",
                       "the Bash-write detector"):
            self.assertIn(lifted, found["guard-paths"])
        self.assertIn("every other guard-github rule", found["guard-github"])


def report_in(message):
    """The report command a refusal's text gives, which it quotes in backticks."""
    return next(part for part in message.split("`") if "check-enforcement" in part)


REPOSITORY = "owner/proj"
STARTED, RUNNING, FAILED = guardgate.Outcome.STARTED, guardgate.Outcome.RUNNING, guardgate.Outcome.FAILED


class TheRecorderStart(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.tmp), guardgate.SWITCH: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_recorder_is_started_and_a_second_is_not_while_it_holds_the_start_lock(self):
        started = []

        class Fake:
            def __init__(self, argv, **kw):
                started.append(argv)

        with mock.patch.object(guardgate.subprocess, "Popen", Fake):
            first = guardgate.start_recorder(self.tmp, REPOSITORY)

        self.assertEqual(first.outcome, STARTED)
        self.assertEqual(len(started), 1)
        self.assertIn(guardgate.MODULE, started[0])

    def test_the_start_lock_is_held_for_the_recorders_life_so_a_second_is_not_started(self):
        # The child inherits the lock, so a refused call that arrives while it still runs finds it held
        # (the lock used to be released the moment the child was spawned, so each refused call started
        # another recorder; review round 3). Closing the child's copy frees it again.
        import fcntl
        children = []

        class Child:
            def __init__(self, argv, **kw):
                children.append([os.dup(fd) for fd in kw["pass_fds"]])

        with mock.patch.object(guardgate.subprocess, "Popen", Child):
            first = guardgate.start_recorder(self.tmp, REPOSITORY)
            second = guardgate.start_recorder(self.tmp, REPOSITORY)

        self.assertEqual((first.outcome, second.outcome, len(children)), (STARTED, RUNNING, 1))
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=False)
        probe = os.open(directory / guardgate.START_LOCK, os.O_RDWR)
        self.addCleanup(os.close, probe)
        with self.assertRaises(OSError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # held by the child's copy
        for fd in children[0]:
            os.close(fd)
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the child is gone: free again

    def test_a_recorder_that_cannot_be_spawned_leaves_no_lock_behind(self):
        import fcntl

        def broken(argv, **kw):
            raise OSError("no such interpreter")

        with mock.patch.object(guardgate.subprocess, "Popen", broken):
            found = guardgate.start_recorder(self.tmp, REPOSITORY)

        self.assertEqual(found.outcome, FAILED)
        self.assertIn("no such interpreter", found.detail)
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=False)
        left = guardgate.last_reasons(self.tmp, REPOSITORY, self.tmp)  # what the next refusal relays: no recorder died
        self.assertEqual(left, ["the recorder could not be started (OSError)"])
        probe = os.open(directory / guardgate.START_LOCK, os.O_RDWR)
        self.addCleanup(os.close, probe)
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_start_the_lock_refuses_starts_nothing(self):
        import fcntl

        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        handle = os.open(directory / guardgate.START_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = []

        with mock.patch.object(guardgate.subprocess, "Popen", lambda *a, **kw: started.append(a)):
            self.assertEqual(guardgate.start_recorder(self.tmp, REPOSITORY).outcome, RUNNING)

        self.assertEqual(started, [])

    def test_a_cache_that_is_not_private_is_a_failed_start_not_a_running_recorder(self):
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        os.chmod(directory, 0o777)

        self.assertEqual(guardgate.start_recorder(self.tmp, REPOSITORY).outcome, FAILED)

    def test_a_recorder_lock_that_cannot_be_probed_is_a_failed_start(self):
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        (directory / guardgate.RECORDER_LOCK).symlink_to(self.tmp / "elsewhere")

        self.assertEqual(guardgate.start_recorder(self.tmp, REPOSITORY).outcome, FAILED)

    def test_the_operators_switch_stops_a_guards_start_too(self):
        started = []
        with mock.patch.object(guardgate.subprocess, "Popen", lambda *a, **kw: started.append(a)):
            found = guardgate.start_recorder(self.tmp, REPOSITORY, {"TRIMTAB_ENFORCEMENT_RECORDER": "0"})

        self.assertEqual((found.outcome, started), (FAILED, []))
        self.assertIn("TRIMTAB_ENFORCEMENT_RECORDER", found.detail)

    def test_a_project_with_no_origin_is_no_pass(self):
        self.assertFalse(guardgate.holds(self.tmp, start=False))

    def test_a_recorder_holding_only_the_cache_lock_is_running(self):
        # The session-mode hook's recorder takes that lock and not the start lock.
        started = []
        with enforcement_record._locked(self.tmp), \
                mock.patch.object(guardgate.subprocess, "Popen", lambda *a, **kw: started.append(a)):
            found = guardgate.start_recorder(self.tmp, REPOSITORY)

        self.assertEqual((found.outcome, started), (RUNNING, []))

    def test_a_base_with_no_runner_is_a_failed_start(self):
        with mock.patch.object(guardgate.roots, "code_root", lambda: self.tmp):
            found = guardgate.start_recorder(self.tmp, REPOSITORY)

        self.assertEqual((found.outcome, found.retry), (FAILED, False))
        self.assertIn(guardgate.RUNNER, found.detail)

    def test_a_failed_start_is_worth_a_retry_only_where_the_fault_may_pass(self):
        def failing(err):
            def popen(*args, **kw):
                raise err
            return mock.patch.object(guardgate.subprocess, "Popen", popen)

        for err, retry in ((OSError(errno.EAGAIN, "busy"), True), (PermissionError(errno.EACCES, "no"), False)):
            with self.subTest(err), failing(err):
                self.assertEqual(guardgate.start_recorder(self.tmp, REPOSITORY).retry, retry)
        with mock.patch.object(guardgate.tools, "trusted", side_effect=tools.ToolError("no python3")):
            self.assertFalse(guardgate.start_recorder(self.tmp, REPOSITORY).retry)

    def test_a_link_planted_at_the_start_lock_is_not_worth_a_retry(self):
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        (directory / guardgate.START_LOCK).symlink_to(self.tmp / "elsewhere")

        found = guardgate.start_recorder(self.tmp, REPOSITORY)

        self.assertEqual((found.outcome, found.retry), (FAILED, False))

    def test_a_lock_that_fails_for_another_reason_is_not_called_a_running_recorder(self):
        real = guardgate.fcntl.flock

        def flock(handle, how):
            if os.path.samestat(os.fstat(handle), os.stat(directory / guardgate.RECORDER_LOCK)):
                raise OSError(errno.ENOLCK, "no locks available")
            return real(handle, how)

        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        (directory / guardgate.RECORDER_LOCK).touch(mode=0o600)
        with mock.patch.object(guardgate.fcntl, "flock", flock):
            self.assertEqual(guardgate.start_recorder(self.tmp, REPOSITORY).outcome, FAILED)

    def test_a_recorder_is_stopped_at_its_time_limit(self):
        # It holds both locks for its life, so one that never ends would keep every later one from starting.
        code = self.tmp / "code"
        (code / "hooks").mkdir(parents=True)
        (code / "hooks" / guardgate.RUNNER).write_text("import time\ntime.sleep(60)\n")
        with mock.patch.object(guardgate.roots, "code_root", lambda: code), \
                mock.patch.object(guardgate, "RECORDER_SECONDS", 1):
            guardgate.start_recorder(self.tmp, REPOSITORY)
            for _ in range(100):
                if guardgate.start_recorder(self.tmp, "owner/other").outcome is not RUNNING:
                    return
                time.sleep(0.1)

        self.fail("the recorder was still running after ten times its limit")

    def test_a_directory_with_no_github_project_says_not_to_retry(self):
        subprocess.run(["git", "init", "-q", str(self.tmp / "no-origin")], check=True)
        for project in (self.tmp, self.tmp / "no-origin"):
            with self.subTest(project.name), redirect_stderr(StringIO()) as said:
                guardgate.holds(project)

                self.assertIn(guardgate.STOP, said.getvalue())


REAL_GH_AUTH = tools.GhAuth


def GH_AUTH():
    """gh's real token read, for a case that fakes the process it runs: no gh need be installed (TST-1)."""
    return REAL_GH_AUTH(binary="/bin/true")


def slow_root():
    """git runs, but the read of a checkout's top directory passes its bound."""
    real = subprocess.run

    def run(argv, *args, **kw):
        if "--show-toplevel" in argv:
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return real(argv, *args, **kw)

    return mock.patch.object(gate.subprocess, "run", run)


class TheRecorderProcess(unittest.TestCase):
    """The child a guard really spawns: the interpreter, flags, arguments and lock are the shipped ones."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.project = self.tmp / "project"
        self.config = self.tmp / "config"
        self.config.mkdir(mode=0o700)
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.origin("https://github.com/owner/proj.git")
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config),
                                               "TRIMTAB_INSTANCE": str(make_instance(self.tmp)),
                                               guardgate.SWITCH: "1"})
        no_token = mock.patch.object(tools, "GhAuth", side_effect=tools.ToolError("no gh in a test"))
        for patch in (patcher, no_token):  # the machine's own gh is never asked for a token (TST-1)
            patch.start()
            self.addCleanup(patch.stop)
        self.cache = guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        guardstate.write(self.cache / gate.EPOCH, "f" * 32)

    def origin(self, url):
        subprocess.run(["git", "-C", str(self.project), "config", "remote.origin.url", url], check=True)

    def finished(self):
        """Wait for the child: it holds the start lock for its whole life."""
        import fcntl
        fd = os.open(self.cache / guardgate.START_LOCK, os.O_RDWR)
        self.addCleanup(os.close, fd)
        for _ in range(600):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
                return
            except OSError:
                time.sleep(0.05)
        self.fail("the recorder did not finish")

    def base(self, module):
        """A base whose recorder module is `module`, started by the shipped runner."""
        code = self.tmp / "code"
        (code / "hooks").mkdir(parents=True)
        (code / "trimtab" / "adapters").mkdir(parents=True)
        for init in ("trimtab/__init__.py", "trimtab/adapters/__init__.py"):
            (code / init).write_text("")
        (code / "hooks" / guardgate.RUNNER).write_text((roots.code_root() / "hooks" / guardgate.RUNNER).read_text())
        (code / "trimtab" / "adapters" / "enforcement_record.py").write_text(module)
        return mock.patch.object(guardgate.roots, "code_root", lambda: code)

    def refusal(self):
        with redirect_stderr(StringIO()) as said:
            self.assertFalse(guardgate.holds(self.project))
        return said.getvalue()

    def test_the_child_runs_the_recorder(self):
        self.origin("https://example.invalid/owner/proj.git")  # it stops here, before any network read

        self.assertEqual(guardgate.start_recorder(self.project, REPOSITORY).outcome, STARTED)
        self.finished()

        status = guardstate.read(self.cache / "unknown-repository.status")
        self.assertIn("origin is not a github.com repository", status or "no status: the recorder never ran")

    def test_a_child_that_raises_leaves_its_reason_in_the_next_refusal(self):
        with self.base("raise RuntimeError('the recorder broke here')\n"):
            self.refusal()
            self.finished()

            self.assertIn("the recorder broke here", self.refusal())
            self.finished()

    def test_a_child_that_is_killed_is_said_to_have_died(self):
        with self.base("import os\nos.kill(os.getpid(), 9)\n"):
            self.refusal()
            self.finished()

            self.assertIn("died before it could say why", self.refusal())
            self.finished()

    def test_a_reason_is_shown_without_control_characters_and_cut_short(self):
        with self.base("raise RuntimeError('\\x1b[31m' + 'x' * 9000)\n"):
            self.refusal()
            self.finished()
            said = self.refusal()
            self.finished()

        self.assertNotIn("\x1b", said)
        self.assertIn("xxx", said)
        self.assertLess(len(said), 2000)

    def test_a_planted_link_at_the_reason_file_is_not_followed(self):
        target = self.tmp / "target"
        target.write_text("untouched")
        reason = self.cache / guardgate.started_status(REPOSITORY, self.project)
        reason.symlink_to(target)
        with self.base("raise RuntimeError('boom')\n"):
            started = guardgate.start_recorder(self.project, REPOSITORY)
            self.finished()

        self.assertEqual((started.outcome, target.read_text(), reason.is_symlink()), (STARTED, "untouched", False))

    def test_a_reason_file_that_cannot_be_written_does_not_stop_the_recorder(self):
        (self.cache / guardgate.started_status(REPOSITORY, self.project)).mkdir()
        ran = self.tmp / "ran"
        with self.base(f"open({str(ran)!r}, 'w').close()\n"):
            started = guardgate.start_recorder(self.project, REPOSITORY)
            self.finished()

        self.assertEqual((started.outcome, ran.exists()), (STARTED, True))
        self.assertIn("reason", started.detail)  # and the refusal can say that none will be kept

    def test_another_projects_reason_is_not_given_as_this_ones(self):
        guardstate.write(self.cache / guardgate.started_status("owner/other", self.project), "not passed: E9: theirs\n")

        self.assertNotIn("theirs", self.stopped_refusal())

    def test_another_checkouts_reason_and_status_are_not_given_as_this_ones(self):
        # Each checkout has its own recorder: a worktree's refusal must not relay the main checkout's (Amendment 6).
        other = self.tmp / "worktree"
        guardstate.write(self.cache / guardgate.started_status(REPOSITORY, other), "not passed: E9: its reason\n")
        guardstate.write(self.cache / (gate.cache_name(REPOSITORY, other) + ".status"), "not passed: E9: its status\n")

        said = self.stopped_refusal()

        self.assertEqual(("its reason" in said, "its status" in said), (False, False))

    def stopped_refusal(self):
        """A refusal that starts a recorder which does nothing, so it says only what was left before it."""
        with self.base(""):
            said = self.refusal()
            self.finished()
        return said

    def test_the_projects_status_line_is_said(self):
        guardstate.write(self.cache / (gate.cache_name(REPOSITORY, self.project) + ".status"), "not passed: E9: ours\n")

        self.assertIn("E9: ours", self.stopped_refusal())

    def test_a_reason_left_in_both_files_is_said_once(self):
        for name in (guardgate.started_status(REPOSITORY, self.project), gate.cache_name(REPOSITORY, self.project) + ".status"):
            guardstate.write(self.cache / name, "not passed: E9: ours\n")

        self.assertEqual(self.stopped_refusal().count("E9: ours"), 1)

    def test_a_status_that_cannot_be_read_is_itself_said(self):
        (self.cache / (gate.cache_name(REPOSITORY, self.project) + ".status")).symlink_to(self.tmp / "elsewhere")

        self.assertIn("could not be read", self.stopped_refusal())

    def test_a_status_of_passed_is_not_relayed_as_the_reason_for_a_refusal(self):
        guardstate.write(self.cache / (gate.cache_name(REPOSITORY, self.project) + ".status"), "passed\n")

        said = self.stopped_refusal()

        self.assertIn("no pass is cached", said)
        self.assertNotIn("last recorder", said)

    def test_a_start_that_fails_says_why_and_what_the_last_recorder_said(self):
        guardstate.write(self.cache / (gate.cache_name(REPOSITORY, self.project) + ".status"), "not passed: E9: ours\n")
        with mock.patch.object(guardgate.tools, "trusted", side_effect=self.no_python):
            said = self.refusal()

        self.assertIn("no trusted python3", said)
        self.assertIn("E9: ours", said)

    @staticmethod
    def no_python(name, *args):
        if name == "python3":
            raise tools.ToolError("no trusted python3")
        return f"/usr/bin/{name}"

    def test_an_instance_that_cannot_be_read_is_said(self):
        with mock.patch.dict(os.environ, {"TRIMTAB_INSTANCE": "/nonexistent"}):
            said = self.refusal()

        self.assertIn("instance", self.verdict(said, guardgate.STOP))
        self.assertIn(f"this checkout's project is {REPOSITORY}\n", said)

    def test_an_old_reason_is_not_relayed_after_its_file_could_not_be_replaced(self):
        guardstate.write(self.cache / guardgate.started_status(REPOSITORY, self.project), "not passed: E9: stale\n")
        with self.base(""), mock.patch.object(guardgate.guardstate, "write", side_effect=OSError("disk full")):
            guardgate.start_recorder(self.project, REPOSITORY)
            self.finished()

        self.assertEqual(guardgate.last_reasons(self.config, REPOSITORY, self.project), [])

    # Each cause gives one verdict, in the last line: a blocked run acts on whether waiting can help.

    def verdict(self, said, expected):
        """The last line of `said`, once shown to be the only one with a verdict, and that to be `expected`."""
        lines = said.strip().splitlines()
        given = [(n, word) for n, line in enumerate(lines)
                 for word in (guardgate.RETRY, guardgate.STOP, guardgate.WAIT) if word in line]
        self.assertEqual(given, [(len(lines) - 1, expected)], said)
        return lines[-1]

    def cache_a_pass(self, base="1" * 40):
        gate.record_pass(self.config, REPOSITORY, self.project, ("e" * 40, base, "d" * 40, "x" * 64), "f" * 32)

    def kept(self):
        """Whether the cached pass is still there and no recorder, which would remove it, was started."""
        return (self.cache / gate.cache_name(REPOSITORY, self.project)).exists() and not (
            self.cache / guardgate.started_status(REPOSITORY, self.project)).exists()

    def test_a_started_recorder_is_worth_one_retry_whatever_the_last_one_left(self):
        guardstate.write(self.cache / (gate.cache_name(REPOSITORY, self.project) + ".status"), "not passed: E9: ours\n")

        self.verdict(self.stopped_refusal(), guardgate.RETRY)

    def test_a_running_recorder_is_worth_waiting_for(self):
        with enforcement_record._locked(self.config):
            self.assertIn("running", self.verdict(self.refusal(), guardgate.WAIT))

    def test_a_refusal_names_the_project_the_report_is_run_for(self):
        self.assertIn(f"this checkout's project is {REPOSITORY}\n", self.stopped_refusal())

    # A cache file that cannot be read now is not one that is missing or wrong.

    def unreadable(self, name, err):
        """The open of the cache file `name` fails with `err`."""
        real = os.open

        def opened(path, *args, **kw):
            if os.path.basename(path) == name:
                raise err
            return real(path, *args, **kw)

        return mock.patch.object(guardstate.os, "open", opened)

    def test_a_pass_that_cannot_be_read_for_now_is_kept(self):
        self.cache_a_pass()
        with self.unreadable(gate.cache_name(REPOSITORY, self.project), OSError(errno.EMFILE, "too many open files")):
            self.assertIn("cannot be read", self.verdict(self.refusal(), guardgate.RETRY))

        self.assertTrue(self.kept())

    def test_a_pass_whose_read_fails_midway_is_kept(self):
        self.cache_a_pass()
        real = guardstate.read

        def read(path):
            if path.name == gate.cache_name(REPOSITORY, self.project):
                raise OSError(errno.EIO, "input/output error")
            return real(path)

        with mock.patch.object(gate.guardstate, "read", read):
            self.verdict(self.refusal(), guardgate.RETRY)

        self.assertTrue(self.kept())

    def fails_on_read(self, name, nth):
        """The `nth` read of the cache file `name` fails for now; every other read is real."""
        real, seen = guardstate.read, []

        def read(path):
            if path.name == name:
                seen.append(path)
                if len(seen) == nth:
                    raise OSError(errno.EIO, "input/output error")
            return real(path)

        return mock.patch.object(gate.guardstate, "read", read)

    def test_a_pass_or_epoch_that_fails_its_second_read_is_not_a_mismatch(self):
        key = ("e" * 40, "1" * 40, "d" * 40, "x" * 64)
        for name in (gate.cache_name(REPOSITORY, self.project), gate.EPOCH):
            self.cache_a_pass()
            with self.subTest(name), mock.patch.object(gate, "pinned_key", return_value=key), \
                    self.fails_on_read(name, 2):
                said = self.refusal()

                self.assertIn("could not be checked", self.verdict(said, guardgate.RETRY))
                self.assertNotIn("other settings", said)
                self.assertTrue(self.kept())

    def test_an_install_directory_that_cannot_be_listed_for_now_keeps_the_pass(self):
        real = os.scandir

        def scandir(path="."):
            if str(path).endswith("/trimtab/enforcement"):
                raise OSError(errno.EMFILE, "too many open files")
            return real(path)

        self.cache_a_pass(base=gate.head_of(roots.code_root()))
        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "d" * 40), \
                mock.patch.object(os, "scandir", scandir):
            self.assertIn("too many open files", self.verdict(self.refusal(), guardgate.RETRY))

        self.assertTrue(self.kept())

    def test_a_checkout_that_changes_while_it_is_read_keeps_the_pass(self):
        """A file gone before it is looked at, or before it is opened, and a directory gone before it is listed."""
        for call, gone in (("lstat", "/trimtab/scrub.py"), ("open", "/trimtab/scrub.py"),
                           ("scandir", "/trimtab/enforcement")):
            real = getattr(os, call)

            def vanished(path=".", *args, real=real, gone=gone, **kw):
                if str(path).endswith(gone):
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
                return real(path, *args, **kw)

            self.cache_a_pass(base=gate.head_of(roots.code_root()))
            with self.subTest(call), mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "d" * 40), \
                    mock.patch.object(guardgate, "start_recorder", return_value=guardgate.Start(STARTED)) as start, \
                    mock.patch.object(os, call, vanished):
                self.assertIn("vanished", self.verdict(self.refusal(), guardgate.RETRY))
                self.assertFalse(start.called)

    def test_a_link_planted_while_the_head_is_read_is_replaced_by_a_recorder(self):
        def planted(*args, **kw):
            path = self.cache / gate.cache_name(REPOSITORY, self.project)
            path.unlink()
            path.symlink_to(self.tmp / "elsewhere")
            return ("e" * 40, "1" * 40, "d" * 40, "x" * 64)

        self.cache_a_pass()
        with mock.patch.object(gate, "pinned_key", planted):
            self.assertIn("a recorder was started", self.verdict(self.stopped_refusal(), guardgate.RETRY))

    def test_a_killed_object_read_keeps_the_pass(self):
        real = subprocess.Popen

        def killed(argv, *args, **kw):
            if "cat-file" in argv:
                argv = ["/bin/sh", "-c", "read line; kill -9 $$"]
            return real(argv, *args, **kw)

        self.cache_a_pass(base=gate.head_of(roots.code_root()))
        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "d" * 40), \
                mock.patch.object(tools.subprocess, "Popen", killed):
            self.assertIn("ended early", self.verdict(self.refusal(), guardgate.RETRY))

        self.assertTrue(self.kept())

    def test_an_object_read_that_ends_by_itself_is_an_answer(self):
        real = subprocess.Popen
        for ending in ("exit 1", "exec >&-; exec sleep 30"):  # the second has closed its output and not gone yet
            def ended(argv, *args, ending=ending, **kw):
                return real(["/bin/sh", "-c", f"read line; {ending}"] if "cat-file" in argv else argv, *args, **kw)

            self.cache_a_pass(base=gate.head_of(roots.code_root()))
            with self.subTest(ending), mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "d" * 40), \
                    mock.patch.object(tools.subprocess, "Popen", ended), \
                    mock.patch.object(guardgate, "start_recorder", return_value=guardgate.Start(STARTED)):
                said = self.verdict(self.refusal(), guardgate.RETRY)

                self.assertIn("a recorder was started", said)
                self.assertIn("ended early", said)

    def test_a_planted_link_at_the_pass_is_replaced_by_a_recorder(self):
        (self.cache / gate.cache_name(REPOSITORY, self.project)).symlink_to(self.tmp / "elsewhere")

        self.assertIn("a recorder was started", self.verdict(self.stopped_refusal(), guardgate.RETRY))

    def test_a_file_that_is_not_a_pass_is_replaced_by_a_recorder(self):
        for text in ("{}", "[]", '{"trimtab_sha": 1, "base_sha": 2}'):
            with self.subTest(text), mock.patch.object(guardgate, "start_recorder",
                                                       return_value=guardgate.Start(STARTED)):
                guardstate.write(self.cache / gate.cache_name(REPOSITORY, self.project), text)

                self.assertIn("not a pass", self.verdict(self.refusal(), guardgate.RETRY))

    def test_an_epoch_that_cannot_be_read_for_now_is_not_said_to_be_missing(self):
        self.cache_a_pass()
        with self.unreadable(gate.EPOCH, OSError(errno.EMFILE, "too many open files")):
            self.assertIn("epoch cannot be read", self.verdict(self.refusal(), guardgate.RETRY))

        self.assertTrue(self.kept())

    def test_an_epoch_others_can_write_is_said_to_be_that(self):
        os.chmod(self.cache, 0o750)

        self.assertIn("not private", self.verdict(self.refusal(), guardgate.STOP))

    def test_no_cache_at_all_is_no_epoch(self):
        subprocess.run(["rm", "-rf", str(self.config / guardstate.ROOT)], check=True)

        self.assertIn("there is no enforcement epoch", self.verdict(self.refusal(), guardgate.STOP))

    # A guard out of time still says what to do, wherever the alarm found it.

    def test_a_deadline_inside_a_read_is_not_taken_for_that_reads_own_failure(self):
        # gh may take 30 s, past the guard's own deadline. Taken for a missing token, the check went on with no
        # alarm left, until the hook's `timeout` killed it before it could say anything.
        self.cache_a_pass()

        def slow(*args, **kw):
            os.kill(os.getpid(), signal.SIGALRM)
            raise AssertionError("the alarm did not end the read")

        before = signal.signal(signal.SIGALRM, guardgate.out_of_time)
        self.addCleanup(signal.signal, signal.SIGALRM, before)
        with mock.patch.object(tools.subprocess, "run", self.only("token", slow)), \
                mock.patch.object(tools, "GhAuth", GH_AUTH), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}), \
                mock.patch.object(tools.Git, "ls_remote", side_effect=AssertionError("read on past the deadline")):
            said = self.refusal()

        self.assertIn("deadline", self.verdict(said, guardgate.RETRY))
        self.assertIn(f"this checkout's project is {REPOSITORY}\n", said)

        self.assertTrue(self.kept())

    @staticmethod
    def only(word, instead):
        """`subprocess.run`, with `instead` for a command holding `word`."""
        real = subprocess.run
        return lambda argv, *args, **kw: (instead if word in argv else real)(argv, *args, **kw)

    def test_a_fault_nobody_expected_is_refused_with_a_verdict(self):
        with mock.patch.object(gate, "held_pass", side_effect=RuntimeError("a bug here")):
            self.assertIn("a bug here", self.verdict(self.refusal(), guardgate.STOP))

    def test_a_passing_fault_nobody_expected_is_worth_a_retry(self):
        with mock.patch.object(gate, "held_pass", side_effect=OSError(errno.EMFILE, "too many open files")):
            self.verdict(self.refusal(), guardgate.RETRY)

    def test_a_recorder_switched_off_is_not_worth_a_retry(self):
        with mock.patch.dict(os.environ, {guardgate.SWITCH: "0"}):
            self.assertIn(guardgate.SWITCH, self.verdict(self.refusal(), guardgate.STOP))

    def test_no_epoch_is_not_worth_a_retry_and_starts_nothing(self):
        (self.cache / gate.EPOCH).unlink()

        self.assertIn("epoch", self.verdict(self.refusal(), guardgate.STOP))
        self.assertFalse((self.cache / guardgate.started_status(REPOSITORY, self.project)).exists())

    def test_an_origin_that_is_not_github_is_not_worth_a_retry(self):
        self.origin("https://example.invalid/owner/proj.git")

        self.assertIn("github.com", self.verdict(self.refusal(), guardgate.STOP))

    def test_a_worktree_pointed_elsewhere_is_refused_and_not_worth_a_retry(self):
        subprocess.run(["git", "-C", str(self.project), "config", "core.worktree", str(self.tmp)], check=True)

        self.verdict(self.refusal(), guardgate.STOP)

    def test_a_git_too_slow_to_name_the_checkout_is_worth_a_retry(self):
        self.cache_a_pass()
        with slow_root():
            self.assertIn("TimeoutExpired", self.verdict(self.refusal(), guardgate.RETRY))

        self.assertTrue(self.kept())

    @staticmethod
    def times_out(argv, *args, **kw):
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

    def test_a_git_too_slow_to_read_the_origin_is_worth_a_retry(self):
        with mock.patch.object(tools.subprocess, "run", self.only("remote.origin.url", self.times_out)):
            self.assertIn("TimeoutExpired", self.verdict(self.refusal(), guardgate.RETRY))

    def test_a_git_that_was_killed_is_worth_a_retry(self):
        def killed(argv, *args, **kw):
            return subprocess.CompletedProcess(argv, -9, b"", b"")

        for word in ("remote.origin.url", "--show-toplevel"):
            with self.subTest(word), mock.patch.object(tools.subprocess, "run", self.only(word, killed)):
                self.verdict(self.refusal(), guardgate.RETRY)

    def test_an_object_read_past_its_deadline_keeps_the_pass(self):
        self.cache_a_pass(base=gate.head_of(roots.code_root()))
        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "d" * 40), \
                mock.patch.object(tools.select, "select", lambda *args: ([], [], [])):
            self.assertIn("did not answer", self.verdict(self.refusal(), guardgate.RETRY))

        self.assertTrue(self.kept())

    def test_a_check_of_the_pass_that_times_out_keeps_it(self):
        self.cache_a_pass()
        with mock.patch.object(gate, "pinned_key", side_effect=TimeoutError("timed out")):
            self.verdict(self.refusal(), guardgate.RETRY)

        self.assertTrue(self.kept())

    def test_a_pass_whose_base_is_not_here_is_refused_and_a_recorder_started(self):
        self.cache_a_pass(base="1" * 40)
        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "d" * 40), \
                mock.patch.object(guardgate, "start_recorder", return_value=guardgate.Start(STARTED)):
            said = self.refusal()

        self.assertIn("could not be checked", self.verdict(said, guardgate.RETRY))
        self.assertIn("a recorder was started", said)

    def test_a_pass_that_cannot_be_read_is_said_to_be_that(self):
        guardstate.write(self.cache / gate.cache_name(REPOSITORY, self.project), "{")

        self.assertIn("cannot be read", self.verdict(self.stopped_refusal(), guardgate.RETRY))

    def unanswered(self, gh_error=None, git_error=None):
        """A refusal where the server gives no head, and gh's token could not be had where `gh_error` is given."""
        def silent(*args, **kw):
            raise tools.ToolError("git ls-remote failed") from git_error

        self.cache_a_pass()
        with mock.patch.object(tools.Git, "ls_remote", silent), \
                mock.patch.object(tools, "GhAuth", side_effect=gh_error, return_value=object()):
            return self.refusal()

    def test_a_head_unread_with_a_token_is_worth_a_retry(self):
        self.verdict(self.unanswered(), guardgate.RETRY)
        self.assertTrue(self.kept())

    def test_a_head_read_that_timed_out_without_a_token_is_worth_a_retry(self):
        # A public repository answers without one, so the missing token need not be why this read failed.
        said = self.unanswered(tools.ToolError("gh has no token for github.com"), subprocess.TimeoutExpired("git", 3))

        self.assertIn("gh has no token", self.verdict(said, guardgate.RETRY))

    def test_the_head_is_read_with_ghs_token(self):
        seen, auth = [], object()

        def answered(git, cwd, url, ref, timeout, auth=None):
            seen.append(auth)
            return "d" * 40

        self.cache_a_pass()
        with mock.patch.object(tools.Git, "ls_remote", answered), mock.patch.object(tools, "GhAuth", lambda: auth), \
                mock.patch.object(guardgate, "start_recorder", return_value=guardgate.Start(STARTED)):
            self.refusal()

        self.assertEqual(seen, [auth])

    def test_a_head_unread_for_want_of_a_token_says_so_and_is_not_worth_a_retry(self):
        said = self.unanswered(tools.ToolError("gh has no token for github.com"))

        self.assertIn("gh has no token", self.verdict(said, guardgate.STOP))
        self.assertTrue(self.kept())

    def test_a_killed_gh_is_not_a_missing_token(self):
        def killed(argv, *args, **kw):
            return subprocess.CompletedProcess(argv, -9, "", "")

        def silent(*args, **kw):
            raise tools.ToolError("git ls-remote exited 128")

        self.cache_a_pass()
        with mock.patch.object(tools.Git, "ls_remote", silent), mock.patch.object(tools, "GhAuth", GH_AUTH), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}), \
                mock.patch.object(tools.subprocess, "run", self.only("token", killed)):
            said = self.refusal()

        self.assertNotIn("no token", self.verdict(said, guardgate.RETRY))
        self.assertTrue(self.kept())

    def test_a_head_unread_because_gh_was_slow_is_worth_a_retry(self):
        def silent(*args, **kw):
            raise tools.ToolError("git ls-remote exited 128")

        self.cache_a_pass()
        with mock.patch.object(tools.Git, "ls_remote", silent), mock.patch.object(tools, "GhAuth", GH_AUTH), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}), \
                mock.patch.object(tools.subprocess, "run", self.only("token", self.times_out)):
            self.verdict(self.refusal(), guardgate.RETRY)

        self.assertTrue(self.kept())


class TheReportsWait(unittest.TestCase):
    """The report command waits for a recorder at work, so a run told to wait has something that takes time."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.now, self.slept = 0.0, []

    def wait(self, on_sleep=lambda: None):
        def sleep(seconds):
            self.now += seconds
            self.slept.append(seconds)
            on_sleep()

        with redirect_stderr(StringIO()) as said:
            guardgate.await_recorder(self.tmp, clock=lambda: self.now, sleep=sleep)
        return said.getvalue()

    def held(self, name):
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        handle = os.open(directory / name, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def test_it_waits_until_the_recorder_ends(self):
        for name in (guardgate.RECORDER_LOCK, guardgate.START_LOCK):  # the session's own, and one a guard started
            with self.subTest(name):
                handle, self.slept = self.held(name), []

                said = self.wait(lambda: len(self.slept) == 3 and os.close(handle))

                self.assertEqual(len(self.slept), 3)
                self.assertIn("waiting", said)

    def test_it_stops_waiting_at_its_limit(self):
        self.addCleanup(os.close, self.held(guardgate.RECORDER_LOCK))

        self.wait()

        self.assertAlmostEqual(self.now, guardgate.WAIT_SECONDS, delta=1)

    def test_five_waits_outlast_a_recorder(self):
        self.assertGreaterEqual(5 * guardgate.WAIT_SECONDS, guardgate.RECORDER_SECONDS)

    def test_it_does_not_wait_or_write_where_no_recorder_is_at_work(self):
        self.assertEqual((self.wait(), self.slept, list(self.tmp.iterdir())), ("", [], []))

    def test_it_creates_no_lock_where_the_cache_has_none(self):
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)

        self.wait()

        self.assertEqual(list(directory.iterdir()), [])

    def test_another_report_waiting_is_not_taken_for_a_recorder(self):
        handle = self.held(guardgate.RECORDER_LOCK)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_SH)  # as another report holds it while it looks

        self.wait()

        self.assertEqual(self.slept, [])

    def test_it_leaves_the_locks_free_for_a_recorder(self):
        for name in (guardgate.RECORDER_LOCK, guardgate.START_LOCK):
            os.close(self.held(name))

        self.wait()

        for name in (guardgate.RECORDER_LOCK, guardgate.START_LOCK):
            with self.subTest(name), open(guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=False) / name) as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises where the wait still holds it

    def test_a_lock_it_cannot_read_costs_the_wait_and_is_said(self):
        directory = guardstate.directory(self.tmp, *gate.CACHE_PARTS, create=True)
        (directory / guardgate.RECORDER_LOCK).symlink_to(self.tmp / "elsewhere")

        self.assertIn("cannot tell whether a recorder is running", self.wait())
        self.assertEqual(self.slept, [])


class TheAdaptersEntryPoints(unittest.TestCase):
    """Both adapters block on a payload they cannot read (ADR 0001, SEC-2.5)."""

    def run_module(self, module, payload_text):
        argv = [str(roots.code_root() / "hooks" / "run_module.py"), str(roots.code_root()), module]
        return subprocess.run(["python3", "-I", "-S", "-B", *argv], input=payload_text,
                              capture_output=True, text=True)

    def test_the_deadline_ends_a_read_that_catches_every_exception(self):
        def absorbing(payload):
            try:
                os.kill(os.getpid(), signal.SIGALRM)
            except Exception:  # as a read that takes any failure for its own does
                pass
            return ALLOW, ""

        self.addCleanup(signal.signal, signal.SIGALRM, signal.getsignal(signal.SIGALRM))
        self.addCleanup(signal.alarm, 0)
        for module in (plan_gate, guard_github):
            with self.subTest(module.__name__), mock.patch.object(module, "decide", absorbing), \
                    mock.patch("sys.stdin", StringIO("{}")), redirect_stderr(StringIO()) as said:
                self.assertEqual(module.main(), BLOCK)
                self.assertIn("Make the same call once more; if it is refused again, stop", said.getvalue())

    def test_a_deadline_in_the_resume_check_is_not_called_the_gates(self):
        def slow(*args):
            raise guardgate.OutOfTime("the guard's deadline passed")

        with mock.patch.object(plan_gate, "_resume", slow):
            code, message = plan_gate.decide(payload(), holds=lambda where: True)

        self.assertEqual(code, BLOCK)
        self.assertIn("E13", message)
        self.assertNotIn("E21", message)
        self.assertIn("Make the same call once more; if it is refused again, stop", message)

    def test_a_payload_that_is_not_json_blocks(self):
        for module in ("trimtab.adapters.plan_gate", "trimtab.adapters.plan_review_record"):
            with self.subTest(module):
                done = self.run_module(module, "not json")

                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn("blocked", done.stderr.lower())

    def test_a_payload_that_is_not_an_object_blocks(self):
        for module in ("trimtab.adapters.plan_gate", "trimtab.adapters.plan_review_record"):
            with self.subTest(module):
                done = self.run_module(module, "[1, 2]")

                self.assertEqual(done.returncode, 2, done.stderr)

    def test_a_call_neither_adapter_judges_passes(self):
        load = json.dumps({"tool_name": "Read", "hook_event_name": "PreToolUse", "cwd": "/",
                           "tool_input": {"file_path": "/x"}})
        for module in ("trimtab.adapters.plan_gate", "trimtab.adapters.plan_review_record"):
            with self.subTest(module):
                done = self.run_module(module, load)

                self.assertEqual(done.returncode, 0, done.stderr)


class TheKey(unittest.TestCase):
    """The current key, what a pass is accepted for, and what reading it costs (ADR 0063 §3)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.config = self.tmp / "config"
        self.config.mkdir(mode=0o700)
        self.code = roots.code_root()
        self.head = "d" * 40
        self.lock, self.base = "e" * 40, gate.head_of(self.code)
        for patch in stable_install():
            patch.start()
            self.addCleanup(patch.stop)

    def key(self, **kw):
        return gate.pinned_key("owner/proj", self.code, self.code, self.code, self.config,
                               head=self.head, pinned=(self.lock, self.base), **kw)

    def arm(self, epoch="f" * 32, key=None):
        """Write a pass as the recorder does, under a current epoch."""
        directory = gate.guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        gate.guardstate.write(directory / gate.EPOCH, epoch)
        gate.record_pass(self.config, "owner/proj", self.code, key or self.key(), epoch)

    def test_the_key_names_the_lock_the_base_the_head_and_the_install_digest_in_that_order(self):
        got = self.key()

        self.assertEqual(got[:3], (self.lock, self.base, self.head))
        self.assertRegex(got[3], r"^[0-9a-f]{64}$")
        self.assertEqual(got, self.key())  # the same install reads as the same key

    def test_a_pass_for_this_key_holds_and_one_for_another_head_does_not(self):
        self.arm()

        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: self.head):
            self.assertTrue(gate.pass_holds("owner/proj", self.code, self.code, self.code, self.config))
        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: "9" * 40):
            self.assertFalse(gate.pass_holds("owner/proj", self.code, self.code, self.code, self.config))

    def test_a_pass_from_an_earlier_epoch_does_not_hold(self):
        self.arm()
        directory = gate.guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        gate.guardstate.write(directory / gate.EPOCH, "a" * 32)

        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: self.head):
            self.assertFalse(gate.pass_holds("owner/proj", self.code, self.code, self.code, self.config))

    def test_a_pass_whose_lock_or_base_differs_does_not_hold(self):
        self.arm(key=("1" * 40, self.base, self.head, "x"))

        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: self.head):
            self.assertFalse(gate.pass_holds("owner/proj", self.code, self.code, self.code, self.config))

    def test_no_cached_pass_is_no_pass(self):
        directory = gate.guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        gate.guardstate.write(directory / gate.EPOCH, "f" * 32)
        with mock.patch.object(gate, "remote_head", lambda git, repo, auth=None: self.head):
            self.assertFalse(gate.pass_holds("owner/proj", self.code, self.code, self.code, self.config))

    def test_a_repository_that_is_not_owner_name_is_refused(self):
        with self.assertRaises(gate.GateError):
            gate.pinned_key("nope", Path("/"), Path("/"), Path("/"), Path("/"))

    def test_a_failed_read_is_no_pass_never_an_allow(self):
        self.assertFalse(gate.pass_holds("owner/proj", Path("/nonexistent"), Path("/nonexistent"),
                                         Path("/nonexistent"), Path("/nonexistent")))

    def test_the_head_is_read_by_ls_remote_under_its_own_bound(self):
        calls = []

        class FakeGit:
            def ls_remote(self, cwd, url, ref, timeout, auth=None):
                calls.append((url, ref, timeout))
                return "a" * 40

        self.assertEqual(gate.remote_head(FakeGit(), "owner/proj"), "a" * 40)
        self.assertEqual(calls, [("https://github.com/owner/proj.git", "HEAD", gate.LS_REMOTE_SECONDS)])

    def test_a_remote_that_names_no_head_is_a_failed_read(self):
        class FakeGit:
            def ls_remote(self, cwd, url, ref, timeout, auth=None):
                raise tools.ToolError("ls-remote failed")

        with self.assertRaises(gate.GateError):
            gate.remote_head(FakeGit(), "owner/proj")


class LsRemote(unittest.TestCase):
    """`Git.ls_remote` reads the SHA of one ref from the command's output, or fails (ADR 0063 §3)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])

    def git(self, out, code=0):
        git = tools.Git.__new__(tools.Git)
        git._binary, git._env, git._timeout = "/bin/true", {}, 1
        git._raw = lambda cwd, *args, **kw: out.encode()
        return git

    def recording(self, out=None):
        """A Git whose `_raw` records each call as (cwd, args) and answers `out` for ls-remote."""
        calls = []
        git = tools.Git.__new__(tools.Git)
        git._binary, git._env, git._timeout = "/bin/true", {}, 1

        def raw(cwd, *args, **kw):
            calls.append((Path(cwd), args))
            return (out or f"{'a' * 40}\tHEAD\n").encode() if "ls-remote" in args else b""

        git._raw = raw
        return git, calls

    def test_the_pinned_credential_helper_is_given_when_an_auth_is(self):
        git, calls = self.recording()

        class Auth:
            binary = "/usr/bin/gh"
            env = {"GH_CONFIG_DIR": "/tmp/empty", "GH_HOST": "github.com", "GH_TOKEN": "x"}

        git.ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1, Auth())

        listing = [args for _, args in calls if "ls-remote" in args][0]
        self.assertIn("credential.helper=!/usr/bin/gh auth git-credential", listing)

    def test_the_read_runs_inside_a_bare_repository_of_its_own(self):
        # Git discovers a repository upward from its directory and reads that repository's config, so
        # an `insteadOf` planted in a repository above the temp dir would answer for the key's head
        # (review round 2). A bare repository made for the read is found first, with an empty config.
        git, calls = self.recording()

        git.ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1)

        made = [args for _, args in calls if "init" in args]
        listing = [(cwd, args) for cwd, args in calls if "ls-remote" in args][0]
        self.assertEqual(len(made), 1)
        self.assertIn("--bare", made[0])
        self.assertEqual(listing[0], self.tmp / "ls-remote.git")
        self.assertEqual(made[0][-1], str(self.tmp / "ls-remote.git"))

    def test_a_failed_init_is_a_failed_read(self):
        git = tools.Git.__new__(tools.Git)
        git._binary, git._env, git._timeout = "/bin/true", {}, 1

        def raw(cwd, *args, **kw):
            raise tools.ToolError("init failed")

        git._raw = raw

        with self.assertRaises(tools.ToolError):
            git.ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1)

    def test_the_named_refs_sha_is_returned(self):
        out = f"{'a' * 40}\tHEAD\n{'b' * 40}\trefs/heads/main\n"

        self.assertEqual(self.git(out).ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1),
                         "a" * 40)

    def test_another_refs_line_is_not_taken_for_it(self):
        out = f"{'b' * 40}\trefs/heads/main\n"

        with self.assertRaises(tools.ToolError):
            self.git(out).ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1)

    def test_a_short_or_absent_sha_is_a_failure(self):
        for out in ("", "\n", "deadbeef\tHEAD\n", "\tHEAD\n", f"{'a' * 40} HEAD\n"):
            with self.subTest(out=out), self.assertRaises(tools.ToolError):
                self.git(out).ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1)


    def test_a_probe_directory_that_already_exists_is_a_failed_read_not_reused(self):
        # A same-uid process could plant `ls-remote.git/config` between the temp dir's creation and the
        # init, and `git init` on an existing directory keeps that config; creating it exclusively makes
        # the planted case fail closed (review round 3).
        (self.tmp / "ls-remote.git").mkdir()
        git, calls = self.recording()

        with self.assertRaises(tools.ToolError):
            git.ls_remote(self.tmp, "https://example.invalid/x.git", "HEAD", 1)

        self.assertEqual(calls, [])


class TheHookBranch(unittest.TestCase):
    """hooks/guard-paths.sh reads the gate only in a run session."""

    def hook(self, load, environ=None):
        """The hook's environment is built, never copied: a developer's `TRIMTAB_PLAN_RUN` or
        `TRIMTAB_INSTANCE` would otherwise decide the case, and CI and a shell would disagree (TST-1)."""
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/root"),
               "HOOK_ALLOW_HARNESS": "0", **(environ or {})}
        return subprocess.run(["bash", str(roots.code_root() / "hooks" / "guard-paths.sh")],
                              input=json.dumps(load), capture_output=True, text=True, env=env)

    def test_an_adapter_that_dies_blocks_and_says_what_to_do(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = Path(tmp) / "hooks"
            hooks.mkdir()
            for name in ("guard-paths.sh", "session-mode.sh"):
                (hooks / name).write_text((roots.code_root() / "hooks" / name).read_text())
            (hooks / guardgate.RUNNER).write_text("import os\nos.kill(os.getpid(), 9)\n")
            done = subprocess.run(["bash", str(hooks / "guard-paths.sh")], capture_output=True, text=True,
                                  input=json.dumps({"tool_name": "Bash", "cwd": tmp, "tool_input": {"command": "ls"}}),
                                  env={"PATH": "/usr/bin:/bin", "HOME": tmp, "TRIMTAB_PLAN_RUN": "1",
                                       "CLAUDE_CONFIG_DIR": tmp})

        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("the enforcement gate check failed (exit 137)", done.stderr)
        self.assertIn("Make the same call once more; if it is refused again, stop", done.stderr)

    def test_an_interactive_session_reads_no_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = self.hook({"tool_name": "Bash", "cwd": tmp, "tool_input": {"command": "ls"}})

        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_run_session_refuses_a_command_while_the_gate_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = self.hook({"tool_name": "Bash", "cwd": tmp, "tool_input": {"command": "ls"}},
                             {"TRIMTAB_PLAN_RUN": "1", "CLAUDE_CONFIG_DIR": tmp})

        self.assertEqual(done.returncode, 2)
        self.assertIn("E21", done.stderr)

    def test_a_run_session_with_a_passing_gate_falls_through_to_the_path_guard(self):
        # The gate is read, passes, and the call then meets the ordinary path checks: a write to a
        # protected path is still refused, by the layer below (ADR 0039).
        with tempfile.TemporaryDirectory() as tmp:
            done = self.hook({"tool_name": "Write", "cwd": tmp,
                              "tool_input": {"file_path": f"{tmp}/CLAUDE.md"}},
                             {"TRIMTAB_PLAN_RUN": "1", "CLAUDE_CONFIG_DIR": tmp,
                              "HOOK_ALLOW_PATHS": "1"})

        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_run_session_blocks_when_the_classifier_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = Path(tmp) / "hooks"
            hooks.mkdir()
            (hooks / "guard-paths.sh").write_text(
                (roots.code_root() / "hooks" / "guard-paths.sh").read_text())
            done = subprocess.run(["bash", str(hooks / "guard-paths.sh")],
                                  input=json.dumps({"tool_name": "Bash", "cwd": tmp,
                                                    "tool_input": {"command": "ls"}}),
                                  capture_output=True, text=True,
                                  env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                       "HOME": tmp, "TRIMTAB_PLAN_RUN": "1",
                                       "CLAUDE_CONFIG_DIR": tmp})

        self.assertEqual(done.returncode, 2)
        self.assertIn("classifier", done.stderr)

    def test_a_run_session_allows_the_report_command(self):
        report = f"{(roots.code_root() / 'bin' / 'trimtab').resolve()} check-enforcement"
        with tempfile.TemporaryDirectory() as tmp:
            done = self.hook({"tool_name": "Bash", "cwd": tmp, "tool_input": {"command": report}},
                             {"TRIMTAB_PLAN_RUN": "1", "CLAUDE_CONFIG_DIR": tmp})

        self.assertEqual(done.returncode, 0, done.stderr)


class TheReportOnAnInstalledBase(unittest.TestCase):
    """The report command through the whole hook where this base is the installed one, so `bin/trimtab` is
    itself live control plane and the strict scan would refuse its path (ADR 0063 Amendment 5)."""

    hook = TheHookBranch.hook

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        self.config = self.tmp / "config"
        self.config.mkdir(mode=0o700)
        self.code = roots.code_root()
        for name in ("hooks", "bin"):
            (self.config / name).symlink_to(self.code / name)
        (self.config / "settings.json").write_text("{}")
        self.installed = (self.code / "bin" / "trimtab").resolve()

    def run_bash(self, command):
        return self.hook({"tool_name": "Bash", "cwd": str(self.tmp), "tool_input": {"command": command}},
                         {"TRIMTAB_PLAN_RUN": "1", "CLAUDE_CONFIG_DIR": str(self.config)})

    def test_a_session_told_never_to_use_the_path_is_told_of_the_report(self):
        done = subprocess.run([str(self.code / "hooks" / "session-path.sh")], input="{}", text=True,
                              capture_output=True, env={"PATH": "/usr/bin:/bin", "HOME": str(self.tmp)})

        said = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("never call it by its path", said)
        self.assertIn("check-enforcement command an E21 refusal gives", said)

    def test_the_report_named_by_its_path_is_allowed(self):
        for command in (f"{self.installed} check-enforcement", f"{self.config}/bin/trimtab check-enforcement",
                        f"{self.installed} check-enforcement --repo ."):
            with self.subTest(command):
                done = self.run_bash(command)

                self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_report_runs_no_program_the_sessions_path_finds_first(self):
        # A run that could write once, while a pass held, could leave these for when none does.
        planted = self.tmp / "planted"
        planted.mkdir()
        ran = self.tmp / "ran"
        for name in ("bash", "env", "dirname", "readlink", "python3", "git", "gh"):
            (planted / name).write_text(f"#!/bin/sh\necho {name} >> {ran}\nexit 0\n")
            (planted / name).chmod(0o755)
        script = self.tmp / "bash_env"
        script.write_text(f"echo BASH_ENV >> {ran}\n")

        done = subprocess.run([str(self.installed), "check-enforcement", "--repository", "owner/proj", "--repo",
                               str(self.tmp), "--instance", str(make_instance(self.tmp))],
                              capture_output=True, text=True, timeout=60,
                              env={"PATH": f"{planted}:/usr/bin:/bin", "HOME": str(self.tmp), "BASH_ENV": str(script)})

        self.assertEqual((ran.read_text() if ran.exists() else "", done.returncode), ("", 2), done.stderr)
        self.assertIn("names no checkout", done.stderr)  # the real command ran, and stopped before any network read

    def test_every_other_form_keeps_the_callers_python(self):
        # CI installs PyYAML into the python3 its setup step puts on PATH, which --server and the rest must use.
        planted = self.tmp / "ci"
        planted.mkdir()
        (planted / "python3").write_text("#!/bin/sh\necho the caller\n")
        (planted / "python3").chmod(0o755)
        for arguments in (["check-enforcement", "--server"], ["check-enforcement", "--repo", ".", "--server"],
                          ["registry"]):
            with self.subTest(arguments):
                done = subprocess.run([str(self.installed), *arguments], capture_output=True, text=True,
                                      env={"PATH": f"{planted}:/usr/bin:/bin", "HOME": str(self.tmp)})

                self.assertEqual(done.stdout, "the caller\n")

    def both(self, command):
        """Each guard's exit code for the call as Claude Code sends it, `description` included: that second key
        is what sends an ordinary command to guard-github's adapter."""
        load = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(self.tmp), "session_id": "s1",
                "tool_input": {"command": command, "description": "Report the gate"}}
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.config),
               "TRIMTAB_PLAN_RUN": "1"}
        return [subprocess.run(["bash", str(self.code / "hooks" / name)], input=json.dumps(load), text=True,
                               capture_output=True, env=env).returncode for name in ("guard-paths.sh", "guard-github.sh")]

    def test_the_command_a_refusal_gives_passes_both_guards(self):
        self.assertEqual(self.both(report_in(guardgate.next_steps("HOOK_ALLOW_X"))), [0, 0])

    def test_neither_guard_passes_anything_more_than_the_report(self):
        report = f"{self.installed} check-enforcement --repository owner/proj"
        for command in (f"{report}; gh pr view 7", f"{report} && ls", f"{report}\nls", "gh pr view 7", "ls",
                        f"'{self.installed}' check-enforcement", f"{self.installed} registry"):
            with self.subTest(command):
                self.assertEqual(self.both(command), [2, 2])

    def test_anything_more_than_the_report_is_refused(self):
        report = f"{self.installed} check-enforcement"
        for command in (f"{report}; ls", f"{report} && ls", f"{report} | cat", f"{report} > out",
                        f"{report}\nls", f"{report} $(ls)", f"{report} & ls", f"x=1 {report}",
                        f"{self.installed} registry", f"cat {self.installed}",
                        f"{self.code}/bin/other check-enforcement", f"{self.installed}\rcheck-enforcement",
                        f"{report} --repo {{.,--server}}", f"{report} --repo ?-server"):
            with self.subTest(command):
                self.assertEqual(self.run_bash(command).returncode, 2)

    def test_the_reports_arguments_are_still_scanned(self):
        for separator in (" ", "\t"):
            for value in (f"{self.config}/hooks", f"{self.code}/trimtab", f"{self.config}/guard-state"):
                with self.subTest(value=value, separator=separator):
                    command = separator.join((str(self.installed), "check-enforcement", "--repo", value))

                    done = self.run_bash(command)

                    self.assertEqual(done.returncode, 2)
                    self.assertNotIn("E21", done.stderr)  # refused by the path scan, not by the gate


if __name__ == "__main__":
    unittest.main()
