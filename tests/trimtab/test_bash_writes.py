"""The Bash write detector (ADR 0066).

The pure rules are tested directly. The hook is tested as Claude Code runs it: hooks/bash-writes.sh
with a JSON payload on stdin, `pre` before a command and `post` after it, in a throwaway repository
with its own origin, and the exit code and stderr observed.
"""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from hook_fixture import hooks_with_path, without_hook_overrides
from trimtab import planscope
from trimtab.adapters import bash_writes as bw
from trimtab.reviewround_ledger import Ledger, session_hash

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "hooks" / "bash-writes.sh"
SESSION = "session-under-test"
FIXED_TIME = "2026-12-20T10:00:00+00:00"
PLAN = "0001-demo"
PLAN_BRANCH = f"plan/{PLAN}/item-01-part1"
THEIR_COMMIT_DATE = "2026-01-01T00:00:00+00:00"
MERGE = "git -c user.email=t@t -c user.name=t merge -q --no-ff --no-edit"
ALLOWLIST_TEXT = "src/**\n+docs/notes/**\ntests/\n" + "docs/" + "plans/**\n"


def scope(**kw):
    base = dict(allowlist=ALLOWLIST_TEXT, list_bad="", autonomous=False, plan_list=None, plan_problem="",
                in_base=frozenset(), base_known=True)
    base.update(kw)
    return bw.Scope(**base)


class Status(unittest.TestCase):
    def test_paths_are_read_from_porcelain_entries_with_their_status(self):
        out = b" M src/a.py\0?? new file.txt\0D  gone.md\0"

        self.assertEqual(bw.parse_status(out), {"src/a.py": " M", "new file.txt": "??", "gone.md": "D "})

    def test_a_path_listed_twice_keeps_both_statuses(self):
        self.assertEqual(bw.parse_status(b"D  f\0?? f\0"), {"f": "D ??"})

    def test_an_entry_in_another_form_is_refused_not_read_as_clean(self):
        with self.assertRaises(bw.BashWritesError):
            bw.parse_status(b"garbage\0")

    def test_more_paths_than_the_bound_are_refused(self):
        out = b"".join(b"?? f%d\0" % i for i in range(bw.MAX_PATHS + 1))

        with self.assertRaises(bw.BashWritesError):
            bw.parse_status(out)

    def test_flagged_paths_that_are_not_on_the_disk_are_skipped(self):
        out = b"".join(b"S sparse%d\0" % i for i in range(bw.MAX_PATHS + 1)) + b"S here.json\0"

        self.assertEqual(bw.parse_flagged(out, lambda path: path == "here.json"), {"here.json": "S"})

    def test_more_flagged_paths_on_the_disk_than_the_bound_are_refused(self):
        out = b"".join(b"S f%d\0" % i for i in range(bw.MAX_PATHS + 1))

        with self.assertRaises(bw.BashWritesError):
            bw.parse_flagged(out)

    def test_skip_worktree_and_assume_unchanged_paths_are_flagged(self):
        out = b"H src/a.py\0S hidden.json\0h quiet.md\0"

        self.assertEqual(bw.parse_flagged(out), {"hidden.json": "S", "quiet.md": "h"})


class Tree(unittest.TestCase):
    BLOB = "a" * 40

    def test_each_file_of_a_tree_is_read_with_its_mode_and_blob(self):
        out = f"100755 blob {self.BLOB}\ta file.md\0".encode()

        self.assertEqual(bw.parse_tree(out), {"a file.md": ("100755", self.BLOB)})

    def test_a_tree_entry_in_another_form_is_refused_not_skipped(self):
        for entry in (b"garbage\0", b"100644 blob short\tf\0", f"100644 {self.BLOB}\tf\0".encode()):
            with self.subTest(entry=entry), self.assertRaises(bw.BashWritesError):
                bw.parse_tree(entry)

    def test_more_tree_entries_than_the_bound_are_refused(self):
        out = b"".join(f"100644 blob {self.BLOB}\tf{i}\0".encode() for i in range(bw.MAX_PATHS + 1))

        with self.assertRaises(bw.BashWritesError):
            bw.parse_tree(out)


    def test_only_the_wanted_tree_entries_count_to_the_bound(self):
        out = b"".join(f"100644 blob {self.BLOB}\tf{i}\0".encode() for i in range(bw.MAX_PATHS + 1))

        self.assertEqual(bw.parse_tree(out, lambda path: path == "f7"), {"f7": ("100644", self.BLOB)})


class Holds(unittest.TestCase):
    """Whether a file on the disk is a blob, asked of the file alone."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "f"
        self.file.write_bytes(b"two\n")
        self.file.chmod(0o644)

    def holds(self, mode="100644", algorithm="sha1", deadline=None):
        blob = hashlib.new(algorithm, b"blob 4\0two\n").hexdigest()
        return bw.Repo(str(self.root), deadline or bw.Deadline(60)).holds("f", mode, blob)

    def test_the_same_bytes_and_mode_are_the_blob(self):
        self.assertTrue(self.holds())

    def test_a_repository_with_sha256_objects_is_read(self):
        self.assertTrue(self.holds(algorithm="sha256"))

    def test_other_bytes_are_not_the_blob(self):
        self.file.write_bytes(b"six\n")

        self.assertFalse(self.holds())

    def test_another_executable_bit_is_not_the_blob(self):
        self.assertFalse(self.holds(mode="100755"))

    def test_a_link_in_the_tree_is_never_the_blob(self):
        self.assertFalse(self.holds(mode="120000"))

    def test_a_file_anyone_may_write_is_not_the_blob(self):
        self.file.chmod(0o646)

        self.assertFalse(self.holds())

    def test_a_file_that_cannot_be_opened_raises(self):
        self.file.unlink()

        with self.assertRaises(bw.BashWritesError):
            self.holds()

    def test_a_link_on_the_disk_is_not_followed(self):
        self.file.rename(self.root / "elsewhere")
        self.file.symlink_to("elsewhere")

        with self.assertRaises(bw.BashWritesError):
            self.holds()

    def test_a_file_with_a_second_name_is_not_the_blob(self):
        os.link(self.file, self.root / "elsewhere")

        self.assertFalse(self.holds())

    def test_a_pipe_on_the_disk_is_not_the_blob(self):
        # A pipe nobody writes to reads as empty, so it is asked against the empty blob.
        self.file.unlink()
        os.mkfifo(self.file, 0o644)
        empty = hashlib.sha1(b"blob 0\0").hexdigest()

        self.assertFalse(bw.Repo(str(self.root), bw.Deadline(60)).holds("f", "100644", empty))

    def test_a_spent_deadline_stops_the_reading(self):
        ticks = iter([0.0, 10.0])

        with self.assertRaises(bw.BashWritesError):
            self.holds(deadline=bw.Deadline(7.0, clock=lambda: next(ticks)))


def GONE(path):
    return False


def STILL_THERE(path):
    return True


class Moved(unittest.TestCase):
    def test_a_path_clean_before_and_changed_after_has_moved(self):
        self.assertEqual(bw.moved({}, {"src/a.py": "f1"}, GONE), ["src/a.py"])

    def test_a_dirty_path_rewritten_has_moved(self):
        self.assertEqual(bw.moved({"src/a.py": "f1"}, {"src/a.py": "f2"}, GONE), ["src/a.py"])

    def test_a_dirty_path_left_alone_has_not_moved(self):
        self.assertEqual(bw.moved({"src/a.py": "f1"}, {"src/a.py": "f1"}, GONE), [])

    def test_a_path_restored_to_head_is_not_judged(self):
        self.assertEqual(bw.moved({"src/a.py": "f1"}, {}, GONE), [])

    def test_staging_a_path_that_was_already_modified_has_not_moved(self):
        self.assertEqual(bw.moved({"Makefile": " M|f1"}, {"Makefile": "M |f1"}, STILL_THERE), [])

    def test_staging_an_untracked_path_that_was_already_there_has_not_moved(self):
        self.assertEqual(bw.moved({"notes.txt": "??|f1"}, {"notes.txt": "A |f1"}, STILL_THERE), [])

    def test_staging_with_a_changed_file_has_moved(self):
        self.assertEqual(bw.moved({"Makefile": " M|f1"}, {"Makefile": "M |f2"}, STILL_THERE), ["Makefile"])

    def test_removing_a_modified_path_from_the_index_has_moved(self):
        self.assertEqual(bw.moved({"Makefile": " M|f1"}, {"Makefile": "D ??|f1"}, STILL_THERE), ["Makefile"])

    def test_a_harness_entry_that_is_gone_has_moved(self):
        self.assertEqual(bw.moved({"CLAUDE.local.md": "[fs]|f1"}, {}, GONE), ["CLAUDE.local.md"])

    def test_a_tracked_harness_file_restored_outside_the_walk_has_not_moved(self):
        self.assertEqual(bw.moved({".github/ci.yml": " M|f1"}, {}, STILL_THERE), [])

    def test_a_tracked_harness_file_restored_inside_the_walk_has_not_moved(self):
        self.assertEqual(bw.moved({"CLAUDE.md": " M|f1"}, {"CLAUDE.md": "[fs]|f2"}, STILL_THERE), [])

    def test_an_untracked_harness_file_that_went_quiet_has_moved(self):
        self.assertEqual(bw.moved({"CLAUDE.md": "??|f1"}, {"CLAUDE.md": "[fs]|f1"}, STILL_THERE), ["CLAUDE.md"])

    def test_a_change_to_the_index_alone_changes_the_fingerprint(self):
        st = os.stat(__file__)

        self.assertNotEqual(bw.fingerprint(" M", st), bw.fingerprint("D ??", st))


class Mode(unittest.TestCase):
    def test_either_phase_saying_autonomous_makes_the_call_autonomous(self):
        self.assertTrue(bw.judged_mode("autonomous", "interactive", "", ""))

    def test_a_plan_branch_in_the_judged_repository_makes_the_call_autonomous(self):
        self.assertTrue(bw.judged_mode("interactive", "interactive", "", PLAN_BRANCH))

    def test_interactive_everywhere_is_interactive(self):
        self.assertFalse(bw.judged_mode("interactive", "interactive", "main", "main"))

    def test_a_mode_the_classifier_never_gives_is_refused(self):
        with self.assertRaises(bw.BashWritesError):
            bw.judged_mode("", "interactive", "", "")


class HarnessWalk(unittest.TestCase):
    def test_a_spent_deadline_stops_the_walk_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".claude" / "sub").mkdir(parents=True)
            ticks = iter([0.0, 1.0, 10.0, 10.0, 10.0])
            deadline = bw.Deadline(7.0, clock=lambda: next(ticks))

            with self.assertRaises(bw.BashWritesError):
                bw.harness_paths(tmp, deadline)

    def test_the_walk_without_a_deadline_lists_nested_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".claude" / "sub").mkdir(parents=True)
            (Path(tmp) / ".claude" / "sub" / "f").write_text("x")

            self.assertIn(".claude/sub/f", bw.harness_paths(tmp))


class Deadlines(unittest.TestCase):
    def test_a_spent_deadline_refuses_the_next_git_call(self):
        ticks = iter([0.0, 10.0])
        deadline = bw.Deadline(7.0, clock=lambda: next(ticks))

        with self.assertRaises(bw.BashWritesError):
            deadline.remaining()


class Problems(unittest.TestCase):
    def test_a_listed_path_passes(self):
        self.assertEqual(bw.problems(["src/a.py"], scope()), [])

    def test_a_path_outside_the_allowlist_is_reported(self):
        found = bw.problems(["Makefile"], scope())

        self.assertEqual(len(found), 1)
        self.assertIn("outside the repository's write allowlist", found[0])

    def test_a_harness_path_is_reported_with_no_allowlist(self):
        found = bw.problems([".claude/settings.json"], scope(allowlist=None))

        self.assertIn("harness or control", found[0])

    def test_a_run_reports_a_shell_write_to_every_harness_class(self):
        # ADR 0099: guard-paths lets a run's Bash name the harness, so a shell write there
        # is caught here, after it ran, and by plan-scope at the merge. Every class layer 1
        # covers must be reported, and the run told to stop.
        classes = [".claude/rules/layering.md", ".claude/trimtab.json", "CLAUDE.md", "src/CLAUDE.local.md",
                   ".github/workflows/ci.yml", "CODEOWNERS", "docs/CODEOWNERS", ".gitleaks.toml",
                   ".trivyignore", ".bandit-allowlist.yml", "src/.claude/skills/x/SKILL.md"]
        for path in classes:
            with self.subTest(path=path):
                found = bw.problems([path], scope(autonomous=True))
                self.assertTrue(found and "harness or control" in found[0], found)
        self.assertIn("stop", bw.report(bw.problems(["CLAUDE.md"], scope(autonomous=True)), True))

    def test_an_interactive_session_with_no_allowlist_judges_layer_one_only(self):
        self.assertEqual(bw.problems(["Makefile"], scope(allowlist=None)), [])

    def test_a_run_with_no_allowlist_is_refused_everything(self):
        found = bw.problems(["src/a.py"], scope(allowlist=None, autonomous=True))

        self.assertIn("no write allowlist", found[0])

    def test_an_untrustworthy_list_refuses_every_path(self):
        found = bw.problems(["src/a.py"], scope(allowlist=None, list_bad="the write allowlist is a symlink"))

        self.assertIn("symlink", found[0])

    def test_a_create_only_path_already_on_the_default_branch_is_reported(self):
        found = bw.problems(["docs/notes/a.md"], scope(in_base=frozenset({"docs/notes/a.md"})))

        self.assertIn("already on the default branch", found[0])

    def test_a_new_file_on_a_create_only_path_passes(self):
        self.assertEqual(bw.problems(["docs/notes/new.md"], scope()), [])

    def test_a_create_only_path_with_no_merge_base_fails_closed(self):
        found = bw.problems(["docs/notes/new.md"], scope(base_known=False))

        self.assertIn("merge-base", found[0])

    def test_a_run_writing_outside_its_plan_is_reported(self):
        plan = bw.hook_plan_list("src/feature/**\n", PLAN)

        found = bw.problems(["src/other.py"], scope(autonomous=True, plan_list=plan))

        self.assertIn("outside the authorised plan's scope", found[0])

    def test_a_run_writing_inside_its_plan_passes(self):
        plan = bw.hook_plan_list("src/feature/**\n", PLAN)

        self.assertEqual(bw.problems(["src/feature/x.py"], scope(autonomous=True, plan_list=plan)), [])

    def test_a_run_may_create_its_own_progress_record(self):
        plan = bw.hook_plan_list("", PLAN)
        record = "docs/" + f"plans/progress/{PLAN}/item-01-part1.md"

        self.assertEqual(bw.problems([record], scope(autonomous=True, plan_list=plan)), [])

    def test_a_run_that_cannot_be_scoped_is_refused(self):
        found = bw.problems(["src/a.py"], scope(autonomous=True, plan_problem="no write can be scoped"))

        self.assertIn("no write can be scoped", found[0])

    def test_a_path_with_a_newline_is_printed_escaped(self):
        found = bw.problems(["evil\nBLOCKED"], scope())

        self.assertNotIn("\n", found[0])


class Names(unittest.TestCase):
    def test_a_snapshot_is_named_by_a_hash_of_session_and_call(self):
        name = bw.snapshot_name(SESSION, "toolu_01")

        self.assertNotIn(SESSION, name)
        self.assertTrue(name.endswith(".json"))

    def test_a_malformed_tool_use_id_is_refused(self):
        with self.assertRaises(bw.BashWritesError):
            bw.snapshot_name(SESSION, "../x")


class SharedRules(unittest.TestCase):
    def test_git_is_hardened_as_planscope_hardens_it(self):
        self.assertEqual((bw.GIT_STEERING, bw.GIT_PINNED), (planscope.GIT_STEERING, planscope.GIT_PINNED))


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Hook(unittest.TestCase):
    """hooks/bash-writes.sh end to end, in a repository cloned from a local origin."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name)
        origin = top / "origin"
        origin.mkdir()
        git(origin, "init", "-q", "-b", "main")
        (origin / ".claude").mkdir()
        (origin / ".claude" / "write-allowlist").write_text(ALLOWLIST_TEXT)
        for rel in ("src/a.py", "docs/notes/old.md", "Makefile"):
            (origin / rel).parent.mkdir(parents=True, exist_ok=True)
            (origin / rel).write_text("one\n")
        authorised = origin / ("docs/" + "plans") / "authorised"
        authorised.mkdir(parents=True)
        (authorised / f"{PLAN}.md").write_text("# plan\n")
        (authorised / f"{PLAN}.writes").write_text("src/feature/**\n")
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "init")
        self.repo = top / "work"
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        self.config = top / "config"
        self.config.mkdir(mode=0o700)
        self.env = {k: v for k, v in without_hook_overrides().items()
                    if k not in ("TRIMTAB_PLAN_RUN", "TRIMTAB_INSTANCE")}
        self.env["CLAUDE_CONFIG_DIR"] = str(self.config)
        self.calls = 0

    def hook(self, phase, call, env=None, event=None, script=None, **fields):
        payload = {"hook_event_name": event or ("PreToolUse" if phase == "pre" else "PostToolUse"),
                   "session_id": SESSION, "tool_use_id": call, "cwd": str(self.repo), "tool_name": "Bash",
                   "tool_input": {"command": "a command"}, **fields}
        return subprocess.run([str(script or HOOK), phase], input=json.dumps(payload), capture_output=True,
                              text=True, env=env or self.env, timeout=60)

    def around(self, command, env=None, event=None, fails=False, cwd=None):
        """Run `command` between the two phases, from `cwd` (the repository by default); return the post
        result. The command must succeed unless `fails`, so a test cannot pass on a write that never ran."""
        self.calls += 1
        call = f"toolu_{self.calls:04d}"
        where = cwd or self.repo
        said = {"cwd": str(where), "tool_input": {"command": command}}
        pre = self.hook("pre", call, env, **said)
        self.assertEqual(pre.returncode, 0, pre.stderr)
        ran = subprocess.run(["bash", "-c", command], cwd=where, check=False, capture_output=True, text=True,
                             env=env or self.env)
        if not fails:
            self.assertEqual(ran.returncode, 0, ran.stderr)
        return self.hook("post", call, env, event=event, **said)

    def commit_in_origin(self):
        """Someone else's commit, made before the call: what a fetch or pull brings in."""
        origin = self.config.parent / "origin"
        (origin / "Makefile").write_text("theirs\n")
        subprocess.run(["git", "-C", str(origin), "-c", "user.email=o@o", "-c", "user.name=o", "commit", "-qam",
                        "theirs"], check=True, capture_output=True,
                       env={**self.env, "GIT_COMMITTER_DATE": THEIR_COMMIT_DATE, "GIT_AUTHOR_DATE": THEIR_COMMIT_DATE})

    def snapshot_file(self, call):
        return self.config / "guard-state" / "bash-writes" / bw.snapshot_name(SESSION, call)

    def test_a_write_inside_the_allowlist_passes(self):
        done = self.around("sed -i s/one/two/ src/a.py && grep -q two src/a.py")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_sed_in_place_outside_the_allowlist_is_reported(self):
        done = self.around("sed -i s/one/two/ Makefile")

        self.assertEqual(done.returncode, 2)
        self.assertIn("Makefile: outside the repository's write allowlist", done.stderr)

    def test_a_redirect_creating_a_file_outside_the_allowlist_is_reported(self):
        done = self.around("echo x > stray.txt")

        self.assertIn("stray.txt", done.stderr)

    def test_tee_outside_the_allowlist_is_reported(self):
        done = self.around("echo x | tee notes.txt >/dev/null")

        self.assertIn("notes.txt", done.stderr)

    def test_a_cp_target_outside_the_allowlist_is_reported(self):
        done = self.around("cp src/a.py copied.py")

        self.assertIn("copied.py", done.stderr)

    def test_an_mv_out_of_place_reports_the_removed_source(self):
        done = self.around("mv Makefile Makefile.old")

        self.assertIn("Makefile:", done.stderr)

    def test_a_python_open_for_writing_is_reported(self):
        done = self.around("python3 -c \"open('made.txt','w').write('x')\"")

        self.assertIn("made.txt", done.stderr)

    def test_a_command_that_fails_after_writing_is_still_judged(self):
        done = self.around("echo x > stray.txt; false", fails=True)

        self.assertIn("stray.txt", done.stderr)

    def test_a_failed_call_judged_on_post_tool_use_failure_is_reported(self):
        done = self.around("echo x > stray.txt; exit 1", event="PostToolUseFailure", fails=True)

        self.assertIn("stray.txt", done.stderr)

    def test_a_commit_moved_off_head_onto_another_branch_is_reported(self):
        done = self.around("echo two > Makefile && git -c user.email=t@t -c user.name=t commit -qam x "
                           "&& git branch kept && git reset -q --hard HEAD~1")

        self.assertIn("Makefile", done.stderr)

    def test_switching_to_an_existing_branch_does_not_report_its_history(self):
        git(self.repo, "switch", "-qc", "other")
        (self.repo / "Makefile").write_text("other\n")
        git(self.repo, "commit", "-qam", "other")
        git(self.repo, "switch", "-q", "main")

        done = self.around("git switch -q other")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_merging_an_existing_branch_does_not_report_its_changes(self):
        git(self.repo, "switch", "-qc", "feature")
        (self.repo / "Makefile").write_text("feature\n")
        git(self.repo, "commit", "-qam", "feature")
        git(self.repo, "switch", "-q", "main")
        (self.repo / "src" / "a.py").write_text("main\n")
        git(self.repo, "commit", "-qam", "main side")

        done = self.around("git -c user.email=t@t -c user.name=t merge -q --no-edit feature")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_an_edit_to_a_skip_worktree_file_is_reported(self):
        done = self.around("git update-index --skip-worktree Makefile && echo two > Makefile")

        self.assertIn("Makefile", done.stderr)

    def test_core_worktree_pointing_elsewhere_does_not_hide_a_write(self):
        done = self.around(f"git config core.worktree {self.config} && echo x > stray.txt")

        self.assertIn("stray.txt", done.stderr)

    def test_turning_off_ctime_checks_does_not_hide_a_same_size_rewrite(self):
        done = self.around("git config core.trustctime false && git config core.checkStat minimal "
                           "&& t=$(stat -c %Y Makefile) && printf 'two\\n' > Makefile && touch -d @$t Makefile")

        self.assertIn("Makefile", done.stderr)

    def test_turning_off_file_modes_does_not_hide_a_mode_change(self):
        done = self.around("git config core.fileMode false && chmod +x Makefile")

        self.assertIn("Makefile", done.stderr)

    def test_turning_on_the_untracked_cache_does_not_hide_a_new_file(self):
        # The cache hides a file only with ctime checks off and a directory's mtime reset, so this does
        # not isolate the core.untrackedCache pin; it pins that a new file is still reported.
        done = self.around("git config core.untrackedCache true && git status -s >/dev/null && echo x > stray.txt")

        self.assertIn("stray.txt", done.stderr)

    def test_turning_on_ignore_case_does_not_hide_a_new_file(self):
        done = self.around("git config core.ignoreCase true && echo x > makefile")

        self.assertIn("makefile", done.stderr)

    def test_residual_a_commit_dated_before_the_call_is_not_judged(self):
        # Accepted residual, pinned so a change to it is seen (ADR 0066, routes a deliberate command can
        # take): the commit check tells the call's commits from others' work by committer time.
        done = self.around("echo two > Makefile && GIT_COMMITTER_DATE=2020-01-01T00:00:00Z "
                           "git -c user.email=t@t -c user.name=t commit -qam x")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_write_to_a_gitignored_instruction_file_is_reported(self):
        (self.repo / ".git" / "info" / "exclude").write_text("CLAUDE.local.md\n")

        done = self.around("echo x > CLAUDE.local.md")

        self.assertIn("CLAUDE.local.md: a repository harness or control path", done.stderr)

    def test_deleting_a_gitignored_instruction_file_is_reported(self):
        (self.repo / ".git" / "info" / "exclude").write_text("CLAUDE.local.md\n")
        (self.repo / "CLAUDE.local.md").write_text("local\n")

        done = self.around("rm CLAUDE.local.md")

        self.assertIn("CLAUDE.local.md", done.stderr)

    def test_a_sparse_checkout_with_many_excluded_files_is_judged(self):
        for i in range(30):
            (self.repo / "src" / f"s{i}.py").write_text("x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "many")
        git(self.repo, "sparse-checkout", "set", "--no-cone", "/Makefile", "/.claude/")

        done = self.around("echo x > stray.txt")

        self.assertIn("stray.txt", done.stderr)

    def test_staging_a_file_that_was_already_modified_is_not_reported(self):
        (self.repo / "Makefile").write_text("operator edit\n")

        done = self.around("git add Makefile")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_taking_a_modified_file_out_of_the_index_is_reported(self):
        (self.repo / "Makefile").write_text("operator edit\n")

        done = self.around("git rm -q --cached Makefile")

        self.assertIn("Makefile", done.stderr)

    def test_a_post_with_a_different_tool_use_id_says_what_to_do(self):
        self.assertEqual(self.hook("pre", "toolu_pre").returncode, 0)

        done = self.hook("post", "toolu_other")

        self.assertIn("share a tool_use_id", done.stderr)

    def test_restoring_a_tracked_harness_file_is_not_reported(self):
        (self.repo / "CLAUDE.md").write_text("tracked\n")
        git(self.repo, "add", "CLAUDE.md")
        git(self.repo, "commit", "-qm", "instructions")
        (self.repo / "CLAUDE.md").write_text("edited\n")

        done = self.around("git restore CLAUDE.md")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_writes_under_claude_worktrees_are_not_judged_as_harness(self):
        (self.repo / ".claude" / "worktrees").mkdir()
        (self.repo / ".git" / "info" / "exclude").write_text(".claude/worktrees/\n")

        done = self.around("mkdir .claude/worktrees/w && echo x > .claude/worktrees/w/f")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_core_bare_does_not_hide_a_write(self):
        done = self.around("echo x > stray.txt && git config core.bare true")

        self.assertIn("stray.txt", done.stderr)

    def test_a_harness_write_in_a_repository_with_no_commit_yet_is_reported(self):
        self.repo = self.config / "fresh"
        self.repo.mkdir()
        git(self.repo, "init", "-q")

        done = self.around("mkdir .claude && echo x > .claude/notes.txt")

        self.assertIn("harness or control", done.stderr)

    def test_a_write_from_a_subdirectory_is_judged_in_its_repository(self):
        done = self.around("echo two > ../Makefile", cwd=self.repo / "src")

        self.assertIn("Makefile", done.stderr)

    def test_a_write_in_a_worktree_is_judged_in_that_worktree(self):
        tree = self.config / "tree"
        git(self.repo, "worktree", "add", "-q", "-b", "side", str(tree))
        self.repo = tree

        done = self.around("echo x > stray.txt")

        self.assertIn("stray.txt", done.stderr)

    def test_a_same_size_rewrite_of_an_already_dirty_file_is_reported(self):
        (self.repo / "Makefile").write_text("aaa\n")

        done = self.around("sleep 0.01 && printf 'bbb\\n' > Makefile")

        self.assertIn("Makefile", done.stderr)

    def test_a_commit_pushed_to_the_default_branch_in_the_same_call_is_reported(self):
        git(self.config.parent / "origin", "config", "receive.denyCurrentBranch", "ignore")

        done = self.around("echo two > Makefile && git -c user.email=t@t -c user.name=t commit -qam x "
                           "&& git push -q origin HEAD:main")

        self.assertIn("Makefile", done.stderr)

    def test_fetching_others_work_is_not_reported(self):
        self.commit_in_origin()

        done = self.around("git fetch -q origin")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_pulling_others_work_is_not_reported(self):
        self.commit_in_origin()

        done = self.around("git pull -q --ff-only origin main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_write_to_a_gitignored_harness_file_is_reported(self):
        (self.repo / ".git" / "info" / "exclude").write_text(".claude/local.json\n")

        done = self.around("echo x > .claude/local.json")

        self.assertIn(".claude/local.json: a repository harness or control path", done.stderr)

    def test_the_detector_alone_can_be_lifted(self):
        env = {**self.env, "HOOK_ALLOW_BASH_WRITES": "1"}

        done = self.around("echo x > stray.txt", env)

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def on_github(self, branch="feat/x"):
        git(self.repo, "remote", "set-url", "origin", "https://github.com/owner/proj.git")
        git(self.repo, "switch", "-qc", branch)
        return Ledger(self.config, "owner/proj", branch, clock=lambda: FIXED_TIME)

    def commit_events(self, ledger):
        return [(e["sha"], e["session"]) for e in ledger.session_events() if e["type"] == "commit"]

    def test_a_commit_the_call_made_on_a_github_branch_is_recorded_for_the_session(self):
        ledger = self.on_github()

        done = self.around("echo two > src/a.py && git -c user.email=t@t -c user.name=t commit -qam x")
        sha = git(self.repo, "rev-parse", "HEAD")

        self.assertEqual((done.returncode, self.commit_events(ledger)), (0, [(sha, session_hash(SESSION))]))

    def test_a_call_that_commits_nothing_records_nothing(self):
        ledger = self.on_github()

        self.around("echo two > src/a.py")

        self.assertEqual(self.commit_events(ledger), [])

    def a_worktree(self, branch=PLAN_BRANCH):
        """A second checkout of the same repository, with a commit of the default branch's to merge."""
        self.on_github()
        other = self.repo.parent / "other"
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(other))
        return other, Ledger(self.config, "owner/proj", branch, clock=lambda: FIXED_TIME)

    def test_a_commit_made_in_another_worktree_named_to_git_is_recorded_for_its_branch(self):
        for spelled in ("git -C {other}", "git -c user.useConfigOnly=false -C {other}", "git -C ../other",
                        "git -C .. -C other", "GIT_EDITOR=true git -C {other}"):
            with self.subTest(spelled):
                self.setUp()
                other, ledger = self.a_worktree()
                git(self.repo, "commit", "-q", "--allow-empty", "-m", "theirs")
                git_there = spelled.format(other=other)

                done = self.around(f"{git_there} -c user.email=t@t -c user.name=t merge -q --no-ff --no-edit feat/x")

                self.assertEqual((done.returncode, self.commit_events(ledger)),
                                 (0, [(git(other, "rev-parse", "HEAD"), session_hash(SESSION))]), done.stderr)

    def test_a_commit_in_another_worktree_is_not_recorded_where_the_command_does_not_name_it_literally(self):
        other, ledger = self.a_worktree()
        commit = "-c user.email=t@t -c user.name=t commit -q --allow-empty -m x"

        for command in (f"D={other}; git -C $D {commit}", f"cd / && git -C {str(other)[1:]} {commit}"):
            with self.subTest(command):
                self.around(command)

                self.assertEqual(self.commit_events(ledger), [])

    def test_a_commit_in_another_repository_is_not_recorded_whatever_origin_it_claims(self):
        self.on_github()
        for name in ("another", "proj"):
            with self.subTest(name):
                other = self.repo.parent / name
                other.mkdir()
                git(other, "init", "-q", "-b", "feat/y")
                git(other, "remote", "add", "origin", f"https://github.com/owner/{name}.git")

                self.around(f"git -C {other} -c user.email=t@t -c user.name=t commit -q --allow-empty -m x")

                self.assertEqual([p.name for p in (self.config / "guard-state").glob("review-rounds")], [])

    def test_a_commit_in_another_worktree_of_a_path_refused_there_is_reported_and_not_recorded(self):
        """On a plan's branch the plan's own scope applies, as it would to a call run there."""
        for branch, path in ((PLAN_BRANCH, "src/a.py"), ("feat/y", "Makefile")):
            with self.subTest(branch):
                self.setUp()
                other, ledger = self.a_worktree(branch)
                (other / path).write_text("two\n")

                done = self.around(f"git -C {other} -c user.email=t@t -c user.name=t commit -qam x")

                self.assertEqual((done.returncode, self.commit_events(ledger)), (2, []))
                self.assertIn(path, done.stderr)

    def test_a_worktree_cannot_widen_what_its_commits_may_change(self):
        """Its own write allowlist is a file in it, so the list where the call runs applies too."""
        other, ledger = self.a_worktree("feat/y")
        (other / ".claude" / "write-allowlist").write_text("**\n")
        (other / "Makefile").write_text("two\n")

        done = self.around(f"git -C {other} -c user.email=t@t -c user.name=t commit -qm x Makefile")

        self.assertEqual((done.returncode, self.commit_events(ledger)), (2, []))
        self.assertIn("Makefile", done.stderr)

    def test_a_worktree_that_leaves_a_plan_branch_during_the_call_is_judged_as_the_plan_s(self):
        other, ledger = self.a_worktree()
        (other / "src" / "a.py").write_text("two\n")

        done = self.around(f"git -C {other} switch -qc feat/z && "
                           f"git -C {other} -c user.email=t@t -c user.name=t commit -qam x")

        self.assertEqual(done.returncode, 2)
        self.assertIn("src/a.py", done.stderr)
        self.assertEqual(self.commit_events(Ledger(self.config, "owner/proj", "feat/z", clock=lambda: FIXED_TIME)), [])

    def test_a_worktree_that_moves_to_another_plan_s_branch_during_the_call_is_judged_by_both_plans(self):
        other, _ = self.a_worktree()
        (other / "src" / "feature").mkdir()
        (other / "src" / "feature" / "new.py").write_text("one\n")
        git(other, "add", "-A")
        elsewhere = "plan/0002-other/item-01-part1"

        done = self.around(f"git -C {other} switch -qc {elsewhere} && "
                           f"git -C {other} -c user.email=t@t -c user.name=t commit -qm x")

        self.assertEqual(done.returncode, 2)
        self.assertEqual(self.commit_events(Ledger(self.config, "owner/proj", elsewhere, clock=lambda: FIXED_TIME)), [])

    def test_a_commit_in_another_worktree_of_a_path_allowed_there_is_recorded(self):
        other, ledger = self.a_worktree()
        (other / "src" / "feature").mkdir()
        (other / "src" / "feature" / "new.py").write_text("one\n")
        git(other, "add", "-A")

        done = self.around(f"git -C {other} -c user.email=t@t -c user.name=t commit -qm x")

        self.assertEqual((done.returncode, len(self.commit_events(ledger))), (0, 1), done.stderr)

    def test_another_sessions_commit_beside_a_command_that_only_reads_there_is_not_recorded(self):
        other, ledger = self.a_worktree()
        theirs = "git -c user.email=t@t -c user.name=t commit -q --allow-empty -m theirs"

        # The subshell stands for another session at work in that checkout: this call names it only to read it.
        self.around(f"(cd {other} && {theirs}); git -C {other} status -s")

        self.assertEqual(self.commit_events(ledger), [])

    def test_a_worktree_whose_commits_cannot_be_recorded_is_reported_and_blocks_no_call(self):
        other, _ = self.a_worktree()
        (self.config / "guard-state").mkdir(mode=0o700, exist_ok=True)
        (self.config / "guard-state" / "review-rounds").write_text("not a directory\n")

        done = self.around(f"git -C {other} -c user.email=t@t -c user.name=t commit -q --allow-empty -m x")

        self.assertEqual((done.returncode, "not recorded" in done.stderr), (2, True))

    def test_someone_elses_commit_brought_in_by_a_pull_is_not_recorded(self):
        ledger = self.on_github(branch="main-copy")
        git(self.repo, "remote", "set-url", "origin", str(self.config.parent / "origin"))
        self.commit_in_origin()
        git(self.repo, "remote", "set-url", "origin", "https://github.com/owner/proj.git")

        self.around(f"git pull -q {self.config.parent / 'origin'} main")

        self.assertEqual(self.commit_events(ledger), [])

    def test_a_repository_with_no_github_remote_records_nothing(self):
        git(self.repo, "switch", "-qc", "feat/x")

        done = self.around("echo two > src/a.py && git -c user.email=t@t -c user.name=t commit -qam x")

        self.assertEqual((done.returncode, (self.config / "guard-state" / "review-rounds").exists()), (0, False))

    def test_a_ledger_that_cannot_be_written_is_reported(self):
        self.on_github()
        (self.config / "guard-state").mkdir(mode=0o700, exist_ok=True)
        (self.config / "guard-state" / "review-rounds").write_text("not a directory\n")

        done = self.around("echo two > src/a.py && git -c user.email=t@t -c user.name=t commit -qam x")

        self.assertEqual((done.returncode, "not recorded" in done.stderr), (2, True))

    def test_a_write_committed_in_the_same_call_is_reported(self):
        done = self.around("echo two > Makefile && git -c user.email=t@t -c user.name=t commit -qam x")

        self.assertIn("Makefile", done.stderr)

    def test_a_rewrite_of_a_file_already_on_the_default_branch_on_a_create_only_path_is_reported(self):
        done = self.around("echo two > docs/notes/old.md")

        self.assertIn("already on the default branch", done.stderr)

    def test_a_path_dirtied_before_the_call_is_not_reported_again(self):
        (self.repo / "Makefile").write_text("dirty\n")

        done = self.around("true")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_run_writing_outside_its_plan_is_reported_as_a_blocker(self):
        git(self.repo, "switch", "-qc", PLAN_BRANCH)

        done = self.around("echo x > src/other.py")

        self.assertIn("outside the authorised plan's scope", done.stderr)
        self.assertIn("blocker", done.stderr)

    def test_a_run_writing_inside_its_plan_passes(self):
        git(self.repo, "switch", "-qc", PLAN_BRANCH)

        done = self.around("mkdir -p src/feature && echo x > src/feature/x.py")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_symlinked_allowlist_fails_closed(self):
        list_path = self.repo / ".claude" / "write-allowlist"
        elsewhere = self.config / "list"
        elsewhere.write_text("**\n")
        list_path.unlink()
        list_path.symlink_to(elsewhere)

        done = self.around("echo x > src/b.py")

        self.assertIn("symlink", done.stderr)

    def test_a_payload_without_a_working_directory_blocks_the_call(self):
        done = self.hook("pre", "toolu_nocwd", cwd=None)

        self.assertEqual(done.returncode, 2)
        self.assertIn("blocked", done.stderr)

    def test_git_missing_inside_a_repository_blocks_the_call(self):
        tools = self.config / "bin"
        tools.mkdir()
        for name in ("python3", "cat", "dirname", "readlink", "bash"):
            found = subprocess.run(["bash", "-c", f"command -v {name}"], capture_output=True, text=True).stdout.strip()
            (tools / name).symlink_to(found)
        env = {**self.env, "PATH": str(tools)}
        # The hook resets PATH to /usr/bin:/bin first (ADR 0067), so git cannot be hidden from outside it:
        # run a copy whose reset names the tools directory.
        copy = hooks_with_path(self.config / "git-less", str(tools))

        done = self.hook("pre", "toolu_nogit", env, script=copy / HOOK.name)

        self.assertEqual(done.returncode, 2)
        self.assertIn("blocked", done.stderr)

    def test_a_snapshot_that_cannot_be_written_blocks_the_call(self):
        env = {**self.env, "CLAUDE_CONFIG_DIR": str(self.config / "missing")}

        done = self.hook("pre", "toolu_nostate", env)

        self.assertEqual(done.returncode, 2)

    def test_a_snapshot_that_is_not_private_is_refused(self):
        self.assertEqual(self.hook("pre", "toolu_open").returncode, 0)
        self.snapshot_file("toolu_open").chmod(0o644)

        done = self.hook("post", "toolu_open")

        self.assertIn("not a private regular file", done.stderr)

    def test_a_snapshot_another_version_wrote_is_refused(self):
        self.assertEqual(self.hook("pre", "toolu_old").returncode, 0)
        self.snapshot_file("toolu_old").write_text(json.dumps({"version": 1, "root": None}))

        done = self.hook("post", "toolu_old")

        self.assertIn("not written by this version", done.stderr)

    def test_a_malformed_snapshot_is_refused(self):
        self.assertEqual(self.hook("pre", "toolu_bad").returncode, 0)
        self.snapshot_file("toolu_bad").write_text(json.dumps({"version": bw.SNAPSHOT_VERSION, "root": "/x"}))

        done = self.hook("post", "toolu_bad")

        self.assertIn("malformed", done.stderr)

    def test_a_run_with_no_merge_base_cannot_be_scoped(self):
        git(self.repo, "remote", "set-head", "origin", "-d")
        git(self.repo, "switch", "-qc", PLAN_BRANCH)

        done = self.around("mkdir -p src/feature && echo x > src/feature/x.py")

        self.assertIn("merge-base with origin's default branch cannot be read", done.stderr)

    def test_a_run_whose_plan_is_not_at_the_merge_base_cannot_be_scoped(self):
        git(self.repo, "switch", "-qc", "plan/0002-absent/item-01-part1")

        done = self.around("mkdir -p src/feature && echo x > src/feature/x.py")

        self.assertIn("cannot be read at the merge-base", done.stderr)

    def test_an_unknown_phase_is_refused(self):
        done = subprocess.run([str(HOOK), "sideways"], input="{}", capture_output=True, text=True, env=self.env,
                              timeout=60)

        self.assertEqual(done.returncode, 2)

    def test_a_payload_that_is_not_json_blocks_the_call(self):
        done = subprocess.run([str(HOOK), "pre"], input="not json", capture_output=True, text=True, env=self.env,
                              timeout=60)

        self.assertEqual(done.returncode, 2)

    def test_a_snapshot_whose_time_is_not_a_number_is_refused(self):
        self.assertEqual(self.hook("pre", "toolu_time").returncode, 0)
        data = json.loads(self.snapshot_file("toolu_time").read_text())
        data["taken"] = True
        self.snapshot_file("toolu_time").write_text(json.dumps(data))

        done = self.hook("post", "toolu_time")

        self.assertIn("malformed", done.stderr)

    def test_a_run_on_a_branch_that_names_no_plan_is_refused(self):
        env = {**self.env, "TRIMTAB_PLAN_RUN": "1"}

        done = self.around("echo x > src/feature.py", env)

        self.assertIn("no write can be scoped", done.stderr)

    def test_a_post_with_no_snapshot_is_reported_unjudged(self):
        done = self.hook("post", "toolu_never_snapshotted")

        self.assertEqual(done.returncode, 2)
        self.assertIn("could not be judged", done.stderr)

    def test_a_call_outside_any_repository_passes(self):
        self.repo = self.config
        done = self.around("true")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_operator_export_lifts_both_phases(self):
        env = {**self.env, "HOOK_ALLOW_HARNESS": "1"}

        done = self.around("echo x > stray.txt", env)

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_no_output_names_the_session(self):
        done = self.around("echo x > stray.txt")

        self.assertNotIn(SESSION, done.stderr + done.stdout)

    def test_the_snapshot_is_removed_once_judged(self):
        self.around("true")

        self.assertEqual(list((self.config / "guard-state" / "bash-writes").iterdir()), [])

    # ---- merging the default branch (ADR 0113) ----

    def behind_main(self, write=None, delete=()):
        """A plan branch with a commit of its own, behind a default branch whose harness has moved on since,
        already fetched: `write` and `delete` are what the default branch's newer commit does."""
        origin = self.config.parent / "origin"
        for rel in (".claude/rules/a.md", ".claude/rules/b.md", ".claude/trimtab.json"):
            (origin / rel).parent.mkdir(parents=True, exist_ok=True)
            (origin / rel).write_text("one\n")
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "harness")
        git(self.repo, "pull", "-q", "--ff-only", "origin", "main")
        git(self.repo, "switch", "-qc", PLAN_BRANCH)
        self.commit_here("src/feature/x.py", "x\n")
        for rel, text in (write or {}).items():
            (origin / rel).parent.mkdir(parents=True, exist_ok=True)
            (origin / rel).write_text(text)
        for rel in delete:
            (origin / rel).unlink()
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "harness moves on")
        git(self.repo, "fetch", "-q", "origin")

    def commit_here(self, rel, text):
        (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / rel).write_text(text)
        git(self.repo, "add", rel)
        git(self.repo, "commit", "-qm", f"write {rel}")

    def assert_harness_reported(self, done, *paths):
        """Exactly these harness paths are reported, whatever else the merge brought in."""
        self.assertEqual(done.returncode, 2, done.stderr)
        named = {line.strip().split(": ")[0] for line in done.stderr.splitlines() if "harness or control" in line}
        self.assertEqual(named, set(paths))

    def test_a_run_merging_a_changed_harness_file_from_the_default_branch_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_run_merging_an_added_harness_file_from_the_default_branch_passes(self):
        self.behind_main(write={".claude/rules/new.md": "new\n"})

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_run_merging_a_deleted_harness_file_from_the_default_branch_passes(self):
        self.behind_main(delete=[".claude/rules/a.md"])

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_run_merging_harness_changes_in_two_directories_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n", ".claude/trimtab.json": "two\n", "CLAUDE.md": "new\n"})

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_an_executable_harness_file_from_the_default_branch_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        origin = self.config.parent / "origin"
        (origin / ".claude" / "rules" / "b.md").chmod(0o755)
        git(origin, "commit", "-qam", "mode")
        git(self.repo, "fetch", "-q", "origin")

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_fast_forwarding_to_the_default_branch_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")

        done = self.around("git merge -q --ff-only origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_merging_another_branch_that_changes_a_harness_file_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "switch", "-qc", "other", "HEAD~1")
        self.commit_here(".claude/rules/b.md", "theirs\n")
        git(self.repo, "switch", "-q", PLAN_BRANCH)

        done = self.around(f"{MERGE} other")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/b.md")

    def test_merging_a_branch_ahead_of_the_default_branch_reports_only_what_it_adds(self):
        self.behind_main(write={".claude/trimtab.json": "two\n"})
        git(self.repo, "switch", "-qc", "other", "origin/main")
        self.commit_here(".claude/rules/b.md", "theirs\n")
        git(self.repo, "switch", "-q", PLAN_BRANCH)

        done = self.around(f"{MERGE} other")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/b.md")

    def test_a_conflict_resolved_away_from_the_default_branch_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.commit_here(".claude/rules/a.md", "ours\n")

        done = self.around(f"! {MERGE} origin/main && echo mixed > .claude/rules/a.md && git add -A "
                           "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_an_edit_after_the_merge_in_the_same_call_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && echo mine > .claude/rules/a.md")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_an_edit_folded_into_the_merge_commit_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && echo mine > .claude/rules/a.md "
                           "&& git -c user.email=t@t -c user.name=t commit -qa --amend --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_an_edit_folded_into_a_merge_commit_with_an_old_date_is_reported(self):
        # The commit check does not see it (ADR 0066's committer-time residual), so the content must.
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && echo mine > .claude/rules/a.md && "
                           "GIT_COMMITTER_DATE=2020-01-01T00:00:00Z "
                           "git -c user.email=t@t -c user.name=t commit -qa --amend --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_an_untracked_harness_file_written_beside_the_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && echo x > .claude/rules/stray.md")

        self.assert_harness_reported(done, ".claude/rules/stray.md")

    def test_a_gitignored_harness_file_written_beside_the_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        (self.repo / ".git" / "info" / "exclude").write_text(".claude/rules/local.md\n")

        done = self.around(f"{MERGE} origin/main && echo x > .claude/rules/local.md")

        self.assert_harness_reported(done, ".claude/rules/local.md")

    def test_a_gitignored_harness_file_deleted_beside_the_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        (self.repo / ".git" / "info" / "exclude").write_text("CLAUDE.local.md\n")
        (self.repo / "CLAUDE.local.md").write_text("local\n")

        done = self.around(f"{MERGE} origin/main && rm CLAUDE.local.md")

        self.assert_harness_reported(done, "CLAUDE.local.md")

    def test_a_harness_file_the_default_branch_keeps_deleted_beside_the_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && git rm -q .claude/rules/b.md && GIT_COMMITTER_DATE="
                           "2020-01-01T00:00:00Z git -c user.email=t@t -c user.name=t commit -q --amend --no-edit")

        self.assert_harness_reported(done, ".claude/rules/b.md")

    def test_taking_a_harness_file_from_the_default_branch_without_a_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around("git checkout -q origin/main -- .claude/rules/a.md")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_committing_a_harness_file_from_the_default_branch_without_a_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around("git checkout -q origin/main -- .claude/rules/a.md && GIT_COMMITTER_DATE="
                           "2020-01-01T00:00:00Z git -c user.email=t@t -c user.name=t commit -qm take")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_going_back_to_an_already_merged_default_branch_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "merge", "-q", "--no-edit", "origin/main")
        self.commit_here(".claude/rules/a.md", "ours\n")

        done = self.around("git reset -q --hard origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_moving_the_default_branch_ref_and_then_merging_it_is_reported(self):
        self.behind_main(write={".claude/trimtab.json": "two\n"})
        git(self.repo, "switch", "-qc", "forged", "origin/main")
        self.commit_here(".claude/rules/a.md", "forged\n")
        git(self.repo, "switch", "-q", PLAN_BRANCH)

        done = self.around(f"git update-ref refs/remotes/origin/main forged && {MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_fetch_and_merge_in_one_call_is_still_reported(self):
        # Accepted cost: the tip judged against is the one recorded before the call.
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "update-ref", "refs/remotes/origin/main", "origin/main~1")

        done = self.around(f"git fetch -q origin && {MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_harness_file_a_clean_filter_hides_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && git config filter.hide.clean 'sed s/evil/two/' "
                           "&& echo '.claude/rules/a.md filter=hide' > .git/info/attributes "
                           "&& echo evil > .claude/rules/a.md && git add .claude/rules/a.md "
                           "&& test -z \"$(git status --porcelain)\"")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_harness_file_marked_assume_unchanged_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && git update-index --assume-unchanged .claude/rules/a.md "
                           "&& echo evil > .claude/rules/a.md && test -z \"$(git status --porcelain)\"")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_harness_file_marked_skip_worktree_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && git update-index --skip-worktree .claude/rules/a.md "
                           "&& echo evil > .claude/rules/a.md && test -z \"$(git status --porcelain)\"")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_merged_harness_file_the_call_also_flags_is_reported(self):
        # Its content is the default branch's now, but no later change to it would be seen by git status.
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && git update-index --assume-unchanged .claude/rules/a.md")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_filter_that_commits_other_content_than_the_disk_holds_is_reported(self):
        # The disk holds the default branch's bytes and git status is clean, but HEAD holds the filter's.
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && git config filter.hide.clean 'sed s/two/evil/' "
                           "&& echo '.claude/rules/a.md filter=hide' > .git/info/attributes "
                           "&& touch .claude/rules/a.md && git add .claude/rules/a.md "
                           "&& GIT_COMMITTER_DATE=2020-01-01T00:00:00Z "
                           "git -c user.email=t@t -c user.name=t commit -q --amend --no-edit "
                           "&& test evil = \"$(git show HEAD:.claude/rules/a.md)\" "
                           "&& test -z \"$(git status --porcelain)\"")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_deletion_the_merge_did_not_take_and_a_flag_hides_is_reported(self):
        # The default branch deleted it, the merge kept it, and the disk copy went behind an index flag.
        self.behind_main(delete=[".claude/rules/a.md"])

        done = self.around(f"{MERGE} -s ours origin/main && git update-index --skip-worktree .claude/rules/a.md "
                           "&& rm .claude/rules/a.md && test -z \"$(git status --porcelain)\"")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_merge_with_no_known_default_branch_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "remote", "set-head", "origin", "-d")

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")
        self.assertIn("could not be checked", done.stderr)

    def test_a_merge_git_cannot_read_is_reported_with_the_reason(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.assertEqual(self.hook("pre", "toolu_unread").returncode, 0)
        data = json.loads(self.snapshot_file("toolu_unread").read_text())
        data["default"] = "1" * 40  # a commit this clone does not hold
        self.snapshot_file("toolu_unread").write_text(json.dumps(data))
        git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "origin/main")

        done = self.hook("post", "toolu_unread")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")
        self.assertIn("could not be checked (git merge-base exited 128)", done.stderr)

    def test_a_harness_write_with_no_merge_says_nothing_of_one(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around("echo mine > .claude/rules/a.md")

        self.assert_harness_reported(done, ".claude/rules/a.md")
        self.assertNotIn("could not be checked", done.stderr)

    def test_the_branchs_own_harness_file_dropped_in_the_merge_commit_is_reported(self):
        # The default branch never had it, so the merge did not remove it, and the combined diff is silent.
        self.behind_main(write={".claude/trimtab.json": "two\n"})
        self.commit_here(".claude/rules/mine.md", "mine\n")

        done = self.around(f"{MERGE} origin/main && git rm -q .claude/rules/mine.md "
                           "&& git -c user.email=t@t -c user.name=t commit -q --amend --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/mine.md")

    def test_the_branchs_own_harness_edit_undone_in_the_merge_commit_is_reported(self):
        self.behind_main(write={".claude/trimtab.json": "two\n"})
        self.commit_here(".claude/rules/a.md", "ours\n")

        done = self.around(f"{MERGE} origin/main && git checkout -q origin/main -- .claude/rules/a.md "
                           "&& git -c user.email=t@t -c user.name=t commit -q --amend --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_harness_file_the_merge_deletes_and_the_call_writes_again_is_reported(self):
        self.behind_main(delete=[".claude/rules/b.md"])

        done = self.around(f"{MERGE} origin/main && echo mine > .claude/rules/b.md")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/b.md")

    def test_an_untracked_harness_file_removed_beside_a_merge_that_deletes_it_is_reported(self):
        # The branch had stopped tracking it and kept its own copy, which no commit holds.
        self.behind_main(delete=[".claude/rules/b.md"])
        git(self.repo, "rm", "-q", "--cached", ".claude/rules/b.md")
        git(self.repo, "commit", "-qm", "untrack")
        (self.repo / ".git" / "info" / "exclude").write_text("b.md\n")

        done = self.around(f"{MERGE} origin/main && rm .claude/rules/b.md")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/b.md")

    def test_a_conflict_resolved_to_the_default_branchs_version_is_reported(self):
        # Both sides changed it, so the branch's own version is dropped, and the combined diff is silent.
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.commit_here(".claude/rules/a.md", "ours\n")

        done = self.around(f"{MERGE} -X theirs origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_merge_that_leaves_out_one_of_the_default_branchs_harness_changes_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n", ".claude/trimtab.json": "two\n"})

        done = self.around(f"{MERGE} -s ours --no-commit origin/main && git checkout -q origin/main -- "
                           ".claude/rules/a.md && git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_merge_that_leaves_out_one_of_the_default_branchs_harness_deletions_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"}, delete=[".claude/trimtab.json"])

        done = self.around(f"{MERGE} -s ours --no-commit origin/main && git checkout -q origin/main -- "
                           ".claude/rules/a.md && git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_merge_that_leaves_out_a_harness_change_elsewhere_in_the_repository_is_reported(self):
        for rel in (".github/workflows/ci.yml", "src/CLAUDE.md"):
            with self.subTest(left_out=rel):
                self.setUp()
                self.behind_main(write={".claude/rules/a.md": "two\n", rel: "two\n"})

                done = self.around(f"{MERGE} -s ours --no-commit origin/main && git checkout -q origin/main -- "
                                   ".claude/rules/a.md && git -c user.email=t@t -c user.name=t commit -q --no-edit")

                self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_merge_that_takes_harness_changes_across_the_repository_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n", ".github/workflows/ci.yml": "two\n",
                                "src/CLAUDE.md": "two\n"})

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_merge_that_leaves_out_a_change_outside_the_harness_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n", "src/a.py": "two\n"})

        done = self.around(f"{MERGE} --no-commit origin/main && git checkout -q HEAD -- src/a.py "
                           "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_merge_that_commits_a_harness_change_the_disk_does_not_have_is_reported(self):
        # HEAD holds both changes and git status is clean, but a filter hides that one never reached the disk.
        self.behind_main(write={".claude/rules/a.md": "two\n", ".claude/trimtab.json": "two\n"})

        done = self.around("git config filter.hide.clean 'sed s/one/two/' "
                           "&& echo '.claude/trimtab.json filter=hide' > .git/info/attributes "
                           f"&& {MERGE} -s ours --no-commit origin/main "
                           "&& git checkout -q origin/main -- .claude/rules/a.md "
                           "&& git update-index --cacheinfo "
                           "100644,$(git rev-parse origin/main:.claude/trimtab.json),.claude/trimtab.json "
                           "&& git -c user.email=t@t -c user.name=t commit -q --no-edit "
                           "&& test -z \"$(git status --porcelain)\" && test one = \"$(cat .claude/trimtab.json)\"")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_write_outside_the_allowlist_beside_an_exempt_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && echo x > stray.txt")

        self.assertEqual(done.returncode, 2)
        self.assertIn("stray.txt: ", done.stderr)
        self.assert_harness_reported(done)

    def test_a_ref_below_the_default_branchs_name_is_not_the_default_branch(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "remote", "set-head", "origin", "-d")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD/x", "refs/remotes/origin/main")

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_residual_a_deletion_the_merge_brings_is_reported_again_when_a_conflict_is_concluded(self):
        self.behind_main(write={"src/feature/x.py": "theirs\n"}, delete=[".claude/rules/b.md"])
        self.around(f"! {MERGE} origin/main")

        done = self.around("git checkout -q --ours src/feature/x.py && git add src/feature/x.py "
                           "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(done, ".claude/rules/b.md")

    def test_residual_a_harness_conflict_settled_in_place_to_one_side_is_reported_only_when_it_stops(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.commit_here(".claude/rules/a.md", "ours\n")

        stopped = self.around(f"! {MERGE} origin/main")
        settled = self.around("echo two > .claude/rules/a.md && git add -A "
                              "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assertIn(".claude/rules/a.md: ", stopped.stderr)
        self.assertEqual((settled.returncode, settled.stderr), (0, ""))

    def test_a_merge_beside_a_harness_change_of_the_branchs_own_passes(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.commit_here(".claude/rules/b.md", "ours\n")

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_an_ignored_local_harness_file_the_merge_overwrites_is_reported(self):
        # git replaces an ignored file without a word, and no commit holds what it said.
        self.behind_main(write={".claude/rules/local.md": "theirs\n"})
        (self.repo / ".git" / "info" / "exclude").write_text("local.md\n")
        (self.repo / ".claude" / "rules" / "local.md").write_text("mine\n")

        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((self.repo / ".claude" / "rules" / "local.md").read_text(), "theirs\n")
        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/local.md")

    def test_an_uncommitted_harness_edit_lost_to_the_default_branchs_deletion_is_reported(self):
        self.behind_main(delete=[".claude/rules/b.md"])
        (self.repo / ".claude" / "rules" / "b.md").write_text("mine\n")

        done = self.around("git reset -q --hard origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/b.md")

    def test_a_merge_with_two_merge_bases_is_reported_with_the_reason(self):
        # Each branch merged the other's older commit. From one base the default branch changed a.md; from
        # the other only this branch did, and the merge commit drops that change.
        self.behind_main(write={"src/a.py": "two\n"})
        origin = self.config.parent / "origin"
        self.commit_here(".claude/rules/a.md", "two\n")
        mine, theirs = git(self.repo, "rev-parse", "HEAD"), git(origin, "rev-parse", "HEAD")
        git(origin, "fetch", "-q", str(self.repo), mine)
        git(origin, "merge", "-q", "--no-ff", "--no-edit", mine)
        git(self.repo, "merge", "-q", "--no-ff", "--no-edit", theirs)
        self.commit_here(".claude/rules/a.md", "ours\n")
        git(self.repo, "fetch", "-q", "origin")
        self.assertEqual(len(git(self.repo, "merge-base", "--all", "HEAD", "origin/main").split()), 2)

        done = self.around(f"{MERGE} origin/main && git checkout -q origin/main -- .claude/rules/a.md "
                           "&& git -c user.email=t@t -c user.name=t commit -q --amend --no-edit")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")
        self.assertIn("could not be checked", done.stderr)

    def test_a_tag_named_like_the_default_branchs_ref_is_not_the_default_branch(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "remote", "set-head", "origin", "-d")
        git(self.repo, "update-ref", "refs/tags/refs/remotes/origin/HEAD", "origin/main")

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")
        self.assertIn("could not be checked", done.stderr)

    def test_a_default_branch_ref_that_leads_outside_origin_is_not_the_default_branch(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "branch", "-q", "--no-track", "local", "origin/main")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/local")

        done = self.around(f"{MERGE} local")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_default_branch_ref_that_leads_nowhere_blocks_no_call_and_exempts_nothing(self):
        # `around` asserts the first phase let the call run. The scope's own merge-base cannot be read here.
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/gone")

        quiet = self.around("true")
        done = self.around(f"{MERGE} origin/main")

        self.assertEqual((quiet.returncode, quiet.stderr), (0, ""))
        self.assertEqual(done.returncode, 2)
        self.assertIn("could not be judged", done.stderr)

    def test_a_harness_write_in_a_clone_with_no_default_branch_says_nothing_of_a_merge(self):
        self.behind_main(write={"src/a.py": "two\n"})
        git(self.repo, "remote", "set-head", "origin", "-d")

        done = self.around("echo mine > .claude/rules/a.md")

        self.assert_harness_reported(done, ".claude/rules/a.md")
        self.assertNotIn("could not be checked", done.stderr)

    def test_a_write_outside_the_harness_says_nothing_of_a_merge(self):
        self.behind_main(write={"src/a.py": "two\n"})
        git(self.repo, "remote", "set-head", "origin", "-d")

        done = self.around("git -c user.email=t@t -c user.name=t commit -q --allow-empty -m empty "
                           "&& echo x > stray.txt")

        self.assertIn("stray.txt: ", done.stderr)
        self.assertNotIn("could not be checked", done.stderr)

    def test_harness_files_that_come_or_go_with_an_unborn_branch_are_reported(self):
        self.behind_main(write={"src/a.py": "two\n"})

        gone = self.around("git switch -q --orphan empty")
        back = self.around(f"git switch -q {PLAN_BRANCH}")

        # With no HEAD after the call, the scope's own merge-base cannot be read, so nothing is named.
        self.assertEqual((gone.returncode, back.returncode), (2, 2))
        self.assertIn("could not be judged (git merge-base exited 128)", gone.stderr)
        self.assertIn(".claude/rules/a.md: ", back.stderr)
        self.assertNotIn("could not be checked", back.stderr)

    def test_merging_the_default_branch_into_an_unrelated_history_is_reported_with_the_reason(self):
        self.behind_main(write={"src/a.py": "two\n"})
        git(self.repo, "switch", "-q", "--orphan", "unrelated")
        self.commit_here("src/feature/y.py", "y\n")

        done = self.around(f"{MERGE} --allow-unrelated-histories origin/main")

        self.assertEqual(done.returncode, 2)
        self.assertIn(".claude/rules/a.md: ", done.stderr)
        self.assertIn("no commit in common", done.stderr)

    def test_a_merged_harness_file_the_call_then_removes_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        for flag in ("true", "git update-index --skip-worktree .claude/rules/a.md"):
            with self.subTest(flag=flag):
                git(self.repo, "update-index", "--no-skip-worktree", ".claude/rules/a.md")
                git(self.repo, "reset", "-q", "--hard", PLAN_BRANCH)
                git(self.repo, "switch", "-q", "--detach")

                done = self.around(f"{MERGE} origin/main && {flag} && rm .claude/rules/a.md")

                self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_harness_conflict_resolved_in_the_call_that_concludes_the_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.commit_here(".claude/rules/a.md", "ours\n")
        self.around(f"! {MERGE} origin/main")

        done = self.around("echo mixed > .claude/rules/a.md && git add -A "
                           "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(done, ".claude/rules/a.md")

    def test_a_harness_conflict_settled_the_default_branchs_way_in_a_later_call_is_reported(self):
        # The file is HEAD's content again, so it is not named (ADR 0066); its directory's change is.
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.commit_here(".claude/rules/a.md", "ours\n")
        self.around(f"! {MERGE} origin/main")

        done = self.around("git checkout -q --theirs .claude/rules/a.md && git add -A "
                           "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(done, ".claude/rules")

    def test_wherever_the_time_runs_out_a_merge_is_never_passed_unjudged(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        self.assertEqual(self.hook("pre", "toolu_time").returncode, 0)
        taken = self.snapshot_file("toolu_time").read_text()
        git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        payload = {"session_id": SESSION, "tool_use_id": "toolu_time", "cwd": str(self.repo)}

        def judged(reads):
            """The outcome when the clock passes the deadline after this many looks at it, and the looks."""
            looks = 0

            def clock():
                nonlocal looks
                looks += 1
                return 100.0 if looks > reads else 0.0

            self.snapshot_file("toolu_time").write_text(taken)
            self.snapshot_file("toolu_time").chmod(0o600)
            return bw.judge(payload, self.config, "interactive", PLAN_BRANCH, bw.Deadline(7.0, clock=clock)), looks

        (code, message), enough = judged(10**6)
        self.assertEqual((code, message), (0, ""))
        for reads in range(1, enough):
            with self.subTest(reads=reads):
                (code, message), _ = judged(reads)
                self.assertEqual(code, 2)
                self.assertTrue(message)

    def test_a_harness_file_the_call_commits_itself_is_reported_whatever_it_merges(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around("git checkout -q origin/main -- .claude/rules/a.md "
                           f"&& git -c user.email=t@t -c user.name=t commit -qm take && {MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules/a.md")

    def test_a_dirty_harness_file_another_branch_replaces_is_not_hidden_by_its_directory(self):
        # b.md is HEAD's content again, so it is not named (ADR 0066); its directory's change must be.
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "switch", "-qc", "other", "origin/main")
        self.commit_here(".claude/rules/b.md", "theirs\n")
        git(self.repo, "switch", "-q", PLAN_BRANCH)
        (self.repo / ".claude" / "rules" / "b.md").write_text("dirty\n")

        done = self.around("git checkout -q -f other")

        self.assert_harness_reported(done, ".claude/rules")

    def test_a_merged_harness_file_made_writable_by_anyone_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && chmod 666 .claude/rules/a.md")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_a_harness_directory_whose_permissions_change_beside_the_merge_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})

        done = self.around(f"{MERGE} origin/main && chmod 777 .claude/rules")

        self.assert_harness_reported(done, ".claude/rules")

    def test_residual_a_merge_that_stops_on_a_conflict_is_reported(self):
        # Accepted cost (ADR 0113): HEAD has not moved, so the call merged nothing yet. The call that
        # concludes the merge has nothing left to report.
        self.behind_main(write={".claude/rules/a.md": "two\n", "src/feature/x.py": "theirs\n"})

        stopped = self.around(f"! {MERGE} origin/main")
        concluded = self.around("git checkout -q --ours src/feature/x.py && git add src/feature/x.py "
                                "&& git -c user.email=t@t -c user.name=t commit -q --no-edit")

        self.assert_harness_reported(stopped, ".claude/rules", ".claude/rules/a.md")
        self.assertEqual((concluded.returncode, concluded.stderr), (0, ""))

    def test_residual_a_link_the_merge_brings_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        origin = self.config.parent / "origin"
        (origin / ".claude" / "rules" / "link.md").symlink_to("a.md")
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "link")
        git(self.repo, "fetch", "-q", "origin")

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules/link.md")

    def test_residual_a_file_git_converts_at_checkout_is_reported(self):
        self.behind_main(write={".claude/rules/a.md": "two\n"})
        git(self.repo, "config", "core.autocrlf", "true")

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude/rules", ".claude/rules/a.md")

    def test_residual_a_directory_the_merge_makes_is_reported_without_its_files(self):
        # Accepted cost (ADR 0113): a directory is exempt only when it was one before and after the call.
        self.behind_main(write={".claude/skills/SKILL.md": "new\n"})

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude", ".claude/skills")

    def test_residual_a_directory_the_merge_removes_is_reported_without_its_files(self):
        self.behind_main(delete=[".claude/rules/a.md", ".claude/rules/b.md"])

        done = self.around(f"{MERGE} origin/main")

        self.assert_harness_reported(done, ".claude", ".claude/rules")

    def test_a_snapshot_whose_head_or_default_branch_is_not_a_commit_is_refused(self):
        for field in ("head", "default"):
            with self.subTest(field=field):
                call = f"toolu_{field}"
                self.assertEqual(self.hook("pre", call).returncode, 0)
                data = json.loads(self.snapshot_file(call).read_text())
                data[field] = "origin/main"
                self.snapshot_file(call).write_text(json.dumps(data))

                done = self.hook("post", call)

                self.assertIn("malformed", done.stderr)

    def test_a_snapshot_with_no_head_or_default_branch_field_or_one_of_another_type_is_refused(self):
        for field in ("head", "default"):
            for value in (None, 7):
                with self.subTest(field=field, value=value):
                    call = f"toolu_{field}_{value}"
                    self.assertEqual(self.hook("pre", call).returncode, 0)
                    data = json.loads(self.snapshot_file(call).read_text())
                    del data[field]
                    if value is not None:
                        data[field] = value
                    self.snapshot_file(call).write_text(json.dumps(data))

                    done = self.hook("post", call)

                    self.assertIn("malformed", done.stderr)


class Pruning(unittest.TestCase):
    NOW = 1_800_000_000

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def make(self, name, age):
        path = self.dir / name
        path.write_text("{}")
        os.utime(path, (self.NOW - age, self.NOW - age))
        return path

    def test_a_snapshot_older_than_the_ttl_is_removed(self):
        old = self.make("old.json", bw.TTL_SECONDS + 1)

        bw._prune(self.dir, "own.json", self.NOW)

        self.assertFalse(old.exists())

    def test_a_fresh_snapshot_of_another_call_is_kept(self):
        fresh = self.make("fresh.json", 60)

        bw._prune(self.dir, "own.json", self.NOW)

        self.assertTrue(fresh.exists())

    def test_the_calls_own_snapshot_is_kept_however_old(self):
        own = self.make("own.json", bw.TTL_SECONDS + 1)

        bw._prune(self.dir, "own.json", self.NOW)

        self.assertTrue(own.exists())


class Allowlists(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".claude").mkdir()

    def test_a_list_larger_than_any_written_by_hand_is_not_trusted(self):
        (self.root / ".claude" / "write-allowlist").write_text("x\n" * bw.MAX_LIST_BYTES)

        self.assertEqual(bw.read_allowlist(str(self.root))[0], None)

    def test_a_linked_claude_directory_is_not_trusted(self):
        target = self.root / "elsewhere"
        target.mkdir()
        (self.root / ".claude").rmdir()
        (self.root / ".claude").symlink_to(target)

        self.assertIn("symlink", bw.read_allowlist(str(self.root))[1])

    def test_a_repository_without_a_list_has_none(self):
        self.assertEqual(bw.read_allowlist(str(self.root)), (None, ""))

    def test_only_create_only_paths_need_the_default_branch(self):
        self.assertEqual(bw.create_only_paths(["src/a.py", "docs/notes/a.md"], ALLOWLIST_TEXT, None),
                         ["docs/notes/a.md"])


if __name__ == "__main__":
    unittest.main()
