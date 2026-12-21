"""The shim (ADR 0003). Integration tests at the process boundary.

GitHub is a true external system, so a fake `git` first on PATH serves a local
fixture repository for the one URL the shim may build. The shim itself takes no
URL from anywhere. No test reaches the network.
"""

import contextlib
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from trimtab import config
from trimtab import instance as instance_file

CHECKOUT = Path(__file__).resolve().parents[2]
SHIM = CHECKOUT / "shim" / "bootstrap.sh"
REAL_GIT = shutil.which("git")
BASE_REPO = "owner/base"
URL = f"https://github.com/{BASE_REPO}.git"

# ADR 0102: fixtures for the plan-run keys. Every key set below is checked against the reader's own
# (trimtab/instance.py), so a key it gains fails a test here until the fixture and the shim learn it.
JOB = {"workflow": ".github/workflows/ci.yml", "job": "lint-test"}
RECORD = "docs/adr/0063-the-plan-run-enforcement-gate.md"
REVIEW = {"run": {"workflow": ".github/workflows/review.yml", "job": "review", "event": "pull_request_target"},
          "facts": {"workflow": ".github/workflows/review.yml", "job": "facts"},
          "login": "claude[bot]", "rerequest_label": "re-review",
          "tags": {tag: f"[{tag}]" for tag in sorted(instance_file.TAGS)},
          "review_minutes": 45, "watch_hours": 12, "comment_policy": "blocking-only"}


def full_document(sha):
    """An instance.json that uses every key the package reads, at every level."""
    return {"schema_version": 1, "repo": "owner/inst", "base": {"repo": BASE_REPO, "sha": sha},
            "guards": {"secrets_packs": "none", "secrets_patterns": "private/patterns.tsv"},
            "accounts": {"admin": "some-owner", "agent": "some-agent", "approver": "some-app[bot]",
                         "agent_git": {"name": "Some Agent", "email": "agent@example.invalid"}},
            "enforcement": {"record": RECORD, "projects": {"owner/proj": {
                "E1": JOB, "E2": {**JOB, "event": "pull_request_target"}}}},
            "secret_scan": JOB, "review": REVIEW,
            "fix_limits": {"markers": ["# noqa"], "thresholds": [r"fail_under\s*=\s*\d+"]},
            "review_loop": {"exempt": ["owner/core"]}}


class Level:
    """One object inside the document, with the reader's name for the set of keys it may hold."""

    def __init__(self, reader_set, path, document):
        self.reader_set, self.path, self.document = reader_set, path, document
        self.full = document
        for step in path:
            self.full = self.full[step]

    def place(self, obj):
        document = copy.deepcopy(self.document)
        parent = document
        for step in self.path[:-1]:
            parent = parent[step]
        if self.path:
            parent[self.path[-1]] = obj
            return document
        return obj

    def name_of(self, key):
        """What both refusals must name: the level, or the key itself at the top."""
        return ".".join(self.path) or key


def levels(sha):
    document = full_document(sha)
    row = ("enforcement", "projects", "owner/proj", "E2")
    return [Level(name, path, document) for name, path in (
        ("TOP", ()), ("BASE", ("base",)), ("GUARDS", ("guards",)), ("ACCOUNTS", ("accounts",)),
        ("ENFORCEMENT", ("enforcement",)), ("ROW_JOB", row), ("JOB", ("secret_scan",)),
        ("REVIEW", ("review",)), ("RUN_JOB", ("review", "run")), ("JOB", ("review", "facts")),
        ("TAGS", ("review", "tags")), ("FIX_LIMITS", ("fix_limits",)),
        ("AGENT_GIT", ("accounts", "agent_git")), ("REVIEW_LOOP", ("review_loop",)))]


def package_verdict(data):
    """None when the reader accepts `data`, else its message."""
    try:
        instance_file.parse(json.loads(json.dumps(data)))
    except instance_file.InstanceFileError as err:
        return str(err)
    return None


def shim_validator():
    """The block of bootstrap.sh that python3 -I runs on instance.json, as source."""
    found = re.search(r"python3 -I - \"\$INSTANCE/instance\.json\" <<'PY'\n(.*?)\nPY\n", SHIM.read_text(), re.DOTALL)
    assert found, "the shim's inline validator moved: update this extraction"
    return found.group(1)


def shim_verdict(data):
    """None when the shim's validator accepts `data`, else what it printed to stderr."""
    with tempfile.NamedTemporaryFile("w", suffix=".json") as handle:
        json.dump(data, handle)
        handle.flush()
        argv, err = sys.argv, io.StringIO()
        sys.argv = ["-", handle.name]
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                # The code under test is the shim's own validator, run in-process for speed.
                exec(compile(shim_validator(), "bootstrap.sh", "exec"), {"__name__": "shim"})  # noqa: S102
        except SystemExit as stop:
            assert stop.code == 1, stop.code
            return err.getvalue().strip()
        finally:
            sys.argv = argv
    return None


def git(root, *args):
    return subprocess.run([REAL_GIT, "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Shim(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # A fixture base whose bootstrap records how it was called.
        self.base = self.tmp / "base-origin"
        self.base.mkdir()
        (self.base / "bootstrap.sh").write_text(
            '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$SHIM_CALLED"\n')
        (self.base / "bootstrap.sh").chmod(0o755)
        git(self.base, "init", "-q")
        git(self.base, "add", "-A")
        git(self.base, "commit", "-qm", "base")
        self.sha = git(self.base, "rev-parse", "HEAD")
        # A fake git: rewrites the one allowed URL to the fixture, records every URL it saw.
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        # The shim hands git a scrubbed environment, so the fake takes its settings from files, not variables.
        self.env_log = self.tmp / "git-env.log"
        self.log = self.tmp / "git.log"
        (self.bin / "git").write_text(
            "#!/usr/bin/env bash\n"
            # fail-probe: git cannot answer the worktree question (old git, dubious ownership).
            f'[[ -e "{self.tmp}/fail-probe" && " $* " == *" --absolute-git-dir "* ]] && exit 1\n'
            # what the shim let through to git
            f'printf "proxy=%s ca=%s askpass=%s\\n" "${{HTTPS_PROXY:-unset}}" "${{SSL_CERT_FILE:-unset}}" "${{GIT_ASKPASS:-unset}}" >> "{self.env_log}"\n'
            f'args=(); for a in "$@"; do printf "%s\\n" "$a" >> "{self.log}"; '
            f'[[ "$a" == "{URL}" ]] && a="{self.base}"; args+=("$a"); done\n'
            f'exec "{REAL_GIT}" "${{args[@]}}"\n')
        (self.bin / "git").chmod(0o755)
        # The instance: a git checkout holding the shim and instance.json.
        self.inst = self.tmp / "instance"
        self.inst.mkdir()
        shutil.copy(SHIM, self.inst / "bootstrap.sh")
        self.write_instance({"schema_version": 1, "repo": "owner/inst",
                             "base": {"repo": BASE_REPO, "sha": self.sha}})
        git(self.inst, "init", "-q")
        git(self.inst, "add", "-A")
        git(self.inst, "commit", "-qm", "instance")
        self.data = self.tmp / "share"
        self.store = self.data / "trimtab" / "core"
        self.called = self.tmp / "called"
        self.log = self.tmp / "git.log"

    def write_instance(self, data):
        (self.inst / "instance.json").write_text(json.dumps(data))

    def run_shim(self, *args, cwd=None, env_extra=None, proc_cwd=None):
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "XDG_DATA_HOME": str(self.data),
               "SHIM_CALLED": str(self.called), "FAKE_GIT_LOG": str(self.log), **(env_extra or {})}
        return subprocess.run([str((cwd or self.inst) / "bootstrap.sh"), *args], capture_output=True,
                              text=True, env=env, timeout=60, cwd=proc_cwd)

    def test_a_missing_snapshot_is_fetched_verified_and_handed_over(self):
        out = self.run_shim("--check")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(git(self.store / self.sha, "rev-parse", "HEAD"), self.sha)
        self.assertEqual(self.called.read_text().split("\n")[:3], ["--instance", str(self.inst), "--check"])

    def test_the_only_url_fetched_is_the_pinned_base_on_github(self):
        self.run_shim()
        urls = [line for line in self.log.read_text().splitlines() if "://" in line or line.startswith("git@")]
        self.assertEqual(urls, [URL])

    def test_an_existing_clean_snapshot_is_reused_without_fetching(self):
        self.run_shim()
        self.log.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn(URL, self.log.read_text() if self.log.exists() else "")

    def test_a_dirty_snapshot_stops_the_shim_and_is_not_repaired(self):
        self.run_shim()
        (self.store / self.sha / "planted.sh").write_text("echo hi\n")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertIn(self.sha, out.stderr)
        self.assertTrue((self.store / self.sha / "planted.sh").exists())
        self.assertFalse(self.called.exists())

    def test_a_snapshot_at_another_sha_stops_the_shim(self):
        self.run_shim()
        git(self.store / self.sha, "commit", "-q", "--allow-empty", "-m", "moved")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertFalse(self.called.exists())

    def test_a_pin_the_base_does_not_have_stops_and_leaves_no_snapshot(self):
        self.write_instance({"schema_version": 1, "repo": "owner/inst", "base": {"repo": BASE_REPO, "sha": "f" * 40}})
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertFalse((self.store / ("f" * 40)).exists())
        self.assertEqual([p for p in self.store.glob("*") if p.is_dir()] if self.store.exists() else [], [])
        # glob("*") skips dot-directories, so the temporary clone is checked by name.
        self.assertEqual(list(self.store.glob(".fetch.*")), [])

    def test_a_linked_worktree_is_refused_unless_allowed(self):
        wt = self.tmp / "wt"
        git(self.inst, "worktree", "add", "-q", "--detach", str(wt))
        refused = self.run_shim(cwd=wt)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("worktree", refused.stderr)
        self.assertFalse(self.store.exists())
        self.assertFalse(self.called.exists())
        allowed = self.run_shim("--allow-worktree", cwd=wt)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn("--allow-worktree", self.called.read_text().splitlines())

    def test_a_checkout_git_cannot_answer_for_is_refused_not_waved_through(self):
        (self.tmp / "fail-probe").write_text("")
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertIn("worktree", out.stderr)
        self.assertFalse(self.store.exists())
        self.assertFalse(self.called.exists())

    def test_a_copy_that_is_not_a_git_checkout_is_installed(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        shutil.copy(self.inst / "bootstrap.sh", plain / "bootstrap.sh")
        shutil.copy(self.inst / "instance.json", plain / "instance.json")
        out = self.run_shim(cwd=plain)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.called.read_text().splitlines()[:2], ["--instance", str(plain)])

    def test_an_instance_in_a_subdirectory_of_a_checkout_is_not_mistaken_for_a_worktree(self):
        sub = self.inst / "sub"
        sub.mkdir()
        shutil.copy(self.inst / "bootstrap.sh", sub / "bootstrap.sh")
        shutil.copy(self.inst / "instance.json", sub / "instance.json")
        out = self.run_shim(cwd=sub)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_an_instance_flag_from_the_caller_is_refused(self):
        other = self.tmp / "other"
        other.mkdir()
        out = self.run_shim("--instance", str(other))
        self.assertEqual(out.returncode, 1)
        self.assertIn("--instance", out.stderr)
        self.assertFalse(self.called.exists())
        self.assertFalse(self.store.exists())

    def test_a_hostile_git_config_cannot_redirect_the_clone(self):
        home = self.tmp / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(f'[url "/nonexistent/evil"]\n\tinsteadOf = {self.base}\n')
        out = self.run_shim(env_extra={"HOME": str(home)})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(git(self.store / self.sha, "rev-parse", "HEAD"), self.sha)

    def test_git_environment_variables_cannot_redirect_git(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        git(elsewhere, "init", "-q")
        out = self.run_shim(env_extra={
            "GIT_DIR": str(elsewhere / ".git"), "GIT_WORK_TREE": str(elsewhere),
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "url./nonexistent/evil.insteadOf",
            "GIT_CONFIG_VALUE_0": str(self.base)})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(git(self.store / self.sha, "rev-parse", "HEAD"), self.sha)

    def test_a_tracked_file_changed_in_the_snapshot_stops_the_shim(self):
        self.run_shim()
        (self.store / self.sha / "bootstrap.sh").write_text("#!/usr/bin/env bash\necho owned\n")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertFalse(self.called.exists())

    def test_a_change_hidden_with_assume_unchanged_stops_the_shim(self):
        self.run_shim()
        snap = self.store / self.sha
        git(snap, "update-index", "--assume-unchanged", "bootstrap.sh")
        (snap / "bootstrap.sh").write_text("#!/usr/bin/env bash\necho owned\n")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertFalse(self.called.exists())

    def test_a_planted_file_hidden_by_the_snapshots_own_exclude_stops_the_shim(self):
        self.run_shim()
        snap = self.store / self.sha
        (snap / ".git" / "info").mkdir(exist_ok=True)  # the empty template leaves no info/ directory
        with open(snap / ".git" / "info" / "exclude", "a") as f:
            f.write("planted.sh\n")
        (snap / "planted.sh").write_text("echo hi\n")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertIn("planted.sh", out.stderr)
        self.assertFalse(self.called.exists())

    def test_a_planted_fsmonitor_in_the_snapshot_config_is_never_run(self):
        self.run_shim()
        snap = self.store / self.sha
        marker = self.tmp / "fsmonitor-ran"
        hook = self.tmp / "fsm.sh"
        hook.write_text(f"#!/usr/bin/env bash\ntouch {marker}\n")
        hook.chmod(0o755)
        with open(snap / ".git" / "config", "a") as f:
            f.write(f"[core]\n\tfsmonitor = {hook}\n")
        self.run_shim()
        self.assertFalse(marker.exists())

    def test_bytecode_in_a_snapshot_stops_the_shim_and_is_left_in_place(self):
        self.run_shim()
        cache = self.store / self.sha / "__pycache__"
        cache.mkdir()
        (cache / "x.cpython-313.pyc").write_bytes(b"\0")
        self.called.unlink()

        out = self.run_shim()

        self.assertEqual(out.returncode, 1)
        self.assertTrue((cache / "x.cpython-313.pyc").exists())
        self.assertIn("x.cpython-313.pyc", out.stdout + out.stderr)
        self.assertFalse(self.called.exists())

    def test_a_symlinked_bytecode_directory_is_not_followed_and_stops_the_shim(self):
        self.run_shim()
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.store / self.sha / "__pycache__").symlink_to(elsewhere)
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertTrue(elsewhere.exists())
        self.assertFalse(self.called.exists())

    def test_a_replace_ref_cannot_make_a_tampered_tree_match(self):
        self.run_shim()
        snap = self.store / self.sha
        (snap / "bootstrap.sh").write_text("#!/usr/bin/env bash\necho owned\n")
        git(snap, "add", "bootstrap.sh")
        forged = git(snap, "commit-tree", git(snap, "write-tree"), "-m", "forged")
        git(snap, "replace", self.sha, forged)
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertFalse(self.called.exists())

    def test_a_hook_in_the_snapshot_git_directory_stops_the_shim(self):
        self.run_shim()
        hooks = self.store / self.sha / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "post-checkout").write_text("#!/usr/bin/env bash\ntrue\n")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1)
        self.assertIn("hooks", out.stderr)
        self.assertFalse(self.called.exists())

    def test_a_template_directory_from_the_environment_installs_no_hook(self):
        marker = self.tmp / "post-checkout-ran"
        templates = self.tmp / "templates"
        (templates / "hooks").mkdir(parents=True)
        hook = templates / "hooks" / "post-checkout"
        hook.write_text(f"#!/usr/bin/env bash\ntouch {marker}\n")
        hook.chmod(0o755)
        out = self.run_shim(env_extra={"GIT_TEMPLATE_DIR": str(templates)})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(list((self.store / self.sha / ".git" / "hooks").glob("*"))
                         if (self.store / self.sha / ".git" / "hooks").exists() else [], [])

    def refused_after_planting(self, plant):
        self.run_shim()
        plant(self.store / self.sha / ".git")
        self.called.unlink()
        out = self.run_shim()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertFalse(self.called.exists())
        return out

    def test_a_hooks_path_in_the_snapshot_config_stops_the_shim(self):
        def plant(dot_git):
            with open(dot_git / "config", "a") as f:
                f.write("[core]\n\thooksPath = /attacker/hooks\n")
        self.assertIn("config", self.refused_after_planting(plant).stderr)

    def test_a_filter_or_include_in_the_snapshot_config_stops_the_shim(self):
        for section in ('[filter "x"]\n\tclean = true\n', "[include]\n\tpath = /attacker/config\n"):
            with self.subTest(section=section):
                self.reset_store()
                def plant(dot_git, section=section):
                    with open(dot_git / "config", "a") as f:
                        f.write(section)
                self.refused_after_planting(plant)

    def reset_store(self):
        shutil.rmtree(self.data, ignore_errors=True)

    def test_an_unreadable_hooks_directory_stops_the_shim_rather_than_reading_as_empty(self):
        if os.geteuid() == 0:
            self.skipTest("root can read a mode-000 directory")
        def plant(dot_git):
            (dot_git / "hooks").mkdir(exist_ok=True)
            (dot_git / "hooks").chmod(0)
            self.addCleanup((dot_git / "hooks").chmod, 0o755)
        self.refused_after_planting(plant)

    def test_alternate_object_stores_in_the_snapshot_stop_the_shim(self):
        def plant(dot_git):
            (dot_git / "objects" / "info").mkdir(exist_ok=True)
            (dot_git / "objects" / "info" / "alternates").write_text("/attacker/objects\n")
        self.refused_after_planting(plant)

    def test_attributes_in_the_snapshot_git_directory_stop_the_shim(self):
        def plant(dot_git):
            (dot_git / "info").mkdir(exist_ok=True)
            (dot_git / "info" / "attributes").write_text("* filter=x\n")
        self.refused_after_planting(plant)

    def test_a_file_in_the_snapshot_git_directory_that_a_clone_never_writes_stops_the_shim(self):
        # commondir redirects git to another directory's config, hooks and objects; the rest are other
        # files git reads. None is on the allowlist.
        for name in ("commondir", "gitdir", "config.worktree", "shallow", "info/grafts", "info/sparse-checkout",
                     "description", "worktrees", "unexpected"):
            with self.subTest(name=name):
                self.reset_store()
                def plant(dot_git, name=name):
                    # commondir names a real repository (git would take its objects, config and hooks
                    # from it); shallow and grafts name a real commit, so git accepts both.
                    content = {"commondir": f"{self.base / '.git'}\n", "shallow": f"{self.sha}\n",
                               "info/grafts": f"{self.sha}\n"}.get(name, "/attacker/dir\n")
                    target = dot_git / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content)
                self.refused_after_planting(plant)

    def test_a_symlinked_entry_in_the_snapshot_git_directory_stops_the_shim(self):
        elsewhere = self.tmp / "elsewhere-objects"
        shutil.copytree(self.base / ".git" / "objects", elsewhere)
        def plant(dot_git):
            shutil.rmtree(dot_git / "objects")
            (dot_git / "objects").symlink_to(elsewhere)
        self.refused_after_planting(plant)

    def test_what_normal_use_leaves_in_the_snapshot_git_directory_does_not_stop_the_shim(self):
        self.run_shim()
        dot_git = self.store / self.sha / ".git"
        (dot_git / "FETCH_HEAD").write_text("")
        (dot_git / "ORIG_HEAD").write_text(self.sha + "\n")
        (dot_git / "info").mkdir(exist_ok=True)
        (dot_git / "info" / "exclude").write_text("# nothing\n")
        (dot_git / "hooks").mkdir(exist_ok=True)
        out = self.run_shim()
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_corrupted_tree_object_stops_the_shim(self):
        # A loose tree object rewritten to list a tampered blob, with the tampered file in place: the HEAD
        # still equals the pin and the working tree matches what ls-tree now says. Only the objects' own
        # hashes give it away.
        import zlib
        def plant(dot_git):
            snap = dot_git.parent
            evil = b"#!/usr/bin/env bash\necho owned\n"
            (snap / "bootstrap.sh").write_bytes(evil)
            blob = git(snap, "hash-object", "-w", "bootstrap.sh")
            tree = git(snap, "rev-parse", "HEAD^{tree}")
            body = b"100755 bootstrap.sh\0" + bytes.fromhex(blob)
            path = dot_git / "objects" / tree[:2] / tree[2:]
            path.chmod(0o644)
            path.write_bytes(zlib.compress(b"tree %d\0" % len(body) + body))
        self.refused_after_planting(plant)

    def test_a_forged_pack_entry_stops_the_shim(self):
        # git does not re-hash an object it reads from a pack, so a tree stored under the pinned tree's name
        # but holding other content passes ls-tree. The snapshot's repository is rewritten as a hand-built
        # pack: the real commit, an honest tampered blob, and a forged tree under the original tree's name.
        import hashlib
        import struct
        import zlib

        def entry(kind, body):
            size, first, out = len(body), (kind << 4) | (len(body) & 15), bytearray()
            size >>= 4
            while size:
                out.append(first | 0x80)
                first, size = size & 0x7F, size >> 7
            out.append(first)
            return bytes(out) + zlib.compress(body)

        def plant(dot_git):
            snap = dot_git.parent
            evil = b"#!/usr/bin/env bash\necho owned\n"
            (snap / "bootstrap.sh").write_bytes(evil)
            blob = bytes.fromhex(git(snap, "hash-object", "bootstrap.sh"))
            tree = bytes.fromhex(git(snap, "rev-parse", "HEAD^{tree}"))
            commit = subprocess.run([REAL_GIT, "-C", str(snap), "cat-file", "commit", "HEAD"],
                                    check=True, capture_output=True).stdout
            objects = [(1, bytes.fromhex(self.sha), commit),
                       (2, tree, b"100755 bootstrap.sh\0" + blob),
                       (3, blob, evil)]
            data, offsets, crcs = b"PACK" + struct.pack(">II", 2, len(objects)), {}, {}
            for kind, name, body in objects:
                packed = entry(kind, body)
                offsets[name], crcs[name] = len(data), zlib.crc32(packed)
                data += packed
            checksum = hashlib.sha1(data).digest()
            names = sorted(offsets)
            fanout = [sum(1 for n in names if n[0] <= i) for i in range(256)]
            idx = (b"\xfftOc" + struct.pack(">I", 2) + struct.pack(">256I", *fanout) + b"".join(names)
                   + struct.pack(f">{len(names)}I", *(crcs[n] for n in names))
                   + struct.pack(f">{len(names)}I", *(offsets[n] for n in names)) + checksum)
            idx += hashlib.sha1(idx).digest()
            objects_dir = dot_git / "objects"
            for child in objects_dir.iterdir():
                if child.name != "info":
                    shutil.rmtree(child)
            (objects_dir / "pack").mkdir()
            (objects_dir / "pack" / f"pack-{checksum.hex()}.pack").write_bytes(data + checksum)
            (objects_dir / "pack" / f"pack-{checksum.hex()}.idx").write_bytes(idx)
        self.refused_after_planting(plant)

    def test_proxy_and_ca_settings_reach_git_but_credential_helpers_and_other_variables_do_not(self):
        self.run_shim(env_extra={"HTTPS_PROXY": "http://proxy.invalid:3128", "SSL_CERT_FILE": "/ca/bundle.pem",
                                 "GIT_ASKPASS": "/attacker/askpass", "GIT_PROXY_COMMAND": "/attacker/cmd"})
        lines = set(self.env_log.read_text().splitlines())
        self.assertEqual(lines, {"proxy=http://proxy.invalid:3128 ca=/ca/bundle.pem askpass=unset"})

    def test_a_ceiling_directory_from_the_environment_cannot_hide_a_worktree(self):
        wt = self.tmp / "wt"
        git(self.inst, "worktree", "add", "-q", "--detach", str(wt))
        sub = wt / "sub"
        sub.mkdir()
        shutil.copy(self.inst / "bootstrap.sh", sub / "bootstrap.sh")
        shutil.copy(self.inst / "instance.json", sub / "instance.json")
        out = self.run_shim(cwd=sub, env_extra={"GIT_CEILING_DIRECTORIES": str(wt)})
        self.assertEqual(out.returncode, 1)
        self.assertIn("worktree", out.stderr)

    def test_a_module_in_the_working_directory_cannot_stand_in_for_the_validator(self):
        evil = self.tmp / "evil"
        evil.mkdir()
        (evil / "json.py").write_text("import sys\nsys.stderr.write('HIJACKED\\n')\nsys.exit(1)\n")
        for label, kwargs in (("cwd", {"proc_cwd": evil}), ("PYTHONPATH", {"env_extra": {"PYTHONPATH": str(evil)}})):
            with self.subTest(via=label):
                out = self.run_shim("--check", **kwargs)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertNotIn("HIJACKED", out.stderr)

    def test_a_module_in_the_working_directory_cannot_stand_in_for_the_verifier(self):
        self.run_shim()
        evil = self.tmp / "evil"
        evil.mkdir()
        (evil / "hashlib.py").write_text("import sys\nsys.stderr.write('HIJACKED\\n')\nsys.exit(1)\n")
        out = self.run_shim(proc_cwd=evil)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("HIJACKED", out.stderr)

    def test_the_shim_and_the_package_accept_and_refuse_the_same_files(self):
        sha = self.sha
        good = {"schema_version": 1, "repo": "owner/inst", "base": {"repo": BASE_REPO, "sha": sha}}

        def with_base(**changes):
            return {**good, "base": {"repo": BASE_REPO, "sha": sha, **changes}}

        def with_guards(guards):
            return {**good, "guards": guards}

        # (file, the key both refusals must name; None when the file is accepted)
        cases = [
            (good, None),
            (with_base(sha=sha[:12]), "base.sha"),
            (with_base(sha=sha.upper()), "base.sha"),
            (with_base(repo="https://github.com/owner/base"), "base.repo"),
            (with_base(repo="owner/base;rm"), "base.repo"),
            (with_base(repo="../x"), "base.repo"),
            (with_base(repo="owner/.."), "base.repo"),
            ({**good, "base": "x"}, "base"),
            ({**good, "base": {"repo": BASE_REPO}}, "base.sha"),
            ({**good, "repo": "not a repo"}, "repo"),
            ({**good, "repo": "../x"}, "repo"),
            ({**good, "routines": {}}, "routines"),
            ({**good, "cloud": {}}, "cloud"),
            ({**good, "schema_version": 2}, "schema_version"),
            ({**good, "schema_version": True}, "schema_version"),
            ({**good, "schema_version": 1.0}, "schema_version"),
            ({**good, "extra": 1}, "extra"),
            (with_guards("x"), "guards"),
            (with_guards({"x": 1}), "guards.x"),
            ({**good, "accounts": {"admin": "some-owner"}}, None),
            ({**good, "accounts": "some-owner"}, "accounts"),
            ({**good, "accounts": {}}, "accounts.admin"),
            ({**good, "accounts": {"admin": "some-owner", "x": 1}}, "accounts.x"),
            ({**good, "accounts": {"admin": "some-owner", "routines": {}}}, "accounts.routines"),
            ({**good, "accounts": {"admin": "some-owner[bot]"}}, "accounts.admin"),
            ({**good, "accounts": {"admin": "some-owner\n"}}, "accounts.admin"),
            ({**good, "accounts": {"admin": "-leading"}}, "accounts.admin"),
            ({**good, "accounts": {"admin": "a" * 40}}, "accounts.admin"),
            ({**good, "accounts": {"admin": 5}}, "accounts.admin"),
            ({**good, "accounts": {"admin": ""}}, "accounts.admin"),
            ({**good, "accounts": {"admin": " "}}, "accounts.admin"),
            ({**good, "accounts": {"admin": None}}, "accounts.admin"),
            ({**good, "accounts": None}, "accounts"),
            ({**good, "accounts": {"admin": "a"}}, None),
            ({**good, "accounts": {"admin": "a" * 39}}, None),
            ({**good, "accounts": {"admin": "user_corp"}}, None),
            ({**good, "accounts": {"admin": "some-owner", "agent": "some-agent"}}, None),
            ({**good, "accounts": {"agent": "some-agent"}}, "accounts.admin"),
            ({**good, "accounts": {"admin": "some-owner", "agent": "some-agent[bot]"}}, "accounts.agent"),
            ({**good, "accounts": {"admin": "some-owner", "agent": ""}}, "accounts.agent"),
            ({**good, "accounts": {"admin": "some-owner", "agent": None}}, "accounts.agent"),
            ({**good, "accounts": {"admin": "some-owner", "agent": "SOME-OWNER"}}, "accounts.agent"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "some-app[bot]"}}, None),
            ({**good, "accounts": {"admin": "some-owner", "approver": "a" * 34 + "[bot]"}}, None),
            ({**good, "accounts": {"approver": "some-app[bot]"}}, "accounts.admin"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "some-user"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": ""}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": None}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "[bot]"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "some-app[BOT]"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "some-app[bot]\n"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "a" * 35 + "[bot]"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": " "}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": 5}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "-leading[bot]"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "approver": "some.app[bot]"}}, "accounts.approver"),
            ({**good, "accounts": {"admin": "some-owner", "agent": "some-agent", "approver": "some-app[bot]"}}, None),
            # Accepted and ignored, whatever the value (ADR 0095).
            (with_guards({"secrets_packs": "none"}), None),
            (with_guards({"secrets_packs": ["aws", "gh-1"]}), None),
            (with_guards({"secrets_packs": []}), None),
            (with_guards({"secrets_packs": ["BAD"]}), None),
            (with_guards({"secrets_packs": "all"}), None),
            (with_guards({"secrets_patterns": "private/patterns.tsv"}), None),
            (with_guards({"secrets_patterns": "/abs/p"}), "guards.secrets_patterns"),
            (with_guards({"secrets_patterns": "~/p"}), "guards.secrets_patterns"),
            (with_guards({"secrets_patterns": "../p"}), "guards.secrets_patterns"),
            (with_guards({"secrets_patterns": "a/../b"}), "guards.secrets_patterns"),
            (with_guards({"secrets_patterns": ""}), "guards.secrets_patterns"),
            (with_guards({"secrets_patterns": 5}), "guards.secrets_patterns"),
            (with_guards({"secrets_patterns": "a\\b"}), "guards.secrets_patterns"),
        ]
        for data, key in cases:
            with self.subTest(data=data):
                self.write_instance(data)
                package_error = package_verdict(data)
                out = self.run_shim("--check")
                self.assertEqual(out.returncode == 0, package_error is None, out.stderr)
                if key is not None:
                    self.assertIn(key, package_error)
                    self.assertIn(key, out.stderr)

    # ADR 0102: the plan-run keys. The shim's validator is run on its own here (the block
    # bootstrap.sh feeds to python3 -I, extracted), so the whole key-for-key matrix costs
    # milliseconds; the end-to-end tests below go through the real shim.

    def test_a_file_with_every_key_of_the_package_passes_the_shim_end_to_end(self):
        self.write_instance(full_document(self.sha))
        out = self.run_shim("--check")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.called.read_text().split("\n")[:3], ["--instance", str(self.inst), "--check"])

    def test_a_bad_plan_run_key_stops_the_shim_naming_the_key_and_changes_nothing(self):
        for key, bad_value in (("enforcement", {"record": "ADR-63"}), ("secret_scan", {"workflow": "ci.yml", "job": "x"}),
                               ("review", {}), ("fix_limits", {"markers": []})):
            with self.subTest(key=key):
                self.write_instance({**full_document(self.sha), key: bad_value})
                out = self.run_shim("--check")
                self.assertEqual(out.returncode, 1)
                self.assertIn(key, out.stderr)
                self.assertIn("nothing was changed", out.stderr)
                self.assertFalse(self.store.exists())
                self.assertFalse(self.called.exists())

    def test_every_top_level_key_of_the_package_is_known_to_the_shim(self):
        for key in sorted(instance_file.TOP):
            with self.subTest(key=key):
                self.assertNotIn("unknown key", shim_verdict({"schema_version": 1, "repo": "owner/inst", key: 0}) or "")

    def test_the_shim_and_the_package_agree_on_every_key_at_every_level(self):
        sha = self.sha
        for level in levels(sha):
            with self.subTest(level=level.path, step="the fixture names every key the package knows"):
                self.assertEqual(set(level.full), getattr(instance_file, level.reader_set),
                                 "a key was added to or dropped from the reader: teach the shim "
                                 "(bootstrap.sh) and this fixture")
            with self.subTest(level=level.path, step="all keys present"):
                self.assertAgree(level.place(level.full), None)
            for key in sorted(level.full):
                with self.subTest(level=level.path, step=f"without {key}"):
                    self.assertAgree(level.place({k: v for k, v in level.full.items() if k != key}), "same")
            for extra in ("zz_unknown", "cloud", "routines"):
                with self.subTest(level=level.path, step=f"extra {extra}"):
                    self.assertAgree(level.place({**level.full, extra: 1}), level.name_of(extra))

    def test_an_event_on_a_project_row_is_judged_alike_for_every_row_and_event(self):
        sha = self.sha
        events = ("push", *config.PR_EVENTS, "workflow_run", "bogus", "")
        for number in range(1, 24):
            row = f"E{number}"
            for event in events:
                project = {"owner/proj": {row: {**JOB, "event": event}}}
                data = {**full_document(sha), "enforcement": {"record": RECORD, "projects": project}}
                accepted = event == "push" or (event in config.PR_EVENTS and row in config.PR_ROWS)
                with self.subTest(row=row, event=event):
                    self.assertAgree(data, None if accepted else f"enforcement.projects.owner/proj.{row}.event")
        self.assertEqual(set(config.PR_ROWS), {"E2", "E3", "E4", "E22"}, "ADR 0101's rows changed: say so in ADR 0102")

    def test_a_row_id_outside_e1_to_e23_is_refused_by_both(self):
        for row in ("E0", "E24", "e2", "E02", "E2 ", "E", "2", "E1\n"):
            with self.subTest(row=row):
                project = {"owner/proj": {row: JOB}}
                self.assertAgree({**full_document(self.sha), "enforcement": {"record": RECORD, "projects": project}},
                                 f"enforcement.projects.owner/proj.{row}")

    def test_the_shim_and_the_package_accept_and_refuse_the_same_plan_run_values(self):
        sha = self.sha

        def enforcement(**changes):
            return {**full_document(sha), "enforcement": {"record": RECORD, "projects": {}, **changes}}

        def row(**changes):
            return enforcement(projects={"owner/proj": {"E1": {**JOB, **changes}}})

        def review(**changes):
            return {**full_document(sha), "review": {**REVIEW, **changes}}

        def fix(value):
            return {**full_document(sha), "fix_limits": value}

        long_job = "j" * 100
        cases = [
            # enforcement
            (enforcement(), None),
            (enforcement(record=RECORD), None),
            (enforcement(record=RECORD.replace("0063", "63")), "enforcement.record"),
            (enforcement(record=RECORD.replace("gate", "GATE")), "enforcement.record"),
            (enforcement(record="../" + RECORD), "enforcement.record"),
            (enforcement(record=RECORD + "\n"), "enforcement.record"),
            (enforcement(record=5), "enforcement.record"),
            ({**full_document(sha), "enforcement": {"projects": {}}}, "enforcement.record"),
            ({**full_document(sha), "enforcement": []}, "enforcement"),
            ({**full_document(sha), "enforcement": None}, "enforcement"),
            (enforcement(projects=[]), "enforcement.projects"),
            (enforcement(projects={"not a repo": {}}), "enforcement.projects"),
            (enforcement(projects={"../x": {}}), "enforcement.projects"),
            (enforcement(projects={"owner/..": {}}), "enforcement.projects"),
            (enforcement(projects={"owner/proj": {}, "OWNER/Proj": {}}), "enforcement.projects"),
            (enforcement(projects={"owner/proj": []}), "enforcement.projects.owner/proj"),
            (enforcement(projects={"owner/proj": {"E1": []}}), "enforcement.projects.owner/proj.E1"),
            (row(), None),
            (row(job=long_job), None),
            (row(job=long_job + "j"), ".job"),
            (row(job=""), ".job"),
            (row(job="a\tb"), ".job"),
            (row(job=5), ".job"),
            (row(workflow=".github/workflows/ci.yaml"), None),
            (row(workflow=".github/workflows/ci.txt"), ".workflow"),
            (row(workflow=".github/workflows/sub/ci.yml"), ".workflow"),
            (row(workflow="ci.yml"), ".workflow"),
            (row(workflow=".github/workflows/ci.yml\n"), ".workflow"),
            (row(workflow=None), ".workflow"),
            (enforcement(projects={"owner/proj": {"E1": {"job": "x"}}}), ".workflow"),
            (enforcement(projects={"owner/proj": {"E1": {"workflow": JOB["workflow"]}}}), ".job"),
            (row(routines={}), "routines"),
            (row(extra=1), "extra"),
            # event on E2, E3, E4, E22 is accepted; on E1 it is refused (ADR 0101)
            (enforcement(projects={"owner/proj": {"E2": {**JOB, "event": "pull_request_target"}}}), None),
            (enforcement(projects={"owner/proj": {"E3": {**JOB, "event": "pull_request"}}}), None),
            (enforcement(projects={"owner/proj": {"E4": {**JOB, "event": "pull_request"}}}), None),
            (enforcement(projects={"owner/proj": {"E22": {**JOB, "event": "pull_request"}}}), None),
            (row(event="pull_request"), "enforcement.projects.owner/proj.E1.event"),
            (row(event="pull_request_target"), "enforcement.projects.owner/proj.E1.event"),
            (row(event=None), "enforcement.projects.owner/proj.E1.event"),
            (row(event=["pull_request"]), "enforcement.projects.owner/proj.E1.event"),
            (enforcement(projects={"owner/proj": {"E2": {**JOB, "event": "workflow_run"}}}), ".event"),
            # secret_scan: a job ref
            ({**full_document(sha), "secret_scan": {**JOB}}, None),
            ({**full_document(sha), "secret_scan": []}, "secret_scan"),
            ({**full_document(sha), "secret_scan": None}, "secret_scan"),
            ({**full_document(sha), "secret_scan": {"workflow": JOB["workflow"]}}, "secret_scan.job"),
            ({**full_document(sha), "secret_scan": {"job": "x"}}, "secret_scan.workflow"),
            ({**full_document(sha), "secret_scan": {**JOB, "event": "push"}}, "secret_scan.event"),
            ({**full_document(sha), "secret_scan": {**JOB, "cloud": 1}}, "secret_scan.cloud"),
            # review
            (review(), None),
            ({**full_document(sha), "review": []}, "review"),
            ({**full_document(sha), "review": {**REVIEW, "run": []}}, "review.run"),
            (review(run={**REVIEW["run"], "event": "push"}), None),
            (review(run={**REVIEW["run"], "event": "workflow_run"}), None),
            (review(run={**REVIEW["run"], "event": "issues"}), "review.run.event"),
            (review(run={k: v for k, v in REVIEW["run"].items() if k != "event"}), "review.run.event"),
            (review(run={**REVIEW["run"], "job": "a\nb"}), "review.run.job"),
            (review(run={**REVIEW["run"], "extra": 1}), "review.run.extra"),
            (review(facts={"workflow": REVIEW["run"]["workflow"], "job": REVIEW["run"]["job"]}), "review.facts"),
            (review(facts=None), "review.facts"),
            (review(facts={**REVIEW["facts"], "event": "push"}), "review.facts.event"),
            (review(login="a" * 39), None),
            (review(login="a" * 40), "review.login"),
            (review(login="a" * 34 + "[bot]"), None),
            (review(login="a" * 35 + "[bot]"), "review.login"),
            # review.run and review.facts are job refs: a bad part is named, a pair that differs in one part is fine
            (review(run={**REVIEW["run"], "workflow": "ci.yml"}), "review.run.workflow"),
            (review(run={**REVIEW["run"], "job": ""}), "review.run.job"),
            (review(facts={**REVIEW["facts"], "workflow": "ci.yml"}), "review.facts.workflow"),
            (review(facts={**REVIEW["facts"], "job": "a\nb"}), "review.facts.job"),
            (review(facts={"workflow": REVIEW["run"]["workflow"].replace("review", "other"),
                           "job": REVIEW["run"]["job"]}), None),
            (review(login="some-user"), None),
            (review(login="some-app[bot]"), None),
            (review(login="-bad"), "review.login"),
            (review(login="some-app[BOT]"), "review.login"),
            (review(login=5), "review.login"),
            (review(login="x\n"), "review.login"),
            (review(rerequest_label="r" * 50), None),
            (review(rerequest_label="r" * 51), "review.rerequest_label"),
            (review(rerequest_label=""), "review.rerequest_label"),
            (review(rerequest_label="a\nb"), "review.rerequest_label"),
            (review(rerequest_label=5), "review.rerequest_label"),
            (review(tags={**REVIEW["tags"], "extra": "[extra]"}), "review.tags"),
            (review(tags={k: v for k, v in REVIEW["tags"].items() if k != "moot"}), "review.tags"),
            (review(tags=[]), "review.tags"),
            (review(tags={**REVIEW["tags"], "fixed": "fixed"}), "review.tags"),
            (review(tags={**REVIEW["tags"], "fixed": "[Fixed]"}), "review.tags"),
            (review(tags={**REVIEW["tags"], "fixed": "[" + "a" * 21 + "]"}), "review.tags"),
            (review(tags={**REVIEW["tags"], "fixed": "[" + "a" * 20 + "]"}), None),
            (review(tags={**REVIEW["tags"], "fixed": "[x]\n"}), "review.tags"),
            (review(tags={**REVIEW["tags"], "fixed": 5}), "review.tags"),
            (review(tags={**REVIEW["tags"], "fixed": REVIEW["tags"]["wrong"]}), "review.tags"),
            (review(review_minutes=1), None),
            (review(review_minutes=24 * 60), None),
            (review(review_minutes=24 * 60 + 1), "review.review_minutes"),
            (review(review_minutes=0), "review.review_minutes"),
            (review(review_minutes=True), "review.review_minutes"),
            (review(review_minutes=1.0), "review.review_minutes"),
            (review(review_minutes="60"), "review.review_minutes"),
            (review(review_minutes=None), None),
            (review(watch_hours=24 * 14), None),
            (review(watch_hours=24 * 14 + 1), "review.watch_hours"),
            (review(watch_hours=0), "review.watch_hours"),
            (review(watch_hours=-1), "review.watch_hours"),
            (review(watch_hours=False), "review.watch_hours"),
            (review(comment_policy="all"), None),
            (review(comment_policy="blocking-only"), None),
            (review(comment_policy="none"), "review.comment_policy"),
            (review(comment_policy=None), "review.comment_policy"),
            (review(comment_policy=["all"]), "review.comment_policy"),
            (review(routines=1), "review.routines"),
            # fix_limits
            (fix({}), None),
            (fix({"markers": ["# noqa"]}), None),
            (fix({"markers": []}), "fix_limits.markers"),
            (fix({"markers": ["  "]}), "fix_limits.markers"),
            (fix({"markers": ["\t"]}), "fix_limits.markers"),
            (fix({"markers": ["# noqa", "# noqa"]}), "fix_limits.markers"),
            (fix({"markers": ["a\nb"]}), "fix_limits.markers"),
            (fix({"markers": [""]}), "fix_limits.markers"),
            (fix({"markers": ["m" * 300]}), None),
            (fix({"markers": ["m" * 301]}), "fix_limits.markers"),
            (fix({"markers": [f"m{i}" for i in range(200)]}), None),
            (fix({"markers": [f"m{i}" for i in range(201)]}), "fix_limits.markers"),
            (fix({"markers": ["m", 5]}), "fix_limits.markers"),
            (fix({"markers": "# noqa"}), "fix_limits.markers"),
            (fix({"markers": None}), "fix_limits.markers"),
            (fix({"thresholds": []}), None),
            (fix({"thresholds": [r"fail_under\s*=\s*\d+"]}), None),
            (fix({"thresholds": ["("]}), "fix_limits.thresholds"),
            (fix({"thresholds": ["a", "a"]}), "fix_limits.thresholds"),
            (fix({"thresholds": [""]}), "fix_limits.thresholds"),
            (fix({"thresholds": ["a\x01"]}), "fix_limits.thresholds"),
            (fix({"thresholds": "x"}), "fix_limits.thresholds"),
            (fix({"thresholds": [f"t{i}" for i in range(201)]}), "fix_limits.thresholds"),
            (fix({"extra": []}), "fix_limits.extra"),
            (fix([]), "fix_limits"),
            (fix(None), "fix_limits"),
            # a malformed section is refused wherever the other keys are valid
            ({**full_document(sha), "routines": {}}, "routines"),
            ({**full_document(sha), "cloud": {}}, "cloud"),
        ]
        for data, key in cases:
            with self.subTest(data=data):
                self.assertAgree(data, key)

    def test_review_run_event_is_judged_alike_for_every_event_the_package_knows(self):
        for event in (*sorted(instance_file.EVENTS), "issues", ""):
            with self.subTest(event=event):
                data = {**full_document(self.sha), "review": {**REVIEW, "run": {**REVIEW["run"], "event": event}}}
                self.assertAgree(data, None if event in instance_file.EVENTS else "review.run.event")

    def test_an_unhashable_review_event_is_refused_by_the_shim(self):
        # Shim only: the reader's set lookup raises TypeError here rather than InstanceFileError (reported apart).
        data = {**full_document(self.sha), "review": {**REVIEW, "run": {**REVIEW["run"], "event": ["push"]}}}
        self.assertIn("review.run.event", shim_verdict(data))

    def test_the_shim_and_the_package_accept_and_refuse_the_same_review_loop_and_agent_git_values(self):
        sha = self.sha
        core, agent = "owner/core", {"name": "Some Agent", "email": "agent@example.invalid"}

        def exempt(value):
            return {**full_document(sha), "review_loop": value}

        def agent_git(value):
            doc = full_document(sha)
            return {**doc, "accounts": {**doc["accounts"], "agent_git": value}}

        cases = [
            # review_loop (ADR 0105 decision 3)
            (exempt({"exempt": [core]}), None),
            (exempt({}), None),
            (exempt({"exempt": []}), None),
            (exempt({"exempt": [f"owner/r{i}" for i in range(instance_file.EXEMPT_LIMIT)]}), None),
            (exempt([core]), "review_loop"),
            (exempt(None), "review_loop"),
            (exempt({"exempt": [core], "extra": 1}), "review_loop.extra"),
            (exempt({"exempt": core}), "review_loop.exempt"),
            (exempt({"exempt": ["https://github.com/a/b"]}), "review_loop.exempt"),
            (exempt({"exempt": ["a/.."]}), "review_loop.exempt"),
            (exempt({"exempt": ["../b"]}), "review_loop.exempt"),
            (exempt({"exempt": [3]}), "review_loop.exempt"),
            (exempt({"exempt": [core, core]}), "review_loop.exempt"),
            (exempt({"exempt": [core, core.upper()]}), "review_loop.exempt"),
            (exempt({"exempt": [f"owner/r{i}" for i in range(instance_file.EXEMPT_LIMIT + 1)]}),
             "review_loop.exempt"),
            # accounts.agent_git (ADR 0105 decision 5)
            (agent_git(agent), None),
            (agent_git({**agent, "name": "n" * 100}), None),
            (agent_git("Some Agent <agent@example.invalid>"), "accounts.agent_git"),
            (agent_git(None), "accounts.agent_git"),
            (agent_git({"name": "Some Agent"}), "accounts.agent_git"),
            (agent_git({"email": "agent@example.invalid"}), "accounts.agent_git"),
            (agent_git({**agent, "extra": 1}), "accounts.agent_git.extra"),
            (agent_git({**agent, "name": ""}), "accounts.agent_git.name"),
            (agent_git({**agent, "name": 5}), "accounts.agent_git.name"),
            (agent_git({**agent, "name": "a\nb"}), "accounts.agent_git.name"),
            (agent_git({**agent, "name": "a <b>"}), "accounts.agent_git.name"),
            (agent_git({**agent, "name": "n" * 101}), "accounts.agent_git.name"),
            (agent_git({**agent, "email": "nobody"}), "accounts.agent_git.email"),
            (agent_git({**agent, "email": "a b@c.d"}), "accounts.agent_git.email"),
            (agent_git({**agent, "email": "<a@b.c>"}), "accounts.agent_git.email"),
            (agent_git({**agent, "email": "a" * 250 + "@b.cd"}), "accounts.agent_git.email"),
            (agent_git({**agent, "email": None}), "accounts.agent_git.email"),
        ]
        for data, key in cases:
            with self.subTest(data=data):
                self.assertAgree(data, key)

    def assertAgree(self, data, key):
        """The shim's validator and the package's reader reach the same verdict on `data`. `key`: None when both
        must accept; "same" when only agreement is asserted; else a string both refusals must contain."""
        package_error, shim_error = package_verdict(data), shim_verdict(data)
        self.assertEqual(shim_error is None, package_error is None,
                         f"shim: {shim_error!r}; package: {package_error!r}")
        if key is None:
            self.assertIsNone(package_error)
        elif key != "same" and package_error is not None:
            self.assertIn(key, package_error)
            self.assertIn(key, shim_error)
        elif key != "same":
            self.fail(f"both accepted a file that should be refused for {key}")
