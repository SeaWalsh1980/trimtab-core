"""`trimtab review-round`'s pure decisions (ADR 0104): the findings block, the round policy, the fix limits and
the PR comment. RVL-1 is the specification each test names."""

import subprocess
import sys
import unittest
from pathlib import Path

from trimtab import reviewround as rr
from trimtab.instance import DEFAULT_FIX_MARKERS
from trimtab.review_triage import MANIFESTS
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
            path=FILE, text="The error is swallowed.", fix="Re-raise it.", origin="unknown"):
    return rr.Finding(skill=skill, severity=severity, path=path, line=line, category=category, rule=rule, origin=origin,
                      key=key or f"{category}-{line}".ljust(64, "0")[:64], text=text, fix=fix)


def round_(number=1, head=H1, found=(), required=FLOOR, recorded=None, submitted=None, added=None,
           triage_failed="", at_base=frozenset(), abandoned=False, prose=frozenset(), lost=()):
    recorded = FLOOR if recorded is None else recorded
    by_skill = {s: () for s in (FLOOR if submitted is None else submitted)}
    for f in found:
        by_skill[f.skill] = by_skill.get(f.skill, ()) + (f,)
    return rr.Round(number=number, head=head, required=frozenset(required), recorded=frozenset(recorded),
                    submitted=by_skill, added=ADDED if added is None else added, triage_failed=triage_failed,
                    at_base=frozenset(at_base), abandoned=abandoned, prose=frozenset(prose), lost=tuple(lost))


def mine(*commits):
    return rr.Authorship(commits=commits or (C1,), session=frozenset(commits or (C1,)), user=frozenset())


def decide(rounds, head=None, authorship=None, breaches=(), scan="", touched=None, run=False, plan=False):
    head = head or rounds[-1].head if rounds else head or H1
    return rr.decide(head, tuple(rounds), authorship or mine(), tuple(breaches), scan=scan, touched=touched,
                     run=run, plan=plan)


# ---- the findings block ------------------------------------------------------------------------------------

def block(*rows):
    return "\n".join([rr.OPEN, *rr.HEADER, *rows, rr.CLOSE])


def row(severity="high", path=FILE, line="2", category="error-handling", rule="ENG-2",
        text="The error is swallowed.", fix="Re-raise it.", origin="introduced"):
    return f"| {severity} | {path} | {line} | {category} | {rule} | {origin} | {text} | {fix} |"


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

    def test_a_row_carries_where_the_finding_came_from(self):
        for origin in ("introduced", "worsened", "pre-existing", "unknown"):
            with self.subTest(origin):
                self.assertEqual(rr.parse_findings(CODE, block(row(origin=origin)), read_line)[0].origin, origin)

    def test_an_origin_out_of_shape_fails(self):
        for origin in ("old", "Pre-existing", ""):
            with self.subTest(origin), self.assertRaises(FactsError):
                rr.parse_findings(CODE, block(row(origin=origin)), read_line)

    def test_a_version_1_block_is_read_with_its_origin_unknown(self):
        body = "\n".join(["<!-- trimtab-round-findings v1 -->",
                          "| severity | path | line | category | rule | finding | fix |", "|---|---|---|---|---|---|---|",
                          "| high | app/x.py | 2 | naming | ENG-1 | Vague. | Rename. |", rr.CLOSE])

        self.assertEqual([f.origin for f in rr.parse_findings(CODE, body, read_line)], ["unknown"])

    def test_the_same_finding_listed_with_two_origins_fails(self):
        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(row(), row(origin="pre-existing")), read_line)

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

    def test_a_projects_multi_part_rule_ids_are_accepted(self):
        for rule in ("CT-LOGGING-AND-PII-3", "CT-INGRESS-4", "CT-B2B-ORDERS-1", "ENG-7.2", "CT-CONFIG-2.1", "-"):
            with self.subTest(rule):
                self.assertEqual(rr.parse_findings(CODE, block(row(rule=rule)), read_line)[0].rule, rule)

    def test_a_rule_id_out_of_shape_or_too_long_is_refused(self):
        longest = "CT-" + "A" * (rr.MAX_RULE - 5) + "-1"
        self.assertEqual(rr.parse_findings(CODE, block(row(rule=longest)), read_line)[0].rule, longest)

        for rule in ("eng-2", "CT", "CT-INGRESS", "CT--4", "-CT-4", "4", "CT-INGRESS-4.", "CT-4.1.2", "CT_X-4", "CT X-4",
                     "CT-A" + longest[3:]):
            with self.subTest(rule), self.assertRaises(FactsError):
                rr.parse_findings(CODE, block(row(rule=rule)), read_line)

    def test_a_refusal_names_the_row_the_field_the_value_and_what_is_accepted(self):
        cases = {"rule": ("eng-2", rr.RULE.pattern), "category": ("Error Handling", rr.CATEGORY.pattern),
                 "line": ("0", rr.LINE.pattern), "path": ("../x", "repository-relative"),
                 "severity": ("blocker", "critical, high, medium, low"), "origin": ("old", "introduced, worsened")}
        for name, (value, accepted) in cases.items():
            with self.subTest(name), self.assertRaises(FactsError) as caught:
                rr.parse_findings(CODE, block(row(line="1"), row(**{name: value})), read_line)

            for part in ("row 2", name, repr(value), accepted):
                self.assertIn(part, str(caught.exception))

    def test_every_field_out_of_shape_is_named_in_one_refusal(self):
        with self.assertRaises(FactsError) as caught:
            rr.parse_findings(CODE, block(row(rule="eng-2", line="0"), row(category="A B")), read_line)

        for part in ("row 1: line '0'", "row 1: rule 'eng-2'", "row 2: category 'A B'"):
            self.assertIn(part, str(caught.exception))

    def test_a_refusal_stays_short_however_many_rows_or_characters_are_wrong(self):
        with self.assertRaises(FactsError) as caught:
            rr.parse_findings(CODE, block(*[row(rule="x" * 5000)] * 200), read_line)

        self.assertLess(len(str(caught.exception)), 3000)
        self.assertIn("195 more", str(caught.exception))

    def refusal(self, *rows):
        with self.assertRaises(FactsError) as caught:
            rr.parse_findings(CODE, block(*rows), read_line)
        return caught.exception

    def test_a_character_outside_ascii_is_refused_by_row_and_field(self):
        for name, value in (("text", "It\u2019s vague."), ("fix", "Rename \u2014 now."), ("path", "app/\u00e9.py")):
            with self.subTest(name):
                why = str(self.refusal(row(line="1"), row(**{name: value})))

                for part in ("row 2", {"text": "finding"}.get(name, name), f"U+{ord(max(value)):04X}", "ASCII"):
                    self.assertIn(part, why)

    def test_a_row_that_is_no_row_or_has_the_wrong_cells_is_refused_by_number(self):
        for bad, why in (("high, app/x.py, 2", "table row"), ("| high | app/x.py | 2 |", "8 cells")):
            with self.subTest(bad):
                for part in ("row 2", why):
                    self.assertIn(part, str(self.refusal(row(line="1"), bad)))

    def test_a_finding_and_its_fix_hold_at_most_the_limit(self):
        for name, field in (("text", "finding"), ("fix", "fix")):
            with self.subTest(name):
                self.assertEqual(len(rr.parse_findings(CODE, block(row(**{name: "a" * rr.MAX_TEXT})), read_line)), 1)
                for part in ("row 1", field, str(rr.MAX_TEXT + 1)):
                    self.assertIn(part, str(self.refusal(row(**{name: "a" * (rr.MAX_TEXT + 1)}))))

    def test_problems_past_the_limit_are_counted_and_none_are_when_all_are_named(self):
        self.assertNotIn("more", str(self.refusal(*[row(rule="eng-2")] * rr.MAX_PROBLEMS)))
        self.assertIn("and 1 more", str(self.refusal(*[row(rule="eng-2")] * (rr.MAX_PROBLEMS + 1))))

    def test_a_refused_value_is_cut_only_past_the_limit(self):
        self.assertIn(repr("x" * rr.MAX_SHOWN), str(self.refusal(row(rule="x" * rr.MAX_SHOWN))))
        self.assertIn(repr("x" * rr.MAX_SHOWN + "..."), str(self.refusal(row(rule="x" * (rr.MAX_SHOWN + 1)))))

    def test_what_a_pass_says_is_not_a_fault_of_shape(self):
        cases = {"a line the head lacks": ((row(line="1"), row(line="999")), ("row 2", "app/x.py:999")),
                 "two severities": ((row(severity="high"), row(severity="low")), ("rows 1 and 2", "high", "low")),
                 "two origins": ((row(origin="introduced"), row(origin="pre-existing")),
                                 ("rows 1 and 2", "introduced", "pre-existing")),
                 "too many rows": ((row(),) * (rr.MAX_ROWS + 1), (str(rr.MAX_ROWS),))}
        for name, (rows, parts) in cases.items():
            with self.subTest(name):
                refused = self.refusal(*rows)

                self.assertNotIsInstance(refused, rr.ShapeError)
                for part in parts:
                    self.assertIn(part, str(refused))

    def test_a_value_only_the_pass_can_supply_is_not_a_fault_of_shape(self):
        for name, value in (("severity", "blocker"), ("severity", ""), ("origin", "old"), ("line", "0"), ("line", "-"),
                            ("line", "12-15")):
            with self.subTest(f"{name} {value!r}"):
                refused = self.refusal(row(**{name: value}), row(rule="eng-2"))

                self.assertNotIsInstance(refused, rr.ShapeError)
                self.assertIn(f"row 1: {name} {value!r}", str(refused))

    def test_an_answer_the_pass_left_out_is_not_a_fault_of_shape(self):
        for name, bad in (("no severity", row().replace("| high |", "| |")),
                          ("no severity, spaced", row(severity="")),
                          ("no line", row(line="").replace("|  |", "| |")),
                          ("no path", row(path="")),
                          ("no category", row(category="")),
                          ("no finding", row(text="")),
                          ("no fix", row(fix="")),
                          ("a cell left out", row().replace(" introduced |", "")),
                          ("nothing between its bars", "| |"),
                          ("a dash for a line", row(line="\u2014")),
                          ("a range of lines", row(line="12\u201315")),
                          ("a severity of its own beside a curly quote", row(severity="blocker", text="It\u2019s vague."))):
            with self.subTest(name):
                refused = self.refusal(bad)

                self.assertNotIsInstance(refused, rr.ShapeError)
                self.assertIn("row 1", str(refused))

    def test_an_origin_the_pass_did_not_give_may_be_corrected_to_unknown(self):
        for bad in (row(origin=""), row(origin="-"), row().replace("| introduced |", "| |")):
            with self.subTest(bad):
                self.assertIsInstance(self.refusal(bad), rr.ShapeError)

    def test_a_stray_bar_or_a_broken_row_is_a_fault_of_shape(self):
        for bad in (row(text="a | b"), row(text="a|b"), row().removesuffix(" |"), "", "Two findings follow."):
            with self.subTest(bad):
                self.assertIsInstance(self.refusal(bad), rr.ShapeError)

    def test_a_stray_bar_does_not_hide_an_answer_the_pass_left_out(self):
        for name, bad in (("severity", row(severity="", text="a | b")), ("severity", row(severity="blocker", text="a|b")),
                          ("line", row(line="12-15", text="a | b")), ("path", row(path="", fix="a | b")),
                          ("category", row(category="", text="a || b")), ("origin", row(origin="old", text="a | b")),
                          ("fix", row(text="a | ", fix="")), ("finding", row(text="", fix="a | b"))):
            with self.subTest(name, row=bad):
                self.assertNotIsInstance(self.refusal(bad), rr.ShapeError)

    def test_bars_in_the_text_of_a_full_row_are_a_fault_of_shape(self):
        for bad in (row(text="a || b"), row(text="a | b | c", fix="d | e"), row(origin="", text="a | b")):
            with self.subTest(bad):
                self.assertIsInstance(self.refusal(bad), rr.ShapeError)

    def test_a_value_written_another_way_is_a_fault_of_shape(self):
        for name, value in (("severity", "HIGH"), ("origin", "Pre-Existing"), ("line", "02"), ("line", "L2")):
            with self.subTest(f"{name} {value!r}"):
                self.assertIsInstance(self.refusal(row(**{name: value})), rr.ShapeError)

    def test_a_character_outside_ascii_is_refused_where_no_field_can_be_named(self):
        for bad, parts in ((row(text="caf\u00e9 | bar"), ("row 2", "U+00E9")),
                           ("\u00a0" + row(), ("row 2", "outside its cells"))):
            with self.subTest(parts):
                refused = self.refusal(row(line="1"), bad)

                self.assertIsInstance(refused, rr.ShapeError)
                for part in parts:
                    self.assertIn(part, str(refused))

    def test_a_refused_block_is_told_the_markers_and_header_it_needs(self):
        for body, needed in (("no block", (rr.OPEN, rr.CLOSE)),
                             (block().replace("| severity |", "| level |"), rr.HEADER)):
            with self.subTest(body), self.assertRaises(rr.ShapeError) as caught:
                rr.parse_findings(CODE, body, read_line)

            for part in needed:
                self.assertIn(part, str(caught.exception))

    def test_a_fault_of_shape_says_so_by_its_type(self):
        self.assertIsInstance(self.refusal(row(rule="eng-2")), rr.ShapeError)
        self.assertIsInstance(self.refusal(row(text="It\u2019s vague.")), rr.ShapeError)
        for body in ("no block", block().replace("| severity |", "| level |")):
            with self.subTest(body), self.assertRaises(rr.ShapeError):
                rr.parse_findings(CODE, body, read_line)

    def test_a_cell_holding_a_pipe_cannot_forge_a_row(self):
        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(row(text="a | b")), read_line)

    def test_a_header_out_of_shape_fails(self):
        body = "\n".join([rr.OPEN, "| severity | path |", rr.HEADER[1], rr.CLOSE])

        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, body, read_line)

    def test_a_line_number_past_seven_digits_fails(self):
        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(row(line="12345678")), read_line)

    def test_crlf_line_endings_are_read(self):
        body = block(row()).replace("\n", "\r\n")

        self.assertEqual(len(rr.parse_findings(CODE, body, read_line)), 1)

    def test_a_block_closed_before_it_opens_fails(self):
        body = "\n".join([rr.CLOSE, rr.OPEN, *rr.HEADER])

        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, body, read_line)

    def test_a_character_outside_printable_ascii_fails(self):
        with self.assertRaises(FactsError):
            rr.parse_findings(CODE, block(row(text="caf\u00e9")), read_line)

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
        v = rr.decide(H1, (), mine(), (), scan="")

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


S1, S2 = "1" * 64, "2" * 64


def call(session, head):
    return rr.SessionEvent(type="call", session=session, head=head)


def made(sha, session):
    return rr.SessionEvent(type="commit", session=session, sha=sha)


AGENT = ("agent", "agent@example.invalid")


class Identity(unittest.TestCase):
    def bound(self, authors, agent=AGENT, user=frozenset()):
        return rr.bind([made(C1, S1), call(S1, H1)], (C1, C2), H1, frozenset(), user=user,
                       authors=authors, agent=agent)

    def test_a_session_commit_by_the_agents_identity_is_no_mismatch(self):
        who = self.bound({C1: AGENT}, user=frozenset({C2}))

        self.assertEqual(decide([round_()], authorship=who).kind, "done")

    def test_a_session_commit_by_another_author_stops_the_loop(self):
        who = self.bound({C1: ("someone", "someone@example.invalid")})

        v = decide([round_()], authorship=who)

        self.assertEqual((v.kind, v.code), ("stop", "author_mismatch"))

    def test_an_email_differing_only_in_case_is_the_same_identity(self):
        who = self.bound({C1: ("agent", "Agent@Example.invalid")})

        self.assertEqual(who.mismatch, "")

    def test_a_name_differing_only_in_case_is_another_identity(self):
        who = self.bound({C1: ("Agent", "agent@example.invalid")})

        self.assertIn(C1[:12], who.mismatch)

    def test_no_agent_identity_set_stops_a_change_with_session_commits(self):
        who = self.bound({C1: AGENT}, agent=None)

        self.assertIn("agent_git", who.mismatch)

    def test_a_change_with_no_session_commits_needs_no_agent_identity(self):
        who = rr.bind([call(S1, H1)], (C2,), H1, frozenset(), user=frozenset({C2}), authors={}, agent=None)

        self.assertEqual(decide([round_()], authorship=who).kind, "done")

    def test_the_users_commits_are_not_held_to_the_agents_identity(self):
        who = self.bound({C1: AGENT, C2: ("user", "user@example.invalid")}, user=frozenset({C2}))

        self.assertEqual(who.mismatch, "")


class EnforcementLayers(unittest.TestCase):
    def problems(self, **kwargs):
        base = dict(recorders_built=True, ledger_error="", settings={}, settings_name="user", lifted=())
        return [p for p in rr.enforcement_problems(**{**base, **kwargs}) if "is not registered" not in p]

    def test_a_layer_that_disables_all_hooks_is_a_problem(self):
        self.assertEqual(self.problems(layers=[("managed", {"disableAllHooks": True}, "")]),
                         ["managed disables all hooks"])

    def test_a_layer_allowing_managed_hooks_only_is_a_problem(self):
        self.assertIn("managed hooks only", self.problems(layers=[("managed", {"allowManagedHooksOnly": True}, "")])[0])

    def test_a_missing_layer_is_no_problem(self):
        self.assertEqual(self.problems(layers=[("project", None, "")]), [])

    def test_a_hook_file_that_cannot_run_is_a_problem(self):
        self.assertEqual(self.problems(hook_files={"bash-writes.sh": "x is not a file", "guard-paths.sh": ""}),
                         ["the hook bash-writes.sh cannot run: x is not a file"])

    def test_running_from_another_snapshot_than_the_pin_is_a_problem(self):
        self.assertIn("not the pinned base", self.problems(base=("a" * 40, "b" * 40))[0])

    def test_running_from_the_pinned_snapshot_is_no_problem(self):
        self.assertEqual(self.problems(base=("a" * 40, "a" * 40)), [])


class Bind(unittest.TestCase):
    def test_the_session_with_a_call_on_the_head_owns_its_recorded_commits(self):
        who = rr.bind([made(C1, S1), call(S1, H1)], (C1,), H1, frozenset())

        self.assertEqual((who.unbound, who.session), ("", frozenset({C1})))

    def test_calls_from_two_sessions_on_the_loops_heads_leave_it_unbound(self):
        who = rr.bind([call(S1, H1), call(S2, H2)], (C1,), H2, frozenset({H1}))

        self.assertEqual(who.unbound, "more than one session ran this loop")

    def test_a_call_from_an_earlier_loop_on_another_head_is_not_counted(self):
        who = rr.bind([call(S2, H3), call(S1, H1)], (C1,), H1, frozenset())

        self.assertEqual(who.unbound, "")

    def test_a_call_only_on_an_older_head_leaves_the_head_unbound(self):
        who = rr.bind([call(S1, H1)], (C1,), H2, frozenset({H1}))

        self.assertIn("no session call", who.unbound)

    def test_another_sessions_commit_is_not_the_bound_sessions(self):
        who = rr.bind([made(C1, S2), call(S1, H1)], (C1,), H1, frozenset())

        self.assertEqual(who.session, frozenset())


S3 = "3" * 64


def took(session, follows, head=H2, rounds=1):
    return rr.SessionEvent(type="resume", session=session, head=head, follows=follows, rounds=rounds)


class TakingOver(unittest.TestCase):
    """A session the hook let take the loop over owns it, with the commits of the owners before it (ADR 0115)."""

    def bound(self, *events, commits=(C1, C2), head=H2, heads=frozenset({H1})):
        return rr.bind(events, commits, head, heads)

    def test_the_new_owner_is_bound_with_every_owners_commits(self):
        who = self.bound(made(C1, S1), call(S1, H1), took(S2, S1), made(C2, S2), call(S2, H2))

        self.assertEqual((who.unbound, who.session), ("", frozenset({C1, C2})))

    def test_a_third_session_may_take_over_from_the_second(self):
        who = self.bound(made(C1, S1), call(S1, H1), took(S2, S1), call(S2, H1), took(S3, S2), made(C2, S3),
                         call(S3, H2))

        self.assertEqual((who.unbound, who.session), ("", frozenset({C1, C2})))

    def test_a_call_by_the_earlier_owner_after_the_takeover_leaves_it_unbound(self):
        who = self.bound(call(S1, H1), took(S2, S1), call(S2, H2), call(S1, H1))

        self.assertEqual(who.unbound, rr.MANY_SESSIONS)

    def test_the_new_owner_must_itself_call_on_the_head(self):
        who = self.bound(call(S1, H1), call(S1, H2), took(S2, S1))

        self.assertIn("no session call", who.unbound)

    def test_a_commit_the_earlier_owner_makes_after_the_takeover_is_not_counted(self):
        who = self.bound(made(C1, S1), call(S1, H1), took(S2, S1), made(C2, S1), call(S2, H2))

        self.assertEqual(who.session, frozenset({C1}))

    def test_a_commit_by_a_session_that_never_owned_the_loop_is_not_counted(self):
        who = self.bound(made(C1, S3), call(S1, H1), took(S2, S1), made(C2, S2), call(S2, H2))

        self.assertEqual(who.session, frozenset({C2}))

    def test_a_run_that_stopped_before_the_loop_began_is_followed_by_its_commits(self):
        for name, before in (("first", ()), ("after the new session looked", (call(S2, H2),))):
            with self.subTest(name):
                who = self.bound(made(C1, S1), *before, took(S2, S1), made(C2, S2), call(S2, H2), heads=frozenset())

                self.assertEqual((who.unbound, who.session), ("", frozenset({C1, C2})))

    def test_an_owner_taking_in_an_earlier_runs_commits_closes_no_round_of_its_own(self):
        own = rr.ownership([made(C1, S1), call(S2, H2), took(S2, S1)], frozenset({H2}))

        self.assertEqual((own.owner, own.takeovers), (S2, ()))

    def test_whom_a_session_would_follow(self):
        cases = (("the owner", [call(S1, H1)], S1),
                 ("nobody, when it owns the loop", [call(S2, H1)], ""),
                 ("the last run that committed, when nobody owns it", [made(C1, S3), made(C2, S1)], S1),
                 ("a run that committed before it first looked", [made(C1, S1), call(S2, H1)], S1),
                 ("nobody who committed after it began", [call(S2, H1), made(C1, S1)], ""),
                 ("nobody twice", [made(C1, S1), call(S2, H1), took(S2, S1, head=H1)], ""))
        for name, events, follows in cases:
            with self.subTest(name):
                own = rr.ownership(events, frozenset({H1}))

                self.assertEqual(rr.predecessor(events, own, S2), follows)

    def test_a_replaced_session_cannot_take_the_loop_back(self):
        own = rr.ownership([call(S1, H1), took(S2, S1), took(S1, S2)], frozenset({H1}))

        self.assertEqual((own.owner, [t.session for t in own.takeovers]), (S2, [S2]))

    def test_a_takeover_that_does_not_follow_the_owner_changes_nothing(self):
        who = self.bound(call(S1, H1), took(S2, S3), call(S2, H2))

        self.assertEqual(who.unbound, rr.MANY_SESSIONS)


class AbandonedRounds(unittest.TestCase):
    """A round an earlier session left incomplete is closed by a takeover, and still counts (ADR 0115)."""

    def test_the_next_round_is_asked_for_once_the_head_has_moved(self):
        v = decide([round_(submitted={CODE}, abandoned=True)], head=H2)

        self.assertEqual((v.kind, v.code, v.round), ("review", "next_round", 2))

    def test_on_the_same_head_the_round_goes_on(self):
        v = decide([round_(submitted={CODE, TESTS}, abandoned=True)])

        self.assertEqual((v.kind, v.missing, v.round), ("review", (SECURITY,), 1))

    def test_the_round_after_it_decides(self):
        rs = [round_(submitted={CODE}, abandoned=True), round_(number=2, head=H2)]

        v = decide(rs)

        self.assertEqual((v.kind, v.round), ("done", 2))
        self.assertIn("round 1", v.decisions[0])

    def test_a_complete_round_is_judged_as_any_other(self):
        v = decide([round_(found=[finding(severity="high")], abandoned=True)])

        self.assertEqual((v.kind, len(v.to_fix)), ("fix", 1))

    def test_a_finding_fixed_before_it_that_comes_back_after_it_is_still_stuck(self):
        f = finding(severity="high")
        rs = [round_(found=[f]), round_(number=2, head=H2, submitted={CODE}, abandoned=True),
              round_(number=3, head=H3, found=[f])]

        self.assertEqual(decide(rs, run=True).code, "stuck")

    def test_ten_rounds_used_by_an_abandoned_tenth_stop(self):
        heads = [f"{n:040x}" for n in range(1, 11)]
        rs = [round_(number=n, head=h, abandoned=n == 10, submitted={CODE} if n == 10 else None)
              for n, h in enumerate(heads, start=1)]

        v = decide(rs, head=H2)

        self.assertEqual((v.kind, v.code), ("stop", "rounds_used"))

    def test_the_comment_shows_each_judged_round_once_and_none_as_where_the_loop_stopped(self):
        low = finding(severity="low", line=4)
        closed = {"submitted": {CODE}, "abandoned": True}
        for name, rs in (("first", [round_(**closed), round_(number=2, head=H2, found=[low])]),
                         ("between", [round_(found=[finding(line=2)]), round_(number=2, head=H2, **closed),
                                      round_(number=3, head=H3, found=[low])])):
            with self.subTest(name):
                v = decide(rs)
                text = rr.render_comment(rs[-1].head, rs, private=True, verdict=v)

                self.assertEqual(v.kind, "done")
                self.assertEqual((text.count(f"### Round {len(rs)} "), text.count("the loop stopped")), (1, 0))

    def test_the_comment_shows_a_closed_last_rounds_findings_as_open(self):
        rs = [round_(submitted={CODE}, found=[finding(severity="high")], abandoned=True)]

        text = rr.render_comment(H2, rs, private=True, verdict=decide(rs, head=H2))

        self.assertIn("open (the loop stopped)", text)

    def test_a_finding_that_could_not_be_carried_is_named(self):
        rs = [round_(submitted={CODE}, abandoned=True), round_(number=2, head=H2, lost=(("app/x.py", "naming"),))]

        self.assertTrue(any("naming in app/x.py" in d and "round 1" in d for d in decide(rs).decisions))

    def test_what_an_earlier_session_was_told_to_fix_is_still_known(self):
        f = finding(severity="high")
        rs = [round_(found=[f]), round_(number=2, head=H2, submitted={CODE}, abandoned=True)]

        self.assertEqual([x.key for x in rr.told_to_fix(rs)], [f.key])
        self.assertEqual(rr.told_to_fix([]), ())

    def test_a_round_no_takeover_closed_still_stops(self):
        v = decide([round_(submitted={CODE})], head=H2)

        self.assertEqual((v.kind, v.code), ("stop", "head_moved_incomplete"))


class Replay(unittest.TestCase):
    def test_rounds_out_of_order_stop(self):
        self.assertEqual(decide([round_(number=2)]).code, "ledger_order")

    def test_two_rounds_on_one_head_stop(self):
        self.assertEqual(decide([round_(), round_(number=2)]).code, "ledger_order")

    def test_an_earlier_round_left_incomplete_stops(self):
        rs = [round_(submitted={CODE}), round_(number=2, head=H2)]

        self.assertEqual(decide(rs).code, "incomplete_round")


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

    def test_a_selection_of_no_pass_requires_the_fixed_passes(self):
        v = decide([round_(required=(), recorded=set(), submitted=set())])

        self.assertEqual((v.kind, v.missing), ("review", (CODE, SECURITY, TESTS)))

    def test_a_selection_of_no_pass_goes_on_once_the_fixed_passes_ran(self):
        v = decide([round_(required=())])

        self.assertEqual((v.kind, len(v.decisions)), ("done", 1))

    def test_a_failed_triage_runs_the_fixed_passes_and_names_the_decision(self):
        v = decide([round_(triage_failed="fail_closed")])

        self.assertEqual((v.kind, v.decisions),
                         ("done", ("round 1: triage failed (fail_closed); the fixed passes were required with every row "
                                   "it resolved: code-review, security-review, trimtab-review",)))

    def test_a_failed_triage_keeps_every_row_it_resolved(self):
        need = rr.Requirement(all_of=("codebase-design",))

        v = decide([round_(required={need}, triage_failed="fail_closed")])

        self.assertEqual((v.kind, v.missing), ("review", ("codebase-design",)))

    def test_a_failed_triage_still_needs_every_fixed_pass(self):
        v = decide([round_(triage_failed="fail_closed", recorded={CODE}, submitted={CODE})])

        self.assertEqual((v.kind, v.missing), ("review", (SECURITY, TESTS)))

    def test_the_fixed_passes_are_the_plan_runs_three(self):
        from trimtab.planledger import PASSES

        self.assertEqual(rr.FALLBACK_PASSES, frozenset(PASSES))

    def test_a_rows_alternative_meets_it_when_the_recommended_skill_did_not_run(self):
        need = rr.Requirement(all_of=("codebase-design",), any_of=("code-review-and-quality",))
        r = round_(required=FLOOR | {need}, recorded=FLOOR | {"code-review-and-quality"},
                   submitted=FLOOR | {"code-review-and-quality"})

        self.assertEqual(decide([r]).kind, "done")

    def test_a_row_with_neither_its_skill_nor_an_alternative_is_missing(self):
        need = rr.Requirement(all_of=("codebase-design",), any_of=("code-review-and-quality",))

        v = decide([round_(required=FLOOR | {need})])

        self.assertEqual((v.kind, v.missing), ("review", ("codebase-design",)))

    def test_the_head_moving_while_a_round_is_incomplete_stops(self):
        v = decide([round_(submitted={CODE})], head=H2)

        self.assertEqual(v.kind, "stop")
        self.assertIn("incomplete", v.reason)

    def test_a_secret_scan_failure_stops(self):
        v = decide([round_()], scan="the secret scan found a credential")

        self.assertEqual((v.kind, v.reason), ("stop", "secret scan: the secret scan found a credential"))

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

    def test_a_critical_off_the_added_lines_is_filed_and_named_for_the_reviewer(self):
        v = decide([round_(found=[finding(severity="critical", line=4)])])

        self.assertEqual((v.kind, [f.line for f in v.to_file], len(v.decisions)), ("done", [4], 1))

    def test_a_round_with_a_critical_off_the_lines_still_fixes_the_rest(self):
        v = decide([round_(found=[finding(severity="critical", line=4), finding(severity="high", line=2)])])

        self.assertEqual((v.kind, [f.line for f in v.to_fix]), ("fix", [2]))

    def test_the_same_finding_from_two_passes_is_one_finding(self):
        v = decide([round_(found=[finding(skill=CODE), finding(skill=SECURITY)])])

        self.assertEqual(len(v.to_fix), 1)


class LateRounds(unittest.TestCase):
    def rounds(self, last_found, n=4):
        early = [round_(number=i + 1, head=f"{i + 5:040x}",
                        found=[finding(line=1, category=f"c{i}", key=f"k{i}".ljust(64, "0"))])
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

    def test_a_critical_in_round_ten_is_fixed_as_the_last_fix(self):
        v = decide(self.rounds([finding(severity="critical")], n=10))

        self.assertEqual((v.kind, v.code, len(v.to_fix)), ("fix", "fix_final", 1))

    def after_ten(self, *later, touched=None, scan=""):
        """Round ten lists a CRITICAL on FILE:2 to fix; `later` are the commits after round ten's head."""
        rs = self.rounds([finding(severity="critical")], n=10)
        commits = (C1, HEAD, *later)
        return decide(rs, head=later[-1], authorship=mine(*commits), touched=touched, scan=scan)

    def test_a_round_ten_fix_that_changes_its_line_ends_the_loop_unreviewed(self):
        v = self.after_ten(H3, touched={FILE: frozenset({2})})

        self.assertEqual((v.kind, v.round), ("done", 10))
        self.assertIn("stays unreviewed", v.decisions[-1])

    def test_a_round_ten_fix_commit_that_misses_the_line_files_the_finding(self):
        v = self.after_ten(H3, touched={FILE: frozenset({3})})

        self.assertEqual((v.kind, [f.line for f in v.to_file], "was filed" in v.decisions[-1]), ("done", [2], True))

    def test_unread_touched_lines_claim_no_round_ten_fix(self):
        v = self.after_ten(H3)

        self.assertEqual([outcome for _, _, outcome in v.round_ten], ["filed"])

    def test_two_round_ten_findings_sharing_a_key_are_judged_by_their_own_lines(self):
        same = "s" * 64
        rs = self.rounds([finding(severity="critical", line=2, key=same), finding(severity="critical", line=3,
                                                                                  key=same)], n=10)
        v = decide(rs, head=H3, authorship=mine(C1, HEAD, H3), touched={FILE: frozenset({3})})

        text = rr.render_comment(H3, tuple(rs), private=True, verdict=v)

        rows = {line.split("|")[2].strip(): line for line in text.splitlines() if line.startswith("| critical")}
        self.assertEqual(("| filed |" in rows["`app/x.py:2`"], "fixed (unreviewed)" in rows["`app/x.py:3`"]),
                         (True, True))

    def test_a_run_stop_reason_names_no_finding(self):
        v = decide([round_(found=[finding(severity="critical", line=4, category="injection")])], run=True)

        self.assertNotIn("injection", v.reason)

    def test_a_round_ten_head_rewritten_away_stops(self):
        rs = self.rounds([finding(severity="critical")], n=10)

        v = decide(rs, head=H3, authorship=mine(C1, H3), touched={FILE: frozenset({2})})

        self.assertEqual((v.kind, v.code, "no longer on the branch" in v.reason), ("stop", "round_ten_moved", True))

    def test_the_one_commit_after_round_ten_must_be_the_head(self):
        rs = self.rounds([finding(severity="critical")], n=10)

        v = decide(rs, head=H3, authorship=mine(C1, HEAD, H2), touched={FILE: frozenset({2})})

        self.assertEqual(v.code, "round_ten_moved")

    def test_an_unfixed_round_ten_security_finding_is_held_on_a_public_repository(self):
        found = finding(severity="critical", category="injection", rule="SEC-2")
        rs = self.rounds([found], n=10)
        v = decide(rs, head=H3, authorship=mine(C1, HEAD, H3), touched={FILE: frozenset({3})})

        self.assertEqual(rr.hold_unfileable(v, rs, private=False).code, "security_unfileable")

    def test_a_comment_after_round_ten_claims_only_the_fixes_decide_judged_made(self):
        rs = self.rounds([finding(severity="critical"), finding(severity="high", line=3, key="h" * 64)], n=10)
        v = decide(rs, head=H3, authorship=mine(C1, HEAD, H3), touched={FILE: frozenset({2})})

        text = rr.render_comment(H3, tuple(rs), private=True, verdict=v)

        rows = [line for line in text.splitlines() if line.startswith("| critical") or line.startswith("| high")]
        self.assertEqual([("fixed (unreviewed)" in row, "| filed |" in row) for row in rows[-2:]],
                         [(True, False), (False, True)])

    def test_more_than_one_commit_after_round_ten_stops(self):
        v = self.after_ten(H2, H3, touched={FILE: frozenset({2})})

        self.assertEqual((v.kind, v.code), ("stop", "round_ten_moved"))

    def test_round_tens_fixes_still_need_the_secret_scan(self):
        v = self.after_ten(H3, touched={FILE: frozenset({2})}, scan="a credential")

        self.assertEqual(v.code, "secret_scan")

    def test_the_head_moving_after_round_nine_with_fixes_asks_for_round_ten(self):
        v = decide(self.rounds([finding(severity="high")], n=9), head=H3)

        self.assertEqual((v.kind, v.round), ("review", 10))

    def test_more_than_ten_rounds_stop(self):
        rs = [round_(number=i + 1, head=f"{i + 5:040x}", found=[finding(key=f"k{i}".ljust(64, "0"))])
              for i in range(11)]

        self.assertEqual(decide(rs).reason, "more than 10 rounds")

    def test_round_ten_with_nothing_to_fix_ends_the_loop(self):
        v = decide(self.rounds([finding(severity="low")], n=10))

        self.assertEqual((v.kind, v.round), ("done", 10))

    def test_the_head_moving_after_round_ten_stops(self):
        rs = self.rounds([finding(severity="low")], n=10)

        v = decide(rs, head=H3)

        self.assertEqual(v.reason, "round 10 was the last; the head moved after it")


    def test_a_filed_finding_that_comes_back_blocking_is_left_open_for_the_reviewer(self):
        filed = finding(severity="low", line=4, key="l" * 64)
        rs = [round_(found=[filed]), round_(number=2, head=H2, found=[finding(severity="critical", line=4, key="l" * 64)])]

        v = decide(rs)

        self.assertEqual((v.kind, v.to_fix, v.to_file), ("done", (), ()))
        self.assertIn("left open", v.decisions[-1])


class Stuck(unittest.TestCase):
    def test_a_stuck_finding_is_filed_not_fixed_again_and_the_loop_goes_on(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding()])]

        v = decide(rs)

        self.assertEqual((v.kind, len(v.to_file), v.to_fix), ("done", 1, ()))
        self.assertIn("stuck", v.decisions[-1])

    def test_a_finding_that_comes_back_after_its_line_was_edited_is_stuck(self):
        rs = [round_(found=[finding(key="a" * 64)]), round_(number=2, head=H2, found=[finding(key="b" * 64)])]

        self.assertIn("stuck", decide(rs).decisions[-1])

    def test_a_round_with_a_stuck_finding_still_fixes_the_new_one(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding(), finding(line=1, key="n" * 64)])]

        v = decide(rs)

        self.assertEqual(([f.line for f in v.to_fix], [f.line for f in v.to_file]), ([1], [2]))

    def test_a_stuck_finding_that_comes_back_again_is_not_filed_twice(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding(), finding(line=1, key="n" * 64)]),
              round_(number=3, head=H3, found=[finding()])]

        v = decide(rs)

        self.assertEqual((v.kind, v.to_file, v.to_fix), ("done", (), ()))

    def test_a_finding_fixed_in_round_three_that_comes_back_medium_in_round_four_is_stuck(self):
        rs = [round_(number=i + 1, head=f"{i + 5:040x}", found=[finding(severity="low", line=3, category=f"c{i}",
                                                                        key=f"k{i}".ljust(64, "0"))])
              for i in range(2)]
        rs.append(round_(number=3, head=H1, found=[finding(severity="medium")]))
        rs.append(round_(number=4, head=H2, found=[finding(severity="medium")]))

        self.assertIn("stuck", decide(rs).decisions[-1])

    def test_a_different_finding_in_the_next_round_is_not_stuck(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding(category="naming")])]

        self.assertEqual(decide(rs).kind, "fix")


class Decisions(unittest.TestCase):
    """What the loop settles without the user is carried on every later verdict (ADR 0107)."""

    def off_lines_then(self, *later):
        return [round_(found=[finding(severity="critical", line=4, key="o" * 64)]), *later]

    def test_a_decision_from_round_one_is_still_listed_after_a_clean_round_two(self):
        v = decide(self.off_lines_then(round_(number=2, head=H2)))

        self.assertEqual((v.kind, len(v.decisions)), ("done", 1))

    def test_a_decision_is_carried_on_the_next_round_verdict(self):
        v = decide(self.off_lines_then(), head=H2)

        self.assertEqual((v.code, len(v.decisions)), ("next_round", 1))

    def test_a_decision_is_carried_on_a_kept_stop(self):
        v = decide(self.off_lines_then(), breaches=("adds a dependency manifest: requirements.txt",))

        self.assertEqual((v.code, len(v.decisions)), ("fix_limits", 1))

    def test_a_decision_is_carried_while_passes_are_missing(self):
        v = decide(self.off_lines_then(round_(number=2, head=H2, submitted={CODE})))

        self.assertEqual((v.code, len(v.decisions)), ("passes_missing", 1))

    def test_an_off_lines_medium_names_no_decision(self):
        self.assertEqual(decide([round_(found=[finding(severity="medium", line=4)])]).decisions, ())

    def test_a_blocker_filed_off_the_lines_is_not_named_again_when_it_recurs(self):
        again = round_(number=2, head=H2, found=[finding(severity="critical", line=4, key="o" * 64)])

        self.assertEqual(len(decide(self.off_lines_then(again)).decisions), 1)

    def test_a_filed_low_back_high_is_named_once_across_rounds(self):
        rs = [round_(found=[finding(severity="low", line=4, key="l" * 64)])]
        rs += [round_(number=n, head=f"{n + 5:040x}", found=[finding(severity="high", line=4, key="l" * 64)])
               for n in (2, 3)]

        v = decide(rs)

        self.assertEqual([d.startswith("round 2: a filed finding came back high") for d in v.decisions], [True])

    def test_a_filed_finding_whose_line_was_edited_is_still_filed(self):
        rs = [round_(found=[finding(severity="low", line=4, key="a" * 64)]),
              round_(number=2, head=H2, found=[finding(severity="low", line=4, key="b" * 64)])]

        self.assertEqual(decide(rs).to_file, ())


class Unfileable(unittest.TestCase):
    """A security finding due to be filed on a tracker not known to be private stops the loop (RVL-1)."""

    ROUNDS = (round_(found=[finding(skill=SECURITY, severity="medium", line=4, category="injection")]),)

    def hold(self, rounds=ROUNDS, private=False):
        return rr.hold_unfileable(decide(list(rounds)), rounds, private=private)

    def test_it_stops_on_a_repository_not_known_to_be_private(self):
        v = self.hold()

        self.assertEqual((v.kind, v.code, v.to_file), ("stop", "security_unfileable", ()))

    def test_its_reason_names_no_finding(self):
        self.assertNotIn("injection", self.hold().reason)

    def test_a_private_repository_files_it(self):
        self.assertEqual(self.hold(private=True).kind, "done")

    def test_a_plain_finding_to_file_is_not_held(self):
        self.assertEqual(self.hold((round_(found=[finding(severity="medium", line=4, category="naming")]),)).kind,
                         "done")

    def test_the_hold_outlasts_a_clean_round_after_it(self):
        rounds = (*self.ROUNDS, round_(number=2, head=H2))

        self.assertEqual(self.hold(rounds).code, "security_unfileable")

    def test_a_finding_another_pass_called_security_is_held_whichever_copy_is_kept(self):
        plain = finding(severity="medium", line=4, category="naming", key="d" * 64)
        same = finding(skill=SECURITY, severity="medium", line=4, category="injection", key="d" * 64)
        rounds = (round_(found=[plain, same]),)

        self.assertEqual(self.hold(rounds).code, "security_unfileable")


class FiledByLocation(unittest.TestCase):
    def test_a_new_blocker_on_an_added_line_is_not_hidden_by_a_filed_finding_at_that_place(self):
        rs = [round_(found=[finding(severity="medium", line=4, key="a" * 64)]),
              round_(number=2, head=H2, added={FILE: frozenset({1, 2, 3, 4})},
                     found=[finding(severity="high", line=4, key="b" * 64)])]

        self.assertEqual([f.line for f in decide(rs).to_fix], [4])


class SessionDecisionWithholding(unittest.TestCase):
    def test_short_security_words_read_as_security(self):
        self.assertTrue(rr.reads_as_security("kept the old API token in place"))

    def test_a_rule_id_in_any_case_reads_as_security(self):
        self.assertTrue(rr.reads_as_security("followed sec-2.5 here"))

    def test_prose_naming_a_projects_security_rule_reads_as_security(self):
        for rule in ("CT-SEC-LOG-3", "CT-APPSEC-1", "CT-OAUTH2-1", "ct-session-2"):
            with self.subTest(rule):
                self.assertTrue(rr.reads_as_security(f"left {rule} unmet in the export handler"))

        self.assertFalse(rr.reads_as_security("left CT-LAYERING-5 unmet in the export handler"))

    def test_a_security_rule_id_inside_a_longer_word_reads_as_security(self):
        for name in ("SEC-2-compliant", "SEC-2a", "SEC-2.4-style", "CT-SEC-LOG-3-related", "CT-APPSEC-1-style"):
            with self.subTest(name):
                self.assertTrue(rr.reads_as_security(f"left the {name} handling out"))

        self.assertFalse(rr.reads_as_security("kept the CT-LAYERING-5-style split"))

    def test_a_numbered_session_or_branch_is_plain_prose(self):
        for text in ("left for session-2 to decide", "merged fix/session-10 first", "race-1 is the old name"):
            with self.subTest(text):
                self.assertFalse(rr.reads_as_security(text))

    def test_plain_prose_does_not(self):
        self.assertFalse(rr.reads_as_security("kept the author's wording on the session's ADR"))

    def test_a_bare_path_is_masked_on_a_public_repository(self):
        text = rr.render_comment(H1, (round_(),), private=False, decisions=("kept the pin in docker/base.Dockerfile",))

        self.assertNotIn("docker/base.Dockerfile", text)


class TouchedLines(unittest.TestCase):
    def test_a_changed_line_is_touched_on_the_old_side(self):
        patch = "diff --git a/app/x.py b/app/x.py\n--- a/app/x.py\n+++ b/app/x.py\n@@ -2 +2 @@\n-a\n+b\n"

        self.assertEqual(rr.touched_lines(patch), {FILE: frozenset({2})})

    def test_a_pure_insertion_touches_the_lines_either_side(self):
        patch = "diff --git a/app/x.py b/app/x.py\n--- a/app/x.py\n+++ b/app/x.py\n@@ -2,0 +3 @@\n+b\n"

        self.assertEqual(rr.touched_lines(patch), {FILE: frozenset({2, 3})})

    def test_a_new_file_touches_no_old_line(self):
        patch = "diff --git a/app/n.py b/app/n.py\n--- /dev/null\n+++ b/app/n.py\n@@ -0,0 +1 @@\n+b\n"

        self.assertEqual(rr.touched_lines(patch), {})


class Runs(unittest.TestCase):
    """A plan or issue run keeps the judgement stops (ADR 0107): the first point settled stops it, by its code."""

    def test_a_failed_triage_stops_a_run(self):
        self.assertEqual(decide([round_(triage_failed="fail_closed")], run=True).code, "triage_failed")

    def test_a_selection_of_no_pass_stops_a_run(self):
        self.assertEqual(decide([round_(required=(), recorded=(), submitted=())], run=True).code, "no_pass")

    def test_an_off_lines_blocker_stops_a_run(self):
        v = decide([round_(found=[finding(severity="critical", line=4)])], run=True)

        self.assertEqual((v.kind, v.code, v.round), ("stop", "off_scope_blocker", 1))

    def test_a_filed_finding_back_as_a_blocker_stops_a_run(self):
        rs = [round_(found=[finding(severity="low", line=4, key="l" * 64)]),
              round_(number=2, head=H2, found=[finding(severity="high", line=4, key="l" * 64)])]

        self.assertEqual(decide(rs, run=True).code, "filed_blocker")

    def test_a_stuck_finding_stops_a_run(self):
        rs = [round_(found=[finding()]), round_(number=2, head=H2, found=[finding()])]

        self.assertEqual(decide(rs, run=True).code, "stuck")

    def test_a_blocker_in_round_ten_stops_a_run(self):
        rs = [round_(number=i + 1, head=f"{i + 5:040x}", found=[finding(line=1, category=f"c{i}", key=f"k{i}".ljust(64, "0"))])
              for i in range(9)] + [round_(number=10, head=HEAD, found=[finding(severity="critical")])]

        self.assertEqual(decide(rs, run=True).code, "round_ten_finding")

    def test_a_run_with_no_judgement_point_is_judged_as_any_loop(self):
        self.assertEqual(decide([round_(found=[finding()])], run=True).code, "fix")

    def test_a_run_stop_still_lists_the_decisions(self):
        v = decide([round_(found=[finding(severity="critical", line=4)])], run=True)

        self.assertEqual(len(v.decisions), 1)


OLD = "pre-existing"


class OldFindingsInAPlanRun(unittest.TestCase):
    """A CRITICAL or HIGH the merge-base already has, and the change does not make worse, is filed and listed; the
    run goes on (ADR 0112). Everything else keeps the stop."""

    def old(self, line=4, **kw):
        return finding(severity="high", line=line, origin=OLD, **kw)

    def round(self, *found, number=1, head=H1, at_base=((FILE, 4),), **kw):
        return round_(number=number, head=head, found=found, at_base=at_base, **kw)

    def test_it_is_filed_and_the_run_goes_on(self):
        v = decide([self.round(self.old())], run=True, plan=True)

        self.assertEqual((v.kind, [f.line for f in v.to_file]), ("done", [4]))

    def test_it_is_named_as_a_decision_and_listed(self):
        rounds = (self.round(self.old()),)
        v = decide(rounds, run=True, plan=True)

        self.assertEqual(["older than the change" in d for d in v.decisions], [True])
        self.assertEqual([(f.severity, f.line) for f in rr.old_findings(rounds)], [("high", 4)])

    def test_any_other_origin_stops(self):
        for origin in ("introduced", "worsened", "unknown"):
            with self.subTest(origin):
                v = decide([self.round(finding(line=4, origin=origin))], run=True, plan=True)

                self.assertEqual((v.kind, v.code), ("stop", "off_scope_blocker"))

    def test_a_line_not_shown_at_the_merge_base_stops(self):
        v = decide([self.round(self.old(), at_base=())], run=True, plan=True)

        self.assertEqual(v.code, "off_scope_blocker")

    def test_passes_that_disagree_on_the_origin_stop(self):
        for other in ("worsened", "unknown"):
            with self.subTest(other):
                found = (self.old(), finding(severity="low", line=4, skill=TESTS, origin=other))

                self.assertEqual(decide([self.round(*found)], run=True, plan=True).code, "off_scope_blocker")

    def test_another_finding_on_that_line_the_change_caused_stops(self):
        found = (self.old(), finding(severity="low", line=4, category="naming", skill=TESTS, origin="introduced"))

        self.assertEqual(decide([self.round(*found)], run=True, plan=True).code, "off_scope_blocker")

    def test_an_old_finding_never_hides_a_new_one_with_the_same_text(self):
        key = "s" * 64
        for new_line, old_line in ((4, 5), (5, 4)):
            with self.subTest(new_line=new_line):
                found = (finding(line=new_line, key=key, origin="introduced"), self.old(line=old_line, key=key))

                v = decide([self.round(*found, at_base=((FILE, 4), (FILE, 5)))], run=True, plan=True)

                self.assertEqual((v.kind, v.code), ("stop", "off_scope_blocker"))

    def test_two_old_findings_with_the_same_text_are_both_listed(self):
        rounds = (self.round(self.old(line=4, key="s" * 64), self.old(line=5, key="s" * 64),
                             at_base=((FILE, 4), (FILE, 5))),)

        self.assertEqual([f.line for f in rr.old_findings(rounds)], [4, 5])
        self.assertEqual(len(decide(rounds, run=True, plan=True).decisions), 2)

    def test_on_a_line_the_change_adds_it_is_fixed(self):
        v = decide([self.round(self.old(line=2), at_base=((FILE, 2),))], run=True, plan=True)

        self.assertEqual((v.kind, [f.line for f in v.to_fix]), ("fix", [2]))

    def test_raised_again_in_a_later_round_it_does_not_stop(self):
        rs = [self.round(self.old(), finding(line=2)), self.round(self.old(), number=2, head=H2)]

        v = decide(rs, run=True, plan=True)

        self.assertEqual((v.kind, v.to_file), ("done", ()))

    def test_filed_lower_and_back_as_an_old_blocker_it_does_not_stop(self):
        key = "k" * 64
        rs = [self.round(finding(severity="low", line=4, key=key), finding(line=2)),
              self.round(self.old(key=key), number=2, head=H2)]

        v = decide(rs, run=True, plan=True)

        self.assertEqual((v.kind, [f.line for f in rr.old_findings(tuple(rs))]), ("done", [4]))

    def test_worsened_by_a_later_fix_it_stops(self):
        for origin in ("worsened", "introduced", "unknown"):
            with self.subTest(origin):
                rs = [self.round(self.old(), finding(line=2)),
                      self.round(finding(line=4, origin=origin), number=2, head=H2)]

                self.assertEqual(decide(rs, run=True, plan=True).code, "off_scope_blocker")

    def test_worsened_after_its_line_was_rewritten_it_stops(self):
        rs = [self.round(self.old(key="a" * 64), finding(line=2)),
              self.round(finding(line=4, key="b" * 64, origin="worsened"), number=2, head=H2)]

        self.assertEqual(decide(rs, run=True, plan=True).code, "off_scope_blocker")

    def test_on_a_line_a_later_fix_adds_it_is_fixed(self):
        rs = [self.round(self.old(), finding(line=2)),
              self.round(self.old(), number=2, head=H2, added={FILE: frozenset({1, 2, 3, 4})})]

        self.assertEqual([f.line for f in decide(rs, run=True, plan=True).to_fix], [4])

    def test_an_issue_run_keeps_the_stop(self):
        self.assertEqual(decide([self.round(self.old())], run=True).code, "off_scope_blocker")

    def test_a_secret_scan_failure_still_stops(self):
        v = decide([self.round(self.old())], run=True, plan=True, scan="the scan job on the head is fail")

        self.assertEqual(v.code, "secret_scan")

    def test_a_security_one_is_held_on_a_repository_not_known_to_be_private(self):
        rounds = (self.round(self.old(rule="SEC-2")),)

        v = rr.hold_unfileable(decide(rounds, run=True, plan=True), rounds, private=False)

        self.assertEqual((v.kind, v.code, v.to_file), ("stop", "security_unfileable", ()))

    def test_the_comment_lists_it_first(self):
        rounds = (self.round(self.old()),)

        text = rr.render_comment(H1, rounds, private=True, verdict=decide(rounds, run=True, plan=True))

        self.assertLess(text.index("older than the change"), text.index("### Round 1"))


class DocumentationInAPlanRun(unittest.TestCase):
    """A HIGH about documentation the change made out of date, on a line off the change that holds no code, is filed
    and listed; the run goes on (ADR 0115). Everything else keeps the stop."""

    def doc(self, line=4, severity="high", category="documentation", **kw):
        return finding(severity=severity, line=line, category=category, **kw)

    def round(self, *found, number=1, head=H1, prose=((FILE, 4),), **kw):
        return round_(number=number, head=head, found=found, prose=prose, **kw)

    def code(self, *rounds):
        return decide(list(rounds), run=True, plan=True).code

    def test_it_is_filed_at_its_severity_and_listed_and_the_run_goes_on(self):
        rounds = (self.round(self.doc()),)

        v = decide(rounds, run=True, plan=True)

        self.assertEqual((v.kind, [(f.severity, f.line) for f in v.to_file]), ("done", [("high", 4)]))
        self.assertEqual([(f.severity, f.line) for f in rr.documentation_findings(rounds)], [("high", 4)])
        self.assertEqual((["documentation" in d for d in v.decisions], rr.old_findings(rounds)), ([True], ()))

    def test_a_line_not_shown_to_be_prose_stops(self):
        self.assertEqual(self.code(self.round(self.doc(), prose=())), "off_scope_blocker")

    def test_a_critical_stops(self):
        self.assertEqual(self.code(self.round(self.doc(severity="critical"))), "off_scope_blocker")

    def test_another_category_stops(self):
        self.assertEqual(self.code(self.round(self.doc(category="error-handling"))), "off_scope_blocker")

    def test_another_finding_at_that_place_under_another_category_stops(self):
        found = (self.doc(), finding(severity="low", line=4, category="naming", skill=TESTS))

        self.assertEqual(self.code(self.round(*found)), "off_scope_blocker")

    def test_a_security_finding_stops(self):
        for kw in ({"rule": "SEC-2"}, {"skill": SECURITY}):
            with self.subTest(**kw):
                self.assertEqual(self.code(self.round(self.doc(**kw))), "off_scope_blocker")

    def test_on_a_line_the_change_adds_it_is_fixed(self):
        v = decide([self.round(self.doc(line=2), prose=((FILE, 2),))], run=True, plan=True)

        self.assertEqual((v.kind, [f.line for f in v.to_fix]), ("fix", [2]))

    def test_raised_again_it_is_not_filed_again_and_does_not_stop(self):
        rs = [self.round(self.doc(), finding(line=2)), self.round(self.doc(), number=2, head=H2)]

        v = decide(rs, run=True, plan=True)

        self.assertEqual((v.kind, v.to_file), ("done", ()))

    def test_raised_again_as_a_critical_it_stops(self):
        rs = [self.round(self.doc(), finding(line=2)),
              self.round(self.doc(severity="critical"), number=2, head=H2)]

        self.assertEqual(self.code(*rs), "off_scope_blocker")

    def test_on_a_line_a_later_fix_adds_it_is_fixed(self):
        rs = [self.round(self.doc(), finding(line=2)),
              self.round(self.doc(), number=2, head=H2, added={FILE: frozenset({1, 2, 3, 4})})]

        self.assertEqual([f.line for f in decide(rs, run=True, plan=True).to_fix], [4])

    def test_one_that_is_also_older_than_the_change_is_listed_once_as_old(self):
        rounds = (self.round(self.doc(origin=OLD), at_base=((FILE, 4),)),)

        self.assertEqual((decide(rounds, run=True, plan=True).kind, len(rr.old_findings(rounds)),
                          rr.documentation_findings(rounds)), ("done", 1, ()))

    def test_listed_as_documentation_and_back_as_an_older_critical_it_is_listed_as_that(self):
        rs = (self.round(self.doc(), finding(line=2)),
              self.round(self.doc(severity="critical", origin=OLD), number=2, head=H2, at_base=((FILE, 4),)))

        v = decide(rs, run=True, plan=True)

        self.assertEqual(([f.severity for f in rr.old_findings(rs)], rr.documentation_findings(rs)),
                         (["critical"], ()))
        self.assertEqual([("round 2" in d, "critical" in d) for d in v.decisions if "older than" in d], [(True, True)])

    def test_an_older_finding_that_comes_back_at_a_higher_severity_is_listed_at_it(self):
        rs = (self.round(self.doc(origin=OLD), finding(line=2), at_base=((FILE, 4),)),
              self.round(self.doc(severity="critical", origin=OLD), number=2, head=H2, at_base=((FILE, 4),)))

        v = decide(rs, run=True, plan=True)

        self.assertEqual([f.severity for f in rr.old_findings(rs)], ["critical"])
        self.assertEqual(len([d for d in v.decisions if "older than" in d]), 2)

    def test_listed_as_older_and_back_as_made_out_of_date_it_is_listed_as_that_too(self):
        rs = (self.round(self.doc(origin=OLD), finding(line=2), at_base=((FILE, 4),)),
              self.round(self.doc(origin="worsened"), number=2, head=H2, at_base=((FILE, 4),)))

        self.assertEqual((len(rr.old_findings(rs)), len(rr.documentation_findings(rs))), (1, 1))

    def test_an_issue_run_keeps_the_stop(self):
        self.assertEqual(decide([self.round(self.doc())], run=True).code, "off_scope_blocker")


class InScopeMatching(unittest.TestCase):
    def test_a_blocker_with_a_filed_findings_text_on_a_new_added_line_is_fixed(self):
        rs = [round_(found=[finding(severity="critical", line=4, key="t" * 64)]),
              round_(number=2, head=H2, found=[finding(severity="critical", line=1, key="t" * 64)])]

        self.assertEqual([f.line for f in decide(rs).to_fix], [1])

    def test_an_in_scope_finding_at_a_filed_findings_place_is_judged_afresh(self):
        rs = [round_(found=[finding(severity="medium", line=4, key="a" * 64)]),
              round_(number=2, head=H2, added={FILE: frozenset({1, 2, 3, 4})},
                     found=[finding(severity="medium", line=4, key="b" * 64)])]

        self.assertEqual([f.line for f in decide(rs).to_fix], [4])

    def test_a_finding_both_stuck_and_off_the_lines_gets_one_decision(self):
        rs = [round_(found=[finding(severity="critical")]),
              round_(number=2, head=H2, added={FILE: frozenset({1})}, found=[finding(severity="critical")])]

        v = decide(rs)

        self.assertEqual(([d.split(":")[1] for d in v.decisions], len(v.to_file)),
                         ([" a critical finding came back after its fix (stuck) and was filed"], 1))


class Holds(unittest.TestCase):
    SECRET = finding(skill=SECURITY, severity="medium", line=4, category="injection")

    def test_the_hold_keeps_a_stop_already_reached(self):
        rs = (round_(found=[self.SECRET]),)
        v = decide(list(rs), scan="a credential")

        held = rr.hold_unfileable(v, rs, private=False)

        self.assertEqual((held.code, held.to_file, held.decisions[-1][:12]), ("secret_scan", (), "filing held:"))

    def test_a_held_finding_reads_held_not_filed_in_the_comment(self):
        rs = (round_(found=[self.SECRET]),)
        v = rr.hold_unfileable(decide(list(rs)), rs, private=False)

        self.assertIn("| held, not filed |", rr.render_comment(H1, rs, private=False, verdict=v))

    def test_a_decision_naming_a_security_category_reads_as_security(self):
        rs = (round_(found=[self.SECRET]),)

        self.assertTrue(rr.decision_is_security("a finding: injection at (location withheld)", rs))

    def test_a_plain_decision_does_not(self):
        self.assertFalse(rr.decision_is_security("round 1: a naming finding was filed", (round_(),)))


class TouchedEdges(unittest.TestCase):
    HEAD_LINES = "diff --git a/app/x.py b/app/x.py\n--- a/app/x.py\n+++ b/app/x.py\n"

    def test_a_hunk_over_several_old_lines_touches_each(self):
        self.assertEqual(rr.touched_lines(self.HEAD_LINES + "@@ -5,3 +5 @@\n-a\n-b\n-c\n+d\n"),
                         {FILE: frozenset({5, 6, 7})})

    def test_a_removed_line_that_looks_like_a_header_is_content(self):
        self.assertEqual(rr.touched_lines(self.HEAD_LINES + "@@ -2 +2 @@\n--- a/other.py\n+b\n"),
                         {FILE: frozenset({2})})

    def test_a_hunk_header_out_of_shape_decides_nothing(self):
        with self.assertRaises(rr.FactsError):
            rr.touched_lines(self.HEAD_LINES + "@@ -x +2 @@\n")

    def test_a_quoted_path_decides_nothing(self):
        with self.assertRaises(rr.FactsError):
            rr.touched_lines('diff --git "a/x y" "b/x y"\n--- "a/x y"\n+++ "b/x y"\n@@ -1 +1 @@\n')


class DecisionsOnEveryVerdict(unittest.TestCase):
    def test_a_secret_scan_stop_after_round_ten_keeps_its_fix_decision(self):
        rs = [round_(number=i + 1, head=f"{i + 5:040x}", found=[finding(line=1, category=f"c{i}", key=f"k{i}".ljust(64, "0"))])
              for i in range(9)] + [round_(number=10, head=HEAD, found=[finding(severity="critical")])]

        v = decide(rs, head=H3, authorship=mine(C1, HEAD, H3), touched={FILE: frozenset({2})}, scan="a credential")

        self.assertEqual((v.code, "stays unreviewed" in v.decisions[-1]), ("secret_scan", True))

    def test_a_fix_final_verdict_keeps_earlier_decisions(self):
        rs = [round_(found=[finding(severity="critical", line=4, key="o" * 64)])]
        rs += [round_(number=i + 2, head=f"{i + 5:040x}", found=[finding(line=1, category=f"c{i}", key=f"k{i}".ljust(64, "0"))])
               for i in range(8)]
        rs += [round_(number=10, head=HEAD, found=[finding(severity="critical")])]

        v = decide(rs)

        self.assertEqual((v.code, len(v.decisions)), ("fix_final", 1))

    def test_the_comment_lists_a_repeated_decision_once(self):
        rs = (round_(found=[finding(severity="critical", line=4)]),)
        v = decide(list(rs))

        text = rr.render_comment(H1, rs, private=True, verdict=v)

        self.assertEqual(text.count("off the lines the change adds was filed"), 1)

    def test_a_session_decision_naming_a_withheld_category_is_withheld(self):
        rs = (round_(found=[finding(skill=SECURITY, severity="medium", line=4, category="xxe-parsing")]),)

        text = rr.render_comment(H1, rs, private=False, decisions=("kept the xxe-parsing choice per plan",))

        self.assertNotIn("kept the xxe-parsing", text)


class Breaches(unittest.TestCase):
    def test_a_fix_limit_breach_stops_whatever_the_round_says(self):
        v = decide([round_()], breaches=("adds a dependency manifest: requirements.txt",))

        self.assertEqual(v.kind, "stop")
        self.assertIn("requirements.txt", v.reason)


# ---- the fix limits (RVL-1) --------------------------------------------------------------------------------

def check(*changes, files=frozenset({FILE, "app/y.py"}), base_lines=None, thresholds=(), rules_dir=".claude/rules",
          instance_repo=False, branch="fix/x"):
    return rr.check_fixes(changes, files, base_lines or {}, markers=DEFAULT_FIX_MARKERS, thresholds=thresholds,
                          manifests=frozenset(MANIFESTS), rules_dir=rules_dir, instance_repo=instance_repo,
                          branch=branch)


PART = "plan/0001-x/item-01-part1"
OWN_RECORD = "docs/" "plans/progress/0001-x/item-01-part1.md"
OWN_ENTRY = "docs/" "plans/unauthorised/0001-x/item-01-part1-01.md"


class PlanRunRecords(unittest.TestCase):
    """What a plan run must write after each round is not a fix (ADR 0115)."""

    def test_the_parts_own_record_and_a_new_register_entry_are_no_breach(self):
        for change in (Change(OWN_RECORD, "M", ("- round 1 (abcdef1): fixed",), 0),
                       Change(OWN_RECORD, "A", ("## Status",), 0),
                       Change(OWN_RECORD, "M", ("blocked: x",), 1, False, ("part 2",)),
                       Change(OWN_ENTRY, "A", ("# A finding",), 0)):
            with self.subTest(change=change):
                self.assertEqual(check(change, branch=PART), ())

    def test_a_record_that_quotes_a_suppression_marker_is_no_breach(self):
        self.assertEqual(check(Change(OWN_RECORD, "M", ("the finding was `# noqa`",), 0), branch=PART), ())

    def test_every_other_plan_file_still_breaches(self):
        plans = "docs/" "plans/"
        for path in ("progress/0001-x/item-01-part2.md", "progress/0001-x/item-02-part1.md",
                     "progress/0002-y/item-01-part1.md", "authorised/0001-x.md", "authorised/0001-x.writes",
                     "unauthorised/0001-x/item-01-part2-01.md", "unauthorised/0002-y/item-01-part1-01.md",
                     "unauthorised/0001-x/notes.md", "unauthorised/0001-x/sub/item-01-part1-01.md"):
            with self.subTest(path=path):
                self.assertTrue(check(Change(plans + path, "A", ("x",), 0), files=frozenset({plans + path}),
                                      branch=PART))

    def test_an_entry_the_run_did_not_add_and_a_deleted_or_binary_record_still_breach(self):
        for change in (Change(OWN_ENTRY, "M", ("x",), 1), Change(OWN_ENTRY, "D", (), 3),
                       Change(OWN_ENTRY, "A", (), 0, True), Change(OWN_RECORD, "D", (), 3),
                       Change(OWN_RECORD, "M", (), 0, True)):
            with self.subTest(change=change):
                self.assertTrue(check(change, files=frozenset({change.path}), branch=PART))

    def test_off_a_plan_parts_branch_the_same_files_breach(self):
        for branch in ("fix/x", "", "plan/0001-x", "plan/0001-x/item-01"):
            with self.subTest(branch=branch):
                self.assertTrue(check(Change(OWN_RECORD, "M", ("x",), 0), branch=branch))

    def test_a_breach_beside_the_records_is_still_named(self):
        found = check(Change(OWN_RECORD, "M", ("x",), 0), Change("app/other.py", "M", ("x",), 0), branch=PART)

        self.assertEqual(found, ("edits outside the change's files and their tests: app/other.py",))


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
                     "docs/" "plans/authorised/p.md", ".gitleaks.toml", ".trivyignore", ".bandit-allowlist.yml",
                     "AGENTS.md"):
            with self.subTest(path=path):
                self.assertTrue(check(Change(path, "M", ("x",), 0), files=frozenset({path})))

    def test_each_harness_path_under_the_claude_directory_breaches(self):
        for path in ("docs/CODEOWNERS", "app/CLAUDE.md", ".claude/rules/Security.md", ".claude/skills/x/SKILL.md",
                     ".claude/hooks/guard.sh", ".claude/trimtab.json", "review-triage.json", "instance.json"):
            with self.subTest(path=path):
                self.assertTrue(check(Change(path, "M", ("x",), 0), files=frozenset({path})))

    def test_the_projects_own_rules_directory_is_protected(self):
        path = "docs/rules/Pricing.md"

        self.assertTrue(check(Change(path, "M", ("x",), 0), files=frozenset({path}), rules_dir="docs/rules"))

    def test_the_instance_repositorys_own_harness_is_protected_there(self):
        for path in ("rules/ReviewLoop.md", "skills/x/SKILL.md", "agents/a.md", "guards/g.sh", "routines/r.json",
                     "settings.instance.json", "machine.json", "trimtab.json", "HARNESS.md", "write-allowlist",
                     "bootstrap.sh"):
            with self.subTest(path=path):
                self.assertTrue(check(Change(path, "M", ("x",), 0), files=frozenset({path}), instance_repo=True))

    def test_an_app_file_named_like_harness_is_not_protected(self):
        for path in ("app/hooks/x.py", "src/settings.json", "rules/pricing.py", "docs/plan.md", "skills/x.py"):
            with self.subTest(path=path):
                self.assertEqual(check(Change(path, "M", ("x",), 0), files=frozenset({path})), ())

    def test_deleting_a_test_file_the_change_added_breaches(self):
        self.assertTrue(check(Change("tests/test_x.py", "D", (), 3)))

    def test_removing_more_test_definitions_than_it_adds_breaches(self):
        self.assertTrue(check(Change("tests/test_x.py", "M", (), 1, False, ("def test_y():",))))

    def test_lowering_a_threshold_breaches(self):
        found = check(Change("app/y.py", "M", ("fail_under = 70",), 1, False, ("fail_under = 90",)),
                      thresholds=("fail_under",))

        self.assertTrue(found)

    def test_raising_a_threshold_passes(self):
        found = check(Change("app/y.py", "M", ("fail_under = 95",), 1, False, ("fail_under = 90",)),
                      thresholds=("fail_under",))

        self.assertEqual(found, ())

    def test_a_dependency_file_beyond_the_triage_manifests_breaches(self):
        for path in ("requirements-dev.txt", "requirements/base.txt", "Gemfile.lock", "pom.xml", "build.gradle.kts",
                     "composer.json", "app/app.csproj"):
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

    def test_an_added_line_that_starts_like_a_header_stays_in_its_hunk(self):
        patch = ("diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,2 @@\n+++ b/other.py\n+b\n"
                 "@@ -5 +7 @@\n-x\n+y\n")

        self.assertEqual(rr.added_lines(patch), {"x.py": frozenset({1, 2, 7})})

    def test_a_quoted_file_name_fails_rather_than_dropping_the_file(self):
        patch = 'diff --git "a/x y.py" "b/x y.py"\n--- "a/x y.py"\n+++ "b/x y.py"\n@@ -0,0 +1 @@\n+a\n'

        with self.assertRaises(FactsError):
            rr.added_lines(patch)

    def test_a_hunk_with_no_count_adds_one_line(self):
        patch = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -3 +3 @@\n-a\n+b\n"

        self.assertEqual(rr.added_lines(patch), {"x.py": frozenset({3})})

    def test_a_hunk_header_out_of_shape_fails(self):
        patch = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ nonsense @@\n+b\n"

        with self.assertRaises(FactsError):
            rr.added_lines(patch)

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

    def test_a_plugin_security_pass_is_withheld_too(self):
        hist = (round_(found=[finding(skill="plugin:security-review", category="naming",
                                      text="Token logged.", fix="Drop it.")],
                       recorded=FLOOR | {"plugin:security-review"},
                       submitted=FLOOR | {"plugin:security-review"}), round_(number=2, head=H2))

        self.assertNotIn("Token logged", rr.render_comment(H2, hist, private=False))

    def test_a_finding_a_security_pass_also_raised_is_withheld(self):
        same = dict(category="naming", text="Token logged.", fix="Drop it.", key="s" * 64)
        hist = (round_(found=[finding(skill=CODE, **same), finding(skill=SECURITY, severity="low", **same)]),
                round_(number=2, head=H2))

        self.assertNotIn("Token logged", rr.render_comment(H2, hist, private=False))

    def test_a_withheld_finding_shows_no_location_or_rule_either(self):
        hist = (round_(found=[finding(skill=SECURITY, category="injection", path="app/db.py", rule="SEC-2")]),
                round_(number=2, head=H2))

        text = rr.render_comment(H2, hist, private=False)

        self.assertNotIn("app/db.py", text)
        self.assertNotIn("SEC-2", text)

    def test_a_cell_cannot_break_the_table_or_mention_anyone(self):
        hist = (round_(found=[finding(text="a | b @someone", fix="Do x.")]), round_(number=2, head=H2))

        text = rr.render_comment(H2, hist, private=True)

        self.assertIn("a \\| b @\u200bsomeone", text)

    def test_the_comment_lists_the_decisions_for_the_reviewer_the_loops_then_the_sessions(self):
        verdict = rr.Verdict(kind="done", round=1, head=H2, decisions=("round 1: a high finding was filed",))

        text = rr.render_comment(H2, self.history(), private=True, verdict=verdict,
                                 decisions=("kept digest-pinned images out, as the plan's spec deviation",))

        section = text.split("### Decisions for the reviewer", 1)[1]
        self.assertLess(section.index("round 1: a high"), section.index("kept digest-pinned"))

    def test_a_comment_with_no_decisions_has_no_decisions_section(self):
        text = rr.render_comment(H2, self.history(), private=True, verdict=rr.Verdict("done", 1, H2))

        self.assertNotIn("Decisions for the reviewer", text)

    def test_a_decision_on_a_security_finding_is_withheld_on_a_public_repository(self):
        hist = (round_(found=[finding(skill=SECURITY, category="injection", path="app/db.py", line=4)]),
                round_(number=2, head=H2))
        verdict = decide(hist)

        text = rr.render_comment(H2, hist, private=False, verdict=verdict)

        section = text.split("### Decisions for the reviewer", 1)[1]
        self.assertEqual(("app/db.py" in text, "injection" in text, rr.WITHHELD in section), (False, False, True))

    def test_the_comment_ends_with_the_verdict_and_its_reason(self):
        verdict = rr.Verdict(kind="stop", round=1, head=H2, reason="stuck finding: x")

        text = rr.render_comment(H2, self.history(), private=True, verdict=verdict)

        self.assertIn("stop: stuck finding: x", text)

    def test_a_fix_on_the_current_head_is_open_and_one_after_it_unreviewed(self):
        hist = (round_(found=[finding()]),)

        on_head = rr.render_comment(H1, hist, private=True)
        moved = rr.render_comment(H2, hist, private=True)

        self.assertEqual(("| open |" in on_head, "| fixed (unreviewed) |" in moved), (True, True))

    def test_markup_in_a_finding_is_escaped(self):
        hist = (round_(found=[finding(text="<script>x</script> [a](http://e) ![i](http://e) `c` #12")]),
                round_(number=2, head=H2))

        text = rr.render_comment(H2, hist, private=True)

        for raw in ("<script>", "](http", "![", "`c`", " #12"):
            self.assertNotIn(raw, text)

    def test_a_finding_citing_a_projects_security_rule_is_security(self):
        for rule in ("CT-LOGGING-AND-PII-3", "CT-CREDENTIALS-1", "CT-SECURITY-2", "CT-SEC-3", "CT-SEC-LOG-3",
                     "CT-JWT-1", "SEC-2.4", "CT-SESSION-2", "CT-ENCRYPTION-1", "CT-APPSEC-1", "CT-INFOSEC-2", "CT-MFA-1",
                     "CT-LOGIN-1", "CT-OIDC-1", "CT-OAUTH2-1"):
            with self.subTest(rule):
                self.assertTrue(rr.is_security(finding(category="naming", rule=rule)))

        for rule in ("CT-LAYERING-5", "CT-SECTIONS-1", "ENG-7.2", "-"):
            with self.subTest(rule):
                self.assertFalse(rr.is_security(finding(category="naming", rule=rule)))

    def test_a_finding_citing_a_security_rule_is_withheld_whatever_pass_raised_it(self):
        hist = (round_(found=[finding(skill=TESTS, category="logging", rule="SEC-2", text="Token logged.")]),
                round_(number=2, head=H2))

        self.assertNotIn("Token logged", rr.render_comment(H2, hist, private=False))

    def test_a_stop_on_a_withheld_finding_names_no_category_either(self):
        hist = (round_(found=[finding(skill=SECURITY, category="sql-injection")]), round_(number=2, head=H2))
        verdict = rr.Verdict(kind="stop", round=2, head=H2, reason="stuck finding: sql-injection at app/x.py:2")

        text = rr.render_comment(H2, hist, private=False, verdict=verdict)

        self.assertNotIn("sql-injection", text)

    def test_a_trailing_backslash_cannot_escape_the_cell_break(self):
        hist = (round_(found=[finding(text="ends in \\")]), round_(number=2, head=H2))

        text = rr.render_comment(H2, hist, private=True)

        self.assertNotIn("\\ |", text)

    def test_a_plain_finding_is_shown_in_full_on_a_public_repository(self):
        hist = (round_(found=[finding(category="author-attribution", rule="ENG-2", text="Name says little.")]),
                round_(number=2, head=H2))

        self.assertIn("Name says little.", rr.render_comment(H2, hist, private=False))

    def test_bare_links_and_commit_ids_are_not_linked(self):
        hist = (round_(found=[finding(text="see https://e.io www.e.io abcdef1234567")]), round_(number=2, head=H2))

        text = rr.render_comment(H2, hist, private=True)

        for raw in ("https://", "www.e", "abcdef1234567"):
            self.assertNotIn(raw, text)

    def test_the_round_that_stops_the_loop_still_lists_its_findings(self):
        hist = (round_(found=[finding(text="Left open.")], submitted={CODE}),
                round_(number=2, head=H2))
        verdict = rr.decide(H2, hist, mine(), (), scan="")

        text = rr.render_comment(H2, hist, private=True, verdict=verdict)

        self.assertEqual((verdict.code, "| open (the loop stopped) |" in text, "Left open." in text),
                         ("incomplete_round", True, True))

    def test_a_stop_verdict_keeps_the_decisions_settled_before_it(self):
        hist = (round_(found=[finding(severity="critical", line=4)]),)
        verdict = rr.Verdict("stop", 1, H1, code="fix_limits", reason="a fix breaks the limits")

        text = rr.render_comment(H1, hist, private=True, verdict=verdict)

        self.assertIn("off the lines the change adds was filed", text)

    def test_decisions_come_before_the_findings_and_survive_a_full_comment(self):
        many = [finding(severity="low", line=1 + i % 3, category=f"c{i}", key=f"{i:064x}", text="x" * 400,
                        fix="y" * 400) for i in range(200)]
        hist = tuple(round_(number=n + 1, head=f"{n + 5:040x}", found=many) for n in range(3))

        text = rr.render_comment(H2, hist, private=True, decisions=("kept the plan's image pin",))

        self.assertLess(text.index("kept the plan"), text.index("### Round 1"))
        self.assertLess(len(text), rr.MAX_COMMENT_CHARS)

    def test_session_decisions_past_their_budget_are_counted(self):
        text = rr.render_comment(H2, self.history(), private=True, decisions=("d" * 500,) * 60)

        self.assertIn("more decisions were left out", text)

    def test_a_session_decision_that_reads_as_security_is_withheld_on_a_public_repository(self):
        text = rr.render_comment(H2, self.history(), private=False,
                                 decisions=("left the SQL injection in app/db.py as the plan said",))

        self.assertNotIn("app/db.py", text)
        self.assertIn(rr.WITHHELD, text)

    def test_a_session_decision_has_its_location_masked_on_a_public_repository(self):
        text = rr.render_comment(H2, self.history(), private=False, decisions=("kept the pin at Dockerfile:3",))

        self.assertIn("kept the pin at (location withheld)", text)

    def test_emphasis_and_line_breaks_cannot_fake_comment_structure(self):
        text = rr.render_comment(H2, self.history(), private=True, decisions=("**Result:** done\r\n## x_y_",))

        self.assertIn("- &#42;&#42;Result:&#42;&#42; done  &#35;&#35; x&#95;y&#95;\n", text)

    def test_a_comment_past_its_size_bound_says_how_many_findings_it_left_out(self):
        many = [finding(severity="low", line=1 + i % 3, category=f"c{i}", key=f"{i:064x}", text="x" * 400,
                        fix="y" * 400) for i in range(200)]
        hist = tuple(round_(number=n + 1, head=f"{n + 5:040x}", found=many) for n in range(3))

        text = rr.render_comment(H2, hist, private=True)

        self.assertLessEqual(len(text), rr.MAX_COMMENT_CHARS)
        self.assertIn("left out", text)

    def test_security_words_inside_longer_categories_are_withheld(self):
        for category in ("remote-code-execution", "insecure-default", "unauthenticated-endpoint", "sqlinjection",
                         "path-traversal-risk", "Command-Injection", "unsafe-eval", "weak-tls", "hardcoded-key",
                         "missing-sanitisation", "unescaped-output"):
            with self.subTest(category=category):
                hist = (round_(found=[finding(category=category, text="Detail here.")]), round_(number=2, head=H2))
                self.assertNotIn("Detail here.", rr.render_comment(H2, hist, private=False))

    def test_privacy_and_access_categories_are_withheld(self):
        for category in ("pii-logged", "privacy", "idor", "open-redirect", "access-control", "cors", "csp",
                         "dos", "race-condition"):
            with self.subTest(category=category):
                hist = (round_(found=[finding(category=category, text="Detail here.")]), round_(number=2, head=H2))
                self.assertNotIn("Detail here.", rr.render_comment(H2, hist, private=False))

    def test_a_stop_on_a_withheld_finding_does_not_name_its_location(self):
        hist = (round_(found=[finding(skill=SECURITY, path="app/db.py", line=3)]), round_(number=2, head=H2))
        verdict = rr.Verdict(kind="stop", round=2, head=H2, reason="stuck finding: injection at app/db.py:3")

        text = rr.render_comment(H2, hist, private=False, verdict=verdict)

        self.assertNotIn("app/db.py", text)

    def test_the_comment_opens_with_its_marker(self):
        self.assertTrue(rr.render_comment(H2, self.history(), private=True).startswith(rr.COMMENT_MARKER))


class Enforcement(unittest.TestCase):
    def test_guard_paths_must_guard_the_write_tools_too(self):
        settings = {"hooks": {"PreToolUse": [
            {"matcher": "Skill", "hooks": [{"command": "x/hooks/guard-paths.sh"}]},
            {"matcher": "Bash", "hooks": [{"command": "x/hooks/guard-github.sh"}]}],
            "PostToolUse": [{"matcher": "Skill", "hooks": [{"command": "x/hooks/guard-paths.sh"}]},
                            {"matcher": "Bash", "hooks": [{"command": "x/hooks/bash-writes.sh post"}]}]}}

        problems = rr.enforcement_problems(recorders_built=True, ledger_error="", settings=settings,
                                           settings_name="s", lifted=())

        self.assertIn("guard-paths.sh is not registered for PreToolUse Write in s", problems)

    def test_a_matcher_naming_several_tools_registers_each(self):
        hook = [{"command": '"$HOME/.claude/hooks/guard-paths.sh"'}]
        settings = {"hooks": {"PreToolUse": [{"matcher": "Read|Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": hook}]}}

        problems = rr.enforcement_problems(recorders_built=True, ledger_error="", settings=settings,
                                           settings_name="s", lifted=())

        self.assertFalse([p for p in problems if "guard-paths.sh is not registered for PreToolUse Edit" in p])

    def test_settings_that_cannot_be_read_are_named_as_such(self):
        problems = rr.enforcement_problems(recorders_built=True, ledger_error="", settings=None,
                                           settings_name="s.json", lifted=(), settings_error="not JSON")

        self.assertIn("s.json cannot be read: not JSON", problems)


class Imports(unittest.TestCase):
    def test_the_decisions_load_where_a_hook_runs_python_isolated(self):
        root = str(Path(__file__).resolve().parents[2])
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import trimtab.reviewround; "
                "print('yaml' in sys.modules or 'trimtab.guardstate' in sys.modules)")

        out = subprocess.run([sys.executable, "-I", "-S", "-c", code, root], capture_output=True, text=True,
                             check=True).stdout

        self.assertEqual(out.strip(), "False")


if __name__ == "__main__":
    unittest.main()
