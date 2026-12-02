"""Run `bin/trimtab` inside the test process instead of starting it (ADR 0087).

    done = cli_fixture.run([str(TRIMTAB), "instance", "--root"], capture_output=True, text=True, env=env)

A drop-in for `subprocess.run` on a `bin/trimtab` argv. It calls
`trimtab.cli.main(argv[1:])` here, with the call's environment, working
directory, stdin and sys.argv swapped in and restored afterwards, and answers
with a `subprocess.CompletedProcess` as a real process would:

- the exit code is what main returns, or what its SystemExit carries (a message
  goes to stderr and exits 1, as the interpreter does);
- an uncaught exception exits 1 with its traceback on stderr;
- stdout is captured as bytes, so writes to sys.stdout.buffer land in order
  with text; stderr uses backslashreplace, as the interpreter's does;
- text=True or an encoding returns str, otherwise bytes; check=True raises
  CalledProcessError.

Starting `bin/trimtab` costs about 130 ms of python3 start-up and package
import per call; this costs the command's own work only. What it does not run
is the wrapper itself (`python3 -I -B hooks/run_module.py`): test_cli_fixture.py
runs that for every command as a real process.

It refuses, rather than imitate badly: an argv that is not `bin/trimtab`, a
`bin/trimtab` from another checkout (the imported package would not be the code
that path runs), and a stdout or stderr that is a file (a test of real stream
behaviour, such as a full device, needs a real process: use subprocess.run).
Standard library only.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import traceback
from pathlib import Path
from unittest import mock

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
CAPTURE = (None, subprocess.PIPE)


def _check_argv(argv) -> list[str]:
    argv = [str(a) for a in argv]
    exe = Path(argv[0]) if argv else Path()
    if exe.name != "trimtab" or exe.parent.name != "bin":
        raise ValueError(f"cli_fixture.run runs bin/trimtab only, not {argv[:1]}")
    if exe.resolve().parents[1] != PACKAGE_ROOT:
        raise ValueError(f"{exe} is not this checkout's bin/trimtab ({PACKAGE_ROOT}); start it with subprocess.run")
    return argv


def _exit_code(exc: SystemExit, err) -> int:
    if exc.code is None:
        return 0
    if isinstance(exc.code, int):
        return exc.code
    print(exc.code, file=err)
    return 1


def run(argv, *, capture_output=False, stdout=None, stderr=None, text=None, encoding=None, input=None,
        env=None, cwd=None, check=False, main=None) -> subprocess.CompletedProcess:
    """Run a `bin/trimtab` argv in this process; answer as subprocess.run would. `main` is for tests."""
    argv = _check_argv(argv)
    if stdout not in CAPTURE or stderr not in CAPTURE:
        raise ValueError("cli_fixture.run captures to a pipe or not at all; a file needs a real process")
    if main is None:
        from trimtab import cli
        main = cli.main
    as_text = bool(text or encoding)
    codec = encoding or "utf-8"
    take_out = capture_output or stdout is subprocess.PIPE
    take_err = capture_output or stderr is subprocess.PIPE
    out_b, err_b = io.BytesIO(), io.BytesIO()
    out = io.TextIOWrapper(out_b, encoding="utf-8", write_through=True) if take_out else sys.stdout
    err = io.TextIOWrapper(err_b, encoding="utf-8", errors="backslashreplace", write_through=True) \
        if take_err else sys.stderr
    data = input.encode(codec) if isinstance(input, str) else input
    stdin = io.TextIOWrapper(io.BytesIO(data), encoding="utf-8") if data is not None else sys.stdin
    saved = (sys.stdin, sys.stdout, sys.stderr, list(sys.argv), os.getcwd())
    try:
        with mock.patch.dict(os.environ, env if env is not None else dict(os.environ), clear=True):
            sys.stdin, sys.stdout, sys.stderr = stdin, out, err
            sys.argv = [str(PACKAGE_ROOT / "trimtab" / "__main__.py"), *argv[1:]]
            if cwd is not None:
                os.chdir(cwd)
            try:
                code = main(argv[1:])
                code = 0 if code is None else code
            except SystemExit as exc:
                code = _exit_code(exc, err)
            except Exception:  # noqa: BLE001 — a real process prints it and exits 1; so does this
                traceback.print_exc(file=err)
                code = 1
    finally:
        sys.stdin, sys.stdout, sys.stderr, sys.argv = saved[:4]
        os.chdir(saved[4])

    def answer(buf, taken):
        if not taken:
            return None
        raw = buf.getvalue()
        return raw.decode(codec, "replace") if as_text else raw

    done = subprocess.CompletedProcess(argv, code, answer(out_b, take_out), answer(err_b, take_err))
    if check:
        done.check_returncode()
    return done
