"""Tell guard-paths whether a Bash command only reads, and which paths it reads (ADR 0092).

    python3 -I -S -B run_module.py <root> trimtab.bashread < <hook payload>

guard-paths refuses a Bash command that names a protected path, reads included
(ADR 0002, 0039). When that strict scan refuses one, the hook asks this module
whether the command is a read it can prove. Exit 0 means it is: every simple
command is on the allowlist below with flags that cannot write or run anything,
and stdout lists what it may read, one record per line, for the hook's secrets
check (`check_path`), which still refuses `.env`, keys, `.ssh` and credentials:

    P<word>      a literal word; it may be a path
    G<pattern>   an unquoted glob, absolute, for the hook to expand and check

Exit 1 means "not proved": the hook keeps the strict scan's refusal. Anything
this lexer does not fully understand (command or process substitution,
variables, backticks, heredocs, braces, subshells, a line break, a redirect
other than to /dev/null, an unknown command or flag) is exit 1. So is any error.
The read-only path never widens what a write may do; hooks/bash-writes.sh
still reports a shell write after it ran (ADR 0066).

A quoted word is never a glob, so `grep 'C*' f` names no CLAUDE.md.

Standard library only: the hook runs Python with `-I -S` (ENG-3).
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field

READ_ONLY, NOT_PROVED = 0, 1


class Unsure(Exception):
    """The command is not proved read-only."""


@dataclass
class Word:
    text: str = ""
    glob: bool = False      # an unquoted * ? or [
    quoted: bool = False    # any part quoted or escaped
    tilde: bool = False     # an unquoted leading ~ (alone or before /)


@dataclass
class Simple:
    words: list[Word] = field(default_factory=list)
    reads: list[Word] = field(default_factory=list)  # `< file` targets
    sep_before: str = ""
    sep_after: str = ""


# ---- lexer ---------------------------------------------------------------

# Longest first. Anything else built from | & ; < > is not proved.
OPERATORS = ("&>>", "<<<", "||", "&&", "|&", ";;", ">>", ">|", ">&", "<&", "<>", "<<", "&>",
             "|", ";", "&", ">", "<")
SEPARATORS = {"|", "|&", "||", "&&", ";"}
NULL_TARGET = {">", ">>", ">|", "&>", "&>>"}


def lex(s: str) -> list:
    """Split a command into Word and operator tokens, the way bash would, or raise Unsure."""
    if any(c in s for c in "\n\r\0"):
        raise Unsure("line break")
    toks: list = []
    w = Word()
    started = False
    i, n = 0, len(s)

    def flush():
        nonlocal w, started
        if started:
            if w.glob and w.quoted:
                raise Unsure("a word mixing quoted text and a glob")
            toks.append(w)
        w, started = Word(), False

    while i < n:
        c = s[i]
        if c in " \t":
            flush()
            i += 1
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise Unsure("open quote")
            w.text += s[i + 1:j]
            w.quoted = started = True
            i = j + 1
            continue
        if c == '"':
            i += 1
            part = []
            while True:
                if i >= n:
                    raise Unsure("open quote")
                d = s[i]
                if d == '"':
                    i += 1
                    break
                if d in "$`!":
                    raise Unsure("expansion inside double quotes")
                if d == "\\" and i + 1 < n and s[i + 1] in '$`"\\':
                    part.append(s[i + 1])
                    i += 2
                    continue
                part.append(d)
                i += 1
            w.text += "".join(part)
            w.quoted = started = True
            continue
        if c == "\\":
            if i + 1 >= n:
                raise Unsure("trailing backslash")
            w.text += s[i + 1]
            w.quoted = started = True
            i += 2
            continue
        if c in "$`(){}":
            raise Unsure(f"unparsed {c!r}")
        if c == "#" and not started:
            raise Unsure("comment")
        if c == "~":
            if not started and (i + 1 == n or s[i + 1] in "/ \t|&;<>"):
                w.tilde = started = True
                w.text += "~"
                i += 1
                continue
            if not started or (w.text and w.text[-1] in "=:" and not w.quoted):
                raise Unsure("a tilde bash may expand")
        if c in "|&;<>":
            fd = ""
            if c in "<>" and started and not w.quoted and w.text.isdigit():
                fd, w, started = w.text, Word(), False
            else:
                flush()
            op = next(o for o in OPERATORS if s.startswith(o, i))
            if fd and op not in (">", ">>", ">&", "<", "<&", ">|"):
                raise Unsure("fd before an unusual redirect")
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


def parse(toks: list) -> list[Simple]:
    """Group tokens into simple commands; only /dev/null, fd-dup and `<` redirects are allowed."""
    cmds: list[Simple] = []
    cur = Simple()
    i = 0
    while i < len(toks):
        t = toks[i]
        if isinstance(t, Word):
            cur.words.append(t)
            i += 1
            continue
        op = t[1]
        if op in SEPARATORS:
            if not cur.words:
                raise Unsure("empty command")
            cur.sep_after = op
            cmds.append(cur)
            cur = Simple(sep_before=op)
            i += 1
            continue
        if i + 1 >= len(toks) or not isinstance(toks[i + 1], Word):
            raise Unsure("redirect with no target")
        target = toks[i + 1]
        if op in NULL_TARGET:
            if target.glob or target.tilde or target.text != "/dev/null":
                raise Unsure("a redirect that writes a file")
        elif op in (">&", "<&"):
            if not (target.text.isdigit() or target.text == "-") or target.glob:
                raise Unsure("a redirect that writes a file")
        elif op == "<":
            cur.reads.append(target)
        elif op == "<<<":
            pass  # a here-string: the word is data, not a path
        else:
            raise Unsure(f"operator {op!r}")
        i += 2
    if not cur.words:
        if cmds or cur.reads:
            raise Unsure("trailing operator or bare redirect")
        raise Unsure("empty command")
    cmds.append(cur)
    return cmds


# ---- per-command rules ----------------------------------------------------
# Each rule gets the argument texts and raises Unsure if a flag could write,
# run a program or change state. A command missing from RULES is not proved.

def no_rule(_args: list[str]) -> None:
    return None


def short_letters(arg: str, takes_value: str) -> tuple[str, bool]:
    """The flag letters of a short cluster like `-nE` up to a letter that takes a value.

    Returns the letters and whether the last one takes the next word as its value.
    """
    letters = ""
    for k, ch in enumerate(arg[1:], start=1):
        letters += ch
        if ch in takes_value:
            return letters, k == len(arg) - 1
    return letters, False


def refuse_long(args: list[str], names: tuple[str, ...]) -> None:
    """Refuse a long flag that names one of `names`, in any spelling getopt_long accepts.

    getopt_long and git's parse_options take any unambiguous prefix (`sort --out=f`), so a
    flag refuses when it is a prefix of a forbidden name, or the name is a prefix of it (a
    name ending in `*` covers a family such as `--pre*`).
    """
    for a in args:
        if a == "--":
            return
        flag = a.split("=", 1)[0]
        if not flag.startswith("--") or len(flag) < 3:
            continue
        for n in names:
            full = n.rstrip("*")
            if full.startswith(flag) or flag.startswith(full):
                raise Unsure(f"flag {a}")


def rule_rg(args: list[str]) -> None:
    refuse_long(args, ("--pre*", "--hostname-bin*"))


def rule_find(args: list[str]) -> None:
    for a in args:
        if a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")):
            raise Unsure(f"find {a}")


def rule_sort(args: list[str]) -> None:
    refuse_long(args, ("--output", "--compress-program"))
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--":
            return
        if a.startswith("-") and not a.startswith("--") and len(a) > 1:
            letters, skip = short_letters(a, "kotST")
            if "o" in letters:
                raise Unsure("sort -o")


def rule_file(args: list[str]) -> None:
    refuse_long(args, ("--compile",))
    for a in args:
        if a.startswith("-") and not a.startswith("--") and "C" in a:
            raise Unsure("file -C")


def rule_tree(args: list[str]) -> None:
    refuse_long(args, ("--output",))
    for a in args:
        if a.startswith("-") and not a.startswith("--") and ("o" in a or "R" in a):
            raise Unsure("tree -o / -R")


def rule_uniq(args: list[str]) -> None:
    if "--" in args:  # after `--` every word is an operand, `-x` included
        k = args.index("--")
        operands = [a for a in args[:k] if not a.startswith("-") or a == "-"] + args[k + 1:]
    else:
        operands = [a for a in args if not a.startswith("-") or a == "-"]
    if len(operands) > 1:
        raise Unsure("uniq writes its second operand")


SED_SHORT_OK = set("nErsuz")


def rule_sed(args: list[str]) -> None:
    scripts: list[str] = []
    operands: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            operands += args[i + 1:]
            break
        if a.startswith("--"):
            name, _, val = a.partition("=")
            if name == "--expression":
                if not val and "=" not in a:
                    if i + 1 >= len(args):
                        raise Unsure("sed -e without a script")
                    val = args[i + 1]
                    i += 1
                scripts.append(val)
            elif name in ("--quiet", "--silent", "--regexp-extended", "--separate", "--unbuffered",
                          "--null-data", "--posix", "--debug", "--sandbox"):
                pass
            elif name == "--line-length":
                if "=" not in a:
                    i += 1
            else:
                raise Unsure(f"sed {name}")
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], start=1):
                if ch in SED_SHORT_OK:
                    continue
                if ch in "el":
                    rest = a[k + 1:]
                    if not rest:
                        if i + 1 >= len(args):
                            raise Unsure("sed flag without a value")
                        rest = args[i + 1]
                        i += 1
                    if ch == "e":
                        scripts.append(rest)
                    break
                raise Unsure(f"sed -{ch}")  # -i, -f and anything unknown
        else:
            operands.append(a)
        i += 1
    if not scripts:
        if not operands:
            raise Unsure("sed without a script")
        scripts.append(operands.pop(0))
    for sc in scripts:
        sed_script_ok(sc)


SED_SIMPLE = set("pdDnNgGhHxlqQzP=F")
SED_S_FLAGS = set("gpiImM0123456789")


def sed_script_ok(sc: str) -> None:
    """Raise Unsure unless the script only prints, deletes or substitutes (no w/W/e/r/R)."""
    i, n = 0, len(sc)

    def delimited(i: int) -> int:
        """Skip one delimited part starting at the delimiter; return the index of its closing one."""
        if i >= n or sc[i] in "\\\n":
            raise Unsure("sed: bad delimiter")
        d = sc[i]
        i += 1
        while i < n and sc[i] != d:
            i += 2 if sc[i] == "\\" else 1
        if i >= n:
            raise Unsure("sed: unterminated")
        return i

    def address(i: int) -> int:
        if i < n and sc[i].isdigit():
            while i < n and (sc[i].isdigit() or sc[i] == "~"):
                i += 1
        elif i < n and sc[i] == "$":
            i += 1
        elif i < n and sc[i] in "/\\":
            if sc[i] == "\\":
                i += 1
            i = delimited(i) + 1
            while i < n and sc[i] in "IM":
                i += 1
        elif i < n and sc[i] in "+~":
            i += 1
            while i < n and sc[i].isdigit():
                i += 1
        return i

    while i < n:
        while i < n and sc[i] in " \t;":
            i += 1
        if i >= n:
            return
        i = address(i)
        if i < n and sc[i] == ",":
            i = address(i + 1)
        while i < n and sc[i] in " \t":
            i += 1
        if i < n and sc[i] == "!":
            i += 1
            while i < n and sc[i] in " \t":
                i += 1
        if i >= n:
            raise Unsure("sed: address with no command")
        c = sc[i]
        i += 1
        if c in "{}":
            continue
        if c in SED_SIMPLE:
            while i < n and sc[i].isdigit():
                i += 1
            continue
        if c in "sy":
            i = delimited(i)
            i = delimited(i)
            i += 1
            if c == "s":
                while i < n and sc[i] in SED_S_FLAGS:
                    i += 1
            while i < n and sc[i] in " \t":
                i += 1
            if i < n and sc[i] not in ";}":
                raise Unsure(f"sed: flag {sc[i]!r}")  # w, e and anything else
            continue
        if c in "btT:":
            # GNU sed ends a label at a blank or `;`; what follows is a command (`:a w f`).
            # `}` ends it here too: reading more as commands only refuses more.
            while i < n and sc[i] in " \t":
                i += 1
            while i < n and sc[i] not in " \t;}":
                i += 1
            continue
        if c in "aic":
            return  # the rest of the script is text to print
        raise Unsure(f"sed command {c!r}")  # w W e r R v and anything unknown


GIT_GLOBAL_FLAGS = {"--no-pager", "-P", "--no-optional-locks", "--no-replace-objects"}
GIT_READ = {"status", "log", "show", "diff", "blame", "annotate", "rev-parse", "ls-files", "ls-tree",
            "cat-file", "shortlog", "describe", "rev-list", "grep", "merge-base", "show-ref",
            "for-each-ref", "name-rev", "show-branch", "whatchanged", "count-objects",
            "check-ignore", "check-attr", "diff-tree", "diff-files", "diff-index", "cherry",
            "range-diff", "version"}  # not help: it opens a pager or a browser


GIT_FORBIDDEN_LONG = ("--output", "--output-directory", "--ext-diff", "--open-files-in-pager")


def git_flags_ok(args: list[str]) -> None:
    refuse_long(args, GIT_FORBIDDEN_LONG)
    for a in args:
        if a == "--":
            return
        # -O is grep's --open-files-in-pager (it runs a program); short flags cluster (`-iO`).
        if a.startswith("-") and not a.startswith("--") and "O" in a:
            raise Unsure(f"git {a}")


def positionals(args: list[str]) -> list[str]:
    return [a for a in args if not a.startswith("-")]


# `git branch` and `git tag` list only with these flags; a name anywhere else creates a ref.
LIST_FLAGS = {"-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--list", "-l",
              "--show-current", "--no-color", "--color", "--column", "--no-column", "-i",
              "--ignore-case", "--merged", "--no-merged", "--contains", "--no-contains", "--points-at",
              "--sort", "--format", "-n"}
LIST_VALUED = {"--merged", "--no-merged", "--contains", "--no-contains", "--points-at", "--sort",
               "--format"}


def listing(sub: str, args: list[str]) -> None:
    patterns_ok = "--list" in args or "-l" in args
    i = 0
    while i < len(args):
        a = args[i]
        name = a.split("=", 1)[0]
        if a.startswith("-"):
            if name not in LIST_FLAGS or (sub == "branch" and name == "-n"):
                raise Unsure(f"git {sub} {a}")
            if name in LIST_VALUED and "=" not in a and i + 1 < len(args) and not args[i + 1].startswith("-"):
                i += 1  # its value, e.g. `--contains HEAD`
        elif not patterns_ok:
            raise Unsure(f"git {sub} with a name")
        i += 1


def rule_git(args: list[str]) -> None:
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-C":
            i += 2
            continue
        if a in GIT_GLOBAL_FLAGS:
            i += 1
            continue
        if a.startswith("-"):
            raise Unsure(f"git global {a}")  # -c, --git-dir, --exec-path and the rest
        break
    if i >= len(args):
        raise Unsure("git with no subcommand")
    sub, rest = args[i], args[i + 1:]
    git_flags_ok(rest)
    if sub in GIT_READ:
        return
    pos = positionals(rest)
    if sub in ("branch", "tag"):
        listing(sub, rest)
        return
    if sub == "remote" and (not rest or set(rest) <= {"-v", "--verbose"} or rest[0] in ("get-url", "show")):
        return
    if sub == "stash" and rest[:1] in (["list"], ["show"]):
        return
    if sub == "worktree" and rest[:1] == ["list"]:
        return
    if sub == "reflog" and (not pos or pos[0] in ("show", "exists")) and not (rest and rest[0] in ("expire", "delete")):
        return
    if sub == "config":
        if rest[:1] in (["get"], ["list"]):
            return
        if any(a in ("--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l") for a in rest) \
                and not any(a in ("--add", "--replace-all", "--rename-section", "--remove-section",
                                  "-e", "--edit") or a.startswith("--unset") for a in rest):
            return
    raise Unsure(f"git {sub}")


GH_NOUN_VERBS = {
    "pr": {"view", "list", "diff", "checks", "status"},
    "issue": {"view", "list", "status"},
    "run": {"view", "list"},
    "repo": {"view", "list"},
    "release": {"view", "list"},
    "workflow": {"view", "list"},
    "label": {"list"},
    "cache": {"list"},
    "ruleset": {"view", "list", "check"},
    "search": {"repos", "issues", "prs", "commits", "code"},
}
GH_BODY = ("-f", "-F", "--field", "--raw-field", "--input")


def rule_gh(args: list[str]) -> None:
    # pflag clusters short flags, so `-cw` is `-c -w`.
    if any(a.split("=", 1)[0] == "--web" or (a.startswith("-") and not a.startswith("--") and "w" in a) for a in args):
        raise Unsure("gh --web")
    pos = positionals(args)
    if not pos:
        raise Unsure("gh with no command")
    if pos[0] == "status" and pos[0] == args[0]:
        return
    if pos[0] == "api":
        rule_gh_api(args[args.index("api") + 1:])
        return
    verbs = GH_NOUN_VERBS.get(pos[0])
    if verbs and len(pos) > 1 and pos[1] in verbs and args[:2] == pos[:2]:
        return
    raise Unsure("gh command not known to read")


def rule_gh_api(args: list[str]) -> None:
    i = 0
    while i < len(args):
        a = args[i]
        name, eq, val = a.partition("=")
        # pflag clusters short flags (`-iXDELETE`, `-ifk=v`): only the stuck value forms
        # of -X, -H, -f and -F below are understood; any other short word longer than a flag is not.
        if a.startswith("-") and not a.startswith("--") and len(a) > 2 and a[1] not in "XHfF":
            raise Unsure(f"gh api short flag cluster {a}")
        if a.startswith(GH_BODY) and (a in GH_BODY or name in GH_BODY or a[:2] in ("-f", "-F")):
            raise Unsure("gh api with a body (POST)")
        if name in ("-X", "--method") or a.startswith("-X"):
            if eq:
                method = val
            elif a.startswith("-X") and len(a) > 2:
                method = a[2:]
            else:
                if i + 1 >= len(args):
                    raise Unsure("gh api -X without a method")
                method = args[i + 1]
                i += 1
            if method.upper() != "GET":
                raise Unsure(f"gh api {method}")
        elif name in ("-H", "--header") or a.startswith("-H"):
            header = val if eq else (a[2:] if len(a) > 2 else (args[i + 1] if i + 1 < len(args) else ""))
            if not eq and len(a) <= 2:
                i += 1
            if "method" in header.lower():
                raise Unsure("gh api method override header")
        elif a == "graphql":
            raise Unsure("gh api graphql")
        i += 1


RULES = {
    # Pure readers: no flag of theirs writes a file or runs a program.
    **{c: no_rule for c in (
        "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "pwd", "echo", "printf",
        "basename", "dirname", "realpath", "readlink", "stat", "du", "nl", "cut", "comm", "cmp",
        "diff", "md5sum", "sha1sum", "sha256sum", "sha512sum", "b2sum", "cksum", "od", "strings",
        "column", "tr", "jq", "true", "false", "whoami", "uname", "which")},
    "rg": rule_rg,
    "sed": rule_sed,
    "find": rule_find,
    "sort": rule_sort,
    "file": rule_file,
    "tree": rule_tree,
    "uniq": rule_uniq,
    "git": rule_git,
    "gh": rule_gh,
}


# ---- classify -------------------------------------------------------------

def reads_trees(cmd: str, args: list[str]) -> bool:
    """Whether the command reads the content of files inside a directory operand.

    check_path judges the words a command names, so `grep -r x ~/.claude` names no secret yet
    prints `~/.claude/.credentials.json`. rg always recurses; diff compares same-named files in
    two directories even without -r; git grep reads a tree (`--no-index`, `--untracked`).
    grep recurses by -r, -R or -d (any cluster holding one) or a long flag of that family.
    """
    if cmd in ("rg", "diff"):
        return True
    if cmd == "git":
        return "grep" in args
    if cmd in ("grep", "egrep", "fgrep"):
        for a in args:
            if a == "--":
                break
            if a.startswith("--"):
                flag = a.split("=", 1)[0]
                if any(n.startswith(flag) for n in ("--recursive", "--dereference-recursive", "--directories")) \
                        and len(flag) > 2:
                    return True
            elif a.startswith("-") and any(ch in a for ch in "rRd"):
                return True
    return False


def tree_reaches(target: str, protected: str) -> bool:
    """Whether a recursive read of `target` may reach `protected`: it is it, or holds it."""
    t = os.path.realpath(target)
    return t == protected or protected.startswith(t.rstrip("/") + "/")

def candidates(w: Word, home: str) -> list[str]:
    """Strings in a literal word that may name a path: the word, a flag's value, and after a `:`."""
    t = w.text
    if w.tilde:
        t = home + t[1:]
    out = [t]
    if t.startswith("-"):
        if "=" in t:
            out.append(t.split("=", 1)[1])
        if not t.startswith("--"):
            out += [t[k:] for k in range(2, len(t))]
    if ":" in t:
        out.append(t.split(":", 1)[1])
    return [c for c in out if c]


def classify(command: str, cwd: str, home: str) -> list[str]:
    """The records to print for a read-only command, or raise Unsure."""
    cmds = parse(lex(command))
    if any(c in cwd for c in "*?[\n"):
        raise Unsure("working directory with glob characters")
    prefix = cwd
    records: list[str] = []
    # A cd moves the base only for what runs after it succeeded. Refuse any `||`, which can
    # skip a cd, and a `;` anywhere after one: `cd nope && true; cat *` globs the old cwd.
    cd_at = [k for k, sc in enumerate(cmds) if sc.words[0].text == "cd"]
    if cd_at and any(sc.sep_after == "||" for sc in cmds):
        raise Unsure("cd in a list with ||")
    if cd_at and any(sc.sep_after == ";" for sc in cmds[cd_at[0]:]):
        raise Unsure("a ; after a cd")
    for sc in cmds:
        head, args = sc.words[0], sc.words[1:]
        if head.quoted or head.glob or head.tilde or "/" in head.text or "=" in head.text:
            raise Unsure("command word is not a plain name")
        if head.text == "cd":
            if sc.sep_before in ("|", "|&") or sc.sep_after in ("|", "|&"):
                raise Unsure("cd in a pipeline")
            if sc.sep_after not in ("&&", ""):
                raise Unsure("cd not followed by &&")  # `;` is refused above, a pipe below
            if len(args) != 1 or args[0].glob or args[0].text in ("-", "") or args[0].text.startswith("-"):
                raise Unsure("cd without one plain directory")
            target = candidates(args[0], home)[0]
            records.append("P" + target)
            prefix = os.path.normpath(os.path.join(prefix, target))
            if any(c in prefix for c in "*?["):
                raise Unsure("cd into a directory with glob characters")
            continue
        rule = RULES.get(head.text)
        if rule is None:
            raise Unsure(f"command {head.text!r}")
        rule([w.text for w in args])
        if home and reads_trees(head.text, [w.text for w in args]):
            # A recursive read of the control plane, or of a directory holding it, would print
            # .credentials.json, which check_path never sees: not proved. The base counts too,
            # since `rg x` and `grep -r x` with no operand read the working directory.
            control = os.path.realpath(os.path.join(home, ".claude"))
            if any(w.glob for w in args):
                raise Unsure("a glob given to a recursive reader")
            trees = [prefix] + [os.path.join(prefix, candidates(w, home)[0]) for w in args
                                if not w.text.startswith("-")]
            if any(tree_reaches(t, control) for t in trees):
                raise Unsure("a recursive read that reaches ~/.claude")
        for w in args + sc.reads:
            if w.glob:
                t = home + w.text[1:] if w.tilde else w.text
                records.append("G" + os.path.join(prefix, t))
                continue
            for c in candidates(w, home):
                records.append("P" + c)
                if not c.startswith(("/", "-")):
                    records.append("P" + os.path.normpath(os.path.join(prefix, c)))
    return records


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
        if not isinstance(command, str) or not command.strip():
            return NOT_PROVED
        records = classify(command, os.getcwd(), os.environ.get("HOME", ""))
    except Exception:  # noqa: BLE001 - anything unexpected is "not proved", which keeps the refusal
        return NOT_PROVED
    sys.stdout.write("".join(r + "\n" for r in records))
    return READ_ONLY


if __name__ == "__main__":
    sys.exit(main())
