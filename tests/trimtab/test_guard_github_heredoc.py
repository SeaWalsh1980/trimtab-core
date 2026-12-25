"""guard-github reads the body of a quoted here-document as text (ADR 0037, amendment 2026-12-25).

A refused command the body names is still refused; a line that only looks like a command word the shell builds is
not. GitHub and git are injected (TST-2).
"""

import unittest

import plan_fixture

from test_guard_github_plan import ON_MAIN, NoFacts
from test_guard_github_plan_bypasses import Cases

BUILT = "a command word the shell builds"
# Python whose lines the shell pass reads as a command word followed by words, each with a glob in it.
PYTHON = "import json\n\nold = 'x'\nassert total([1, 2], [3])\nfor k, v in {'git push': [1], 'b': [2]}.items():\n    print(k)\n"


def setUpModule():
    plan_fixture.set_up()


def tearDownModule():
    plan_fixture.tear_down()


class TextInAQuotedHeredoc(Cases):
    def passes(self, *commands):
        for cmd in commands:
            with self.subTest(cmd):
                self.allowed(cmd, git=ON_MAIN, facts=NoFacts())

    def test_python_written_to_a_file_passes(self):
        self.passes(f"cat > t.py <<'EOF'\n{PYTHON}EOF\ngit commit -qm 'add t'\n")

    def test_python_run_from_a_heredoc_passes(self):
        self.passes(f"python3 -I - <<'EOF'\n{PYTHON}EOF\ngit status\n")

    def test_every_quoted_delimiter_form_passes(self):
        self.passes(*(f"cat > t.py {op}\n{PYTHON}{end}\ngit status\n" for op, end in (
            ('<<"EOF"', "EOF"), ("<<\\EOF", "EOF"), ("<< 'EOF'", "EOF"), ("<<'E'OF", "EOF"), ("<<-'EOF'", "\tEOF"))))

    def test_two_heredocs_in_one_command_pass(self):
        self.passes(f"cat > a <<'A'\n{PYTHON}A\ncat > b <<'B'\n{PYTHON}B\ngit status\n")

    def test_other_commands_before_it_on_its_line_pass(self):
        self.passes(f"D=/tmp/x; mkdir -p $D && sed -n 1p a; cat > t.py <<'EOF'; echo ok\n{PYTHON}EOF\ngit status\n")

    def test_a_balanced_substitution_beside_it_passes(self):
        self.passes(f'echo "$(basename x)"\ncat > t.py <<\'EOF\'\n{PYTHON}EOF\ngit status\n')


class StillRefused(Cases):
    def refuses(self, needle, *commands):
        for cmd in commands:
            with self.subTest(cmd):
                self.refused(cmd, needle, git=ON_MAIN, facts=NoFacts())

    def test_a_refused_command_named_in_the_body(self):
        self.refuses("", "cat > x.sh <<'EOF'\ngh pr create --title t\nEOF\ngit status",
                     "cat > x.sh <<'EOF'\ngh pr review 1 --approve\nEOF\ngit status")

    def test_a_command_before_or_after_the_body(self):
        self.refuses(BUILT, f"$G push origin x; cat > t.py <<'EOF'\n{PYTHON}EOF\n",
                     f"cat > t.py <<'EOF'\n{PYTHON}EOF\n$G push origin x\n",
                     f"cat > t.py <<'EOF'; $G push origin x\n{PYTHON}EOF\n")

    def test_a_body_that_something_in_the_command_may_run(self):
        body = "<<'EOF'\n$G push origin x\nEOF\n"
        self.refuses(BUILT, f"bash {body}", f"cat {body[:7]} | sh\n$G push origin x\nEOF\n", f"b'a'sh {body}",
                     f"$SH {body}", f"sudo $SH {body}", f"X=1 $SH {body}",
                     f"while read l; do $l; done {body}", f"cat > x.sh {body}. x.sh\n", f"env -S 'bash' {body}")

    def test_a_body_whose_output_reaches_a_shell_through_a_group_or_a_pipe(self):
        body = "<<'EOF'\n$G push origin x\nEOF\n"
        self.refuses(BUILT, f"$(cat {body})", f"{{\ncat {body}}} | $SH", f"(cat {body}) | $SH",
                     f"cat {body[:7]} |\n$G push origin x\nEOF\n$SH", f"cat > >($SH) {body}",
                     f"if true; then\ncat {body}fi | $SH", f"cat > x {body}$SH x", f"cat > x {body}sudo $SH x")

    def test_a_body_line_ending_in_a_backslash_does_not_hide_the_delimiter(self):
        self.refuses(BUILT, "cat > a <<'EOF'\ntext \\\nEOF\n$G push origin x\nEOF\n")

    def test_a_body_whose_delimiter_is_not_quoted(self):
        self.refuses(BUILT, "cat > x.sh <<EOF\n$G push origin x\nEOF\n")

    def test_lines_that_only_look_like_a_heredoc_body(self):
        rest = "\n$G push origin x\nEOF\n"
        self.refuses("", *(start + rest for start in (
            "echo \"<<'EOF'\"", "echo hi # <<'EOF'", "cat <<<'EOF'", "echo $((1<<'EOF'))", "echo \\<<'EOF'",
            "echo \"$(echo \"<<'EOF'\")\"", "echo \"${x:-\"<<'EOF'\"}\"", "echo ${x:-<<'EOF'}",
            "cat $'a\\' <<'EOF' $'b\\'", "echo `echo <<'EOF'`", "echo $[1<<'EOF']", "a[1<<'EOF']=1")))

    def test_a_hash_after_an_escaped_blank_or_operator_starts_no_comment(self):
        self.refuses(BUILT, *(f"echo {c}#'\ncat <<'EOF' #'\n$G push origin x\nEOF\n" for c in ("\\ ", "\\;", "\\|")))

    def test_a_comment_inside_a_quoted_substitution_hides_its_closing_parenthesis(self):
        self.refuses(BUILT, "echo \"$(: # )\n: \"\ncat <<'EOF'\n#\"\n$G push origin x\n)\"\nEOF\n")

    def test_a_backslash_before_a_line_end_outside_the_body(self):
        self.refuses(BUILT, "cat <<'EOF' # x \\\nEOF\n$G push origin x\n",
                     "cat <<'EOF'\\\\\nEOF\\\n\n$G push origin x\n")

    def test_a_heredoc_opened_inside_a_quoted_substitution(self):
        self.refuses(BUILT, "echo \"$(cat <<X)\"\ncat <<'EOF'\nX\n$G push origin x\nEOF\n")

    def test_a_delimiter_holding_a_blank_or_an_operator(self):
        self.refuses(BUILT, *(f"cat <<{c}#X\n{c[1]}#X\n$G push origin x\n{c[1]}\n" for c in ("\\ ", "\\;", "\\|")))

    def test_a_line_after_the_delimiter_that_ends_the_body(self):
        self.refuses(BUILT, "cat > a <<'EOF'\ntext\nEOF\n$G push origin x\nEOF\n",
                     "cat > a <<-'EOF'\ntext\n\tEOF\n$G push origin x\nEOF\n",
                     "cat > a <<'A' <<'B'\nA\nB\n$G push origin x\nB\n")

    def test_a_delimiter_with_text_after_it_does_not_end_the_body(self):
        self.refused("cat > a <<'EOF'\nEOF \ngh pr create --title t\nEOF\ngit status", "", git=ON_MAIN,
                     facts=NoFacts())

    def test_a_body_that_never_ends(self):
        self.refuses(BUILT, "cat > a <<'EOF'\n$G push origin x\n")


class CommandsAfterABody(Cases):
    """A quote in a body ends with the body, so it hides nothing that follows."""

    CREATE = "gh pr create --title t"

    def refuses(self, *commands):
        for cmd in commands:
            with self.subTest(cmd):
                self.refused(cmd, "", git=ON_MAIN, facts=NoFacts())

    def test_a_lone_quote_in_the_body_hides_no_command_after_it(self):
        self.refuses(*(f"cat > a <<'EOF'\n{text}\nEOF\n{self.CREATE}\n" for text in
                       ("don't", 'say "hi', "it's `x", "a $'b", "'\"'", "don't \\")))

    def test_every_refused_write_after_the_body_is_read(self):
        self.refuses(*(f"cat > a <<'EOF'\ndon't\nEOF\n{cmd}\n" for cmd in
                       ("gh pr review 1 --approve", "gh workflow run cd.yml", "gh run delete 1",
                        "X=1 gh pr create", "cd x && gh pr create", "G=gh; $G pr create")))

    def test_a_body_whose_delimiter_is_not_quoted(self):
        self.refuses(f"cat > a <<EOF\ndon't\nEOF\n{self.CREATE}\n",
                     f"cat > a <<-EOF\n\tdon't\n\tEOF\n{self.CREATE}\n")

    def test_an_unquoted_body_line_ending_in_a_backslash_joins_the_next(self):
        self.refuses(f"cat > a <<EOF\ndon't \\\nEOF\nEOF\n{self.CREATE}\n")

    def test_a_body_inside_a_group_a_loop_or_a_nested_shell(self):
        body = f"cat > a <<'EOF'\ndon't\nEOF\n{self.CREATE}\n"
        self.refuses(f"{{\n{body}}}", f"(\n{body})", f"for x in 1; do\n{body}done", f"if true; then\n{body}fi",
                     f"x=$(date)\n{body}", f'echo "$({body})"', f"[ -f a ] || true\n{body}", f"sudo true\n{body}")

    def test_a_body_with_double_quotes_inside_a_quoted_substitution(self):
        body = "$(cat <<'EOF'\nsay \"don't\" now\nEOF\n)"
        self.refuses(f'x="{body}"\n{self.CREATE}\n', f'echo "a {body} b" c\n{self.CREATE}\n',
                     f'echo "$(echo "{body}")"\n{self.CREATE}\n', f'git commit -m "{body}" && {self.CREATE}\n',
                     f'echo "a \\" {body}"\n{self.CREATE}\n', f'echo "`cat <<X\n"don\'t"\nX\n`"\n{self.CREATE}\n')

    def test_a_delimiter_in_an_unusual_quote(self):
        self.refuses(*(f"cat <<{word}\ndon't\n{end}\n{self.CREATE}\n" for word, end in
                       (("$'EOF'", "EOF"), ('$"EOF"', "EOF"), ('"E\\"F"', 'E"F'), ("$'E\\x46'", "EF"))))

    def test_a_shift_in_arithmetic_opens_no_body(self):
        self.refuses(*(f"{shift}; cat <<'EOF'\ndon't\n2\nEOF\n{self.CREATE}\n" for shift in
                       ("x=$((1<<2))", "((x=1<<2))", 'x="$((1<<2))"')))

    def test_nested_subshells_are_not_arithmetic(self):
        self.refuses(*(f"{start}((true); (cat <<{word}))\ndon't\nEOF\n{self.CREATE} # '\n"
                       for start in ("", "x=$") for word in ("'EOF'", "EOF")))

    def test_two_bodies_with_a_quote_in_each(self):
        self.refuses(f"cat > a <<'A' > b <<'B'\ndon't\nA\nit's x' y'\nB\n{self.CREATE}\n",
                     f"cat > a <<'A'\ndon't\nA\ncat > b <<'B'\nwon't'\nB\n{self.CREATE}\n")

    def test_allowed_commands_after_the_body_still_pass(self):
        for after in ("git status", f"{self.CREATE} --draft", "gh pr view 1", "git commit -m 'gh pr create'"):
            with self.subTest(after):
                self.allowed(f"cat > a <<'EOF'\ndon't\nEOF\n{after}\n", git=ON_MAIN, facts=NoFacts())

    def test_a_draft_whose_body_is_a_heredoc_with_quotes_in_it_passes(self):
        self.allowed(f"{self.CREATE} --draft --body \"$(cat <<'EOF'\nsay \"don't\" now\nEOF\n)\"\n", git=ON_MAIN,
                     facts=NoFacts())


if __name__ == "__main__":
    unittest.main()
