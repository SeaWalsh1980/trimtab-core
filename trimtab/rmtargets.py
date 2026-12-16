"""Judge the targets of a recursive or forced `rm` for guard-bash (ADR 0093).

    python3 -I -S -B run_module.py <root> trimtab.rmtargets < <hook payload>

guard-bash runs this when its `rm` pattern fires. Exit 0 allows the command;
exit 2 refuses it, with the reason on stdout. Anything else is a fault, which
the hook refuses too.

The command is split with a quote-aware lexer. Every `rm` that removes
recursively or by force (-r, -R, --recursive, -f, --force) must name only
targets that are:

- strictly under /tmp, /var/tmp or $TMPDIR (the session scratch and the
  harness scratchpad live there), judged both as spelt and at the real path
  of the directory that holds the target; or
- inside a git repository, ignored by it, holding no tracked file, and neither
  the repository root nor its .git.

Refused, whatever the target: a variable other than $TMPDIR and $HOME, one
that is unset, or a command that names either other than to expand it; command or process substitution, backticks, `$'…'`,
braces, subshells, heredocs; an `rm` word anywhere but in command position
(`xargs rm`, `git rm`, `bash -c "rm -rf …"`, a commit message that quotes it);
an unknown rm flag; a relative target after a `cd` that cannot be followed.
A plain `rm` without -r or -f is not judged here.

Standard library only: the hook runs Python with `-I -S` (ENG-3).
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

ALLOW, REFUSE = 0, 2
KNOWN_VARS = ("TMPDIR", "HOME")
# Words that may stand before `rm` in command position without changing what it removes.
TRANSPARENT = {"then", "do", "else", "elif", "!", "time", "sudo", "command", "exec", "nohup", "doas"}
SEPARATORS = {";", "&&", "||", "|", "|&", "&"}
OPERATORS = ("&>>", "||", "&&", "|&", ";;", ">>", ">|", ">&", "<&", "<>", "<<", "&>", "|", ";", "&", ">", "<")
RM_TEXT = re.compile(r"(^|[\s;&|(`])rm(\s|$)")
FLAGS_SHORT = set("rRfidIv")
FLAGS_LONG = {"--recursive", "--force", "--dir", "--verbose", "--one-file-system", "--interactive",
              "--preserve-root", "--no-preserve-root"}
GIT_TIMEOUT = 3


class Refuse(Exception):
    """The command is refused, with a reason."""


@dataclass
class Word:
    text: str = ""
    glob: bool = False
    tilde: bool = False


@dataclass
class Simple:
    words: list[Word] = field(default_factory=list)
    sep_before: str = ""
    sep_after: str = ""


def expand_var(name: str, env: dict[str, str]) -> str:
    if name not in KNOWN_VARS:
        raise Refuse(f"the variable ${name} cannot be resolved here")
    val = env.get(name, "")
    if not val:
        raise Refuse(f"${name} is unset or empty, so the target would change")
    return val


def read_var(s: str, i: int, env: dict[str, str]) -> tuple[str, int]:
    """Expand `$NAME` or `${NAME}` at s[i] (the `$`); return its value and the next index."""
    m = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))").match(s, i)
    if not m:
        raise Refuse("a `$` expansion that cannot be resolved here")
    return expand_var(m.group(1) or m.group(2), env), m.end()


def lex(s: str, env: dict[str, str]) -> list:
    """Words and operator tokens; a line break is a `;`. Raises Refuse for anything unparsed."""
    toks: list = []
    w = Word()
    started = False
    s = s.replace("\\\n", " ")
    i, n = 0, len(s)

    def flush():
        nonlocal w, started
        if started:
            toks.append(w)
        w, started = Word(), False

    while i < n:
        c = s[i]
        if c in " \t":
            flush()
            i += 1
            continue
        if c in "\n\r":
            flush()
            toks.append(("op", ";"))
            i += 1
            continue
        if c == "#" and not started:
            while i < n and s[i] != "\n":
                i += 1
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise Refuse("an unclosed quote")
            w.text += s[i + 1:j]
            started = True
            i = j + 1
            continue
        if c == '"':
            i += 1
            while True:
                if i >= n:
                    raise Refuse("an unclosed quote")
                d = s[i]
                if d == '"':
                    i += 1
                    break
                if d == "`":
                    raise Refuse("a backtick substitution")
                if d == "$":
                    val, i = read_var(s, i, env)
                    w.text += val
                    continue
                if d == "\\" and i + 1 < n and s[i + 1] in '$`"\\':
                    w.text += s[i + 1]
                    i += 2
                    continue
                w.text += d
                i += 1
            started = True
            continue
        if c == "\\":
            if i + 1 >= n:
                raise Refuse("a trailing backslash")
            w.text += s[i + 1]
            started = True
            i += 2
            continue
        if c == "$":
            val, i = read_var(s, i, env)
            if any(ch in val for ch in " \t\n*?["):
                raise Refuse("a variable whose value would split or glob")
            w.text += val
            started = True
            continue
        if c in "`(){}":
            raise Refuse(f"an unparsed {c!r}")
        if c == "~" and not started:
            w.tilde = True
        if c in "|&;<>":
            if c in "<>" and started and w.text.isdigit():
                w, started = Word(), False
            else:
                flush()
            op = next(o for o in OPERATORS if s.startswith(o, i))
            if op in ("<<", ";;", "<>"):
                raise Refuse(f"the operator {op!r}")
            toks.append(("op", op))
            i += len(op)
            continue
        if c in "*?[":
            w.glob = True
        w.text += c
        started = True
        i += 1
    flush()
    return toks


def simples(toks: list) -> list[Simple]:
    """Simple commands; a redirect and its target are dropped."""
    out: list[Simple] = []
    cur = Simple()
    i = 0
    while i < len(toks):
        t = toks[i]
        if isinstance(t, Word):
            cur.words.append(t)
        elif t[1] in SEPARATORS:
            cur.sep_after = t[1]
            if cur.words:
                out.append(cur)
            cur = Simple(sep_before=t[1])
        else:
            i += 1  # a redirect: skip its target
        i += 1
    if cur.words:
        out.append(cur)
    return out


def base(word: str) -> str:
    return word.rsplit("/", 1)[-1]


# ---- judging targets ------------------------------------------------------

def scratch_roots(env: dict[str, str]) -> list[str]:
    roots = ["/tmp", "/var/tmp"]
    t = env.get("TMPDIR", "")
    if t.startswith("/"):
        roots.append(os.path.normpath(t))
    out = []
    for r in roots:
        out.append(r)
        out.append(os.path.realpath(r))
    return [r for r in dict.fromkeys(out) if r != "/"]


def strictly_under(path: str, roots: list[str]) -> bool:
    return any(path.startswith(r.rstrip("/") + "/") for r in roots)


def physical(path: str) -> str:
    """Where rm acts: a trailing slash follows a link, otherwise the last component is removed itself."""
    if path.endswith("/") or path.endswith("/.") or path == ".":
        return os.path.realpath(path)
    parent, name = os.path.split(os.path.normpath(path))
    return os.path.join(os.path.realpath(parent or "/"), name)


def repo_root(path: str) -> str | None:
    d = path
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


NESTED_DEPTH = 4
NESTED_MAX_DIRS = 50000


def nested_repo(path: str) -> str | None:
    """A reason if a repository (a .git entry) sits under `path`, within NESTED_DEPTH levels."""
    if not os.path.isdir(path) or os.path.islink(path):
        return None
    seen = 0
    level = [path]
    for _ in range(NESTED_DEPTH):
        nxt = []
        for d in level:
            try:
                entries = list(os.scandir(d))
            except OSError:
                return f"{d} could not be read to look for a repository inside it (fail closed)"
            for e in entries:
                if e.name == ".git":
                    return f"{path} holds a git repository at {d} (a worktree or a clone)"
                if e.is_dir(follow_symlinks=False):
                    nxt.append(e.path)
            seen += len(entries)
            if seen > NESTED_MAX_DIRS:
                return f"{path} is too large to check for a repository inside it; remove it in a terminal"
        level = nxt
    return None


def git(root: str, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/nonexistent"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-C", root, *args],
        input=stdin, capture_output=True, text=True, env=env, timeout=GIT_TIMEOUT, check=False)


def ignored_and_untracked(paths: list[str]) -> str | None:
    """None if every path is git-ignored with nothing tracked under it, else the reason."""
    by_root: dict[str, list[str]] = {}
    for p in paths:
        root = repo_root(p)
        if root is None:
            return f"{p} is not in scratch or a git repository"
        if root == p:
            return f"{p} is a repository root or its .git"
        nested = nested_repo(p)
        if nested:
            return nested
        rel = os.path.relpath(p, root)
        if rel in (".", "..") or rel.startswith("../") or rel == ".git" or rel.startswith(".git/"):
            return f"{p} is a repository root or its .git"
        by_root.setdefault(root, []).append(rel)
    for root, rels in by_root.items():
        try:
            ign = git(root, "check-ignore", "--no-index", "--stdin", "-z", stdin="\0".join(rels) + "\0")
            tracked = git(root, "ls-files", "-z", "--", *[":(literal)" + r for r in rels])
        except (OSError, subprocess.SubprocessError):
            return "git could not be run to check the target is ignored (fail closed)"
        if ign.returncode not in (0, 1) or tracked.returncode != 0:
            return "git could not tell whether the target is ignored (fail closed)"
        ignored = set(filter(None, ign.stdout.split("\0")))
        for r in rels:
            if r not in ignored:
                return f"{os.path.join(root, r)} is neither scratch nor git-ignored"
        if tracked.stdout.strip("\0"):
            first = tracked.stdout.split("\0", 1)[0]
            return f"git tracks {first} under an ignored target"
    return None


def judge_rm(args: list[Word], cwd: str | None, env: dict[str, str]) -> None:
    """Raise Refuse unless this rm invocation is harmless or every target is allowed."""
    forced = False
    targets: list[Word] = []
    opts_done = False
    for w in args:
        a = w.text
        if not opts_done and a == "--":
            opts_done = True
        elif not opts_done and a.startswith("--"):
            name = a.split("=", 1)[0]
            if name not in FLAGS_LONG:
                raise Refuse(f"an rm flag it does not know: {a}")
            forced |= name in ("--recursive", "--force")
        elif not opts_done and a.startswith("-") and a != "-":
            letters = set(a[1:])
            if not letters <= FLAGS_SHORT:
                raise Refuse(f"an rm flag it does not know: {a}")
            forced |= bool(letters & set("rRf"))
        else:
            targets.append(w)
    if not forced:
        return
    if not targets:
        return
    roots = scratch_roots(env)
    ignored_candidates: list[str] = []
    for w in targets:
        t = w.text
        if w.tilde:
            if not (t == "~" or t.startswith("~/")):
                raise Refuse("a ~user target")
            t = expand_var("HOME", env) + t[1:]
        if not t:
            raise Refuse("an empty target")
        if not t.startswith("/"):
            if cwd is None:
                raise Refuse(f"the relative target {t} after a cd that cannot be followed")
            t = os.path.join(cwd, t)
        matches = sorted(glob.glob(t)) if w.glob else []
        for p in matches or [t]:
            spelt = os.path.normpath(p)
            if strictly_under(spelt, roots) and strictly_under(physical(p), roots):
                continue
            ignored_candidates.append(physical(p))
    if ignored_candidates:
        why = ignored_and_untracked(ignored_candidates)
        if why:
            raise Refuse(why)


def reassigned(command: str) -> None:
    """Refuse when the command names $TMPDIR or $HOME other than to expand it (`TMPDIR=/`, `read HOME`).

    Those two are read from the session's environment, which a command can change before its rm runs.
    `~` is $HOME too.
    """
    for name in KNOWN_VARS:
        rest = re.sub(r"\$\{" + name + r"\}|\$" + name + r"(?![A-Za-z0-9_])", "", command)
        if re.search(r"(?<![A-Za-z0-9_])" + name + r"(?![A-Za-z0-9_])", rest):
            raise Refuse(f"the command names {name} other than to expand it, so its value here may not be the shell's")


def judge(command: str, cwd: str, env: dict[str, str]) -> None:
    reassigned(command)
    here: str | None = cwd
    for sc in simples(lex(command, env)):
        words = sc.words
        k = 0
        while k < len(words) - 1 and words[k].text in TRANSPARENT:
            k += 1
        head = words[k]
        rest = words[k + 1:]
        if base(head.text) == "rm":
            judge_rm(rest, here, env)
        for w in words[:k] + rest:
            if base(w.text) == "rm" or RM_TEXT.search(w.text):
                raise Refuse("rm outside command position (xargs, git rm, a code string or quoted text)")
        if head.text == "cd" and k == 0:
            piped = "|" in (sc.sep_before, sc.sep_after) or "|&" in (sc.sep_before, sc.sep_after)
            if len(rest) != 1 or rest[0].glob or rest[0].text.startswith("-") or piped or here is None:
                here = None
            else:
                t = rest[0].text
                if rest[0].tilde:
                    t = expand_var("HOME", env) + t[1:]
                here = os.path.normpath(os.path.join(here, t))
        if head.text in ("pushd", "popd"):
            here = None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        command = (payload.get("tool_input") or {}).get("command")
        if not isinstance(command, str):
            print("the command could not be read (fail closed)")
            return REFUSE
        cwd = payload.get("cwd")
        if not isinstance(cwd, str) or not cwd.startswith("/"):
            cwd = os.getcwd()
        judge(command, cwd, dict(os.environ))
    except Refuse as e:
        print(e)
        return REFUSE
    except Exception as e:  # noqa: BLE001 - any fault refuses
        print(f"the targets could not be judged ({type(e).__name__}; fail closed)")
        return REFUSE
    return ALLOW


if __name__ == "__main__":
    sys.exit(main())
