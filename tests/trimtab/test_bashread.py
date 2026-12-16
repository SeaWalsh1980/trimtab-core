"""The read-only Bash classifier guard-paths consults (ADR 0092)."""

import io
import json
import unittest
from unittest import mock

from trimtab import bashread
from trimtab.bashread import Unsure, classify

CWD, HOME = "/w", "/h"


def records(cmd: str) -> list[str]:
    return classify(cmd, CWD, HOME)


class ProvedReads(unittest.TestCase):
    """Commands that only read: proved, with every word that may be a path listed."""

    def test_reads_pass(self):
        for cmd in (
            "ls -la .claude",
            "cat CLAUDE.md",
            "head -n 5 a b | tail -1",
            "wc -c *",
            "grep -rn 'C*' .",
            "grep -c REQUIRE *.md",
            "rg -n foo .claude 2>/dev/null",
            "grep -r tok ~/.claude/rules", "diff a b", "git grep -n x .github",
            "sed -n 1,5p f",
            "sed -E 's/a/b/g; /x/d' f",
            "sed -n '/start/,/end/p' f",
            "sed -e 's|a|b|' -e 'y/ab/cd/' f",
            "sed 's/a/b/2' f",
            "sed '$a end' f",
            "find .github -name '*.yml' -type f",
            "sort -k1,1 -t: f",
            "sort --reverse --numeric-sort f", "file --mime-type f", "file --compress f",
            "git log --oneline -n 3", "git diff --stat --exit-code", "git grep -i p",
            "sort -rn f | uniq -c",
            "git status --short",
            "git log --oneline -- CLAUDE.md",
            "git show HEAD~1:CLAUDE.md",
            "git -C /x --no-pager diff --stat",
            "git branch -a",
            "git branch --list 'feat/*'",
            "git branch --contains HEAD",
            "git tag -l 'v*'",
            "git remote -v",
            "git stash list",
            "git worktree list",
            "git config --get user.name",
            "git config list",
            "gh api repos/o/r/contents/x --jq .name",
            "gh api -X GET repos/o/r",
            "gh api --method=get repos/o/r",
            "gh pr view 3 --json body",
            "gh run list -L 5",
            "gh search prs foo",
            "cd .github && ls",
            "echo hi >&2",
            "cat a 2>&1 | head",
            "grep x f > /dev/null",
            "cat < f",
            "grep x <<< 'abc'",
        ):
            with self.subTest(cmd=cmd):
                records(cmd)

    def test_quoted_word_is_never_a_glob(self):
        self.assertNotIn("G", {r[0] for r in records("grep 'C*' f")})
        self.assertIn("PC*", records("grep 'C*' f"))
        self.assertIn("PC*", records('grep "C*" f'))
        self.assertIn("PC*", records(r"grep C\* f"))

    def test_unquoted_glob_is_listed_absolute(self):
        self.assertIn("G/w/*.md", records("grep x *.md"))
        self.assertIn("G/h/*.pem", records("cat ~/*.pem"))

    def test_relative_words_are_also_listed_absolute(self):
        out = records("cat a/b")
        self.assertIn("Pa/b", out)
        self.assertIn("P/w/a/b", out)

    def test_cd_moves_the_base(self):
        self.assertIn("P/h/.ssh/config", records("cd ~/.ssh && cat config"))
        self.assertIn("G/w/x/*", records("cd x && cat *"))

    def test_tilde_expands(self):
        self.assertIn("P/h/.claude/.credentials.json", records("cat ~/.claude/.credentials.json"))

    def test_hidden_path_shapes_are_listed(self):
        self.assertIn("P.env", records("grep -f.env x"))
        self.assertIn("P.env", records("grep --file=.env x"))
        self.assertIn("P.env", records("git show HEAD:.env"))
        self.assertIn("P.env", records("cat < .env"))


class NotProved(unittest.TestCase):
    """Anything that writes, runs a program, or is not understood is not proved."""

    def test_not_proved(self):
        for cmd in (
            # writes and program runs by flag
            "sed -i s/a/b/ f", "sed -ni p f", "sed --in-place s/a/b/ f", "sed -f s.sed f",
            "sed 's/a/b/w out' f", "sed 's/a/b/e' f", "sed 's/a/b/gw out' f", "sed '1e ls' f",
            "sed '1w out' f", "sed 'W out' f", "sed 'r x' f", "sed 'R x' f", "sed '#n' f", "sed",
            "find . -delete", "find . -exec rm x ';'", "find . -execdir x ';'", "find . -ok x ';'",
            "find . -fprint x", "find . -fprintf x y", "find . -fls x",
            "sort -o x y", "sort -uo x y", "sort --output=x y", "sort --compress-program=sh y",
            "rg --pre sh x", "rg --pre=sh x", "rg --hostname-bin=sh x",
            "tree -o x", "tree -R", "file -C", "uniq a b",
            "git -c core.pager=sh log", "git --git-dir=x log", "git diff --output=x",
            "git diff --output x", "git diff --ext-diff", "git grep -O x", "git grep --open-files-in-pager x",
            "git branch new", "git branch -D x", "git branch -m a b", "git tag v1", "git tag -d v1",
            "git config user.name x", "git config --unset --get x", "git stash", "git stash pop",
            "git worktree add x", "git reflog expire", "git checkout x", "git commit -m x",
            "git push", "git", "git remote add x y",
            # getopt_long and git's parse_options take an unambiguous prefix of a long flag
            "sort --out=x y", "sort --outp x y", "sort --comp=sh y", "sort --compress=sh y",
            "file --comp x", "file --compile x", "tree --out x", "tree --o=x",
            "git diff --out=x", "git diff --outp x", "git diff --ext", "git log --ext-d",
            "git grep --open-files=sh p", "git grep --open=sh p", "git grep -iO p",
            "git format-patch --output-dir=x", "git help log", "git help -w log",
            "gh api -f a=b x", "gh api -Fa=b x", "gh api --field a=b x", "gh api --raw-field a=b x",
            "gh api --input f x", "gh api -X POST x", "gh api -XDELETE x", "gh api --method=PATCH x",
            "gh api -H 'X-HTTP-Method-Override: PUT' x", "gh api graphql", "gh pr merge 1",
            "gh pr view 1 --web", "gh auth status", "gh pr create", "gh repo delete x",
            # shell forms the lexer does not prove
            "cat $(echo x)", "cat `x`", "cat <(x)", "cat $X", 'cat "$X"', "cat ${X}", "cat $'x'",
            "cat x > y", "cat x >> y", "cat x >| y", "cat x &> y", "cat x >&y", "cat x 2> y",
            "cat x <<EOF", "cat x <> y", "cat x &", "cat x;", "; cat x", "cat x ;; y",
            "cat x\nrm y", "cat x\rrm y", "(cat x)", "{ cat x; }", "cat {a,b}", "cat ~root/x",
            "cat x=~/y", "X=1 cat x", "./cat x", "/bin/cat x", "\\cat x", "'cat' x", "*at x",
            "cat 'unclosed", "cat x # comment", "cat x | sh", "ls | xargs rm", "eval ls",
            "source x", ". x", "bash -c ls", "env ls", "command ls", "timeout 1 ls",
            "cat x | cd y", "cd", "cd -", "cd a b", "cd *", "cat 'a'*", "rm -rf x", "cp a b",
            "mv a b", "tee x", "touch x", "mkdir x", "awk '{print}' x", "python3 -c x", "date",
            # review of PR 221: label ends at a blank; clustered short flags; uniq after --; cd
            "sed -n ':a w out' f", "sed -n ':a e ls' f", "sed -n 'p;:a s/x/y/w out' f",
            "sed -n 'bx w out;:x' f", "sed -n ':a}w out' f",
            "gh api -iXDELETE x", "gh api -ifk=v x", "gh api -iH 'X-HTTP-Method-Override: PUT' x",
            "gh pr view -cw 1", "uniq -- -x out", "cd nope; cat *", "cd x || cat *",
            "true || cd x && cat *", "cd nope && true; cat *", "cd a && cd b; cat *",
            "gh pr view --web=true 1", "gh pr view --web=1 1",
            # a recursive read of ~/.claude prints .credentials.json, which no word names
            "grep -r tok ~/.claude", "grep -Rn tok ~/.claude", "grep --recursive tok ~/.claude",
            "grep --rec tok ~/.claude", "grep -d recurse tok ~/.claude", "grep -r tok ~",
            "grep -r tok /", "rg -uu tok ~/.claude", "rg tok ~/.c*", "diff -r ~/.claude x",
            "diff ~/.claude x", "git grep --no-index tok ~/.claude", "cd ~/.claude && rg tok",
            "cd ~ && grep -r tok .claude",
        ):
            with self.subTest(cmd=cmd):
                with self.assertRaises(Unsure):
                    records(cmd)

    def test_glob_cwd_is_not_proved(self):
        with self.assertRaises(Unsure):
            classify("cat *", "/w/[x]", HOME)


class Main(unittest.TestCase):
    """The module's exit codes, read from a hook payload on stdin."""

    def run_main(self, payload) -> tuple[int, str]:
        stdin = io.StringIO(payload if isinstance(payload, str) else json.dumps(payload))
        out = io.StringIO()
        with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", out), \
                mock.patch("os.getcwd", return_value=CWD), mock.patch.dict("os.environ", {"HOME": HOME}):
            rc = bashread.main()
        return rc, out.getvalue()

    def test_read_exits_zero_with_records(self):
        rc, out = self.run_main({"tool_input": {"command": "cat a"}})
        self.assertEqual(rc, bashread.READ_ONLY)
        self.assertEqual(out.splitlines(), ["Pa", "P/w/a"])

    def test_raw_command_line_breaks_are_seen(self):
        rc, out = self.run_main({"tool_input": {"command": "cat a\nrm b"}})
        self.assertEqual((rc, out), (bashread.NOT_PROVED, ""))

    def test_faults_are_not_proved(self):
        for payload in ("not json", {}, {"tool_input": {}}, {"tool_input": {"command": 3}},
                        {"tool_input": {"command": "  "}}, {"tool_input": {"command": "rm x"}}):
            with self.subTest(payload=payload):
                rc, out = self.run_main(payload)
                self.assertEqual((rc, out), (bashread.NOT_PROVED, ""))


if __name__ == "__main__":
    unittest.main()
