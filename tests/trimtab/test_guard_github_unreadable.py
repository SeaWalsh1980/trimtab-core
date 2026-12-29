"""guard-github tells a command it cannot read from one it reads as a GitHub write (ADR 0037, amendment 2026-12-29).

Both are refused. Only the first may be reissued in a simpler form, which is judged afresh. GitHub and git are
injected (TST-2).
"""

import unittest

import plan_fixture

from test_guard_github_plan import ON_MAIN, NoFacts, decide
from test_guard_github_plan_bypasses import Cases
from trimtab.adapters import guard_github

REISSUE = "reissue it in a simpler form"
WRITE = "This is a GitHub write the operator makes"
# The shape a plan run was stopped on: read-only, with a backquote after a `|` inside a quoted grep pattern.
SEARCH = "cd /tmp/tree\nF=app/client.py\ngrep -n 'accepted\\|_request`` checks\\|For a read' $F\nsed -n '1,40p' $F\n"
BUILT = "$(printf gi)t status"


def setUpModule():
    plan_fixture.set_up()


def tearDownModule():
    plan_fixture.tear_down()


class Messages(Cases):
    def message(self, command):
        code, text = decide(command, git=ON_MAIN, facts=NoFacts())
        self.assertEqual(code, guard_github.BLOCK, f"allowed: {command}")
        return text


class Unreadable(Messages):
    def test_a_read_only_script_it_cannot_parse_may_be_reissued(self):
        text = self.message(SEARCH)

        self.assertIn(REISSUE, text)
        self.assertNotIn(WRITE, text)

    def test_every_form_it_cannot_read_may_be_reissued(self):
        for cmd in (BUILT, "x=1; $x $y", 'bash -c "$CMD"', 'env -S "$CMD"', "git $SUB",
                    "echo x | xargs sh -c 'ls {}'", "echo x | xargs git status"):
            with self.subTest(cmd):
                self.assertIn(REISSUE, self.message(cmd))

    def test_a_tool_run_from_a_path_held_in_a_variable_may_be_reissued_with_the_path_written_out(self):
        venv = 'VENV="$(git rev-parse --git-common-dir)/../.venv/bin"\n'

        for cmd in (f'{venv}"$VENV/ruff" check "$F"', f'{venv}"$VENV/ruff" check tests && "$VENV/pytest" -q "$T"'):
            with self.subTest(cmd):
                text = self.message(cmd)
                self.assertIn(REISSUE, text)
                self.assertNotIn(WRITE, text)
        self.allowed("/srv/proj/.venv/bin/ruff check tests", git=ON_MAIN, facts=NoFacts())

    def test_a_submission_it_cannot_read_is_not_called_a_github_write(self):
        for cmd in ("trimtab review-round submit --skill $PASS --file f.md",
                    "trimtab review-round submit --skill code-review", "trimtab review-round submit --bogus"):
            with self.subTest(cmd):
                text = self.message(cmd)
                self.assertIn(REISSUE, text)
                self.assertNotIn(WRITE, text)

    def test_the_simpler_form_is_judged_afresh(self):
        self.allowed("grep -n accepted app/client.py", git=ON_MAIN, facts=NoFacts())
        self.assertIn(WRITE, self.message("gh pr review 1 --approve"))

    def test_a_github_read_beside_something_unreadable_may_be_reissued(self):
        for cmd in (f"{BUILT}; gh pr view 1", f"{BUILT}; gh run list", f"{BUILT}; gh pr checks 1"):
            with self.subTest(cmd):
                self.assertIn(REISSUE, self.message(cmd))


class Writes(Messages):
    def never_reissued(self, *commands):
        for cmd in commands:
            with self.subTest(cmd):
                text = self.message(cmd)
                self.assertNotIn(REISSUE, text)
                self.assertIn("do not look for another route", text)

    def test_a_recognised_write_is_never_reissued(self):
        self.never_reissued("gh pr create --title t", "gh pr review 1 --approve", "gh run delete 123",
                            "gh api -X DELETE repos/o/r/actions/runs/1", "git send-pack origin x")

    def test_a_write_beside_something_unreadable_is_never_reissued(self):
        self.never_reissued(f"{BUILT}; gh pr create --title t", f"{BUILT}; gh pr comment 1 --body x",
                            f"{BUILT}; gh api -X POST repos/o/r/issues/1/comments -f body=x",
                            f"{BUILT}; gh api graphql -f query=x", f"{BUILT}; git push origin x",
                            "$G push origin x", f"{BUILT}; git send-pack origin x",
                            f"{BUILT}; curl -d x https://api.github.com/repos/o/r/issues",
                            f"{BUILT}; ${{G}}h workflow run cd.yml", f"{BUILT}; gh pr view 1; gh pr merge 1",
                            f"{BUILT}; /usr/bin/gh pr merge 1", f"{BUILT}; g\"h\" pr merge 1",
                            f"{BUILT}; gh -R o/r pr merge 1", f"{BUILT}; g'i't pu\\sh origin x")

    def test_a_write_the_guard_cannot_read_in_full_is_never_reissued(self):
        self.never_reissued("gh api -X $M repos/o/r/actions/runs/1", "gh pr $SUB 1",
                            "git -c alias.x=push x origin y", "echo 1 | xargs gh run delete")


class Help(Messages):
    def test_a_write_beside_help_is_still_refused(self):
        self.assertIn(WRITE, self.message("trimtab review-round submit --help; gh pr create --title t"))


if __name__ == "__main__":
    unittest.main()
