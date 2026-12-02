"""The in-process stand-in for `bin/trimtab`, and the real entry point it skips (ADR 0087).

`cli_fixture.run` calls `trimtab.cli.main` in the test process instead of
starting `bin/trimtab`. The first class pins that it answers as a process would,
with a fake `main` so nothing else runs. The second runs the real `bin/trimtab`
for every command, so the wrapper, its `-I -B` start and each command's wiring
are still exercised by a real process, and checks that the stand-in and a real
process agree on the same arguments.
"""

import argparse
import contextlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import cli_fixture
from trimtab import cli

REPO = Path(__file__).resolve().parents[2]
TRIMTAB = REPO / "bin" / "trimtab"
ARGV0 = str(TRIMTAB)
EXIT_CODE = 3
MARKER = "zz-cli-fixture-marker"


def returning(code, out="", err=""):
    def main(argv):
        print(out, end="")
        print(err, end="", file=sys.stderr)
        return code
    return main


def raising(exc):
    def main(argv):
        raise exc
    return main


class InProcess(unittest.TestCase):

    def run_fake(self, main, *args, **kw):
        kw.setdefault("capture_output", True)
        kw.setdefault("text", True)
        return cli_fixture.run([ARGV0, *args], main=main, **kw)

    def test_the_value_main_returns_is_the_exit_code(self):
        self.assertEqual(self.run_fake(returning(EXIT_CODE)).returncode, EXIT_CODE)

    def test_a_system_exit_code_is_the_exit_code(self):
        self.assertEqual(self.run_fake(raising(SystemExit(EXIT_CODE))).returncode, EXIT_CODE)

    def test_a_system_exit_message_goes_to_stderr_and_exits_1(self):
        done = self.run_fake(raising(SystemExit(MARKER)))

        self.assertEqual((done.returncode, done.stderr), (1, MARKER + "\n"))

    def test_an_uncaught_exception_exits_1_with_its_traceback_on_stderr(self):
        done = self.run_fake(raising(ValueError(MARKER)))

        self.assertEqual((done.returncode, "Traceback" in done.stderr, MARKER in done.stderr), (1, True, True))

    def test_the_arguments_after_bin_trimtab_reach_main(self):
        seen = []

        self.run_fake(lambda argv: seen.append(argv) or 0, "instance", "--root")

        self.assertEqual(seen, [["instance", "--root"]])

    def test_text_mode_returns_str(self):
        done = self.run_fake(returning(0, out=MARKER, err=MARKER))

        self.assertEqual((done.stdout, done.stderr), (MARKER, MARKER))

    def test_without_text_mode_the_output_is_bytes(self):
        done = self.run_fake(returning(0, out=MARKER), text=None)

        self.assertEqual(done.stdout, MARKER.encode())

    def test_an_encoding_alone_returns_str(self):
        done = self.run_fake(returning(0, out=MARKER), text=None, encoding="utf-8")

        self.assertEqual(done.stdout, MARKER)

    def test_text_and_bytes_written_to_stdout_keep_their_order(self):
        def main(argv):
            print("one")
            sys.stdout.buffer.write("two\n".encode())
            sys.stdout.buffer.flush()
            print("three")
            return 0

        self.assertEqual(self.run_fake(main).stdout, "one\ntwo\nthree\n")

    def test_input_is_what_main_reads_from_stdin(self):
        done = self.run_fake(lambda argv: print(sys.stdin.read(), end="") or 0, input=MARKER)

        self.assertEqual(done.stdout, MARKER)

    def test_stdout_alone_leaves_stderr_uncaptured(self):
        done = cli_fixture.run([ARGV0], main=returning(0, out=MARKER), stdout=subprocess.PIPE, text=True)

        self.assertEqual((done.stdout, done.stderr), (MARKER, None))

    def test_env_is_the_whole_environment_during_the_call(self):
        seen = {}

        self.run_fake(lambda argv: seen.update(os.environ) or 0, env={MARKER: "1"})

        self.assertEqual(seen, {MARKER: "1"})

    def test_the_environment_is_restored_after_the_call(self):
        before = dict(os.environ)

        self.run_fake(returning(0), env={MARKER: "1"})

        self.assertEqual(dict(os.environ), before)

    def test_cwd_is_the_working_directory_during_the_call(self):
        seen = []

        self.run_fake(lambda argv: seen.append(os.getcwd()) or 0, cwd=str(REPO))

        self.assertEqual(seen, [str(REPO)])

    def test_the_working_directory_is_restored_after_a_failing_call(self):
        before = os.getcwd()

        self.run_fake(raising(ValueError(MARKER)), cwd=str(REPO.parent))

        self.assertEqual(os.getcwd(), before)

    def test_sys_argv_names_the_package_main_as_run_module_does(self):
        seen = []

        self.run_fake(lambda argv: seen.append(list(sys.argv)) or 0, "ids")

        self.assertEqual(seen, [[str(REPO / "trimtab" / "__main__.py"), "ids"]])

    def test_check_raises_on_a_nonzero_exit(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_fake(returning(EXIT_CODE), check=True)

    def test_refuses_an_argv_that_is_not_bin_trimtab(self):
        with self.assertRaises(ValueError):
            cli_fixture.run(["git", "status"], main=returning(0))

    def test_refuses_a_bin_trimtab_from_another_checkout(self):
        with self.assertRaises(ValueError):
            cli_fixture.run(["/elsewhere/bin/trimtab"], main=returning(0))

    def test_refuses_a_file_as_stdout_which_needs_a_real_process(self):
        with self.assertRaises(ValueError):
            cli_fixture.run([ARGV0], main=returning(0), stdout=io.StringIO())


def subcommands():
    """Every command path, `routine render` included: [["registry"], ..., ["routine", "render"]]."""
    def walk(parser, prefix):
        found = []
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    found += walk(sub, prefix + [name]) or [prefix + [name]]
        return found
    return walk(cli.build_parser(), [])


def real_env():
    """The environment for both sides of a comparison. argparse wraps help to the terminal width,
    which in process is the test runner's terminal and in a child is a pipe (80 columns): COLUMNS
    pins it for both. PYTHON_COLORS reaches only the in-process side (the wrapper runs -I)."""
    env = {k: v for k, v in os.environ.items() if k not in ("TRIMTAB_INSTANCE", "PYTHON_COLORS")}
    return {**env, "COLUMNS": "80"}


class RealEntryPoint(unittest.TestCase):
    """bin/trimtab as a real process: what the in-process stand-in does not run."""

    def test_there_are_commands_to_check(self):
        self.assertGreaterEqual(len(subcommands()), 29)

    def test_every_command_answers_help_through_the_real_wrapper(self):
        for path in subcommands():
            with self.subTest(command=" ".join(path)):
                done = subprocess.run([ARGV0, *path, "--help"], capture_output=True, text=True, env=real_env(),
                                      timeout=60)

                self.assertEqual((done.returncode, "usage:" in done.stdout), (0, True), done.stderr)

    def test_an_exit_code_main_returns_is_the_real_process_exit_code(self):
        # Every other real-process case here exits through argparse's SystemExit. This one is a
        # plain `return 2` from main (an instance error), so it fails if __main__ or run_module
        # stops handing main's value to sys.exit: the in-process stand-in cannot show that.
        with mock.patch.dict(os.environ, real_env(), clear=True), \
                contextlib.redirect_stderr(io.StringIO()):
            returned = cli.main(["instance", "--root"])

        done = subprocess.run([ARGV0, "instance", "--root"], capture_output=True, text=True, env=real_env(),
                              timeout=60)

        self.assertEqual((returned, done.returncode, done.stdout), (2, 2, ""), done.stderr)

    def test_the_width_pin_reaches_both_sides(self):
        # real_env's COLUMNS only helps if both sides read it. CI has no terminal, so the parity test
        # below passes there either way: here two widths must wrap differently, and alike on each side.
        seen = {}
        for columns in ("40", "120"):
            env = {**real_env(), "COLUMNS": columns}
            real = subprocess.run([ARGV0, "instance", "--help"], capture_output=True, text=True, env=env,
                                  timeout=60)
            stand_in = cli_fixture.run([ARGV0, "instance", "--help"], capture_output=True, text=True, env=env)
            seen[columns] = (stand_in.stdout, real.stdout)

        self.assertEqual((seen["40"][0] == seen["40"][1], seen["120"][0] == seen["120"][1],
                          seen["40"][1] != seen["120"][1]), (True, True, True))

    def test_the_stand_in_answers_as_the_real_process_does(self):
        for args in (["--help"], ["no-such-command"], ["instance", "--help"], ["ids", "--bogus"]):
            with self.subTest(args=args):
                real = subprocess.run([ARGV0, *args], capture_output=True, text=True, env=real_env(), timeout=60)
                stand_in = cli_fixture.run([ARGV0, *args], capture_output=True, text=True, env=real_env())

                self.assertEqual((stand_in.returncode, stand_in.stdout, stand_in.stderr),
                                 (real.returncode, real.stdout, real.stderr))


if __name__ == "__main__":
    unittest.main()
