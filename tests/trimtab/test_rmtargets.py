"""The rm target judge guard-bash runs for a recursive or forced rm (ADR 0093)."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from trimtab import rmtargets
from trimtab.rmtargets import Refuse, judge

ENV = {"TMPDIR": "/tmp/t", "HOME": "/home/u", "PWD": "/w"}


class Scratch(unittest.TestCase):
    def test_scratch_targets_pass(self):
        for cmd in ("rm -rf /tmp/a", "rm -rf /var/tmp/a /tmp/b", 'rm -rf "$TMPDIR/x"', "rm -rf ${TMPDIR}/x",
                    "rm -rf $TMPDIR/x", "cd /tmp && rm -rf x", "sudo rm -rf /tmp/x",
                    "if true; then rm -rf /tmp/x; fi", "rm -rf -- /tmp/-x", "rm -r -f /tmp/x 2>/dev/null",
                    "rm config.txt", "rm -i /home/u/x", "echo hi"):
            with self.subTest(cmd=cmd):
                judge(cmd, "/w", ENV)

    def test_refused(self):
        for cmd in ("rm -rf ~/Documents /tmp/x", "rm -rf / # /tmp/", "rm -rf /tmp", "rm -rf /tmp/../etc",
                    "rm -rf /home/u/tmp/x", "rm -rf $FOO/x", 'rm -rf "$UNSET/x"', "rm -rf $(pwd)/x",
                    "rm -rf `pwd`/x", "rm -rf $'x'", "(rm -rf /tmp/x)", "rm -rf /tmp/{a,b}",
                    "cat f | xargs rm -rf", "git rm -r x", "bash -c 'rm -rf /tmp/x'", "echo 'rm -rf x'",
                    "rm --bogus /tmp/x", "rm -rfx /tmp/x", "rm -rf ~root/x", "rm -rf ''",
                    "cd $(x) && rm -rf y", "cd a | rm -rf b", "cd /tmp\nrm -rf /etc", "rm -rf x <<EOF",
                    "X=1 rm -rf /tmp/x", "rm -rf 'unclosed", "rm -rf /tmp/x\\",
                    "TMPDIR=/; rm -rf $TMPDIR/x", "export TMPDIR=/ && rm -rf \"$TMPDIR/x\"",
                    "read HOME; rm -rf ~/x", "cd / && rm -rf $PWD/x"):
            with self.subTest(cmd=cmd):
                with self.assertRaises(Refuse):
                    judge(cmd, "/w", ENV)

    def test_unset_tmpdir_refuses(self):
        with self.assertRaises(Refuse):
            judge('rm -rf "$TMPDIR/x"', "/w", {"HOME": "/home/u"})

    def test_variable_that_would_split(self):
        with self.assertRaises(Refuse):
            judge("rm -rf $TMPDIR/x", "/w", {"TMPDIR": "/tmp/a b"})

    def test_link_out_of_scratch(self):
        with tempfile.TemporaryDirectory() as d:
            link = os.path.join(d, "l")
            os.symlink("/", link)
            env = {"TMPDIR": d}
            judge(f"rm -rf {link}", "/", env)          # removes the link itself
            with self.assertRaises(Refuse):
                judge(f"rm -rf {link}/", "/", env)     # follows it


class Ignored(unittest.TestCase):
    """Git-ignored targets, in a repository outside every scratch root."""

    def setUp(self):
        here = Path(__file__).resolve().parents[2] / ".claude"
        here.mkdir(exist_ok=True)
        self.tmp = tempfile.mkdtemp(dir=here, prefix="rm-unit.")
        self.addCleanup(subprocess.run, ["rm", "-rf", self.tmp], check=False)
        self.repo = os.path.join(self.tmp, "r")
        for d in ("build/x", "dist", "src", "out/w"):
            os.makedirs(os.path.join(self.repo, d))
        Path(self.repo, ".gitignore").write_text("build/\ndist/\nout/\n")
        Path(self.repo, "dist", "kept").write_text("x")
        Path(self.repo, "out", "w", ".git").write_text("gitdir: x")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "add", "-f", ".gitignore", "dist/kept"], check=True)
        self.env = {"HOME": "/home/u"}  # no TMPDIR: the repository is no scratch

    def ok(self, cmd):
        judge(cmd, self.repo, self.env)

    def refused(self, cmd):
        with self.assertRaises(Refuse):
            judge(cmd, self.repo, self.env)

    def test_ignored_passes(self):
        self.ok("rm -rf build")
        self.ok("rm -rf build/")
        self.ok("cd src && rm -rf ../build")

    def test_not_ignored_tracked_root_nested_refused(self):
        self.refused("rm -rf src")
        self.refused("rm -rf dist")      # ignored, but git tracks a file under it
        self.refused("rm -rf out")       # holds a repository (a worktree)
        self.refused("rm -rf .")
        self.refused("rm -rf .git")
        self.refused("rm -rf build src")


class Main(unittest.TestCase):
    def run_main(self, payload):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", out), \
                mock.patch.dict("os.environ", ENV, clear=True):
            return rmtargets.main(), out.getvalue()

    def test_exit_codes(self):
        self.assertEqual(self.run_main({"tool_input": {"command": "rm -rf /tmp/x"}, "cwd": "/w"}), (0, ""))
        rc, out = self.run_main({"tool_input": {"command": "rm -rf /etc"}, "cwd": "/w"})
        self.assertEqual(rc, rmtargets.REFUSE)
        self.assertIn("/etc", out)
        self.assertEqual(self.run_main({"tool_input": {}})[0], rmtargets.REFUSE)


if __name__ == "__main__":
    unittest.main()
