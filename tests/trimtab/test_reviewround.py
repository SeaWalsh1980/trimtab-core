"""`trimtab review-round`'s pure decisions (ADR 0104): the findings block, the round policy, the fix limits and
the PR comment. RVL-1 is the specification each test names."""

import unittest

from trimtab import reviewround as rr
from trimtab.planreview import thread_key
from trimtab.planrows import Change, FactsError

H1, H2, H3, HEAD = "1" * 40, "2" * 40, "3" * 40, "4" * 40
C1, C2, C3 = "a" * 40, "b" * 40, "f" * 40
CODE, TESTS, SECURITY = "code-review", "trimtab-review", "security-review"
FLOOR = frozenset({CODE, TESTS, SECURITY})
FILE = "app/x.py"
ADDED = {FILE: frozenset({1, 2, 3})}
FILES = {FILE: ["import os", "def f():", "    return os.sep", "# old line"]}


def finding(severity="high", line=2, category="error-handling", skill=CODE, key=None, rule="ENG-2",
            path=FILE, text="The error is swallowed.", fix="Re-raise it."):
    return rr.Finding(skill=skill, severity=severity, path=path, line=line, category=category, rule=rule,
                      key=key or f"{category}-{line}".ljust(64, "0")[:64], text=text, fix=fix)


def round_(number=1, head=H1, found=(), required=FLOOR, recorded=None, submitted=None, added=None,
           triage_failed=""):
    recorded = FLOOR if recorded is None else recorded
    by_skill = {s: () for s in (FLOOR if submitted is None else submitted)}
    for f in found:
        by_skill[f.skill] = by_skill.get(f.skill, ()) + (f,)
    return rr.Round(number=number, head=head, required=frozenset(required), recorded=frozenset(recorded),
                    submitted=by_skill, added=ADDED if added is None else added, triage_failed=triage_failed)


def mine(*commits):
    return rr.Authorship(commits=commits or (C1,), session=frozenset(commits or (C1,)), user=frozenset())


def decide(rounds, head=None, authorship=None, breaches=()):
    head = head or rounds[-1].head if rounds else head or H1
    return rr.decide(head, tuple(rounds), authorship or mine(), tuple(breaches))


# ---- the findings block ------------------------------------------------------------------------------------

def block(*rows):
    return "\n".join([rr.OPEN, *rr.HEADER, *rows, rr.CLOSE])


def row(severity="high", path=FILE, line="2", category="error-handling", rule="ENG-2",
        text="The error is swallowed.", fix="Re-raise it."):
    return f"| {severity} | {path} | {line} | {category} | {rule} | {text} | {fix} |"


def read_line(path, line):
    lines = FILES.get(path)
    return lines[line - 1] if lines and 1 <= line <= len(lines) else None


class Block(unittest.TestCase):
    def test_a_row_becomes_a_finding_keyed_as_e8_keys_it(self):
        found = rr.parse_findings(CODE, f"prose\n{block(row())}\n", read_line)

        self.assertEqual(found[0].key, thread_key(FILE, "error-handling", "def f():"))

    def test_all_four_severities_are_read(self):
        rows = [row(severity=s, line=str(n + 1)) for n, s in enumerate(rr.SEVERITIES)]

        found = rr.parse_findings(CODE, block(*rows), read_line)

        self.assertEqual([f.severity for f in found], list(rr.SEVERITIES))

    def test_an_empty_block_means_no_findings(self):
        self.assertEqual(rr.parse_findings(CODE, block(), read_line), [])

    def test_a_missing_or_doubled_block_fails(self):
        for body in ("no block", block() + "\n" + block()):
            with self.subTest(body=body), self.assertRaises(FactsError):
                rr.parse_findings(CODE, body, read_line)

    def test_a_row_out_of_shape_fails_the_whole_read(self):
        bad = [row(severity="blocker"), row(path="../x"), row(line="0"), row(rule="eng-2"), row(text=""),
               row(fix="caf\u00e9"), "| high | app/x.py | 2 |"]
        for b in bad:
            with self.subTest(b=b), self.assertRaises(FactsError):
                rr.parse_findings(CODE, block(row(line="1"), b), read_line)

    def test_a_cell_holding_a_pipe_cannot_forge_a_row(self):
        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(row(text="a | b")), read_line)

    def test_an_anchor_not_at_the_head_fails(self):
        for b in (row(path="app/gone.py"), row(line="99")):
            with self.subTest(b=b), self.assertRaises(FactsError):
                rr.parse_findings(CODE, block(b), read_line)

    def test_the_same_finding_twice_is_listed_once(self):
        found = rr.parse_findings(CODE, block(row(), row()), read_line)

        self.assertEqual(len(found), 1)

    def test_the_same_finding_at_two_severities_fails(self):
        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(row(), row(severity="low")), read_line)

    def test_more_rows_than_the_bound_fail(self):
        rows = [row(line="1")] * (rr.MAX_ROWS + 1)

        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(*rows), read_line)


# ---- the round policy (RVL-1) -----------------------------------------------------------------------------

class Start(unittest.TestCase):
    def test_no_round_yet_asks_for_round_one(self):
        v = rr.decide(H1, (), mine(), ())

        self.assertEqual((v.kind, v.round), ("review", 1))


class Authorship(unittest.TestCase):
    def test_a_commit_neither_the_session_nor_the_user_made_stops_the_loop(self):
        who = rr.Authorship(commits=(C1, C2), session=frozenset({C1}), user=frozenset())

        v = decide([round_()], authorship=who)

        self.assertEqual(v.kind, "stop")
        self.assertIn(C2[:12], v.reason)

    def test_a_commit_the_user_pushed_counts_as_written(self):
        who = rr.Authorship(commits=(C1, C2), session=frozenset({C1}), user=frozenset({C2}))

        self.assertEqual(decide([round_()], authorship=who).kind, "done")

    def test_no_bound_session_stops_the_loop(self):
        who = rr.Authorship(commits=(C1,), session=frozenset(), user=frozenset(), unbound="no call recorded")

        v = decide([round_()], authorship=who)

        self.assertEqual((v.kind, v.reason), ("stop", "report only: no call recorded"))

    def test_an_empty_change_stops(self):
        v = decide([round_()], authorship=rr.Authorship(commits=(), session=frozenset(), user=frozenset()))

        self.assertEqual(v.kind, "stop")


class Completeness(unittest.TestCase):
    def test_a_selected_pass_with_no_findings_submitted_keeps_the_round_open(self):
        v = decide([round_(submitted={CODE, TESTS})])

        self.assertEqual((v.kind, v.missing), ("review", (SECURITY,)))

    def test_a_selected_pass_never_called_keeps_the_round_open(self):
        v = decide([round_(recorded={CODE, TESTS})])

        self.assertEqual((v.kind, v.missing), ("review", (SECURITY,)))

    def test_an_extra_pass_the_agent_added_is_accepted(self):
        extra = "agent-skills:code-simplification"

        v = decide([round_(recorded=FLOOR | {extra}, submitted=FLOOR | {extra})])

        self.assertEqual(v.kind, "done")

    def test_a_plugin_named_like_the_pass_satisfies_it(self):
        named = {"code-review:code-review", TESTS, SECURITY}

        self.assertEqual(decide([round_(recorded=named, submitted=named)]).kind, "done")

    def test_another_plugins_pass_of_the_same_name_does_not(self):
        other = {"mattpocock-skills:code-review", TESTS, SECURITY}

        v = decide([round_(recorded=other, submitted=other)])

        self.assertEqual((v.kind, v.missing), ("review", (CODE,)))

    def test_a_selection_of_no_pass_stops(self):
        self.assertEqual(decide([round_(required=())]).kind, "stop")

    def test_a_failed_triage_stops(self):
        v = decide([round_(triage_failed="fail_closed")])

        self.assertEqual((v.kind, v.reason), ("stop", "triage failed: fail_closed"))

    def test_a_new_head_after_a_complete_round_asks_for_the_next_round(self):
        r1 = round_(found=[finding()])

        v = decide([r1], head=H2)

        self.assertEqual((v.kind, v.round), ("review", 2))


class EarlyRounds(unittest.TestCase):
    def test_a_round_with_no_findings_ends_the_loop(self):
        self.assertEqual(decide([round_()]).kind, "done")

    def test_rounds_one_to_three_fix_every_finding_on_added_lines(self):
        found = [finding(severity=s, line=n + 1) for n, s in enumerate(("high", "medium", "low"))]

        v = decide([round_(found=found)])

        self.assertEqual((v.kind, len(v.to_fix), v.to_file), ("fix", 3, ()))

    def test_a_medium_off_the_added_lines_is_filed_never_fixed(self):
        v = decide([round_(found=[finding(severity="medium", line=4)])])

        self.assertEqual((v.kind, [f.line for f in v.to_file], v.to_fix), ("done", [4], ()))

    def test_a_critical_off_the_added_lines_stops(self):
        v = decide([round_(found=[finding(severity="critical", line=4)])])

        self.assertEqual(v.kind, "stop")

    def test_the_same_finding_from_two_passes_is_one_finding(self):
        v = decide([round_(found=[finding(skill=CODE), finding(skill=SECURITY)])])

        self.assertEqual(len(v.to_fix), 1)


class LateRounds(unittest.TestCase):
    def rounds(self, last_found, n=4):
        early = [round_(number=i + 1, head=f"{i + 5:040x}", found=[finding(line=1, key=f"k{i}".ljust(64, "0"))])
                 for i in range(n - 1)]
        return early + [round_(number=n, head=HEAD, found=last_found)]

    def test_round_four_fixes_only_critical_and_high_and_files_the_rest(self):
        v = decide(self.rounds([finding(severity="high"), finding(severity="low", line=3, category="naming")]))

        self.assertEqual(([f.severity for f in v.to_fix], [f.severity for f in v.to_file]), (["high"], ["low"]))

    def test_a_late_round_with_no_critical_or_high_ends_the_loop(self):
        v = decide(self.rounds([finding(severity="medium")]))

        self.assertEqual((v.kind, len(v.to_file)), ("done", 1))

    def test_a_filed_finding_is_never_filed_again(self):
        low = finding(severity="low", key="l" * 64)
        rs = self.rounds([low, finding(severity="high", line=1, key="h" * 64)])
        rs.append(round_(number=5, head=H3, found=[low]))

        v = decide(rs)

        self.assertEqual((v.kind, v.to_file), ("done", ()))

    def test_a_critical_in_round_ten_stops_even_when_on_added_lines(self):
        v = decide(self.rounds([finding(severity="critical")], n=10))

        self.assertEqual((v.kind, len(v.to_fix)), ("stop", 1))

    def test_more_than_ten_rounds_stop(self):
        rs = [round_(number=i + 1, head=f"{i + 5:040x}", found=[finding(key=f"k{i}".ljust(64, "0"))])
              for i in range(11)]

        self.assertEqual(decide(rs).kind, "stop")


class Stuck(unittest.TestCase):
    def test_a_finding_listed_to_fix_that_comes_back_is_stuck(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding()])]

        v = decide(rs)

        self.assertEqual(v.kind, "stop")
        self.assertIn("stuck", v.reason)

    def test_a_different_finding_in_the_next_round_is_not_stuck(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding(category="naming")])]

        self.assertEqual(decide(rs).kind, "fix")


class Breaches(unittest.TestCase):
    def test_a_fix_limit_breach_stops_whatever_the_round_says(self):
        v = decide([round_()], breaches=("adds a dependency manifest: requirements.txt",))

        self.assertEqual(v.kind, "stop")
        self.assertIn("requirements.txt", v.reason)


# ---- the fix limits (RVL-1) --------------------------------------------------------------------------------

def check(*changes, files=frozenset({FILE, "app/y.py"}), base_lines=None):
    return rr.check_fixes(changes, files, rr.DEFAULT_MARKERS, base_lines or {})


class FixLimits(unittest.TestCase):
    def test_a_fix_inside_the_changes_files_passes(self):
        self.assertEqual(check(Change(FILE, "M", ("x = 1",), 1)), ())

    def test_a_fix_that_adds_a_suppression_marker_breaches(self):
        self.assertTrue(check(Change(FILE, "M", ("x = 1  # NOQA",), 0)))

    def test_a_fix_outside_the_changes_files_breaches(self):
        self.assertTrue(check(Change("app/other.py", "M", ("x",), 0)))

    def test_a_test_of_a_changed_file_may_be_edited(self):
        self.assertEqual(check(Change("tests/test_x.py", "M", ("def test_y(): pass",), 0)), ())

    def test_a_test_of_another_file_may_not(self):
        self.assertTrue(check(Change("tests/test_other.py", "M", ("def test_y(): pass",), 0)))

    def test_changing_a_test_line_present_at_the_merge_base_breaches(self):
        base = {"tests/test_x.py": frozenset({"assert f() == 1"})}

        found = check(Change("tests/test_x.py", "M", ("assert f() == 2",), 1, False, ("assert f() == 1",)),
                      base_lines=base)

        self.assertTrue(found)

    def test_changing_a_test_line_the_change_itself_added_passes(self):
        base = {"tests/test_x.py": frozenset({"assert f() == 1"})}

        found = check(Change("tests/test_x.py", "M", ("assert g() == 2",), 1, False, ("assert g() == 3",)),
                      base_lines=base)

        self.assertEqual(found, ())

    def test_a_dependency_manifest_breaches_even_when_the_change_touched_it(self):
        self.assertTrue(check(Change("requirements.txt", "M", ("x==1",), 0),
                              files=frozenset({"requirements.txt"})))

    def test_each_protected_path_breaches(self):
        for path in (".github/workflows/ci.yml", "CODEOWNERS", ".claude/settings.json", "CLAUDE.md",
                     "rules/Security.md", "skills/x/SKILL.md", "hooks/guard.sh", "docs/plans/authorised/p.md",
                     ".gitleaks.toml", "trimtab.json", "AGENTS.md"):
            with self.subTest(path=path):
                self.assertTrue(check(Change(path, "M", ("x",), 0), files=frozenset({path})))

    def test_a_binary_test_file_breaches(self):
        self.assertTrue(check(Change("tests/test_x.py", "M", (), 0, True)))


# ---- the added lines ----------------------------------------------------------------------------------------

class AddedLines(unittest.TestCase):
    def test_each_hunk_names_the_lines_it_adds(self):
        patch = ("diff --git a/app/x.py b/app/x.py\n--- a/app/x.py\n+++ b/app/x.py\n"
                 "@@ -1,0 +2,3 @@\n+a\n+b\n+c\n@@ -9 +12 @@\n-x\n+y\n")

        self.assertEqual(rr.added_lines(patch), {"app/x.py": frozenset({2, 3, 4, 12})})

    def test_a_deleted_file_adds_no_line(self):
        patch = "diff --git a/old.py b/old.py\n--- a/old.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-a\n-b\n"

        self.assertEqual(rr.added_lines(patch), {})

    def test_a_hunk_that_only_removes_adds_nothing(self):
        patch = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -3 +2,0 @@\n-a\n"

        self.assertEqual(rr.added_lines(patch), {})


# ---- the PR comment ---------------------------------------------------------------------------------------

class Comment(unittest.TestCase):
    def history(self):
        fixed = finding(severity="high", key="h" * 64)
        filed = finding(severity="medium", line=4, category="naming", key="m" * 64, text="Name says little.")
        return (round_(found=[fixed, filed]), round_(number=2, head=H2, found=[]))

    def test_the_comment_names_the_head_passes_and_each_finding_as_fixed_or_filed(self):
        text = rr.render_comment(H2, self.history(), private=True)

        for part in (H2, CODE, "ENG-2", "fixed", "filed", "Re-raise it.", "Name says little."):
            self.assertIn(part, text)

    def test_security_detail_is_left_out_unless_the_repository_is_private(self):
        hist = (round_(found=[finding(skill=SECURITY, category="injection", text="SQL built from input.",
                                      fix="Bind the parameter.")]), round_(number=2, head=H2))

        text = rr.render_comment(H2, hist, private=False)

        self.assertNotIn("SQL built", text)
        self.assertNotIn("Bind the parameter", text)

    def test_the_comment_opens_with_its_marker(self):
        self.assertTrue(rr.render_comment(H2, self.history(), private=True).startswith(rr.COMMENT_MARKER))


if __name__ == "__main__":
    unittest.main()
