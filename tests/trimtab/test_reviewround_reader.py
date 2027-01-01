"""`trimtab review-round` end to end on a real repository and a real ledger (ADR 0104). The ledger is written
here through its own API, as the hooks of PR B will write it; the command only reads it."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trimtab import config as project_config

from test_enforcement_tools import git
from test_scrub import isolate_git
from trimtab import cli, planacts, reviewround, reviewround_reader
from trimtab.adapters import guard_github, review_round_record, review_takeover
from trimtab.reviewround_ledger import Ledger, session_hash
from trimtab.reviewround_reader import Facts, ReadError

REPO, BRANCH = "owner/proj", "feat/x"
BASE_SETTINGS = Path(__file__).resolve().parents[2] / "settings.base.json"
LIFTS = ("HOOK_ALLOW_HARNESS", "HOOK_ALLOW_BASH_WRITES", "HOOK_ALLOW_PATHS", "HOOK_ALLOW_GITHUB")
SESSION = "session-a"
FLOOR = ("code-review", "trimtab-review", "security-review")
# A CRITICAL on a line the change does not add: filed and named as a decision, never fixed (ADR 0107).
OFF_LINES_CRITICAL = {"severity": "critical", "path": "app/base.py", "line": 1, "category": "error-handling",
                      "rule": "ENG-2", "key": "e" * 64, "text": "Swallowed.", "fix": "Raise."}


def visibility(answer: str) -> mock.Mock:
    """GitHub's answer to the repository read, as gh prints it (GitHub is a true external system, TST-2)."""
    return mock.Mock(returncode=0, stdout=f"{answer}\n")
NOW = "2026-12-20T10:00:00+00:00"
PAST_NS = 946_684_800 * 10**9  # 2000-01-01, a file time well before any index this test writes


ADMIN = "the-admin"


def commit(repo: Path, name: str, text: str, author: str = "t") -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", name)
    git(repo, "-c", f"user.name={author}", "-c", f"user.email={author}@example.invalid", "commit", "-q", "-m", name)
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
        # A temporary instance with no review-triage.json: triage selects the AGW-2 floor only, whatever
        # instance the machine running the tests has (TST-1).
        inst = root / "instance"
        (inst / "rules").mkdir(parents=True)
        (inst / "instance.json").write_text(json.dumps(
            {"schema_version": 1, "repo": "owner/instance", "base": {"repo": "owner/base", "sha": "0" * 40},
             "accounts": {"admin": ADMIN, "agent_git": {"name": "t", "email": "t@example.invalid"}}}))
        os.environ["TRIMTAB_INSTANCE"] = str(inst)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "remote", "add", "origin", f"https://github.com/{REPO}.git")
        commit(self.repo, "app/base.py", "x = 1\n")
        git(self.repo, "switch", "-q", "-c", BRANCH)
        self.head = commit(self.repo, "app/x.py", "def f():\n    return 1\n")
        self.ledger = Ledger(self.cfg, REPO, BRANCH, clock=lambda: NOW)

    def run_cli(self, action: str, *extra: str, where: Path | None = None,
                repo: str | None = REPO) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        named = ["--repo", repo] if repo is not None else []
        with contextlib.chdir(where or self.repo), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["review-round", action, *named, "--base", "main", *extra])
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


class Authors(Command):
    """Who wrote the change: the session's commits carry the agent's identity, and the user's are server facts
    (ADR 0105 decisions 5 and 10). GitHub is a true external system, so `gh` is replaced here (TST-2)."""

    def test_a_recorded_commit_since_amended_away_does_not_break_the_verdict(self):
        self.bind(self.head, "f" * 40)  # a commit the session made, amended, and git has since dropped
        self.full_round(self.head)

        v = self.verdict()

        self.assertEqual(v["head"], self.head)

    def user_commit(self) -> str:
        head = commit(self.repo, "app/y.py", "y = 1\n", author="user")
        self.ledger.call(SESSION, head)
        return head

    def answers(self, *bodies):
        return mock.patch("trimtab.reviewround_reader._gh",
                          side_effect=[mock.Mock(returncode=0, stdout=json.dumps(b)) for b in bodies])

    def signed(self, sha, signer=ADMIN, author=ADMIN, valid=True):
        return {"data": {"repository": {"c0": {"oid": sha, "author": {"user": {"login": author}},
                                               "signature": {"isValid": valid, "signer": {"login": signer}}}}}}

    def unsigned(self):
        return {"data": {"repository": {"c0": None}}}

    def push(self, after, actor=ADMIN, before="0" * 40):
        return [{"activity_type": "push", "actor": {"login": actor}, "before": before, "after": after}]

    def test_a_session_commit_by_another_author_stops_the_loop(self):
        head = commit(self.repo, "app/z.py", "z = 1\n", author="someone")
        self.bind(self.head, head, head=head)
        self.full_round(head)

        self.assertEqual(self.verdict()["code"], "author_mismatch")

    def test_no_agent_identity_in_the_instance_stops_a_change_with_session_commits(self):
        inst = Path(os.environ["TRIMTAB_INSTANCE"])
        data = json.loads((inst / "instance.json").read_text())
        (inst / "instance.json").write_text(json.dumps({**data, "accounts": {"admin": ADMIN}}))
        self.bind()
        self.full_round(self.head)

        self.assertEqual(self.verdict()["code"], "author_mismatch")

    def test_a_commit_github_verifies_as_signed_by_the_admin_is_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.signed(head)):
            v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")  # authorship passed; the test instance names no scan job

    def test_a_signature_by_another_account_does_not_make_it_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.signed(head, signer="someone"), []):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_an_invalid_signature_does_not_make_it_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.signed(head, valid=False), []):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_a_commit_the_admins_push_brought_is_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.unsigned(), self.push(head), {"default_branch": "main"},
                          {"commits": [{"sha": head}]}) as gh:
            v = self.verdict()

        compared = gh.call_args.args[0][1]
        self.assertEqual((v["code"], compared), ("secret_scan", f"repos/{REPO}/compare/main...{head}?per_page=250"))

    def test_a_push_by_another_account_does_not_make_it_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.unsigned(), self.push(head, actor="someone")):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_a_commit_the_admins_push_did_not_hold_is_not_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.unsigned(), self.push(head), {"default_branch": "main"},
                          {"commits": [{"sha": "f" * 40}]}):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_a_failed_read_of_the_servers_facts_decides_nothing(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with mock.patch("trimtab.reviewround_reader._gh", return_value=mock.Mock(returncode=1, stdout="")):
            code, out, err = self.run_cli("verdict")

        self.assertEqual((code, out, "could not be read" in err), (2, "", True))

    def test_a_change_of_only_session_commits_reads_nothing_from_the_server(self):
        self.bind()
        self.full_round(self.head)

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=AssertionError("no read expected")):
            v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")  # authorship passed; the test instance names no scan job

    def failing(self):
        return mock.Mock(returncode=1, stdout="")

    def test_a_signature_by_the_admin_on_a_commit_another_account_wrote_is_not_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.signed(head, author="someone"), []):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_a_graphql_answer_carrying_errors_decides_nothing(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers({**self.signed(head), "errors": [{"message": "Something went wrong"}]}):
            code, out, err = self.run_cli("verdict")

        self.assertEqual((code, out, "has no repository" in err), (2, "", True))

    def test_a_later_push_by_the_admin_is_credited_through_its_own_compare(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.unsigned(), self.push(head, before=self.head), {"commits": [{"sha": head}]}):
            v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")  # credited with no default-branch read: none was answered

    def test_a_force_push_by_the_admin_credits_the_commits_its_compare_lists(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)
        forced = [{**self.push(head, before="e" * 40)[0], "activity_type": "force_push"}]

        with self.answers(self.unsigned(), forced, {"commits": [{"sha": head}]}):
            v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")

    def test_a_force_push_whose_compare_does_not_list_the_commit_is_not_the_users(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)
        forced = [{**self.push(head, before="e" * 40)[0], "activity_type": "force_push"}]

        with self.answers(self.unsigned(), forced, {"commits": []}):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_an_activity_that_is_not_a_push_credits_nothing(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)
        merged = [{**self.push(head, before=self.head)[0], "activity_type": "pr_merge"}]

        with self.answers(self.unsigned(), merged, {"commits": [{"sha": head}]}):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_an_admin_push_older_than_the_compare_limit_credits_nothing(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)
        newer = [self.push("d" * 40, before="c" * 40)[0] for _ in range(reviewround_reader.MAX_PUSH_COMPARES)]
        oldest = self.push(head, before=self.head)[0]
        nothing = [{"commits": []}] * reviewround_reader.MAX_PUSH_COMPARES

        with self.answers(self.unsigned(), [*newer, oldest], *nothing, {"commits": [{"sha": head}]}):
            v = self.verdict()

        self.assertEqual(v["code"], "report_only")

    def test_a_failed_read_of_the_default_branch_for_a_branch_creating_push_decides_nothing(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)
        created = [{**self.push(head)[0], "activity_type": "branch_creation"}]
        bodies = [mock.Mock(returncode=0, stdout=json.dumps(b)) for b in (self.unsigned(), created)]

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=[*bodies, self.failing()]):
            code, out, err = self.run_cli("verdict")

        self.assertEqual((code, out, "default branch" in err), (2, "", True))

    def test_a_default_branch_answer_without_a_name_decides_nothing(self):
        self.bind()
        head = self.user_commit()
        self.full_round(head)

        with self.answers(self.unsigned(), self.push(head), {"default_branch": ""}):
            code, out, err = self.run_cli("verdict")

        self.assertEqual((code, out, "default branch" in err), (2, "", True))

    def test_more_signed_commits_than_one_query_holds_are_all_the_users(self):
        self.bind()
        for n in range(reviewround_reader.SIGNED_BATCH + 1):
            head = commit(self.repo, f"app/u{n}.py", f"u = {n}\n", author="user")
        self.ledger.call(SESSION, head)
        self.full_round(head)

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=FakeSignatures(ADMIN)):
            v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")  # every commit, the 101st included, is the user's


class FakeSignatures:
    """GitHub's GraphQL commit lookup (a true external system, TST-2): every commit asked about is signed by
    `signer`, and like GitHub's node limit it refuses a query naming more than SIGNED_BATCH objects."""

    def __init__(self, signer):
        self.signer = signer

    def __call__(self, args):
        query = next(a for a in args if a.startswith("query="))
        oids = re.findall(r'object\(oid: "([0-9a-f]{40})"\)', query)
        if len(oids) > reviewround_reader.SIGNED_BATCH:
            return mock.Mock(returncode=1, stdout="")
        found = {f"c{i}": {"oid": oid, "author": {"user": {"login": self.signer}},
                           "signature": {"isValid": True, "signer": {"login": self.signer}}}
                 for i, oid in enumerate(oids)}
        return mock.Mock(returncode=0, stdout=json.dumps({"data": {"repository": found}}))


class RuleTree(Command):
    """The rule corpus is read from the commit's tree: regular files only, inside the repository, and bounded
    (ADR 0105 decision 10). Anything else fails closed."""

    RULES = project_config.ProjectConfig.rules_dir

    def facts(self) -> Facts:
        return Facts(self.repo, REPO, BRANCH, "main", self.cfg, environ=os.environ)

    def rule(self, prefix: str) -> str:
        return f'---\nid_prefix: {prefix}\npaths: ["app/**"]\n---\n\n## 1. App\n\n- **REQUIRE** a thing.\n'

    def items_at(self, head: str) -> str:
        return self.facts().items(git(self.repo, "merge-base", "main", head), head)

    def commit_all(self, message: str) -> str:
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)
        return git(self.repo, "rev-parse", "HEAD")

    def link_in_rules(self) -> str:
        """A symlink whose target text is itself a rule: written out as a file, it would be read as one."""
        (self.repo / self.RULES).mkdir(parents=True, exist_ok=True)
        os.symlink(self.rule("LNK"), self.repo / self.RULES / "Link.md")
        git(self.repo, "add", f"{self.RULES}/Link.md")
        return self.commit_all("link")

    def submodule_in_rules(self) -> str:
        git(self.repo, "update-index", "--add", "--cacheinfo", f"160000,{self.head},{self.RULES}/sub")
        return self.commit_all("submodule")

    def test_a_symlink_in_the_rule_tree_is_left_out(self):
        head = self.link_in_rules()

        items = self.items_at(head)

        self.assertNotIn("LNK-1", items.split(","))

    def test_a_submodule_in_the_rule_tree_is_left_out(self):
        commit(self.repo, f"{self.RULES}/App.md", self.rule("APP"))
        head = self.submodule_in_rules()

        items = self.items_at(head)

        self.assertIn("APP-1", items.split(","))

    def test_a_rule_tree_entry_named_dot_dot_decides_nothing(self):
        blob = subprocess.run(["git", "-C", str(self.repo), "hash-object", "-w", "--stdin"], input="",
                              check=True, capture_output=True, text=True).stdout.strip()
        rules = mktree(self.repo, f"100644 blob {blob}\t..\n")
        claude = mktree(self.repo, f"040000 tree {rules}\trules\n")
        top = git(self.repo, "ls-tree", "HEAD") + f"\n040000 tree {claude}\t.claude\n"
        tree = mktree(self.repo, top)
        head = git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                   "commit-tree", tree, "-p", self.head, "-m", "dot dot")

        with self.assertRaisesRegex(ReadError, "outside the repository"):
            self.items_at(head)

    def test_more_rule_files_than_the_limit_decides_nothing(self):
        rules = self.repo / self.RULES
        rules.mkdir(parents=True)
        for n in range(reviewround_reader.MAX_RULE_FILES + 1):
            (rules / f"r{n}.txt").write_text(f"{n}\n")
        git(self.repo, "add", self.RULES)
        head = self.commit_all("many")

        with self.assertRaisesRegex(ReadError, "more than"):
            self.items_at(head)

    def test_a_bad_project_lock_at_the_commit_decides_nothing(self):
        head = commit(self.repo, project_config.PATH, "{not json")

        with self.assertRaisesRegex(ReadError, project_config.PATH):
            self.items_at(head)

    def test_a_bad_project_lock_only_in_the_work_tree_is_not_read(self):
        commit(self.repo, f"{self.RULES}/App.md", self.rule("APP"))
        head = git(self.repo, "rev-parse", "HEAD")
        (self.repo / project_config.PATH).write_text("{not json", encoding="utf-8")

        items = self.items_at(head)

        self.assertIn("APP-1", items.split(","))

    def test_a_symlink_has_no_regular_blob(self):
        head = self.link_in_rules()

        self.assertEqual(self.facts().blob_at(head, f"{self.RULES}/Link.md"), "")

    def test_a_submodule_has_no_regular_blob(self):
        head = self.submodule_in_rules()

        self.assertEqual(self.facts().blob_at(head, f"{self.RULES}/sub"), "")

    def test_a_regular_file_has_its_blob(self):
        head = commit(self.repo, "app/y.py", "y = 1\n")

        self.assertEqual(self.facts().blob_at(head, "app/y.py"), git(self.repo, "rev-parse", f"{head}:app/y.py"))


def mktree(repo: Path, listing: str) -> str:
    """A tree object written as given, bypassing the index, so it can hold an entry no checkout would make."""
    return subprocess.run(["git", "-C", str(repo), "mktree"], input=listing, check=True, capture_output=True,
                          text=True).stdout.strip()


SCAN = ".github/workflows/scan.yml"


class FakeScan:
    """GitHub's record of the scan job on a head (a true external system, TST-2)."""

    def __init__(self, state):
        self.state, self.asked = state, []

    def secret_scan(self, head, branch):
        self.asked.append((head, branch))
        return self.state


class Scan(Command):
    """`done` needs the instance's secret-scan job passed on the exact head, run by the default branch's
    workflow (ADR 0105 decision 7)."""

    def setUp(self):
        super().setUp()
        inst = Path(os.environ["TRIMTAB_INSTANCE"])
        data = json.loads((inst / "instance.json").read_text())
        (inst / "instance.json").write_text(json.dumps({**data, "secret_scan": {"workflow": SCAN, "job": "scan"}}))
        self.blob = self.on_main(SCAN, "on: push\n")
        self.bind()

    def on_main(self, name, text):
        """Commit `name` on main and rebase the branch onto it, so the change does not touch it."""
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, name, text)
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")
        self.head = git(self.repo, "rev-parse", "HEAD")
        return git(self.repo, "rev-parse", f"HEAD:{name}")

    def verdict_with(self, state, default_blob=None):
        if not self.ledger.rounds():
            self.full_round(self.head)
        answer = mock.Mock(returncode=0, stdout=json.dumps({"sha": default_blob or self.blob}))
        with mock.patch("trimtab.reviewround_reader._gh", return_value=answer), \
                mock.patch("trimtab.reviewround_reader._scan_reader", return_value=FakeScan(state)):
            return self.verdict()

    def test_a_scan_passed_on_the_head_is_done(self):
        self.assertEqual(self.verdict_with("pass")["verdict"], "done")

    def test_a_resumed_run_goes_from_the_guards_takeover_to_done(self):
        """Every ledger line after the first session's is written by the hooks themselves (ADR 0115)."""
        branch, new = "plan/0001-x/item-01-part1", "session-b"
        git(self.repo, "branch", "-m", branch)
        self.ledger = Ledger(self.cfg, REPO, branch, clock=lambda: NOW)
        self.bind(*git(self.repo, "rev-list", "main..HEAD").split())
        self.ledger.triage(self.head)
        self.ledger.review_pass(self.head, "code-review", SESSION)
        self.head = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        self.ledger.commit(self.head, SESSION)
        support = mock.Mock(plan_run=True)
        support.facts.branch_head.return_value = self.head
        skill = {"tool_name": "Skill", "cwd": str(self.repo), "session_id": new}
        empty = ("<!-- trimtab-round-findings v2 -->\n"
                 "| severity | path | line | category | rule | origin | finding | fix |\n"
                 "|---|---|---|---|---|---|---|---|\n<!-- /trimtab-round-findings -->\n")

        with mock.patch.object(planacts, "resume_ok"), mock.patch.object(review_takeover, "_stop_cleared"):
            review_takeover.take_over(support, self.repo, new, self.cfg)
        said = [review_round_record.decide({**skill, "hook_event_name": "PreToolUse",
                                            "tool_input": {"skill": "review-triage"}}, self.cfg)]
        for name in FLOOR:
            said.append(review_round_record.decide({**skill, "hook_event_name": "PostToolUse", "tool_response": {},
                                                    "tool_input": {"skill": name}}, self.cfg))
            self.assertEqual(guard_github.record_review_call(self.repo, new, self.cfg, [(name, empty)],
                                                             frozenset({"submit"})), "")
        v = self.verdict_with("pass")

        self.assertEqual(said, [(0, "")] * 4)
        self.assertEqual((v["verdict"], v["round"]), ("done", 2), v["reason"])

    def test_a_failed_scan_stops(self):
        v = self.verdict_with("fail")

        self.assertEqual((v["code"], "scan job on the head is fail" in v["reason"]), ("secret_scan", True))

    def test_a_scan_still_running_is_not_done(self):
        self.assertEqual(self.verdict_with("pending")["code"], "secret_scan")

    def test_a_scan_workflow_the_change_edited_stops(self):
        v = self.verdict_with("pass", default_blob="f" * 40)

        self.assertEqual((v["code"], "not the default branch's" in v["reason"]), ("secret_scan", True))

    def test_a_failed_read_of_the_default_workflow_decides_nothing(self):
        self.full_round(self.head)

        with mock.patch("trimtab.reviewround_reader._gh", return_value=mock.Mock(returncode=1, stdout="")):
            code, out, _ = self.run_cli("verdict")

        self.assertEqual((code, out), (2, ""))

    def test_an_empty_blob_id_from_github_decides_nothing(self):
        # An empty id would equal blob_at's "" for a workflow missing at the head.
        self.full_round(self.head)

        with mock.patch("trimtab.reviewround_reader._gh",
                        return_value=mock.Mock(returncode=0, stdout=json.dumps({"sha": ""}))):
            code, out, _ = self.run_cli("verdict")

        self.assertEqual((code, out), (2, ""))

    def test_a_change_to_a_scanner_exemption_list_stops(self):
        head = commit(self.repo, ".gitleaks.toml", "[allowlist]\n")
        self.head = head
        self.bind(*git(self.repo, "rev-list", "main..HEAD").split(), head=head)

        v = self.verdict_with("pass")

        self.assertEqual((v["code"], ".gitleaks.toml" in v["reason"]), ("secret_scan", True))

    def test_a_change_to_a_local_action_the_scan_may_use_stops(self):
        action = ".github/actions/scan/action.yml"
        self.head = commit(self.repo, action, "runs: {using: composite, steps: []}\n")
        self.bind(*git(self.repo, "rev-list", "main..HEAD").split(), head=self.head)

        v = self.verdict_with("pass")

        self.assertEqual((v["code"], action in v["reason"]), ("secret_scan", True))

    def test_a_verdict_short_of_done_reads_no_scan(self):
        self.full_round(self.head)
        later = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        self.ledger.call(SESSION, later)
        self.ledger.commit(later, SESSION)

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=AssertionError("no read expected")):
            v = self.verdict()

        self.assertEqual(v["verdict"], "review")


class Submit(Command):
    """`submit` checks a pass's findings file and says whether the hook recorded it (ADR 0105 decision 4)."""

    ROW = "| high | app/x.py | 2 | naming | ENG-1 | introduced | Return says nothing. | Name it. |"

    def body(self, *rows):
        return "\n".join((reviewround.OPEN, *reviewround.HEADER, *rows, reviewround.CLOSE)) + "\n"

    def submit(self, body, skill="code-review"):
        path = self.cfg.parent / "findings.md"
        path.write_text(body)
        return self.run_cli("submit", "--skill", skill, "--file", str(path))

    def record(self, body, skill="code-review"):
        """What guard-github records before the command runs."""
        found = reviewround.parse_findings(skill, body, lambda p, n: (self.repo / p).read_text().split("\n")[n - 1])
        items = reviewround.ledger_items(found)
        self.ledger.findings(self.head, skill, reviewround.submission_digest(items), items)

    def test_a_recorded_submission_reports_it_recorded(self):
        self.ledger.triage(self.head)
        self.record(self.body(self.ROW))

        code, out, err = self.submit(self.body(self.ROW))

        self.assertEqual((code, json.loads(out)["recorded"], json.loads(out)["findings"]), (0, True, 1), err)

    def test_a_valid_submission_the_hook_did_not_record_exits_1(self):
        self.ledger.triage(self.head)

        code, out, _ = self.submit(self.body(self.ROW))

        self.assertEqual((code, json.loads(out)["recorded"]), (1, False))

    def test_a_submission_other_than_the_recorded_one_reports_it_not_recorded(self):
        self.ledger.triage(self.head)
        self.record(self.body())

        code, out, _ = self.submit(self.body(self.ROW))

        self.assertEqual((code, json.loads(out)["recorded"]), (1, False))

    def test_a_finding_on_a_line_the_head_does_not_have_decides_nothing(self):
        code, out, err = self.submit(self.body(self.ROW.replace("| 2 |", "| 40 |")))

        self.assertEqual((code, out, "not at the reviewed head" in err), (2, "", True))

    def test_a_submission_without_a_skill_decides_nothing(self):
        path = self.cfg.parent / "findings.md"
        path.write_text(self.body())

        code, _, err = self.run_cli("submit", "--file", str(path))

        self.assertEqual((code, "--skill and --file" in err), (2, True))


class StatusLayers(Command):
    """`status` reads every settings layer and the hook files the user settings point at (ADR 0105 decision 10)."""

    def problems(self):
        _, out, _ = self.run_cli("status")
        return json.loads(out)["problems"]

    def test_a_project_layer_that_disables_all_hooks_is_a_problem(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.local.json").write_text('{"disableAllHooks": true}')

        self.assertTrue(any("settings.local.json disables all hooks" in p for p in self.problems()))

    def test_a_layer_that_cannot_be_read_is_a_problem(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.json").write_text("{not json")

        self.assertTrue(any("settings.json cannot be read" in p for p in self.problems()))

    def test_a_registered_hook_file_that_is_not_executable_is_a_problem(self):
        hook = self.cfg / "guard-github.sh"
        hook.write_text("#!/bin/sh\n")
        hook.chmod(0o644)
        (self.cfg / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": f'"{hook}"'}]}]}}))

        self.assertTrue(any(f"{hook} is not executable" in p for p in self.problems()))

    def test_managed_settings_on_a_platform_whose_path_is_not_read_are_unreadable(self):
        for platform in ("darwin", "win32"):
            with self.subTest(platform=platform):
                _, data, error = reviewround_reader._managed_layer(platform)

                self.assertEqual((data, bool(error)), (None, True))

    def test_managed_settings_on_linux_are_read_from_their_path(self):
        name, _, _ = reviewround_reader._managed_layer("linux")

        self.assertEqual(name, str(reviewround_reader.MANAGED_SETTINGS))

    def test_a_command_run_from_outside_the_pinned_base_is_a_problem(self):
        self.assertTrue(any("not the pinned base" in p for p in self.problems()))


class StatusInstance(Command):
    """`status` reads the instance: what keeps every verdict from `done` is reported (ADR 0105 decisions 5, 7)."""

    def write_instance(self, body):
        (Path(os.environ["TRIMTAB_INSTANCE"]) / "instance.json").write_text(body)

    def problems(self):
        _, out, _ = self.run_cli("status")
        return json.loads(out)["problems"]

    def test_an_instance_without_agent_git_is_a_problem(self):
        self.write_instance(json.dumps({"schema_version": 1, "repo": "owner/instance",
                                        "base": {"repo": "owner/base", "sha": "0" * 40},
                                        "accounts": {"admin": ADMIN}}))

        self.assertTrue(any("accounts.agent_git" in p for p in self.problems()))

    def test_an_instance_without_a_secret_scan_job_is_a_problem(self):
        self.assertTrue(any("secret_scan" in p for p in self.problems()))

    def test_an_instance_that_cannot_be_read_is_a_problem(self):
        self.write_instance("{")

        self.assertTrue(any("the instance cannot be read" in p for p in self.problems()))

    def test_the_mcp_lift_is_a_problem(self):
        os.environ["HOOK_ALLOW_MCP"] = "1"
        self.addCleanup(os.environ.pop, "HOOK_ALLOW_MCP", None)

        self.assertTrue(any("HOOK_ALLOW_MCP is set" in p for p in self.problems()))

    def test_guard_mcp_unregistered_is_a_problem(self):
        self.assertTrue(any("guard-mcp.sh is not registered" in p for p in self.problems()))


class Status(Command):
    def test_status_no_longer_reports_the_recorders_missing(self):
        code, out, _ = self.run_cli("status")

        report = json.loads(out)
        self.assertEqual((code, report["enforced"]), (1, False))  # the test settings register no hook
        self.assertFalse(any("PR B" in p for p in report["problems"]))

    def test_status_names_each_hook_that_is_not_registered(self):
        _, out, _ = self.run_cli("status")

        problems = json.loads(out)["problems"]
        self.assertTrue(any("guard-paths.sh is not registered for PostToolUse Skill" in p for p in problems))

    def test_the_base_settings_register_every_hook_the_loop_needs(self):
        shutil.copy(BASE_SETTINGS, self.cfg / "settings.json")

        _, out, _ = self.run_cli("status")

        self.assertFalse([p for p in json.loads(out)["problems"] if "registered" in p])

    def test_settings_that_disable_all_hooks_are_named(self):
        (self.cfg / "settings.json").write_text(json.dumps({"disableAllHooks": True}))

        _, out, _ = self.run_cli("status")

        self.assertTrue(any("disables all hooks" in p for p in json.loads(out)["problems"]))

    def test_a_lifted_guard_is_named(self):
        with mock.patch.dict(os.environ, {"HOOK_ALLOW_PATHS": "1"}):
            _, out, _ = self.run_cli("status")

        self.assertTrue(any(p.startswith("HOOK_ALLOW_PATHS is set") for p in json.loads(out)["problems"]))

    def test_a_loop_two_sessions_ran_is_named_before_any_verdict(self):
        self.ledger.triage(self.head)
        self.ledger.call("an-earlier-session", self.head)
        later = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        self.ledger.call(SESSION, later)

        code, out, _ = self.run_cli("status")

        self.assertEqual((code, [p for p in json.loads(out)["problems"] if "more than one session" in p] != []),
                         (1, True))

    def test_a_loop_one_session_ran_names_no_session_conflict(self):
        self.full_round(self.head)
        self.bind()

        _, out, _ = self.run_cli("status")

        self.assertFalse([p for p in json.loads(out)["problems"] if "session ran" in p])

    def test_a_checkout_the_recorders_cannot_key_is_not_judged_for_its_sessions(self):
        self.ledger.call("an-earlier-session", self.head)
        self.ledger.call(SESSION, self.head)
        git(self.repo, "switch", "-q", "--detach")

        _, out, _ = self.run_cli("status", "--branch", BRANCH)

        self.assertFalse([p for p in json.loads(out)["problems"] if "more than one session" in p])

    def test_an_unreadable_ledger_is_named(self):
        self.ledger.triage(self.head)
        os.chmod(self.ledger.root / "round-01.jsonl", 0o644)

        _, out, _ = self.run_cli("status")

        self.assertTrue(any(p.startswith("the ledger is unreadable") for p in json.loads(out)["problems"]))

    def unrecordable(self, *extra: str) -> list[str]:
        code, out, _ = self.run_cli("status", *extra)
        self.assertEqual(code, 1)
        return [p for p in json.loads(out)["problems"] if p.startswith("the recorders")]

    def test_a_checkout_the_recorders_key_is_no_problem(self):
        for branch in (BRANCH, "plan/0001-x/item-01-part1"):
            with self.subTest(branch):
                git(self.repo, "switch", "-q", "-C", branch)

                self.assertEqual(self.unrecordable(), [])

    def test_a_checkout_the_recorders_cannot_key_is_a_problem(self):
        git(self.repo, "switch", "-q", "--detach")

        self.assertEqual(len(self.unrecordable("--branch", BRANCH)), 1)

    def test_a_branch_other_than_the_one_the_recorders_key_is_a_problem(self):
        found = self.unrecordable("--branch", "feat/other")

        self.assertEqual([(BRANCH in p, "feat/other" in p) for p in found], [(True, True)])

    def test_the_report_carries_its_version(self):
        _, out, _ = self.run_cli("status")

        self.assertEqual(json.loads(out)["v"], 1)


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
        no_fact = [mock.Mock(returncode=0, stdout=json.dumps({"data": {"repository": {"c0": None}}})),
                   mock.Mock(returncode=0, stdout="[]")]

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=no_fact):
            v = self.verdict()

        self.assertEqual(v["verdict"], "stop")
        self.assertIn(self.head[:12], v["reason"])

    def test_a_clean_round_is_not_done_while_the_instance_names_no_scan_job(self):
        self.bind()
        self.full_round(self.head)

        v = self.verdict()

        self.assertEqual((v["verdict"], v["reason"][:12]), ("stop", "secret scan:"))

    def test_the_verdict_carries_its_version(self):
        self.assertEqual(self.verdict()["v"], 1)

    def test_the_verdict_lists_the_decisions_for_the_reviewer(self):
        self.bind()

        self.assertEqual(self.verdict()["decisions"], [])

    def test_a_sessions_decision_is_in_the_comment(self):
        self.bind()
        self.full_round(self.head)

        with mock.patch("trimtab.reviewround_reader._gh", return_value=visibility("private")):
            code, out, err = self.run_cli("comment", "--decision", "kept the plan's spec deviation out")

        self.assertEqual(code, 0, err)
        self.assertIn("- kept the plan's spec deviation out", out.split("### Decisions for the reviewer")[1])

    def test_a_decision_on_the_verdict_decides_nothing(self):
        code, out, err = self.run_cli("verdict", "--decision", "x")

        self.assertEqual((code, out, "comment only" in err), (2, "", True))

    def test_a_decision_out_of_shape_decides_nothing(self):
        code, out, err = self.run_cli("comment", "--decision", "line\nbreak")

        self.assertEqual((code, out, "printable ASCII" in err), (2, "", True))

    def test_a_blank_decision_decides_nothing(self):
        self.assertEqual(self.run_cli("comment", "--decision", "  ")[0], 2)

    def test_a_decision_over_its_length_decides_nothing(self):
        self.assertEqual(self.run_cli("comment", "--decision", "x" * 501)[0], 2)

    def test_too_many_decisions_decide_nothing(self):
        many = [a for _ in range(201) for a in ("--decision", "x")]

        code, _, err = self.run_cli("comment", *many)

        self.assertEqual((code, "at most 200" in err), (2, True))

    def test_decisions_at_their_limits_are_accepted(self):
        self.bind()
        many = [a for _ in range(200) for a in ("--decision", "x" * 500)]

        with mock.patch("trimtab.reviewround_reader._gh", return_value=visibility("private")):
            code, _, err = self.run_cli("comment", *many)

        self.assertEqual(code, 0, err)

    SECURITY = {"severity": "medium", "path": "app/base.py", "line": 1, "category": "injection", "rule": "SEC-2",
                "key": "5" * 64, "text": "Query built by hand.", "fix": "Bind it."}

    def test_a_security_finding_due_to_be_filed_on_a_public_repository_is_held(self):
        self.bind()
        self.full_round(self.head, findings={"security-review": [self.SECURITY]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=visibility("public")):
            v = self.verdict()

        held = [d for d in v["decisions"] if d["text"].startswith("filing held:")]
        self.assertEqual((v["verdict"], v["file"], len(held)), ("stop", [], 1))

    def test_the_hold_keeps_the_stop_already_reached(self):
        self.bind()
        self.full_round(self.head, findings={"security-review": [self.SECURITY]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=visibility("public")):
            v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")  # the test instance names no scan job

    def test_a_failed_visibility_read_decides_no_verdict(self):
        self.bind()
        self.full_round(self.head, findings={"security-review": [self.SECURITY]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=mock.Mock(returncode=1, stdout="")):
            code, out, err = self.run_cli("verdict")

        self.assertEqual((code, out, "visibility" in err), (2, "", True))

    def ten_rounds_then_a_fix(self, fixed: str) -> dict:
        """Ten rounds, the tenth listing a CRITICAL on app/x.py:2, then one fix commit writing `fixed`."""
        heads = [commit(self.repo, "app/x.py", f"def f():\n    return {n}\n") for n in range(2, 12)]
        for n, head in enumerate(heads, start=1):
            found = [{**OFF_LINES_CRITICAL, "path": "app/x.py", "line": 2, "key": "c" * 64}] if n == 10 else []
            self.full_round(head, findings={"code-review": found})
        fix = commit(self.repo, "app/x.py", fixed)
        self.bind(self.head, *heads, fix, head=fix)
        return self.verdict()

    def test_a_round_ten_fix_commit_that_changes_the_line_is_made_unreviewed(self):
        v = self.ten_rounds_then_a_fix("def f():\n    return 0\n")

        self.assertEqual((v["round"], ["stays unreviewed" in d["text"] for d in v["decisions"]]), (10, [True]))

    def test_a_round_ten_fix_commit_that_misses_the_line_files_the_finding(self):
        v = self.ten_rounds_then_a_fix("def g():\n    return 11\n")

        self.assertEqual(([f["line"] for f in v["file"]], ["was filed" in d["text"] for d in v["decisions"]]),
                         ([2], [True]))

    def test_a_settled_point_is_in_the_verdict_json(self):
        self.bind()
        self.full_round(self.head, findings={"code-review": [OFF_LINES_CRITICAL]})

        decisions = self.verdict()["decisions"]

        self.assertEqual([("off the lines the change adds was filed" in d["text"], d["security"]) for d in decisions],
                         [(True, False)])

    def test_a_decision_naming_a_security_category_is_marked_security(self):
        self.bind()
        found = {**OFF_LINES_CRITICAL, "category": "injection", "rule": "SEC-2"}
        self.full_round(self.head, findings={"code-review": [found]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=visibility("private")):
            decisions = self.verdict()["decisions"]

        self.assertEqual([d["security"] for d in decisions], [True])

    def test_a_finding_another_pass_called_security_is_flagged_in_the_json(self):
        self.bind()
        plain = {**self.SECURITY, "category": "naming", "rule": "ENG-1", "severity": "low"}
        self.full_round(self.head, findings={"code-review": [plain], "security-review": [{**plain, "rule": "SEC-2"}]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=visibility("private")):
            filed = self.verdict()["file"]

        self.assertEqual([f["security"] for f in filed], [True])

    def test_a_plan_run_keeps_the_judgement_stop(self):
        self.bind()
        self.full_round(self.head, findings={"code-review": [OFF_LINES_CRITICAL]})

        with mock.patch.dict(os.environ, {"TRIMTAB_PLAN_RUN": "1"}):
            v = self.verdict()

        self.assertEqual((v["verdict"], v["code"]), ("stop", "off_scope_blocker"))

    def test_the_run_flag_keeps_the_judgement_stop(self):
        self.bind()
        self.full_round(self.head, findings={"code-review": [OFF_LINES_CRITICAL]})

        code, out, err = self.run_cli("verdict", "--run")

        self.assertEqual((code, json.loads(out)["code"]), (0, "off_scope_blocker"), err)

    def plan_run(self, finding):
        """The verdict on one finding with the change on a plan item's branch, whose ledger is its own."""
        branch = "plan/0001-x/item-01-part1"
        git(self.repo, "branch", "-m", branch)
        self.ledger = Ledger(self.cfg, REPO, branch, clock=lambda: NOW)
        self.bind(*git(self.repo, "rev-list", "main..HEAD").split())
        self.full_round(self.head, findings={"code-review": [finding]})
        return self.verdict()

    def test_the_run_flag_in_the_environment_keeps_the_stop_on_an_old_finding(self):
        """Only the branch the ledger is kept for loosens the stop: a command can set its own environment."""
        self.bind()
        self.full_round(self.head, findings={"code-review": [{**OFF_LINES_CRITICAL, "origin": "pre-existing"}]})

        with mock.patch.dict(os.environ, {"TRIMTAB_PLAN_RUN": "1"}):
            self.assertEqual(self.verdict()["code"], "off_scope_blocker")

    def test_a_second_copy_of_an_old_line_in_a_file_git_shows_no_lines_for_stops_a_plan_run(self):
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, ".gitattributes", "app/hidden.py -diff\n")
        commit(self.repo, "app/hidden.py", "try_it()\n")
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")
        self.head = commit(self.repo, "app/hidden.py", "try_it()\nother()\ntry_it()\n")
        found = {**OFF_LINES_CRITICAL, "path": "app/hidden.py", "line": 3, "origin": "pre-existing"}

        self.assertEqual(self.plan_run(found)["code"], "off_scope_blocker")

    def test_an_old_finding_does_not_stop_a_plan_run(self):
        v = self.plan_run({**OFF_LINES_CRITICAL, "origin": "pre-existing"})

        self.assertNotEqual(v["code"], "off_scope_blocker")
        self.assertEqual([(f["path"], f["severity"], f["security"]) for f in v["pre_existing"]],
                         [("app/base.py", "critical", False)])

    def test_an_old_finding_in_a_file_git_shows_no_lines_for_stops_a_plan_run(self):
        """A file marked `-diff` shows no added line, so only the merge-base says whether its lines are old."""
        commit(self.repo, ".gitattributes", "app/hidden.py -diff\n")
        self.head = commit(self.repo, "app/hidden.py", "try_it()\n")

        v = self.plan_run({**OFF_LINES_CRITICAL, "path": "app/hidden.py", "origin": "pre-existing"})

        self.assertEqual((v["code"], v["pre_existing"]), ("off_scope_blocker", []))

    def a_documentation_finding(self, text, line, path="app/old.py"):
        """A HIGH about documentation on `line` of a file the change does not touch."""
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, path, text)
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")
        self.head = git(self.repo, "rev-parse", "HEAD")
        return {**OFF_LINES_CRITICAL, "severity": "high", "path": path, "line": line, "category": "documentation",
                "rule": "-", "origin": "introduced"}

    def test_documentation_made_out_of_date_off_the_lines_is_listed_and_does_not_stop_a_plan_run(self):
        v = self.plan_run(self.a_documentation_finding('def f():\n    """It returns one."""\n    return 1\n', 2))

        self.assertNotEqual(v["code"], "off_scope_blocker")
        self.assertEqual([(f["path"], f["line"], f["severity"]) for f in v["documentation"]],
                         [("app/old.py", 2, "high")])

    def test_one_in_the_projects_own_rules_stops_a_plan_run(self):
        found = self.a_documentation_finding("Text.\n", 1, path="guide/house.md")
        with mock.patch.object(Facts, "rules", lambda facts, commit: ([], "guide")):
            self.assertEqual(self.plan_run(found)["code"], "off_scope_blocker")

    def test_one_on_a_line_of_code_stops_a_plan_run(self):
        v = self.plan_run(self.a_documentation_finding('def f():\n    """It returns one."""\n    return 1\n', 3))

        self.assertEqual((v["code"], v["documentation"]), ("off_scope_blocker", []))

    def test_one_the_change_wrote_in_a_file_git_shows_no_lines_for_stops_a_plan_run(self):
        commit(self.repo, ".gitattributes", "docs/hidden.md -diff\n")
        self.head = commit(self.repo, "docs/hidden.md", "New text.\n")
        found = {**OFF_LINES_CRITICAL, "severity": "high", "path": "docs/hidden.md", "category": "documentation"}

        self.assertEqual(self.plan_run(found)["code"], "off_scope_blocker")

    def test_a_finding_recorded_without_an_origin_still_stops_a_plan_run(self):
        self.assertEqual(self.plan_run(OFF_LINES_CRITICAL)["code"], "off_scope_blocker")

    def test_the_run_flag_alone_keeps_the_stop_on_an_old_finding(self):
        self.bind()
        self.full_round(self.head, findings={"code-review": [{**OFF_LINES_CRITICAL, "origin": "pre-existing"}]})

        code, out, err = self.run_cli("verdict", "--run")

        self.assertEqual((code, json.loads(out)["code"]), (0, "off_scope_blocker"), err)

    def test_a_repository_name_out_of_shape_decides_nothing(self):
        code, out, err = self.run_cli("verdict", repo="owner/../x")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("owner/name", err)

    def test_the_repository_defaults_to_the_checkouts_origin(self):
        code, out, err = self.run_cli("verdict", repo=None)

        self.assertEqual(code, 0, err)

    def test_a_repo_other_than_the_checkouts_origin_decides_nothing(self):
        code, out, err = self.run_cli("comment", repo="other/private")

        self.assertEqual((code, out, "is not the checkout's origin" in err), (2, "", True))

    def test_a_checkout_with_no_github_origin_decides_nothing(self):
        git(self.repo, "remote", "set-url", "origin", "/srv/git/proj")

        code, out, err = self.run_cli("verdict")

        self.assertEqual((code, "no GitHub remote" in err), (2, True))

    def test_a_url_rewrite_of_origin_decides_nothing(self):
        git(self.repo, "config", "url.https://github.com/other/.insteadOf", "https://github.com/owner/")

        code, _, err = self.run_cli("verdict")

        self.assertEqual((code, "insteadOf" in err), (2, True))

    def test_a_second_github_remote_decides_nothing(self):
        git(self.repo, "remote", "add", "upstream", "https://github.com/other/proj.git")

        code, out, err = self.run_cli("verdict")

        self.assertEqual((code, "origin" in err), (2, True))

    def test_an_instance_that_cannot_be_read_decides_nothing(self):
        with mock.patch.dict(os.environ, {"TRIMTAB_INSTANCE": str(self.repo / "no-instance")}):
            code, out, _ = self.run_cli("verdict")

        self.assertEqual((code, out), (2, ""))

    def test_the_read_only_commands_write_nothing(self):
        self.bind()
        self.full_round(self.head)
        before = {p: p.read_bytes() for p in self.ledger.root.iterdir()}

        for action in ("status", "verdict", "check-fixes", "comment"):
            with mock.patch("trimtab.reviewround_reader._gh", side_effect=OSError):
                self.run_cli(action)

        self.assertEqual({p: p.read_bytes() for p in self.ledger.root.iterdir()}, before)

    def test_a_pass_triage_selects_but_never_ran_keeps_the_round_open(self):
        self.bind()
        self.full_round(self.head, passes=("code-review", "trimtab-review"))

        v = self.verdict()

        self.assertEqual((v["verdict"], v["missing"]), ("review", ["security-review"]))

    def test_each_finding_says_whether_it_is_a_security_finding(self):
        self.bind()
        item = {"severity": "medium", "path": "app/x.py", "line": 2, "category": "injection", "rule": "SEC-4",
                "key": "a" * 64, "text": "Input reaches the query.", "fix": "Bind it."}
        self.full_round(self.head, findings={"security-review": [item]})

        v = self.verdict()

        self.assertEqual([f["security"] for f in v["fix"]], [True])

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


class Resumed(Command):
    """Session A stops part way through a round and session B takes over (ADR 0115)."""

    A, B = SESSION, "session-b"

    def setUp(self):
        super().setUp()
        self.now = "2026-12-20T10:00:00+00:00"
        self.branch = "plan/0001-x/item-01-part1"
        git(self.repo, "branch", "-m", self.branch)
        self.ledger = Ledger(self.cfg, REPO, self.branch, clock=lambda: self.now)
        self.first = self.head
        self.ledger.commit(self.head, self.A)
        self.ledger.call(self.A, self.head)

    def stops_part_way(self, findings=()):
        self.ledger.triage(self.first)
        self.ledger.review_pass(self.first, "code-review")
        self.ledger.findings(self.first, "code-review", "1" * 64, list(findings))
        stopped = commit(self.repo, "docs/" "plans/progress/0001-x/item-01-part1.md", "blocked: the session ended\n")
        self.ledger.commit(stopped, self.A)
        return stopped

    def takes_over(self, session, follows, head, rounds=1, at="2026-12-20T11:00:00+00:00"):
        self.now = at
        self.ledger.resume(session, head, session_hash(follows), rounds)

    def a_finding(self, **changed):
        text = "    return 1"
        key = reviewround.thread_key("app/x.py", "naming", text)
        return {"severity": "high", "path": "app/x.py", "line": 2, "category": "naming", "rule": "-", "key": key,
                "text": "Return says nothing.", "fix": "Name it.", **changed}

    def test_the_new_session_gets_a_verdict_that_is_not_a_stop(self):
        stopped = self.stops_part_way()
        self.takes_over(self.B, self.A, stopped)
        self.ledger.call(self.B, stopped)

        self.assertEqual([self.verdict()[k] for k in ("verdict", "code", "round")], ["review", "next_round", 2])

        self.full_round(stopped)
        v = self.verdict()

        self.assertEqual((v["code"], v["round"]), ("secret_scan", 2), v["reason"])  # all that is left: no scan job here

    def test_a_finding_recorded_in_the_interrupted_round_is_judged_in_the_next(self):
        stopped = self.stops_part_way([self.a_finding()])
        moved = commit(self.repo, "app/x.py", "def f():\n    # why\n    return 1\n")
        self.ledger.commit(moved, self.A)
        self.takes_over(self.B, self.A, moved)
        self.ledger.call(self.B, moved)
        self.full_round(moved)

        v = self.verdict()

        self.assertEqual((v["verdict"], [(f["path"], f["line"], f["severity"]) for f in v["fix"]]),
                         ("fix", [("app/x.py", 3, "high")]), v["reason"])

    def test_a_finding_whose_line_is_gone_is_not_carried(self):
        self.stops_part_way([self.a_finding()])
        fixed = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        self.ledger.commit(fixed, self.A)
        self.takes_over(self.B, self.A, fixed)
        self.ledger.call(self.B, fixed)
        self.full_round(fixed)

        v = self.verdict()

        self.assertEqual(v["code"], "secret_scan")
        self.assertTrue(any("naming in app/x.py" in d["text"] for d in v["decisions"]), v["decisions"])

    def test_findings_are_carried_through_two_interrupted_rounds(self):
        stopped = self.stops_part_way([self.a_finding()])
        self.takes_over(self.B, self.A, stopped)
        self.ledger.call(self.B, stopped)
        self.ledger.triage(stopped)
        again = commit(self.repo, "docs/" "plans/progress/0001-x/item-01-part1.md", "blocked: again\n")
        self.ledger.commit(again, self.B)
        self.takes_over("session-c", self.B, again, rounds=2, at="2026-12-20T12:00:00+00:00")
        self.ledger.call("session-c", again)
        self.full_round(again)

        v = self.verdict()

        self.assertEqual((v["verdict"], v["round"], len(v["fix"])), ("fix", 3, 1), v["reason"])

    def test_a_round_the_new_session_worked_in_is_its_own_to_finish(self):
        self.ledger.triage(self.first)
        self.takes_over(self.B, self.A, self.first)
        self.ledger.call(self.B, self.first)
        self.now = "2026-12-20T11:30:00+00:00"
        self.ledger.review_pass(self.first, "code-review")
        moved = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        self.ledger.commit(moved, self.B)
        self.ledger.call(self.B, moved)

        self.assertEqual(self.verdict()["code"], "head_moved_incomplete")

    def test_resume_reports_the_takeover_the_guard_recorded(self):
        self.takes_over(self.B, self.A, self.head, rounds=0)

        code, said = self.resumed(self.B)

        self.assertEqual((code, said["owner"], said["taken_over"], said["at"]), (0, "this session", True, self.head))

    def resumed(self, session):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
            code, out, err = self.run_cli("resume")
        self.assertIn(code, (0, 1), err)
        return code, json.loads(out)

    def test_resume_by_the_session_that_already_owns_the_loop_is_no_failure(self):
        code, said = self.resumed(self.A)

        self.assertEqual((code, said["owner"], said["taken_over"]), (0, "this session", False))

    def test_resume_with_nobody_to_follow_is_no_failure(self):
        self.ledger = Ledger(self.cfg, REPO, "plan/0001-x/item-02-part1", clock=lambda: self.now)
        git(self.repo, "branch", "-m", "plan/0001-x/item-02-part1")

        code, said = self.resumed(self.B)

        self.assertEqual((code, said["owner"]), (0, "none"))

    def test_resume_the_guard_did_not_record_is_a_failure(self):
        """A guard that was off records nothing, whoever owns the loop."""
        self.assertEqual((self.resumed(self.B)[0], self.resumed(self.B)[1]["owner"]), (1, "another session"))

        self.takes_over(self.B, self.A, self.head, rounds=0)

        self.assertEqual(self.resumed("session-c")[0], 1)
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
            code, out, _ = self.run_cli("resume")
        self.assertEqual((code, json.loads(out)["owner"]), (1, "unknown"))

    def test_resume_lists_what_the_stopped_session_was_told_to_fix(self):
        self.full_round(self.first, findings={"code-review": [self.a_finding()]})
        stopped = commit(self.repo, "docs/" "plans/progress/0001-x/item-01-part1.md", "blocked\n")
        self.ledger.commit(stopped, self.A)
        self.takes_over(self.B, self.A, stopped)

        self.assertEqual([(f["path"], f["severity"]) for f in self.resumed(self.B)[1]["to_fix"]], [("app/x.py", "high")])

    def leaves_its_round(self, session):
        """`session` commits without finishing the round, and looks at the verdict."""
        moved = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        self.ledger.commit(moved, session)
        self.ledger.call(session, moved)
        return self.verdict()["code"]

    def test_a_session_cannot_close_a_round_it_ran_a_pass_in_by_taking_over_after_it(self):
        """Else it could read a finding in a pass's output, submit nothing, and drop the round (ADR 0115)."""
        self.ledger.triage(self.first)
        self.ledger.review_pass(self.first, "code-review", self.B)
        self.takes_over(self.B, self.A, self.first)

        self.assertEqual(self.leaves_its_round(self.B), "head_moved_incomplete")

    def test_loading_a_skill_that_is_no_review_pass_is_not_work_in_the_round(self):
        self.ledger.triage(self.first)
        self.ledger.review_pass(self.first, "code-review", self.A)
        self.takes_over(self.B, self.A, self.first)
        self.now = "2026-12-20T11:30:00+00:00"
        self.ledger.review_pass(self.first, "plan-item", self.B)

        self.assertEqual(self.leaves_its_round(self.B), "next_round")

    def test_a_round_opened_after_the_takeover_is_not_closed_by_it(self):
        self.takes_over(self.B, self.A, self.first, rounds=0)
        self.ledger.triage(self.first)  # within the same second

        self.assertEqual(self.leaves_its_round(self.B), "head_moved_incomplete")

    def test_a_third_session_may_close_the_round_the_second_worked_in(self):
        self.ledger.triage(self.first)
        self.takes_over(self.B, self.A, self.first)
        self.now = "2026-12-20T11:30:00+00:00"
        self.ledger.review_pass(self.first, "code-review", self.B)
        self.takes_over("session-c", self.B, self.first, at="2026-12-20T12:00:00+00:00")

        self.assertEqual(self.leaves_its_round("session-c"), "next_round")

    def test_a_finding_whose_line_appears_twice_is_carried_to_the_nearest(self):
        self.stops_part_way([self.a_finding(line=2)])
        twice = commit(self.repo, "app/x.py", "def f():\n    # why\n    return 1\n\n\ndef g():\n    return 1\n")
        again = commit(self.repo, "app/x.py", "def g():\n" + "    pass\n" * 3 + "    return 1\n\n\ndef f():\n"
                       "    return 1\n")
        for sha in (twice, again):
            self.ledger.commit(sha, self.A)
        self.takes_over(self.B, self.A, again)
        self.ledger.call(self.B, again)
        self.full_round(again)

        self.assertEqual([f["line"] for f in self.verdict()["fix"]], [5])

    def test_a_security_finding_stays_one_when_it_is_carried(self):
        key = reviewround.thread_key("app/x.py", "security", "    return 1")
        stopped = self.stops_part_way([self.a_finding(category="security", key=key)])
        self.takes_over(self.B, self.A, stopped)
        self.ledger.call(self.B, stopped)
        self.full_round(stopped)

        self.assertEqual([f["security"] for f in self.verdict()["fix"]], [True])

    def test_status_names_the_takeover_to_a_session_that_does_not_own_the_loop(self):
        said = {}
        for name in (self.A, self.B):
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": name}):
                said[name] = " ".join(json.loads(self.run_cli("status")[1])["problems"])

        self.assertNotIn("another session", said[self.A])
        self.assertIn("another session runs this branch's review loop", said[self.B])
        self.assertIn("trimtab review-round resume", said[self.B])

    def test_with_no_takeover_the_second_session_is_still_a_stop(self):
        stopped = self.stops_part_way()
        self.ledger.call(self.B, stopped)

        self.assertEqual(self.verdict()["verdict"], "stop")

    def test_a_commit_nobody_recorded_is_still_a_stop_after_a_takeover(self):
        self.stops_part_way()
        foreign = commit(self.repo, "app/x.py", "def f():\n    return 3\n")
        self.takes_over(self.B, self.A, foreign)
        self.ledger.call(self.B, foreign)
        no_fact = [mock.Mock(returncode=0, stdout=json.dumps({"data": {"repository": {"c0": None}}})),
                   mock.Mock(returncode=0, stdout="[]")]

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=no_fact):
            v = self.verdict()

        self.assertEqual((v["verdict"], v["code"]), ("stop", "report_only"))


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

        self.assertEqual(code, 1)  # a caller gating on the exit code alone still refuses a breach
        self.assertEqual(json.loads(out)["breaches"], ["edits outside the change's files and their tests: app/base.py"])
        self.assertEqual(v["verdict"], "stop")

    def test_a_plan_run_that_fixes_a_finding_and_records_the_round_goes_on(self):
        """The stop every plan run met after a round that found something (ADR 0115)."""
        branch = "plan/0001-x/item-01-part1"
        git(self.repo, "branch", "-m", branch)
        self.ledger = Ledger(self.cfg, REPO, branch, clock=lambda: NOW)
        first = self.head
        self.full_round(first, findings={"code-review": [
            {"severity": "medium", "path": "app/x.py", "line": 2, "category": "naming", "rule": "-",
             "key": "a" * 64, "text": "Return says nothing.", "fix": "Name it."}]})
        fixed = commit(self.repo, "app/x.py", "def f():\n    return 2\n")
        entry = commit(self.repo, "docs/" "plans/unauthorised/0001-x/item-01-part1-01.md", "# Later\n")
        record = commit(self.repo, "docs/" "plans/progress/0001-x/item-01-part1.md", "- round 1 (abcdef1): fixed\n")
        self.bind(first, fixed, entry, record, head=record)

        v = self.verdict()

        self.assertEqual((v["verdict"], v["code"], v["round"]), ("review", "next_round", 2), v["reason"])

    def test_a_fix_inside_the_changes_files_is_no_breach(self):
        first = self.head
        self.full_round(first)
        commit(self.repo, "app/x.py", "def f():\n    return 2\n")

        code, out, _ = self.run_cli("check-fixes")

        self.assertEqual(code, 0)

        self.assertEqual(json.loads(out)["breaches"], [])

    def test_a_fix_that_weakens_a_test_from_the_merge_base_breaches_from_a_subdirectory_too(self):
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 1\n")
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")
        first = git(self.repo, "rev-parse", "HEAD")
        self.full_round(first)
        commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 2\n")

        _, out, _ = self.run_cli("check-fixes", where=self.repo / "app")

        self.assertIn("changes a test line present at the merge-base: tests/test_x.py", json.loads(out)["breaches"])

    def test_a_test_file_marked_binary_by_attributes_still_breaches(self):
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, ".gitattributes", "tests/test_x.py binary\n")
        commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 1\n")
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")
        self.full_round(git(self.repo, "rev-parse", "HEAD"))
        commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 2\n")

        _, out, _ = self.run_cli("check-fixes")

        self.assertTrue(json.loads(out)["breaches"])

    def facts(self) -> Facts:
        return Facts(self.repo, REPO, BRANCH, "main", self.cfg, environ=os.environ)

    def rule(self, prefix: str) -> str:
        return f'---\nid_prefix: {prefix}\npaths: ["app/**"]\n---\n\n## 1. App\n\n- **REQUIRE** a thing.\n'

    def test_a_rule_committed_at_the_head_reaches_the_change(self):
        head = commit(self.repo, f"{project_config.ProjectConfig.rules_dir}/App.md", self.rule("APP"))

        items = self.facts().items(git(self.repo, "merge-base", "main", head), head)

        self.assertIn("APP-1", items.split(","))

    def on_main(self, path: str, body: str) -> None:
        """A rule merged on the default branch before the change, and the branch rebased onto it."""
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, path, body)
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")

    def test_a_rule_the_change_deletes_still_reaches_it(self):
        path = f"{project_config.ProjectConfig.rules_dir}/App.md"
        self.on_main(path, self.rule("APP"))
        git(self.repo, "rm", "-q", path)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "drop rule")
        head = git(self.repo, "rev-parse", "HEAD")

        items = self.facts().items(git(self.repo, "merge-base", "main", head), head)

        self.assertIn("APP-1", items.split(","))

    def test_a_rule_the_change_swaps_for_a_link_still_reaches_it(self):
        path = f"{project_config.ProjectConfig.rules_dir}/App.md"
        self.on_main(path, self.rule("APP"))
        (self.repo / path).unlink()
        (self.repo / path).symlink_to("/dev/null")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "link rule")
        head = git(self.repo, "rev-parse", "HEAD")

        items = self.facts().items(git(self.repo, "merge-base", "main", head), head)

        self.assertIn("APP-1", items.split(","))

    def test_an_uncommitted_rule_file_is_not_read(self):
        rules = self.repo / project_config.ProjectConfig.rules_dir
        rules.mkdir(parents=True, exist_ok=True)
        (rules / "Planted.md").write_text(self.rule("PLT"), encoding="utf-8")

        items = self.facts().items(git(self.repo, "merge-base", "main", self.head), self.head)

        self.assertNotIn("PLT-1", items.split(","))

    def test_a_committed_rule_edited_in_the_work_tree_is_read_as_committed(self):
        path = f"{project_config.ProjectConfig.rules_dir}/App.md"
        head = commit(self.repo, path, self.rule("APP"))
        (self.repo / path).write_text(self.rule("CHG"), encoding="utf-8")

        items = self.facts().items(git(self.repo, "merge-base", "main", head), head)

        self.assertEqual(("APP-1" in items, "CHG-1" in items), (True, False))

    def test_a_rule_at_an_earlier_round_head_is_read_at_that_head(self):
        path = f"{project_config.ProjectConfig.rules_dir}/App.md"
        first = commit(self.repo, path, self.rule("ONE"))
        commit(self.repo, path, self.rule("TWO"))

        items = self.facts().items(git(self.repo, "merge-base", "main", first), first)

        self.assertEqual(("ONE-1" in items, "TWO-1" in items), (True, False))

    def test_an_uncommitted_rule_file_still_lets_the_verdict_decide(self):
        self.bind()
        self.full_round(self.head)
        rules = self.repo / project_config.ProjectConfig.rules_dir
        rules.mkdir(parents=True, exist_ok=True)
        (rules / "Planted.md").write_text("# planted\n", encoding="utf-8")

        code, _, err = self.run_cli("verdict")

        self.assertEqual(code, 0, err)

    def test_a_merge_base_test_line_holding_a_carriage_return_is_still_matched(self):
        git(self.repo, "switch", "-q", "main")
        commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 1\r  # pinned\n")
        git(self.repo, "switch", "-q", BRANCH)
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "rebase", "-q", "main")
        self.full_round(git(self.repo, "rev-parse", "HEAD"))
        commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 2\n")

        _, out, _ = self.run_cli("check-fixes")

        self.assertIn("changes a test line present at the merge-base: tests/test_x.py", json.loads(out)["breaches"])

    def test_with_no_instance_named_the_fix_limits_decide_nothing(self):
        self.full_round(self.head)
        commit(self.repo, "app/x.py", "def f():\n    return 2\n")

        with mock.patch.dict(os.environ):
            del os.environ["TRIMTAB_INSTANCE"]
            code, out, err = self.run_cli("check-fixes")

        self.assertEqual((code, out), (2, ""))
        self.assertIn("instance", err)

    def test_a_fix_that_lowers_an_instance_threshold_breaches(self):
        inst = Path(os.environ["TRIMTAB_INSTANCE"])
        data = json.loads((inst / "instance.json").read_text())
        (inst / "instance.json").write_text(json.dumps({**data, "fix_limits": {"thresholds": ["fail_under"]}}))
        first = commit(self.repo, "app/cov.cfg", "fail_under = 90\n")
        self.full_round(first)
        commit(self.repo, "app/cov.cfg", "fail_under = 70\n")

        _, out, _ = self.run_cli("check-fixes")

        self.assertTrue(any("threshold" in b for b in json.loads(out)["breaches"]))

    def test_a_change_to_a_file_with_a_non_ascii_name_is_judged(self):
        commit(self.repo, "app/caf\u00e9.py", "x = 1\n")
        self.bind(*git(self.repo, "rev-list", "main..HEAD").split())

        code, _, err = self.run_cli("verdict")

        self.assertEqual(code, 0, err)

    def test_a_fix_that_deletes_a_test_file_breaches(self):
        first = commit(self.repo, "tests/test_x.py", "def test_f():\n    assert f() == 1\n")
        self.full_round(first)
        git(self.repo, "rm", "-q", "tests/test_x.py")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "rm")

        _, out, _ = self.run_cli("check-fixes")

        self.assertTrue(any("deletes a test file" in b for b in json.loads(out)["breaches"]))


class Comment(Command):
    def test_a_repository_github_reports_private_shows_security_detail(self):
        item = {"severity": "low", "path": "app/x.py", "line": 2, "category": "injection", "rule": "SEC-4",
                "key": "a" * 64, "text": "Input reaches the query.", "fix": "Bind it."}
        self.full_round(self.head, findings={"security-review": [item]})
        answer = mock.Mock(returncode=0, stdout="private\n")

        with mock.patch("trimtab.reviewround_reader._gh", return_value=answer):
            _, out, _ = self.run_cli("comment")

        self.assertIn("Input reaches the query.", out)

    def test_an_internal_repository_is_not_private(self):
        item = {"severity": "low", "path": "app/x.py", "line": 2, "category": "injection", "rule": "SEC-4",
                "key": "a" * 64, "text": "Input reaches the query.", "fix": "Bind it."}
        self.full_round(self.head, findings={"security-review": [item]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=mock.Mock(returncode=0, stdout="internal\n")):
            _, out, _ = self.run_cli("comment")

        self.assertNotIn("Input reaches the query.", out)

    def test_a_failed_read_of_the_repository_withholds_security_detail(self):
        item = {"severity": "low", "path": "app/x.py", "line": 2, "category": "injection", "rule": "SEC-4",
                "key": "a" * 64, "text": "Input reaches the query.", "fix": "Bind it."}
        self.full_round(self.head, findings={"security-review": [item]})

        with mock.patch("trimtab.reviewround_reader._gh", return_value=mock.Mock(returncode=1, stdout="")):
            _, out, err = self.run_cli("comment")

        self.assertNotIn("Input reaches the query.", out)
        self.assertIn("not known to be private", err)

    def test_the_comment_opens_with_its_marker_and_names_the_head(self):
        self.full_round(self.head)

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=OSError):
            code, out, _ = self.run_cli("comment")

        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("<!-- trimtab-review-round v1 -->"))
        self.assertIn(self.head, out)

    def test_the_comment_ends_with_the_verdict(self):
        self.full_round(self.head)

        with mock.patch("trimtab.reviewround_reader._gh", side_effect=OSError):
            _, out, _ = self.run_cli("comment")

        self.assertIn("**Result:** stop", out)


if __name__ == "__main__":
    unittest.main()
