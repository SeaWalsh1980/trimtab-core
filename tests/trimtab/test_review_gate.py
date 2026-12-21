"""The PR-create review gate in guard-github (ADR 0105 decisions 1-3, 9).

GitHub and the installed reader are replaced by a fake (TST-2: GitHub is a true external system, and the
reader is the command the gate shells out to); git, the instance file and the ledger are real."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hook_fixture import without_hook_overrides
from trimtab.adapters import guard_github, review_gate
from trimtab.reviewround_ledger import Ledger, session_hash

REPO = "owner/proj"
BRANCH = "feature/x"
SESSION = "session-under-test"
BODY = f"Summary.\n\n{review_gate.BODY_LINE}\n"
ALLOW, BLOCK = guard_github.ALLOW, guard_github.BLOCK


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class FakeIO:
    """GitHub's branch heads and the reader's verdict, as the test sets them; records what was asked."""

    def __init__(self, pushed=None, default="main", default_sha="d" * 40, verdict=None, error=None):
        self.pushed, self.default, self.default_sha = pushed, default, default_sha
        self.answer, self.error, self.asked = verdict, error, []

    def server(self, repo, branch):
        self.asked.append(("server", repo, branch))
        return review_gate.Server(self.default, self.default_sha, self.pushed)

    def verdict(self, root, repo, branch, head, base):
        self.asked.append(("verdict", repo, branch, head, base))
        if self.error:
            raise review_gate.GateError(self.error)
        return self.answer


class NoIO:
    def server(self, *a):
        raise AssertionError("the gate asked GitHub")

    def verdict(self, *a):
        raise AssertionError("the gate ran the reader")


class Gate(unittest.TestCase):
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
        (self.repo / "a.py").write_text("two\n")
        git(self.repo, "commit", "-qam", "change")
        self.head = git(self.repo, "rev-parse", "HEAD")
        self.config = top / "config"
        self.config.mkdir(mode=0o700)
        self.instance = top / "instance"
        (self.instance / "rules").mkdir(parents=True)
        self.write_instance()
        self.env = without_hook_overrides()
        self.env.pop(review_gate.PLAN_RUN, None)
        self.env["TRIMTAB_INSTANCE"] = str(self.instance)
        patcher = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_instance(self, **extra):
        (self.instance / "instance.json").write_text(json.dumps(
            {"schema_version": 1, "repo": "owner/instance", "base": {"repo": "owner/base", "sha": "0" * 40},
             **extra}))

    def done(self, **kw):
        return FakeIO(**{"pushed": self.head, "verdict": {"verdict": "done", "head": self.head}, **kw})

    def not_done(self, **kw):
        return FakeIO(**{"pushed": self.head, "verdict": {"verdict": "fix", "head": self.head, "code": "fix",
                                                          "reason": "a high finding to fix"}, **kw})

    def decide(self, command, io, cwd=None, **env):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.repo),
                   "session_id": SESSION}
        return guard_github.decide(payload, gate_io=io, environ={**self.env, **env})

    def escape(self, command, io=None, **env):
        return self.decide(command, io or self.not_done(), **{review_gate.ESCAPE: "1", **env})


class Done(Gate):
    def test_a_pr_whose_pushed_head_the_loop_judged_done_opens(self):
        code, _ = self.decide("gh pr create --draft --title t --body b", self.done())

        self.assertEqual(code, ALLOW)

    def test_the_reader_is_asked_on_the_head_against_the_servers_default_branch(self):
        io = self.done()

        self.decide("gh pr create --draft --title t --body b", io)

        self.assertEqual(io.asked[-1], ("verdict", REPO, BRANCH, self.head, "d" * 40))

    def test_a_verdict_short_of_done_refuses_and_names_the_escape(self):
        code, why = self.decide("gh pr create --draft --title t --body b", self.not_done())

        self.assertEqual((code, "a high finding to fix" in why, review_gate.ESCAPE in why), (BLOCK, True, True))

    def test_a_done_verdict_on_another_head_refuses(self):
        io = FakeIO(pushed=self.head, verdict={"verdict": "done", "head": "e" * 40})

        code, _ = self.decide("gh pr create --draft --title t --body b", io)

        self.assertEqual(code, BLOCK)

    def test_a_reader_that_fails_refuses(self):
        code, why = self.decide("gh pr create --draft --title t --body b", FakeIO(pushed=self.head, error="boom"))

        self.assertEqual((code, "boom" in why), (BLOCK, True))

    def test_an_unpushed_head_refuses(self):
        code, why = self.decide("gh pr create --draft --title t --body b", self.done(pushed="f" * 40))

        self.assertEqual((code, "push the branch first" in why), (BLOCK, True))


class Flags(Gate):
    def test_a_repo_other_than_origin_refuses(self):
        code, _ = self.decide("gh pr create --draft -R other/proj --title t --body b", self.done())

        self.assertEqual(code, BLOCK)

    def test_the_origins_repo_named_in_another_case_is_accepted(self):
        code, _ = self.decide("gh pr create --draft -R Owner/Proj --title t --body b", self.done())

        self.assertEqual(code, ALLOW)

    def test_a_head_other_than_the_branch_refuses(self):
        code, _ = self.decide("gh pr create --draft --head other --title t --body b", self.done())

        self.assertEqual(code, BLOCK)

    def test_a_head_in_another_owners_fork_refuses(self):
        code, _ = self.decide(f"gh pr create --draft --head someone:{BRANCH} --title t --body b", self.done())

        self.assertEqual(code, BLOCK)

    def test_a_base_other_than_the_default_branch_refuses(self):
        code, why = self.decide("gh pr create --draft --base release --title t --body b", self.done())

        self.assertEqual((code, "default branch" in why), (BLOCK, True))

    def test_a_repo_the_shell_builds_refuses(self):
        code, _ = self.decide('gh pr create --draft -R "$R" --title t --body b', self.done())

        self.assertEqual(code, BLOCK)

    def test_a_pr_opened_after_a_cd_refuses(self):
        code, _ = self.decide(f"cd {self.repo} && gh pr create --draft --title t --body b", self.done())

        self.assertEqual(code, BLOCK)


class Exempt(Gate):
    def test_an_exempt_repository_opens_without_asking_github(self):
        self.write_instance(review_loop={"exempt": [REPO]})

        code, _ = self.decide("gh pr create --draft --title t --body b", NoIO())

        self.assertEqual(code, ALLOW)

    def test_an_instance_that_cannot_be_read_refuses(self):
        (self.instance / "instance.json").write_text("{")

        code, _ = self.decide("gh pr create --draft --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_checkout_with_no_github_origin_refuses(self):
        git(self.repo, "remote", "set-url", "origin", "https://example.invalid/proj.git")

        code, _ = self.decide("gh pr create --draft --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)


class ExemptStillChecksTheTarget(Gate):
    def setUp(self):
        super().setUp()
        self.write_instance(review_loop={"exempt": [REPO]})

    def test_an_exempt_checkout_cannot_open_a_pr_in_another_repository(self):
        code, _ = self.decide("gh pr create --draft -R other/proj --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_repo_given_before_the_subcommand_is_read(self):
        code, _ = self.decide("gh pr -R other/proj create --draft --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_repo_given_before_the_group_is_read(self):
        code, _ = self.decide("gh --repo=other/proj pr create --draft --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)

    def test_gh_repo_in_the_command_refuses(self):
        code, _ = self.decide("GH_REPO=other/proj gh pr create --draft --title t --body b", NoIO())

        self.assertEqual(code, BLOCK)

    def test_gh_repo_in_the_environment_naming_another_repository_refuses(self):
        code, _ = self.decide("gh pr create --draft --title t --body b", NoIO(), GH_REPO="other/proj")

        self.assertEqual(code, BLOCK)

    def test_gh_host_in_the_environment_naming_another_host_refuses(self):
        code, _ = self.decide("gh pr create --draft --title t --body b", NoIO(), GH_HOST="ghe.example.invalid")

        self.assertEqual(code, BLOCK)

    def test_its_own_repository_given_before_the_subcommand_opens(self):
        code, _ = self.decide(f"gh pr -R {REPO} create --draft --title t --body b", NoIO())

        self.assertEqual(code, ALLOW)


class Api(Gate):
    def test_a_rest_creation_refuses_outside_an_exempt_repository(self):
        command = f"gh api -X POST repos/{REPO}/pulls -f head={BRANCH} -f base=main -f title=t -F draft=true"

        code, why = self.decide(command, NoIO())

        self.assertEqual((code, "gh pr create --draft" in why), (BLOCK, True))

    def test_a_graphql_creation_refuses_outside_an_exempt_repository(self):
        command = "gh api graphql -f query='mutation { createPullRequest(input: {}) { clientMutationId } }'"

        code, _ = self.decide(command, NoIO())

        self.assertEqual(code, BLOCK)

    def test_a_rest_creation_in_an_exempt_repository_opens(self):
        self.write_instance(review_loop={"exempt": [REPO]})
        command = f"gh api -X POST repos/{REPO}/pulls -f head={BRANCH} -f base=main -f title=t -F draft=true"

        code, _ = self.decide(command, NoIO())

        self.assertEqual(code, ALLOW)


class Escape(Gate):
    TITLE = "'[unreviewed] the change'"

    def unreviewed_events(self):
        events = Ledger(self.config, REPO, BRANCH, clock=lambda: "x").session_events()
        return [(e["session"], e["head"]) for e in events if e["type"] == "unreviewed"]

    def test_the_escape_opens_a_marked_pr_and_records_it(self):
        code, note = self.escape(f"gh pr create --draft --title {self.TITLE} --body {shlex.quote(BODY)}")

        self.assertEqual((code, review_gate.ESCAPE in note, self.unreviewed_events()),
                         (ALLOW, True, [(session_hash(SESSION), self.head)]))

    def test_the_escape_reads_the_body_from_a_body_file(self):
        (self.repo / "body.md").write_text(BODY)

        code, _ = self.escape(f"gh pr create --draft --title {self.TITLE} --body-file body.md")

        self.assertEqual(code, ALLOW)

    def test_the_escape_covers_a_reader_that_failed(self):
        io = FakeIO(pushed=self.head, error="the reader timed out")

        code, _ = self.escape(f"gh pr create --draft --title {self.TITLE} --body {shlex.quote(BODY)}", io)

        self.assertEqual(code, ALLOW)

    def test_a_title_without_the_marker_refuses(self):
        code, _ = self.escape(f"gh pr create --draft --title plain --body {shlex.quote(BODY)}")

        self.assertEqual((code, self.unreviewed_events()), (BLOCK, []))

    def test_a_body_without_the_line_refuses(self):
        code, _ = self.escape(f"gh pr create --draft --title {self.TITLE} --body 'no line'")

        self.assertEqual(code, BLOCK)

    def test_a_title_the_shell_builds_refuses(self):
        code, _ = self.escape(f'gh pr create --draft --title "$T" --body {shlex.quote(BODY)}')

        self.assertEqual(code, BLOCK)

    def test_a_body_file_the_shell_names_refuses_under_the_escape(self):
        code, _ = self.escape(f'gh pr create --draft --title {self.TITLE} --body-file "$F"')

        self.assertEqual(code, BLOCK)

    def test_a_body_file_the_shell_names_still_opens_a_done_pr(self):
        code, _ = self.decide('gh pr create --draft --title t --body-file "$F"', self.done())

        self.assertEqual(code, ALLOW)

    def test_fill_refuses_under_the_escape(self):
        code, _ = self.escape(f"gh pr create --draft --fill --title {self.TITLE} --body {shlex.quote(BODY)}")

        self.assertEqual(code, BLOCK)

    def test_the_escape_does_not_apply_in_a_plan_run(self):
        command = f"gh pr create --draft --title {self.TITLE} --body {shlex.quote(BODY)}"

        code, _ = self.escape(command, **{review_gate.PLAN_RUN: "1"})

        self.assertEqual(code, BLOCK)

    def test_an_escape_set_to_anything_but_1_does_not_apply(self):
        command = f"gh pr create --draft --title {self.TITLE} --body {shlex.quote(BODY)}"

        code, _ = self.decide(command, self.not_done(), **{review_gate.ESCAPE: "yes"})

        self.assertEqual(code, BLOCK)

    def test_the_escape_does_not_open_an_unpushed_head(self):
        command = f"gh pr create --draft --title {self.TITLE} --body {shlex.quote(BODY)}"

        code, _ = self.escape(command, self.not_done(pushed="f" * 40))

        self.assertEqual(code, BLOCK)


class Reader(Gate):
    """The real subprocess the gate runs: the installed reader, isolated (-I), with fixed arguments."""

    def test_the_reader_subprocess_returns_the_verdict_for_the_head(self):
        os.environ["TRIMTAB_INSTANCE"] = str(self.instance)
        self.addCleanup(os.environ.pop, "TRIMTAB_INSTANCE", None)
        base = git(self.repo, "rev-parse", "main")

        v = review_gate.IO().verdict(self.repo, REPO, BRANCH, self.head, base)

        self.assertEqual((v["head"], v["verdict"]), (self.head, "stop"))  # no session call recorded yet


if __name__ == "__main__":
    unittest.main()
