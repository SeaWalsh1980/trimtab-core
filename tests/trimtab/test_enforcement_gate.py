"""E20: `trimtab check-enforcement` shows each row from facts no agent can write (ADR 0063 §2).

Real git in temporary repositories; gh, a true external system, faked (TST-2)."""

import errno
import fcntl
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from enforcement_fixture import OWNERS, record_text, restated_text, row_line
from gh_fake import FakeGh, path_of, query_of
from test_scrub import isolate_git
from trimtab import cli, guardstate
from trimtab.enforcement import gate, guardgate, manifest, record, tools
from trimtab.enforcement.gate import Facts, GateError

PROJECT = "owner/project"
INSTANCE_REPO = "owner/instance"
BASE_REPO = "owner/core"
ADR_DIR = "docs/" + "adr/"  # in two pieces: the citation test reads a whole path as a citation
RECORD = ADR_DIR + "0001-the-record.md"
GITHUB_HOOK = {"file": "guard-github.sh", "event": "PreToolUse", "matcher": "Bash"}
PATHS_HOOK = {"file": "guard-paths.sh", "event": "PreToolUse", "matcher": "Edit"}
ROWS = {r.id: r for r in record.parse(record_text())}
BASE_ROWS = [rid for rid, r in ROWS.items() if r.side != record.PROJECT]
HOOKED_ROWS = [rid for rid, r in ROWS.items() if r.hooks]
GITHUB_ROWS = [rid for rid in HOOKED_ROWS if "guard-github.sh" in ROWS[rid].hooks]
PROJECT_ROWS = [rid for rid, r in ROWS.items() if r.side != record.BASE]
PINNED = ("a" * 40, "b" * 40, "c" * 40, "d" * 64)
CHECKOUT = Path("/work/project")  # the checkout a planted pass is for, where no real one is needed
OTHER_CHECKOUT = Path("/work/project-worktree")  # another checkout of the same repository


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def init(repo):
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")


def hooks_for(rid):
    row = ROWS[rid]
    if row.hooks == frozenset({"guard-paths.sh"}):
        return [PATHS_HOOK]
    return [GITHUB_HOOK] if row.hooks else []


def every_base_entry():
    return {rid: {"row_sha256": ROWS[rid].sha256, "hooks": hooks_for(rid),
                  "tests": ["test_enforcement_record.ParsesTheTable.test_reads_every_row_in_order"],
                  "decision": {"function": "trimtab.enforcement.gate:decide", "allow": 0}}
            for rid in BASE_ROWS}


def run(head, path, run_id, event="push", branch="main"):
    return {"id": run_id, "head_sha": head, "head_branch": branch, "path": path, "status": "completed",
            "event": event}


def job(head, name, conclusion="success"):
    return {"name": name, "head_sha": head, "status": "completed", "conclusion": conclusion,
            "steps": [{"name": "s"}], "runner_id": 1, "runner_name": "r"}


def skipped(head, name):
    """A job GitHub skipped on a job-level `if`: completed, concluded `skipped`, no runner and no steps."""
    return {"name": name, "head_sha": head, "status": "completed", "conclusion": "skipped",
            "steps": [], "runner_id": None, "runner_name": None}


def facts(**overrides):
    entries = manifest.parse(json.dumps({"schema_version": 1, "rows": every_base_entry()}))
    hooks = {h.file for e in entries.values() for h in e.hooks}
    base = dict(rows=tuple(ROWS.values()), entries=entries, base_ci=None, checkout=None,
                live={h: None for h in hooks}, project_jobs={rid: None for rid in PROJECT_ROWS}, pinned=PINNED)
    base.update(overrides)
    return Facts(**base)


def plant_pass(config, repository, key, epoch=None, checkout=CHECKOUT):
    """A pass as the recorder writes it, under the current epoch (made if there is none)."""
    epoch = epoch or gate.current_epoch(config)
    if epoch is None:
        epoch = os.urandom(16).hex()
        guardstate.write(guardstate.directory(config, *gate.CACHE_PARTS, create=True) / gate.EPOCH, epoch)
    gate.record_pass(config, repository, checkout, key, epoch)
    return epoch


def pass_file(config, repository, checkout=CHECKOUT):
    return config / guardstate.ROOT / gate.CACHE_PARTS[0] / gate.cache_name(repository, checkout)


def problems(results):
    return {r.id: r.problem for r in results if r.problem}


def by_number(ids):
    return sorted(ids, key=lambda r: int(r[1:]))


class Decides(unittest.TestCase):
    def test_shows_every_row_when_every_fact_holds(self):
        self.assertEqual(problems(gate.decide(facts())), {})

    def test_shows_no_base_row_while_this_bases_ci_failed(self):
        self.assertEqual(by_number(problems(gate.decide(facts(base_ci="CI failed")))), BASE_ROWS)

    def test_shows_no_base_row_hooked_or_not_on_a_changed_checkout(self):
        self.assertEqual(by_number(problems(gate.decide(facts(checkout="changed")))), BASE_ROWS)

    def test_shows_no_row_whose_hook_is_not_live(self):
        found = problems(gate.decide(facts(live={"guard-github.sh": "not linked", "guard-paths.sh": None})))

        self.assertEqual(by_number(found), GITHUB_ROWS)

    def test_skips_liveness_on_the_server(self):
        self.assertEqual(problems(gate.decide(facts(live=None))), {})

    def test_shows_no_row_whose_hook_liveness_was_never_read(self):
        self.assertEqual(by_number(problems(gate.decide(facts(live={})))), HOOKED_ROWS)

    def test_shows_no_base_row_the_manifest_leaves_out(self):
        entries = dict(facts().entries)
        del entries["E9"]

        self.assertEqual(list(problems(gate.decide(facts(entries=entries)))), ["E9"])

    def test_shows_no_project_row_the_manifest_maps(self):
        entries = dict(facts().entries)
        entries["E1"] = entries["E20"]

        self.assertIn("consuming project", problems(gate.decide(facts(entries=entries)))["E1"])

    def test_shows_no_project_row_the_instance_names_no_job_for(self):
        jobs = {rid: None for rid in PROJECT_ROWS if rid != "E1"}

        self.assertEqual(list(problems(gate.decide(facts(project_jobs=jobs)))), ["E1"])

    def test_shows_no_project_row_whose_job_failed(self):
        jobs = {**facts().project_jobs, "E3": "a job failed"}

        self.assertEqual(problems(gate.decide(facts(project_jobs=jobs))), {"E3": "a job failed"})

    def test_e22_needs_its_base_entry(self):
        entries = dict(facts().entries)
        del entries["E22"]

        self.assertEqual(list(problems(gate.decide(facts(entries=entries)))), ["E22"])

    def test_e22_needs_its_project_job(self):
        jobs = {rid: None for rid in PROJECT_ROWS if rid != "E22"}

        self.assertEqual(list(problems(gate.decide(facts(project_jobs=jobs)))), ["E22"])


class World(unittest.TestCase):
    """Three repositories (project, instance, this base's checkout) and a config dir, all real."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tmp)])
        isolate_git(self, self.tmp)
        self.git = tools.Git(environ={"HOME": str(self.tmp)})
        self.code, self.inst, self.proj, self.config = (self.tmp / n for n in ("code", "instance", "project", "config"))
        init(self.code)
        (self.code / "hooks").mkdir()
        for name in ("guard-github.sh", "guard-paths.sh"):
            (self.code / "hooks" / name).write_text("#!/bin/sh\n")
            (self.code / "hooks" / name).chmod(0o755)
        self.write_manifest(every_base_entry())
        self.base_sha = commit_all(self.code, "base")
        init(self.inst)
        (self.inst / "README").write_text("x\n")
        commit_all(self.inst, "root")
        self.merge_record(record_text())
        self.jobs = {rid: {"workflow": f".github/workflows/{rid.lower()}.yml", "job": rid.lower()}
                     for rid in PROJECT_ROWS}
        self.trimtab_sha = self.commit_instance()
        init(self.proj)
        self.head = self.commit_lock(self.trimtab_sha)
        self.config.mkdir()
        (self.config / "hooks").mkdir()
        for name in ("guard-github.sh", "guard-paths.sh"):
            (self.config / "hooks" / name).symlink_to(self.code / "hooks" / name)
        self.register()

    def serve_origin(self):
        """GitHub as a bare repository on disk, which the gate's own fetches read in its place (TST-2)."""
        self.bare = self.tmp / "origin.git"
        git(self.proj, "remote", "add", "origin", f"https://github.com/{PROJECT}.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        git(self.proj, "push", "-q", str(self.bare), "main")
        served = mock.patch.object(tools, "github_remote", lambda repository, auth: tools.Remote(
            f"file://{self.bare}", ("-c", "protocol.file.allow=always"), {}))
        served.start()
        self.addCleanup(served.stop)

    def merge_record(self, text, branch="add-record", path=RECORD):
        git(self.inst, "checkout", "-q", "-b", branch)
        (self.inst / "docs" / "adr").mkdir(parents=True, exist_ok=True)
        (self.inst / path).write_text(text)
        commit_all(self.inst, "add the record")
        git(self.inst, "checkout", "-q", "main")
        git(self.inst, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "merge", "-q", "--no-ff",
            "-m", "merge", branch)
        return git(self.inst, "rev-parse", "HEAD")

    def write_manifest(self, rows):
        path = self.code / manifest.PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema_version": 1, "rows": rows}))

    def commit_instance(self, projects=None):
        body = {"schema_version": 1, "repo": INSTANCE_REPO, "base": {"repo": BASE_REPO, "sha": self.base_sha},
                "enforcement": {"record": RECORD, "projects": projects or {PROJECT: self.jobs}}}
        (self.inst / "instance.json").write_text(json.dumps(body))
        return commit_all(self.inst, "instance")

    def commit_lock(self, trimtab_sha, base_sha=None):
        lock = {"trimtab_sha": trimtab_sha, "id_prefix": "CT", "schema_version": 2}
        if base_sha:
            lock["base_sha"] = base_sha
        (self.proj / ".claude").mkdir(exist_ok=True)
        (self.proj / ".claude" / "trimtab.json").write_text(json.dumps(lock))
        head = commit_all(self.proj, "lock")
        git(self.proj, "update-ref", "refs/remotes/origin/main", head)
        return head

    def register(self, command=None, extra=None):
        command = command or f'"{self.config}/hooks/{{}}"'
        hooks = [{"matcher": "Bash", "hooks": [{"type": "command", "command": command.format("guard-github.sh")}]},
                 {"matcher": "Edit", "hooks": [{"type": "command", "command": command.format("guard-paths.sh")}]}]
        (self.config / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": hooks}, **(extra or {})}))

    def gh(self, server_head=None, base_job="success", failing=None, branch="main"):
        answers = {f"repos/{PROJECT}": json.dumps({"default_branch": "main"}),
                   f"repos/{PROJECT}/branches/main": json.dumps({"commit": {"sha": server_head or self.head}}),
                   f"repos/{BASE_REPO}/actions/runs":
                       json.dumps({"workflow_runs": [run(self.base_sha, gate.BASE_WORKFLOW, 1)]}),
                   f"repos/{BASE_REPO}/actions/runs/1/jobs": json.dumps({"jobs": [job(self.base_sha, "lint-test",
                                                                                      base_job)]})}
        runs = [run(self.head, ref["workflow"], 100 + n, branch=branch) for n, ref in enumerate(self.jobs.values())]
        answers[f"repos/{PROJECT}/actions/runs"] = json.dumps({"workflow_runs": runs})
        for n, (rid, ref) in enumerate(self.jobs.items()):
            answers[f"repos/{PROJECT}/actions/runs/{100 + n}/jobs"] = json.dumps(
                {"jobs": [job(self.head, ref["job"], "failure" if rid == failing else "success")]})
        return FakeGh(answers)

    def gather(self, fake=None, repository=PROJECT, **kwargs):
        return gate.gather(repository, self.proj, self.inst, self.code, self.config, run=fake or self.gh(),
                           git=self.git, **kwargs)

    def found(self, fake=None, **kwargs):
        return problems(gate.decide(self.gather(fake, **kwargs)))


class Gathers(World):
    def test_shows_every_row_on_a_complete_install(self):
        self.assertEqual(self.found(), {})

    def test_reads_the_lock_at_the_default_branch_head_not_the_working_tree(self):
        (self.proj / ".claude" / "trimtab.json").write_text(json.dumps(
            {"trimtab_sha": "f" * 40, "id_prefix": "CT", "schema_version": 2}))

        self.assertEqual(self.gather().pinned[0], self.trimtab_sha)

    def test_refuses_a_fetch_that_is_not_the_servers_head(self):
        with self.assertRaises(GateError):
            self.gather(self.gh(server_head="e" * 40))

    def test_refuses_a_project_never_fetched(self):
        git(self.proj, "update-ref", "-d", "refs/remotes/origin/main")

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_lock_with_a_short_trimtab_sha(self):
        self.head = self.commit_lock(self.trimtab_sha[:12])

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_lock_that_does_not_parse(self):
        (self.proj / ".claude" / "trimtab.json").write_text("{")
        self.head = commit_all(self.proj, "broken lock")
        git(self.proj, "update-ref", "refs/remotes/origin/main", self.head)

        with self.assertRaises(GateError):
            self.gather()

    def test_ignores_a_replace_ref_that_forges_the_instance_file(self):
        body = json.loads(git(self.inst, "show", f"{self.trimtab_sha}:instance.json"))
        body["enforcement"]["projects"] = {}
        (self.inst / "instance.json").write_text(json.dumps(body))
        forged = commit_all(self.inst, "forged")
        git(self.inst, "replace", self.trimtab_sha, forged)

        self.assertEqual(self.found(), {})

    def test_refuses_an_instance_with_a_grafts_file(self):
        grafts = Path(git(self.inst, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts"))
        grafts.write_text(self.trimtab_sha + "\n")

        with self.assertRaises(GateError):
            self.gather()

    def test_reads_the_record_as_merged_not_as_edited_later(self):
        lines = "".join(row_line(r, condition="loosened" if r == "E7" else None) for r in OWNERS)
        (self.inst / RECORD).write_text(record_text(lines=lines))
        self.head = self.commit_lock(commit_all(self.inst, "edit the record"))

        self.assertEqual(self.found(), {})

    def test_reads_the_record_last_added_when_it_was_removed_and_added_again(self):
        git(self.inst, "rm", "-q", RECORD)
        commit_all(self.inst, "remove the record")
        lines = "".join(row_line(r, condition="tightened" if r == "E7" else None) for r in OWNERS)
        self.head = self.commit_lock(self.merge_record(record_text(lines=lines), branch="re-add"))

        self.assertEqual(list(self.found()), ["E7"])  # the manifest was written for the first text

    def test_reads_the_restated_rows_from_the_record_that_restates_them(self):
        self.head = self.commit_lock(self.merge_record(restated_text(), "restate", record.RESTATED))

        self.assertEqual(list(self.found()), ["E8", "E11", "E20", "E23"])  # the manifest holds the first text

    def test_shows_the_restated_rows_once_the_manifest_is_written_for_their_text(self):
        entries = every_base_entry()
        for row in record.parse_restated(restated_text()):
            entries[row.id]["row_sha256"] = row.sha256
        self.write_manifest(entries)
        self.base_sha = commit_all(self.code, "the restated text")
        self.commit_instance()
        self.head = self.commit_lock(self.merge_record(restated_text(), "restate", record.RESTATED))

        self.assertEqual(self.found(), {})

    def test_reads_the_restatement_as_merged_not_as_edited_later(self):
        self.merge_record(restated_text(), "restate", record.RESTATED)
        (self.inst / record.RESTATED).write_text(restated_text(condition="condition E8"))
        self.head = self.commit_lock(commit_all(self.inst, "edit the restatement"))

        self.assertEqual(list(self.found()), ["E8", "E11", "E20", "E23"])

    def test_refuses_a_restating_record_it_cannot_parse(self):
        self.head = self.commit_lock(self.merge_record("# no table\n", "restate", record.RESTATED))

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_record_deleted_at_the_locks_commit(self):
        git(self.inst, "rm", "-q", RECORD)
        self.head = self.commit_lock(commit_all(self.inst, "remove the record"))

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_record_the_history_never_added(self):
        body = json.loads((self.inst / "instance.json").read_text())
        body["enforcement"]["record"] = ADR_DIR + "0002-missing.md"
        (self.inst / "instance.json").write_text(json.dumps(body))
        self.head = self.commit_lock(commit_all(self.inst, "missing record"))

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_an_instance_that_names_no_record(self):
        body = json.loads((self.inst / "instance.json").read_text())
        del body["enforcement"]
        (self.inst / "instance.json").write_text(json.dumps(body))
        self.head = self.commit_lock(commit_all(self.inst, "no record"))

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_lock_whose_base_is_not_the_instances(self):
        self.head = self.commit_lock(self.trimtab_sha, base_sha="0" * 40)

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_manifest_that_breaks_its_schema(self):
        (self.code / manifest.PATH).write_text("{}")
        self.base_sha = commit_all(self.code, "bad manifest")
        self.head = self.commit_lock(self.commit_instance())

        with self.assertRaises(GateError):
            self.gather()

    def test_shows_no_base_row_when_this_bases_ci_failed(self):
        self.assertEqual(by_number(self.found(self.gh(base_job="failure"))), BASE_ROWS)

    def test_shows_no_project_row_whose_job_failed(self):
        self.assertEqual(list(self.found(self.gh(failing="E2"))), ["E2"])

    def test_shows_no_project_row_whose_run_is_for_another_branch(self):
        self.assertEqual(by_number(self.found(self.gh(branch="plan/x"))), PROJECT_ROWS)

    def test_finds_the_projects_jobs_whatever_the_case(self):
        self.head = self.commit_lock(self.commit_instance(projects={PROJECT.upper(): self.jobs}))

        self.assertEqual(self.found(), {})

    def test_server_mode_refuses_a_lock_without_the_derived_field(self):
        with self.assertRaises(GateError):
            self.gather(server=True)


class JudgesTheCheckout(World):
    def assertCheckoutRefused(self):
        self.assertEqual(by_number(self.found()), BASE_ROWS)

    def test_refuses_a_checkout_off_the_pinned_base(self):
        (self.code / "README").write_text("x\n")
        commit_all(self.code, "later")

        self.assertCheckoutRefused()

    def test_refuses_an_edited_hook(self):
        (self.code / "hooks" / "guard-github.sh").write_text("#!/bin/sh\nexit 0\n")

        self.assertCheckoutRefused()

    def test_refuses_an_edit_hidden_by_skip_worktree(self):
        git(self.code, "update-index", "--skip-worktree", "hooks/guard-github.sh")
        (self.code / "hooks" / "guard-github.sh").write_text("#!/bin/sh\nexit 0\n")

        self.assertCheckoutRefused()

    def test_refuses_an_ignored_bytecode_file(self):
        (self.code / ".gitignore").write_text("__pycache__/\n")
        pycache = self.code / "trimtab" / "enforcement" / "__pycache__"
        pycache.mkdir()
        (pycache / "gate.cpython-313.pyc").write_bytes(b"forged")

        self.assertCheckoutRefused()

    def test_refuses_a_symlink(self):
        (self.code / "hooks" / "extra.sh").symlink_to("/bin/true")

        self.assertIn("symlink", self.found()["E20"])

    @unittest.skipIf(os.geteuid() == 0, "root lists a 0111 directory, so the case cannot be staged")
    def test_refuses_a_directory_it_cannot_list(self):
        pycache = self.code / "trimtab" / "__pycache__"
        pycache.mkdir()
        (pycache / "cli.cpython-313.pyc").write_bytes(b"forged")
        pycache.chmod(0o111)
        self.addCleanup(pycache.chmod, 0o755)

        self.assertIn("cannot be listed", self.found()["E20"])

    def test_refuses_a_substituted_tree_object_for_the_base(self):
        # A well-formed tree, validly compressed, stored under the genuine tree's name: only the re-hash sees it.
        tree = git(self.code, "rev-parse", f"{self.base_sha}:hooks")
        objects = Path(git(self.code, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
        listing = git(self.code, "ls-tree", tree).replace("guard-paths.sh", "guard-pathz.sh")
        forged = subprocess.run(["git", "-C", str(self.code), "mktree"], input=listing + "\n", text=True,
                                capture_output=True, check=True).stdout.strip()
        loose, source = objects / tree[:2] / tree[2:], objects / forged[:2] / forged[2:]
        loose.chmod(0o644)
        loose.write_bytes(source.read_bytes())

        with self.assertRaises(GateError):
            self.gather()

    def test_refuses_a_top_level_dir_that_is_a_symlink(self):
        real = self.tmp / "real-hooks"
        (self.code / "hooks").rename(real)
        (self.code / "hooks").symlink_to(real)

        self.assertIn("not a plain directory", self.found()["E20"])

    def test_refuses_a_head_it_cannot_read(self):
        head = Path(git(self.code, "rev-parse", "--path-format=absolute", "--git-path", "HEAD"))
        head.unlink()
        os.mkfifo(head)  # snapshot reads it directly, so git (which would block on it) never runs here

        with self.assertRaisesRegex(GateError, "not a regular file"):
            gate.snapshot(self.code, self.config, self.proj, self.inst, [])

    def test_reads_a_linked_worktrees_branch_from_the_common_dir(self):
        linked = self.tmp / "linked"
        git(self.code, "worktree", "add", "-q", "-b", "wt", str(linked))
        own = Path(git(linked, "rev-parse", "--path-format=absolute", "--git-dir"))
        planted = own / "refs" / "heads" / "wt"  # git never reads a branch from here
        planted.parent.mkdir(parents=True)
        planted.write_text("0" * 40 + "\n")

        self.assertEqual(gate.head_of(linked), self.base_sha)

    def test_refuses_a_file_name_that_is_not_utf8(self):
        os.close(os.open(os.fsencode(self.code / "hooks") + b"/\xff.sh", os.O_CREAT | os.O_WRONLY, 0o644))

        self.assertIn("not UTF-8", self.found()["E20"])

    def test_judges_the_checkout_as_it_is_after_every_network_read(self):
        fake = self.gh()

        def edit_during_the_reads(argv, stdin):
            if "actions/runs" in " ".join(argv):
                (self.code / "hooks" / "guard-github.sh").write_text("#!/bin/sh\nexit 0\n")
            return fake(argv, stdin)

        self.assertIn("differ from the pinned base", self.found(edit_during_the_reads)["E20"])

    def test_refuses_a_hook_whose_mode_changed(self):
        (self.code / "hooks" / "guard-github.sh").chmod(0o644)

        self.assertCheckoutRefused()

    def test_refuses_a_missing_file(self):
        (self.code / "hooks" / "guard-paths.sh").unlink()

        self.assertCheckoutRefused()

    def test_reads_the_manifest_at_the_pinned_base_not_the_working_tree(self):
        self.write_manifest({})

        found = self.found()

        self.assertEqual([r for r, why in found.items() if "does not map" in why], [])


class JudgesLiveness(World):
    def test_refuses_an_unregistered_hook(self):
        (self.config / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": []}}))

        self.assertEqual(by_number(self.found()), HOOKED_ROWS)

    def test_refuses_a_hook_registered_for_another_matcher(self):
        command = f'"{self.config}/hooks/{{}}"'
        hooks = [{"matcher": "Write", "hooks": [{"type": "command", "command": command.format("guard-github.sh")}]},
                 {"matcher": "Edit", "hooks": [{"type": "command", "command": command.format("guard-paths.sh")}]}]
        (self.config / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": hooks}}))

        self.assertEqual(by_number(self.found()), GITHUB_ROWS)

    def test_refuses_the_home_command_form_for_a_config_dir_elsewhere(self):
        self.register(command='"$HOME/.claude/hooks/{}"')

        self.assertEqual(by_number(self.found()), HOOKED_ROWS)

    def test_accepts_the_home_command_form_when_the_config_dir_is_home(self):
        self.register(command='"$HOME/.claude/hooks/{}"')

        with mock.patch.object(gate, "_home_config", lambda: self.config):
            self.assertEqual(self.found(), {})

    def test_refuses_an_installed_hook_that_is_another_file(self):
        (self.config / "hooks" / "guard-github.sh").unlink()
        (self.config / "hooks" / "guard-github.sh").write_text("#!/bin/sh\n")
        (self.config / "hooks" / "guard-github.sh").chmod(0o755)  # executable, so only the link check refuses it

        self.assertEqual(by_number(self.found()), GITHUB_ROWS)

    def test_refuses_an_unreadable_settings_file(self):
        (self.config / "settings.json").write_text("{")

        self.assertEqual(by_number(self.found()), HOOKED_ROWS)

    def test_refuses_an_unreadable_optional_settings_file(self):
        (self.proj / ".claude" / "settings.local.json").write_text("{")

        self.assertEqual(by_number(self.found()), HOOKED_ROWS)

    def test_refuses_when_settings_disable_every_hook(self):
        self.register(extra={"disableAllHooks": True})

        self.assertEqual(by_number(self.found()), HOOKED_ROWS)

    def test_refuses_when_the_projects_local_settings_disable_every_hook(self):
        (self.proj / ".claude" / "settings.local.json").write_text(json.dumps({"disableAllHooks": True}))

        self.assertEqual(by_number(self.found()), HOOKED_ROWS)


class FindsTheCheckoutsRoot(World):
    """The settings judged and sealed are the checkout's, whichever directory of it a call names."""

    def test_names_the_root_from_the_root_and_from_inside(self):
        inside = self.proj / "a" / "b"
        inside.mkdir(parents=True)

        self.assertEqual({gate.checkout_root(self.git, self.proj), gate.checkout_root(self.git, inside)},
                         {self.proj.resolve()})

    def test_names_a_linked_worktree_not_its_main_checkout(self):
        worktree = self.tmp / "worktree"
        git(self.proj, "worktree", "add", "-q", "-b", "other", str(worktree))

        self.assertEqual(gate.checkout_root(self.git, worktree), worktree.resolve())

    def test_names_the_real_root_through_a_link_from_outside(self):
        inside = self.proj / "a"
        inside.mkdir()
        link = self.tmp / "link"
        link.symlink_to(inside)

        self.assertEqual(gate.checkout_root(self.git, link), self.proj.resolve())

    def test_a_git_that_is_too_slow_is_a_temporary_failure(self):
        slow = subprocess.TimeoutExpired("git", 1)
        with mock.patch.object(gate.subprocess, "run", side_effect=slow), self.assertRaises(GateError) as caught:
            gate.checkout_root(self.git, self.proj)

        self.assertTrue(gate.temporary(caught.exception))

    def test_only_a_fault_that_may_pass_is_temporary(self):
        def chained(cause):
            err = GateError("x")
            err.__cause__ = cause
            return err

        passing = (TimeoutError("x"), OSError(errno.EMFILE, "x"), OSError(errno.EIO, "x"),
                   subprocess.TimeoutExpired("git", 1))
        # An OSError with no errno is this package's own answer about a file (`snapshot`): not a fault of the read.
        lasting = (OSError(errno.ELOOP, "x"), PermissionError(errno.EACCES, "x"), FileNotFoundError(errno.ENOENT, "x"),
                   OSError("the settings file is not a regular file"), ValueError("x"), None)

        self.assertEqual([gate.temporary(chained(c)) for c in passing], [True] * len(passing))
        self.assertEqual([gate.temporary(chained(c)) for c in lasting], [False] * len(lasting))

    def test_no_repository_is_a_lasting_failure_in_gits_own_words(self):
        with self.assertRaises(GateError) as caught:
            gate.checkout_root(self.git, self.tmp)

        self.assertFalse(gate.temporary(caught.exception))
        self.assertIn("not a git repository", str(caught.exception))

    def test_refuses_a_directory_in_no_repository(self):
        with self.assertRaises(GateError):
            gate.checkout_root(self.git, self.tmp)

    def test_refuses_a_worktree_the_repositorys_config_points_elsewhere(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        git(self.proj, "config", "core.worktree", str(elsewhere))

        with self.assertRaises(GateError):
            gate.checkout_root(self.git, self.proj)

    def test_refuses_a_subdirectory_that_only_looks_like_a_repository(self):
        inside = self.proj / "a"
        (inside / ".git").mkdir(parents=True)  # git passes over it and answers for the repository above

        with self.assertRaises(GateError):
            gate.checkout_root(self.git, inside)


class DigestsTheInstall(World):
    def test_a_registration_change_changes_the_digest(self):
        before = self.gather().pinned[3]
        self.register(extra={"other": 1})

        self.assertNotEqual(self.gather().pinned[3], before)

    def test_a_relinked_hook_changes_the_digest(self):
        before = self.gather().pinned[3]
        (self.config / "hooks" / "guard-github.sh").unlink()
        (self.config / "hooks" / "guard-github.sh").symlink_to(self.tmp / "elsewhere.sh")

        self.assertNotEqual(self.gather().pinned[3], before)

    def digest(self, code=None, instance_root=None):
        hooks = [manifest.Hook(**GITHUB_HOOK)]
        return gate.install_digest(gate.snapshot(code or self.code, self.config, self.proj, instance_root or self.inst, hooks))

    def test_an_edited_file_changes_the_digest(self):
        before = self.digest()
        (self.code / "hooks" / "guard-github.sh").write_text("#!/bin/sh\nexit 0\n")

        self.assertNotEqual(self.digest(), before)

    def test_a_changed_mode_changes_the_digest(self):
        before = self.digest()
        (self.code / "hooks" / "guard-github.sh").chmod(0o644)

        self.assertNotEqual(self.digest(), before)

    def test_another_head_changes_the_digest(self):
        before = self.digest()
        (self.code / "README").write_text("x\n")
        commit_all(self.code, "later")

        self.assertNotEqual(self.digest(), before)

    def test_another_instance_root_changes_the_digest(self):
        self.assertNotEqual(self.digest(instance_root=self.tmp), self.digest())

    def test_the_projects_settings_change_the_digest(self):
        before = self.digest()
        (self.proj / ".claude" / "settings.json").write_text("{}")

        self.assertNotEqual(self.digest(), before)


class FramesTheDigest(unittest.TestCase):
    def install(self, files):
        return gate.Install(files, "a" * 40, {}, {}, ("/c", "/i"))

    def test_moving_bytes_between_a_path_and_its_body_changes_the_digest(self):
        one = self.install({"hooks/ab": (False, b"c")})
        two = self.install({"hooks/a": (False, b"bc")})

        self.assertNotEqual(gate.install_digest(one), gate.install_digest(two))

    def test_the_executable_bit_changes_the_digest(self):
        self.assertNotEqual(gate.install_digest(self.install({"hooks/a": (False, b"x")})),
                            gate.install_digest(self.install({"hooks/a": (True, b"x")})))


class ReadsOnlyWhatItJudges(World):
    def test_refuses_an_instance_that_names_no_jobs_for_this_project(self):
        self.head = self.commit_lock(self.commit_instance(projects={"other/repo": self.jobs}))

        with self.assertRaises(GateError):
            self.gather()

    def test_reads_no_job_for_a_row_this_base_owns(self):
        jobs = {**self.jobs, "E5": {"workflow": ".github/workflows/unread.yml", "job": "unread"}}
        self.head = self.commit_lock(self.commit_instance(projects={PROJECT: jobs}))

        self.assertEqual(self.found(), {})  # no answer is faked for E5's job: reading it would fail the gate

    def test_shows_no_base_row_whose_ci_ran_on_another_branch(self):
        fake = self.gh()
        fake.answers[f"repos/{BASE_REPO}/actions/runs"] = json.dumps(
            {"workflow_runs": [run(self.base_sha, gate.BASE_WORKFLOW, 1, branch="feature")]})

        self.assertEqual(by_number(self.found(fake)), BASE_ROWS)


class CachesAPass(unittest.TestCase):
    def setUp(self):
        self.config = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.config)])

    def test_reads_back_the_pass_it_wrote(self):
        plant_pass(self.config, PROJECT, PINNED)

        self.assertTrue(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_a_pass_for_any_other_key_part_is_no_pass(self):
        plant_pass(self.config, PROJECT, PINNED)
        others = [tuple("e" * len(v) if i == n else v for i, v in enumerate(PINNED)) for n in range(4)]

        self.assertEqual([gate.cached_pass(self.config, PROJECT, CHECKOUT, k) for k in others], [False] * 4)

    def test_clearing_removes_the_pass(self):
        plant_pass(self.config, PROJECT, PINNED)
        gate.clear_pass(self.config, PROJECT, CHECKOUT)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_a_pass_is_its_checkouts_alone(self):
        plant_pass(self.config, PROJECT, PINNED)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, OTHER_CHECKOUT, PINNED))

    def test_two_checkouts_of_one_repository_hold_a_pass_each(self):
        plant_pass(self.config, PROJECT, PINNED)
        plant_pass(self.config, PROJECT, PINNED, checkout=OTHER_CHECKOUT)

        held = [gate.cached_pass(self.config, PROJECT, c, PINNED) for c in (CHECKOUT, OTHER_CHECKOUT)]

        self.assertEqual(held, [True, True])

    def test_clearing_one_checkouts_pass_leaves_the_others(self):
        plant_pass(self.config, PROJECT, PINNED)
        plant_pass(self.config, PROJECT, PINNED, checkout=OTHER_CHECKOUT)

        gate.clear_pass(self.config, PROJECT, OTHER_CHECKOUT)

        self.assertTrue(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_a_repository_cleared_without_its_checkout_is_refused(self):
        plant_pass(self.config, PROJECT, PINNED)

        with self.assertRaises(GateError):
            gate.clear_pass(self.config, PROJECT)

    def test_a_checkout_cleared_without_its_repository_is_refused(self):
        plant_pass(self.config, PROJECT, PINNED)

        with self.assertRaises(GateError):
            gate.clear_pass(self.config, None, CHECKOUT)

    def test_clearing_every_pass_removes_every_checkouts(self):
        plant_pass(self.config, PROJECT, PINNED)
        plant_pass(self.config, PROJECT, PINNED, checkout=OTHER_CHECKOUT)

        gate.clear_pass(self.config)

        held = [gate.cached_pass(self.config, PROJECT, c, PINNED) for c in (CHECKOUT, OTHER_CHECKOUT)]
        self.assertEqual(held, [False, False])

    def test_a_checkout_whose_path_is_not_utf8_holds_its_own_pass(self):
        undecodable = Path(os.fsdecode(b"/work/proj\xff"))
        plant_pass(self.config, PROJECT, PINNED, checkout=undecodable)

        held = [gate.cached_pass(self.config, PROJECT, c, PINNED) for c in (undecodable, CHECKOUT)]

        self.assertEqual(held, [True, False])

    def test_a_pass_moved_to_another_checkouts_name_is_no_pass(self):
        # The pass records its checkout, so a file copied under another checkout's name is not that checkout's.
        plant_pass(self.config, PROJECT, PINNED)
        directory = self.config / guardstate.ROOT / gate.CACHE_PARTS[0]
        os.rename(directory / gate.cache_name(PROJECT, CHECKOUT), directory / gate.cache_name(PROJECT, OTHER_CHECKOUT))

        self.assertFalse(gate.cached_pass(self.config, PROJECT, OTHER_CHECKOUT, PINNED))

    def test_a_pass_from_an_earlier_epoch_is_no_pass(self):
        plant_pass(self.config, PROJECT, PINNED)
        guardstate.write(guardstate.directory(self.config, *gate.CACHE_PARTS, create=False) / gate.EPOCH,
                         os.urandom(16).hex())  # a later session started

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_no_epoch_is_no_pass(self):
        plant_pass(self.config, PROJECT, PINNED)
        os.unlink(guardstate.directory(self.config, *gate.CACHE_PARTS, create=False) / gate.EPOCH)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_writes_no_pass_without_an_epoch(self):
        with self.assertRaises(GateError):
            gate.record_pass(self.config, PROJECT, CHECKOUT, PINNED, "")

    def test_clearing_with_nothing_cached_is_harmless(self):
        gate.clear_pass(self.config, PROJECT, CHECKOUT)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_no_cache_is_no_pass(self):
        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_a_malformed_cache_is_no_pass(self):
        plant_pass(self.config, PROJECT, PINNED)
        path = self.config / guardstate.ROOT / gate.CACHE_PARTS[0] / gate.cache_name(PROJECT, CHECKOUT)
        path.write_text("{")

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_a_planted_symlink_is_no_pass(self):
        epoch = plant_pass(self.config, "other/repo", PINNED)
        directory = guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        real = self.config / "elsewhere.json"
        real.write_text(json.dumps(gate._body(PROJECT, CHECKOUT, PINNED, epoch)))
        (directory / gate.cache_name(PROJECT, CHECKOUT)).symlink_to(real)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))

    def test_a_directory_others_can_write_is_no_pass(self):
        plant_pass(self.config, PROJECT, PINNED)
        os.chmod(self.config / guardstate.ROOT, 0o777)

        self.assertFalse(gate.cached_pass(self.config, PROJECT, CHECKOUT, PINNED))


class TheCommand(World):
    def setUp(self):
        super().setUp()
        (self.inst / "rules").mkdir()
        self.serve_origin()

    def main(self, fake, repo=None, *extra):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tools, "gh_runner", lambda auth=None: fake), mock.patch.object(tools, "GhAuth", lambda: None), \
                mock.patch.object(tools, "Git", lambda **kw: self.git_for_the_command(**kw)), \
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)}), \
                mock.patch.object(cli.roots, "code_root", lambda: self.code), \
                redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check-enforcement", "--repository", PROJECT, "--repo", str(repo or self.proj),
                             "--instance", str(self.inst), *extra])
        self.said = err.getvalue()
        return code, out.getvalue()

    def test_judges_the_checkouts_settings_from_a_directory_inside_it(self):
        (self.proj / ".claude" / "settings.local.json").write_text('{"disableAllHooks": true}')
        inside = self.proj / "src"
        inside.mkdir()

        code, out = self.main(self.gh(), inside)

        self.assertEqual((code, "disableAllHooks" in out), (1, True), out)

    def test_exits_2_in_a_checkout_of_another_project(self):
        git(self.proj, "remote", "set-url", "origin", "https://github.com/owner/another.git")

        self.assertEqual(self.main(self.gh()), (2, ""))
        self.assertIn("owner/another", self.said)

    def test_exits_2_where_there_is_no_checkout(self):
        self.assertEqual(self.main(self.gh(), self.tmp)[0], 2)
        self.assertIn("names no checkout", self.said)

    def test_waits_for_a_recorder_before_it_reads_anything(self):
        self.a_recorder_at_work()

        self.assertEqual(self.main(self.gh(), self.tmp)[0], 2)

        self.assertIn("a recorder is running", self.said)
        self.assertLess(self.said.index("a recorder is running"), self.said.index("names no checkout"))

    def test_the_servers_form_waits_for_no_recorder(self):
        self.a_recorder_at_work()

        self.main(self.gh(), None, "--server")

        self.assertNotIn("a recorder is running", self.said)

    def a_recorder_at_work(self):
        """The recorder's own lock, held for the test, with the wait for it cut short."""
        directory = guardstate.directory(self.config, *gate.CACHE_PARTS, create=True)
        handle = os.open(directory / guardgate.RECORDER_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_EX)
        short = mock.patch.object(guardgate, "WAIT_SECONDS", 0.1)
        short.start()
        self.addCleanup(short.stop)

    def test_says_why_git_cannot_be_trusted(self):
        with mock.patch.object(self, "git_for_the_command", side_effect=tools.ToolError("git is not root-owned")):
            self.assertEqual(self.main(self.gh())[0], 2)

        self.assertIn("git is not root-owned", self.said)

    def git_for_the_command(self, **kw):
        return self.git

    def cached(self):
        return (self.config / guardstate.ROOT).exists()

    def test_exits_0_and_writes_nothing_when_every_row_is_shown(self):
        code, out = self.main(self.gh())

        self.assertEqual((code, out.count(" shown\n"), self.cached()), (0, 23, False))

    def test_exits_1_when_a_row_is_not_shown(self):
        code, out = self.main(self.gh(failing="E1"))

        self.assertEqual((code, "E1 not shown" in out), (1, True))

    def test_exits_2_on_a_failed_read(self):
        code, _ = self.main(FakeGh(returncode=1, stderr="HTTP 500"))

        self.assertEqual(code, 2)

    def test_exits_2_on_an_unexpected_error(self):
        with mock.patch.object(gate, "decide", side_effect=RuntimeError("boom")):
            code, _ = self.main(self.gh())

        self.assertEqual(code, 2)

PR_HEAD = "9" * 40  # the head of the pull request that was merged into the default branch
PR_ROWS = {"E2": "pull_request_target", "E3": "pull_request", "E4": "pull_request_target", "E22": "pull_request"}
GATE_TEXT = "name: plan-gate\n"  # stands for the base's E22 template, which a project copies unchanged


class PullRequestWorld:
    """A project whose E2-E4 and E22 jobs run only on pull-request events, as a mixin over `World`: the answers
    for the pull request merged as the default branch's head and for its runs."""

    def setUp(self):
        super().setUp()
        template = self.code / gate.PLAN_GATE_TEMPLATE
        template.parent.mkdir(parents=True, exist_ok=True)
        template.write_text(GATE_TEXT)
        self.base_sha = commit_all(self.code, "base with the plan-gate template")
        for rid, event in PR_ROWS.items():
            self.jobs[rid]["event"] = event
            workflow = self.proj / self.jobs[rid]["workflow"]
            workflow.parent.mkdir(parents=True, exist_ok=True)
            workflow.write_text(GATE_TEXT if rid == "E22" else "name: x\n")
        self.trimtab_sha = self.commit_instance()
        self.head = self.commit_lock(self.trimtab_sha)

    def pull(self, **overrides):
        row = {"number": 7, "state": "closed", "merged_at": "2026-12-01T00:00:00Z", "merge_commit_sha": self.head,
               "base": {"ref": "main"}, "head": {"sha": PR_HEAD, "ref": "feature"}}
        row.update(overrides)
        return row

    def gh(self, pulls=None, failing=None, run_branch="feature", events=None, extra=None, only_skipped=(),
           **kwargs):
        """`extra`: {row: conclusion of one more run of that row's job on the same head}, as a label starts one;
        `only_skipped`: the rows whose own job was skipped instead of run."""
        fake = super().gh(**kwargs)
        events = events or PR_ROWS
        runs = [run(self.head, self.jobs["E1"]["workflow"], 100, branch="main")]
        answers = {f"repos/{PROJECT}/actions/runs/100/jobs": json.dumps({"jobs": [job(self.head, "e1")]}),
                   f"repos/{PROJECT}/commits/{self.head}/pulls":
                       json.dumps([self.pull()] if pulls is None else pulls)}
        for n, (rid, event) in enumerate(events.items(), start=1):
            ref = self.jobs[rid]
            runs.append(run(PR_HEAD, ref["workflow"], 100 + n, event=event, branch=run_branch))
            answers[f"repos/{PROJECT}/actions/runs/{100 + n}/jobs"] = json.dumps(
                {"jobs": [skipped(PR_HEAD, ref["job"]) if rid in only_skipped
                          else job(PR_HEAD, ref["job"], "failure" if rid == failing else "success")]})
        for n, (rid, conclusion) in enumerate((extra or {}).items(), start=1):
            ref = self.jobs[rid]
            push = rid == "E1"
            head = self.head if push else PR_HEAD
            runs.append(run(head, ref["workflow"], 200 + n, event="push" if push else events[rid],
                            branch="main" if push else run_branch))
            answers[f"repos/{PROJECT}/actions/runs/{200 + n}/jobs"] = json.dumps(
                {"jobs": [skipped(head, ref["job"]) if conclusion == "skipped" else job(head, ref["job"], conclusion)]})
        answers[f"repos/{PROJECT}/actions/runs"] = json.dumps({"workflow_runs": runs})
        fake.answers.update(answers)
        return fake


class PullRequestRows(PullRequestWorld, World):
    """E2-E4 and E22 run on pull-request events, so no push run on the default branch ever shows them: the gate
    judges them on the pull request whose merge is the default branch's head (ADR 0101)."""

    def test_shows_rows_whose_jobs_ran_only_on_pull_request_events(self):
        self.assertEqual(self.found(), {})

    def test_the_lock_field_names_the_event_of_a_pull_request_row_and_leaves_push_out(self):
        jobs = gate.derive_lock_enforcement(self.inst, self.trimtab_sha, PROJECT, git=self.git)["jobs"]

        self.assertEqual({rid: ref.get("event") for rid, ref in jobs.items()},
                         {"E1": None, **PR_ROWS})

    def test_refuses_a_lock_whose_field_does_not_name_the_instances_events(self):
        field = gate.derive_lock_enforcement(self.inst, self.trimtab_sha, PROJECT, git=self.git)
        del field["jobs"]["E2"]["event"]
        lock = {"trimtab_sha": self.trimtab_sha, "id_prefix": "CT", "schema_version": 2, "base_sha": self.base_sha,
                "enforcement": field}
        (self.proj / ".claude" / "trimtab.json").write_text(json.dumps(lock))
        self.head = commit_all(self.proj, "a field that drops an event")
        git(self.proj, "update-ref", "refs/remotes/origin/main", self.head)

        with self.assertRaises(GateError):
            self.gather(self.gh())

    def test_shows_no_row_whose_pull_request_job_failed(self):
        self.assertEqual(list(self.found(self.gh(failing="E3"))), ["E3"])

    def test_still_needs_a_push_run_for_a_row_that_names_none(self):
        fake = self.gh()
        fake.answers[f"repos/{PROJECT}/actions/runs/100/jobs"] = json.dumps({"jobs": [job(self.head, "e1", "failure")]})

        self.assertEqual(list(self.found(fake)), ["E1"])

    def test_shows_no_pull_request_row_when_the_head_is_no_merged_pull_request(self):
        for name, pulls in {"none": [], "open": [self.pull(merged_at=None, state="open")],
                            "another merge": [self.pull(merge_commit_sha="e" * 40)],
                            "another base": [self.pull(base={"ref": "release"})],
                            "two": [self.pull(), self.pull(number=8)]}.items():
            with self.subTest(name):
                self.assertEqual(by_number(self.found(self.gh(pulls=pulls))), list(PR_ROWS))

    def test_shows_no_pull_request_row_for_a_run_of_another_branch_than_the_pull_requests(self):
        self.assertEqual(by_number(self.found(self.gh(run_branch="plan/x"))), list(PR_ROWS))

    def test_shows_no_pull_request_row_with_only_a_push_run(self):
        fake = self.gh(events={"E2": "push", "E3": "pull_request", "E4": "pull_request_target", "E22": "pull_request"})

        self.assertEqual(list(self.found(fake)), ["E2"])

    def test_shows_no_pull_request_row_whose_workflow_the_default_branch_no_longer_holds(self):
        git(self.proj, "rm", "-q", self.jobs["E3"]["workflow"])
        self.head = commit_all(self.proj, "drop the facts workflow")
        git(self.proj, "update-ref", "refs/remotes/origin/main", self.head)

        self.assertEqual(list(self.found(self.gh())), ["E3"])

    def test_refuses_a_pulls_answer_it_cannot_read_as_one_complete_list(self):
        full_page = [self.pull(number=n, merged_at=None) for n in range(100)]
        for name, pulls in {"not a list": {"message": "x"}, "a full page": full_page}.items():
            with self.subTest(name), self.assertRaises(GateError):
                self.found(self.gh(pulls=pulls))

    def test_reads_a_list_one_short_of_a_full_page(self):
        almost = [self.pull(number=n, merged_at=None) for n in range(98)] + [self.pull()]

        self.assertEqual(self.found(self.gh(pulls=almost)), {})

    def test_refuses_a_merged_pull_request_with_no_usable_head(self):
        for name, head in {"no head": None, "a short sha": {"sha": "abc", "ref": "feature"},
                           "no branch": {"sha": PR_HEAD, "ref": ""}}.items():
            with self.subTest(name), self.assertRaises(GateError):
                self.found(self.gh(pulls=[self.pull(head=head)]))

    def test_ignores_a_pulls_row_that_is_not_an_object_and_a_merged_row_with_no_base(self):
        pulls = ["x", self.pull(base=None), self.pull(base={})]

        self.assertEqual(by_number(self.found(self.gh(pulls=pulls))), list(PR_ROWS))

    def test_reads_the_head_s_pull_requests_once_for_every_row_with_a_bound_page(self):
        fake = self.gh()

        self.found(fake)

        pulls = f"repos/{PROJECT}/commits/{self.head}/pulls"
        self.assertEqual([query_of(argv) for argv in fake.argvs() if path_of(argv) == pulls], [{"per_page": "100"}])

    # A label starts a run of the review workflow whose jobs a job-level `if` skips (ADR 0101 Amendment 1).

    def test_counts_a_skipped_run_beside_a_passing_one_as_neutral(self):
        fake = self.gh(extra={"E2": "skipped", "E3": "skipped", "E4": "skipped"})

        self.assertEqual(self.found(fake), {})

    def test_shows_no_row_whose_runs_were_all_skipped(self):
        fake = self.gh(only_skipped=("E2", "E3"), extra={"E2": "skipped"})

        self.assertEqual(by_number(self.found(fake)), ["E2", "E3"])

    def test_shows_no_row_when_a_skipped_run_hides_a_failed_one(self):
        fake = self.gh(extra={"E2": "skipped", "E3": "failure", "E4": "cancelled"})

        self.assertEqual(by_number(self.found(fake)), ["E3", "E4"])

    def test_counts_a_skipped_push_attempt_for_no_row_that_names_the_push_event(self):
        fake = self.gh(extra={"E1": "skipped"})

        self.assertEqual(list(self.found(fake)), ["E1"])

    def test_counts_a_skipped_job_that_ran_steps_or_had_a_runner_for_nothing(self):
        for name, odd in {"steps": {"steps": [{"name": "s"}]}, "runner": {"runner_id": 5, "runner_name": "r"}}.items():
            with self.subTest(name):
                fake = self.gh(extra={"E2": "skipped"})
                body = json.loads(fake.answers[f"repos/{PROJECT}/actions/runs/201/jobs"])
                body["jobs"][0].update(odd)
                fake.answers[f"repos/{PROJECT}/actions/runs/201/jobs"] = json.dumps(body)

                self.assertEqual(list(self.found(fake)), ["E2"])

    def test_shows_no_row_whose_skipped_run_has_not_finished(self):
        fake = self.gh(extra={"E2": "skipped"})
        body = json.loads(fake.answers[f"repos/{PROJECT}/actions/runs"])
        body["workflow_runs"][-1]["status"] = "in_progress"
        fake.answers[f"repos/{PROJECT}/actions/runs"] = json.dumps(body)

        self.assertEqual(list(self.found(fake)), ["E2"])

    # plan-gate is skipped on every head that is not under `plan/`, and the merged pull request usually is not.

    def test_accepts_e22_when_plan_gate_was_skipped_on_a_non_plan_head_and_is_the_template(self):
        self.assertEqual(self.found(self.gh(only_skipped=("E22",))), {})

    def test_shows_no_e22_when_the_skipped_workflow_is_not_the_bases_template(self):
        (self.proj / self.jobs["E22"]["workflow"]).write_text("name: plan-gate\nif: false\n")
        self.head = commit_all(self.proj, "a gate that never runs")
        git(self.proj, "update-ref", "refs/remotes/origin/main", self.head)

        self.assertIn("is not the pinned base's", self.found(self.gh(only_skipped=("E22",)))["E22"])

    def test_shows_no_e22_when_the_base_ships_no_template(self):
        git(self.code, "rm", "-q", gate.PLAN_GATE_TEMPLATE)
        self.base_sha = commit_all(self.code, "a base without the template")
        self.trimtab_sha = self.commit_instance()
        self.head = self.commit_lock(self.trimtab_sha)

        self.assertIn("ships no", self.found(self.gh(only_skipped=("E22",)))["E22"])

    def test_refuses_a_base_tree_it_cannot_read_for_the_template(self):
        real = tools.Objects.file

        def unreadable(objects, commit, path):
            if path == gate.PLAN_GATE_TEMPLATE:
                raise tools.ToolError("the object store is unreadable")
            return real(objects, commit, path)

        with mock.patch.object(tools.Objects, "file", unreadable), self.assertRaises(GateError):
            self.found(self.gh(only_skipped=("E22",)))

    def test_shows_no_e22_for_a_skipped_run_on_a_plan_head(self):
        pull = self.pull(head={"sha": PR_HEAD, "ref": "plan/x"})

        fake = self.gh(pulls=[pull], run_branch="plan/x", only_skipped=("E22",))

        found = self.found(fake)["E22"]
        self.assertIn("was skipped; none passed", found)
        self.assertNotIn("pinned base", found)

    def test_treats_a_head_branch_that_only_resembles_plan_as_not_under_it(self):
        for ref in ("plan", "planning/x", "Plan/x"):
            with self.subTest(ref):
                pull = self.pull(head={"sha": PR_HEAD, "ref": ref})

                self.assertEqual(self.found(self.gh(pulls=[pull], run_branch=ref, only_skipped=("E22",))), {})

    def test_shows_no_e22_when_a_skipped_run_sits_beside_a_failed_one(self):
        fake = self.gh(only_skipped=("E22",), extra={"E22": "failure"})

        self.assertIn("not a completed, passing", self.found(fake)["E22"])

    def test_shows_a_passing_plan_gate_on_any_head_as_before(self):
        self.assertEqual(self.found(self.gh(extra={"E22": "skipped"})), {})


if __name__ == "__main__":
    unittest.main()
