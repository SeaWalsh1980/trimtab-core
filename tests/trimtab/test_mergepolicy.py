"""The merge policy (ADR 0086): the approvals file, the globs, CODEOWNERS, a diff judged against them, and the reads.

Each refusal has a test of its own that fails without the guard (the mutation trial in the ADR removes them one at
a time)."""

import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import yaml
from gh_fake import FakeGh, path_of, query_of
from test_scrub import isolated_git_env
from trimtab import mergepolicy, planscope
from trimtab.capture.sources import PER_PAGE, GhApi
from trimtab.mergepolicy import CodeOwners, Judgement, PolicyInputs, ReadError

MERGER = "policy-merger[bot]"
TOKEN = "bot:policy-merger"
AGENT = "the-agent"  # the login test_mergeauthority configures
REPOSITORY = "owner/repo"
EVENTS = f"repos/{REPOSITORY}/issues/events"
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
PLANS = "docs/" + "plans"  # spelt in two parts: the base cites no plans directory
OWNED = CodeOwners(("docs/adr/", PLANS + "/", "/.github/", "/.claude/", "/CODEOWNERS"))
ALLOW = {"purpose": "docs", "paths": ["README.md", "docs/**"],
         "verdict": {"seats": [{"count": 1, "from": [TOKEN]}]}}
CATCH_ALL = {"purpose": "a person", "paths": ["**"],
             "verdict": {"claude": "comments",
                         "seats": [{"count": 1, "from": ["humans", f"!{TOKEN}", f"!{AGENT}"]}]}}


class _Plain(yaml.SafeDumper):
    """A dump that repeats a shared object in full, not as an anchor and an alias, which the policy refuses."""

    def ignore_aliases(self, data):
        return True


def dump(doc):
    return yaml.dump(doc, Dumper=_Plain, sort_keys=False)


def document(*rules, mode="enforce"):
    doc = {"version": 1, "rules": [dict(r) for r in (rules or (ALLOW, CATCH_ALL))]}
    if mode:
        doc["mode"] = mode
    return doc


def policy_of(doc):
    policy, problems = mergepolicy.parse_policy(dump(doc))
    assert policy is not None, problems
    return policy


def change(spec):
    if isinstance(spec, planscope.Change):
        return spec
    return planscope.Change("M", spec, "100644")


def judged(*paths, doc=None, owned=OWNED, owned_problems=(), held=lambda path: False, merger=MERGER, agent=AGENT):
    return mergepolicy.judge(policy_of(doc or document()), owned, list(owned_problems), [change(p) for p in paths],
                             merger, agent, held)


def allow_rule(**changes):
    rule = {**ALLOW, "verdict": {"seats": [{"count": 1, "from": [TOKEN]}]}}
    rule.update(changes)
    return rule


class TheApprovalsFile(unittest.TestCase):
    def test_a_plain_policy_parses(self):
        policy, problems = mergepolicy.parse_policy(dump(document()))

        self.assertEqual((problems, policy.mode, len(policy.rules)), ([], "enforce", 2))

    def assert_refused(self, text, says):
        policy, problems = mergepolicy.parse_policy(text)

        self.assertIsNone(policy)
        self.assertTrue(any(says in p for p in problems), problems)

    def test_a_duplicate_key_is_refused(self):
        self.assert_refused("version: 1\nversion: 1\nrules: []\n", "twice")

    def test_an_anchor_is_refused(self):
        self.assert_refused("version: 1\nrules: &r []\n", "anchor")

    def test_a_merge_key_is_refused(self):
        self.assert_refused("version: 1\nrules: []\nbase: &b {a: 1}\n", "anchor")
        self.assert_refused("version: 1\n<<: {rules: []}\n", "merge key")

    def test_a_second_document_is_refused(self):
        self.assert_refused("version: 1\nrules: []\n---\nversion: 1\n", "not one YAML document")

    def test_text_that_is_not_yaml_is_refused(self):
        self.assert_refused("version: [1\n", "not one YAML document")

    def parses(self, doc):
        policy, problems = mergepolicy.parse_policy(dump(doc))

        self.assertEqual(problems, [])
        return policy

    def test_a_loader_error_says_where_in_the_file_it_is(self):
        policy, problems = mergepolicy.parse_policy("version: [1\n")

        self.assertIsNone(policy)
        self.assertIn("line", problems[0])

    def test_a_top_level_nested_that_is_neither_value_is_refused(self):
        doc = document()
        doc["nested"] = "sideways"

        self.assert_refused(dump(doc), "top-level nested")

    def test_a_top_level_nested_of_inherit_or_overwrite_parses(self):
        for value in ("inherit", "overwrite"):
            doc = document()
            doc["nested"] = value

            self.parses(doc)

    def test_a_rule_nested_that_is_neither_value_is_refused(self):
        self.assert_refused(dump(document(allow_rule(nested="sideways"), CATCH_ALL)), "nested is not one of")

    def test_a_rule_nested_of_inherit_parses(self):
        self.parses(document(allow_rule(nested="inherit"), CATCH_ALL))

    def test_a_rule_that_is_not_a_mapping_is_refused(self):
        self.assert_refused(dump({"version": 1, "rules": ["docs/**"]}), "rule 1 is not a mapping")

    def test_a_rule_with_no_verdict_mapping_is_refused(self):
        self.assert_refused(dump(document(allow_rule(verdict="humans"), CATCH_ALL)), "no verdict mapping")

    def test_a_claude_that_is_not_text_is_refused(self):
        rule = allow_rule(verdict={"claude": 5, "seats": [{"count": 1, "from": [TOKEN]}]})

        self.assert_refused(dump(document(rule, CATCH_ALL)), "claude is not text")

    def test_seats_that_are_not_a_list_are_refused(self):
        self.assert_refused(dump(document(allow_rule(verdict={"seats": "one"}), CATCH_ALL)), "seats is not a list")

    def test_more_seats_than_the_bound_are_refused_and_exactly_the_bound_parses(self):
        seat = {"count": 1, "from": [TOKEN]}

        self.parses(document(allow_rule(verdict={"seats": [seat] * mergepolicy.SEAT_LIMIT}), CATCH_ALL))
        self.assert_refused(dump(document(allow_rule(verdict={"seats": [seat] * (mergepolicy.SEAT_LIMIT + 1)}),
                                          CATCH_ALL)), "seats is not a list")

    def assert_seat_refused(self, seat):
        self.assert_refused(dump(document(allow_rule(verdict={"seats": [seat]}), CATCH_ALL)), "a seat that is not")

    def test_a_seat_count_that_is_text_is_refused(self):
        self.assert_seat_refused({"count": "1", "from": [TOKEN]})

    def test_a_seat_that_is_not_a_mapping_is_refused(self):
        self.assert_seat_refused(TOKEN)

    def test_a_seat_with_no_sources_is_refused(self):
        self.assert_seat_refused({"count": 1, "from": []})

    def test_a_seat_with_more_sources_than_the_bound_is_refused(self):
        self.assert_seat_refused({"count": 1, "from": [f"a{i}" for i in range(mergepolicy.SOURCE_LIMIT + 1)]})

    def test_a_seat_source_that_is_not_text_is_refused(self):
        self.assert_seat_refused({"count": 1, "from": [TOKEN, 7]})

    def test_a_blank_seat_source_is_refused(self):
        self.assert_seat_refused({"count": 1, "from": [TOKEN, "   "]})

    def test_a_seat_source_over_a_hundred_characters_is_refused_and_a_hundred_parses(self):
        self.parses(document(allow_rule(verdict={"seats": [{"count": 1, "from": [TOKEN, "a" * 100]}]}), CATCH_ALL))
        self.assert_seat_refused({"count": 1, "from": [TOKEN, "a" * 101]})

    def assert_paths_refused(self, paths):
        self.assert_refused(dump(document(allow_rule(paths=paths), CATCH_ALL)), "paths is not a list")

    def test_no_paths_are_refused(self):
        self.assert_paths_refused([])

    def test_more_paths_than_the_bound_are_refused_and_exactly_the_bound_parses(self):
        self.parses(document(allow_rule(paths=[f"d{i}/**" for i in range(mergepolicy.PATH_PATTERN_LIMIT)]),
                             CATCH_ALL))
        self.assert_paths_refused([f"d{i}/**" for i in range(mergepolicy.PATH_PATTERN_LIMIT + 1)])

    def test_a_path_that_is_not_text_is_refused(self):
        self.assert_paths_refused(["docs/**", 7])

    def test_an_empty_path_is_refused(self):
        self.assert_paths_refused([""])

    def test_a_pattern_over_the_bound_is_refused_and_exactly_the_bound_parses(self):
        self.parses(document(allow_rule(paths=["a" * mergepolicy.PATTERN_LIMIT]), CATCH_ALL))
        self.assert_paths_refused(["a" * (mergepolicy.PATTERN_LIMIT + 1)])

    def test_text_nested_too_deeply_is_refused_not_raised(self):
        self.assert_refused("a: " + "[" * 5000 + "]" * 5000, "not one YAML document")

    def test_a_policy_of_exactly_the_size_bound_parses_and_one_byte_over_is_refused(self):
        base = dump(document())
        exact = base + "#" * (mergepolicy.FILE_LIMIT - len(base.encode()))

        self.assertEqual(len(exact.encode()), mergepolicy.FILE_LIMIT)
        self.assertEqual(mergepolicy.parse_policy(exact)[1], [])
        self.assert_refused(exact + "#", "bytes")

    def test_exactly_the_rule_bound_parses(self):
        self.parses(document(*([CATCH_ALL] * mergepolicy.RULE_LIMIT)))

    def test_an_impossible_date_is_refused_not_raised(self):
        self.assert_refused("version: 1\nrules: []\npurpose: 2026-13-45\n", "not one YAML document")

    def test_a_tag_the_loader_cannot_read_is_refused_not_raised(self):
        self.assert_refused("version: !!int abc\n", "not one YAML document")
        self.assert_refused("version: !!bool maybe\n", "not one YAML document")

    def test_an_impossible_date_as_a_key_is_refused_not_raised(self):
        self.assert_refused("2026-13-45: 1\n", "not one YAML document")

    def test_a_policy_over_the_size_bound_is_refused(self):
        self.assert_refused("# " + "x" * mergepolicy.FILE_LIMIT, "bytes")

    def test_a_policy_that_is_not_a_mapping_is_refused(self):
        self.assert_refused("- version\n", "not a mapping")

    def test_an_unknown_top_level_key_is_refused(self):
        doc = document()
        doc["armed"] = True

        self.assert_refused(dump(doc), "'armed'")

    def test_an_unknown_rule_key_is_refused(self):
        self.assert_refused(dump(document(allow_rule(override=True), CATCH_ALL)), "'override'")

    def test_an_unknown_verdict_key_is_refused(self):
        self.assert_refused(dump(document(allow_rule(verdict={"merge": True}), CATCH_ALL)), "'merge'")

    def test_another_version_is_refused(self):
        doc = document()
        doc["version"] = 2

        self.assert_refused(dump(doc), "version: 1")

    def test_a_true_for_the_version_is_refused(self):
        doc = document()
        doc["version"] = True

        self.assert_refused(dump(doc), "version: 1")

    def test_a_mode_that_is_neither_enforce_nor_observe_is_refused(self):
        self.assert_refused(dump(document(mode="armed")), "neither")

    def test_no_rules_is_refused(self):
        self.assert_refused("version: 1\nrules: []\n", "rules")

    def test_too_many_rules_are_refused(self):
        rules = [CATCH_ALL] * (mergepolicy.RULE_LIMIT + 1)

        self.assert_refused(dump(document(*rules)), "rules")

    def test_a_seat_of_zero_is_refused(self):
        rule = allow_rule(verdict={"seats": [{"count": 0, "from": [TOKEN]}]})

        self.assert_refused(dump(document(rule, CATCH_ALL)), "seat")

    def test_a_seat_count_of_true_is_refused(self):
        rule = allow_rule(verdict={"seats": [{"count": True, "from": [TOKEN]}]})

        self.assert_refused(dump(document(rule, CATCH_ALL)), "seat")

    def test_a_seat_with_an_unknown_key_is_refused(self):
        rule = allow_rule(verdict={"seats": [{"count": 1, "from": [TOKEN], "also": 1}]})

        self.assert_refused(dump(document(rule, CATCH_ALL)), "seat")

    def test_paths_that_are_not_a_list_of_text_are_refused(self):
        self.assert_refused(dump(document(allow_rule(paths="docs/**"), CATCH_ALL)), "paths")


class Armed(unittest.TestCase):
    def test_enforce_arms_a_policy(self):
        verdict = judged("docs/guide.md")

        self.assertEqual((verdict.problems, verdict.armed, verdict.would_pass, verdict.rules), ((), True, True, (1,)))

    def test_observe_never_passes_but_reports_what_it_would(self):
        verdict = judged("docs/guide.md", doc=document(mode="observe"))

        self.assertEqual((verdict.armed, verdict.would_pass), (False, True))
        self.assertIn("is not armed", verdict.problems[0])

    def test_no_mode_never_passes(self):
        verdict = judged("docs/guide.md", doc=document(mode=""))

        self.assertEqual((verdict.armed, verdict.would_pass), (False, True))
        self.assertIn("absent", verdict.problems[0])

    def test_a_structural_fault_is_not_what_arming_would_cure(self):
        verdict = judged("src/app.py", doc=document(mode="observe"))

        self.assertFalse(verdict.would_pass)


class TheRulesOfTheFile(unittest.TestCase):
    def test_no_allow_rule_is_a_soft_stop(self):
        verdict = judged("docs/guide.md", doc=document(CATCH_ALL))

        self.assertTrue(any("soft stop" in p for p in verdict.problems), verdict.problems)

    def test_no_catch_all_is_refused(self):
        verdict = judged("docs/guide.md", doc=document(ALLOW))

        self.assertTrue(any("`**` alone" in p for p in verdict.problems), verdict.problems)

    def test_a_rule_that_does_not_exclude_the_merger_is_refused(self):
        other = {"paths": ["src/**"], "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{AGENT}"]}]}}

        verdict = judged("docs/guide.md", doc=document(ALLOW, other, CATCH_ALL))

        self.assertTrue(any(f"does not exclude !{TOKEN}" in p for p in verdict.problems), verdict.problems)

    def test_a_rule_that_does_not_exclude_the_agent_is_refused(self):
        other = {"paths": ["src/**"], "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{TOKEN}"]}]}}

        verdict = judged("docs/guide.md", doc=document(ALLOW, other, CATCH_ALL))

        self.assertTrue(any(f"does not exclude !{AGENT}" in p for p in verdict.problems), verdict.problems)

    def test_the_catch_all_must_exclude_both_too(self):
        weak = {**CATCH_ALL, "verdict": {"seats": [{"count": 1, "from": ["humans"]}]}}

        verdict = judged("docs/guide.md", doc=document(ALLOW, weak))

        self.assertTrue(any("does not exclude" in p for p in verdict.problems), verdict.problems)

    def assert_catch_all_refused(self, weak, says):
        verdict = judged("docs/guide.md", doc=document(ALLOW, weak))

        self.assertTrue(any("covers `**` alone but" in p and says in p for p in verdict.problems), verdict.problems)
        self.assertTrue(any("`**` alone, so a path" in p for p in verdict.problems), verdict.problems)
        self.assertFalse(verdict.would_pass)

    def test_a_catch_all_with_a_condition_is_refused(self):
        self.assert_catch_all_refused({**CATCH_ALL, "if": "false"}, "`if`")

    def test_a_catch_all_with_no_seat_is_refused(self):
        self.assert_catch_all_refused({**CATCH_ALL, "verdict": {"claude": "comments"}}, "no seat")

    def test_a_catch_all_where_the_model_fills_a_seat_is_refused(self):
        weak = {**CATCH_ALL, "verdict": {"claude": "approves", "seats": CATCH_ALL["verdict"]["seats"]}}

        self.assert_catch_all_refused(weak, "model")

    def assert_syntax_refused(self, pattern):
        other = {"paths": [pattern], "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{TOKEN}",
                                                                                 f"!{AGENT}"]}]}}

        verdict = judged("docs/guide.md", doc=document(ALLOW, other, CATCH_ALL))

        self.assertTrue(any("syntax this module does not read" in p for p in verdict.problems), verdict.problems)
        self.assertFalse(verdict.would_pass)

    def test_another_rules_brace_set_is_refused(self):
        self.assert_syntax_refused("src/{api,web}/**")

    def test_another_rules_negation_is_refused(self):
        self.assert_syntax_refused("!docs/*")

    def test_another_rules_extended_glob_is_refused(self):
        self.assert_syntax_refused("docs/@(a|b)/*")

    def test_another_rules_pattern_with_a_space_is_refused(self):
        self.assert_syntax_refused("docs/a b.md")

    def test_another_rules_escape_is_refused(self):
        self.assert_syntax_refused("docs/a\\*b")

    def test_another_rules_class_is_read_as_any_character_and_not_refused(self):
        other = {"paths": ["src/[ab]*"], "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{TOKEN}",
                                                                                     f"!{AGENT}"]}]}}

        self.assertEqual(judged("docs/guide.md", doc=document(ALLOW, other, CATCH_ALL)).problems, ())

    def test_an_exclusion_is_matched_without_case(self):
        loose = {**CATCH_ALL, "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{TOKEN.upper()}",
                                                                          f"!{AGENT.lower()}"]}]}}

        self.assertEqual(judged("docs/guide.md", doc=document(ALLOW, loose)).problems, ())

    def assert_not_an_allow_rule(self, rule, says):
        verdict = judged("docs/guide.md", doc=document(rule, CATCH_ALL))

        self.assertTrue(any("not a plain allow rule" in p and says in p for p in verdict.problems), verdict.problems)

    def test_an_allow_rule_with_a_condition_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(**{"if": "pr.files < 5"}), "`if`")

    def test_an_allow_rule_where_the_model_fills_a_seat_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(verdict={"claude": "approves",
                                                          "seats": [{"count": 1, "from": [TOKEN]}]}), "model")

    def test_an_allow_rule_of_two_seats_is_refused(self):
        seat = {"count": 1, "from": [TOKEN]}

        self.assert_not_an_allow_rule(allow_rule(verdict={"seats": [seat, seat]}), "one seat of one")

    def test_an_allow_rule_for_two_approvals_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(verdict={"seats": [{"count": 2, "from": [TOKEN]}]}), "one seat of one")

    def test_an_allow_rule_that_names_another_source_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(verdict={"seats": [{"count": 1, "from": [TOKEN, "humans"]}]}),
                                      "besides")

    def test_an_allow_rule_over_the_whole_tree_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["**"]), "whole tree")

    def test_an_allow_rule_starting_with_a_wildcard_segment_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["**/*.md"]), "whole tree")

    def test_an_allow_rule_of_one_wildcard_directory_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["*/**"]), "whole tree")

    def test_an_allow_rule_of_wildcard_directories_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["*/*/**"]), "whole tree")

    def test_an_allow_rule_of_a_one_character_wildcard_directory_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["?/**"]), "whole tree")

    def test_an_allow_rule_of_a_bare_star_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["*"]), "whole tree")

    def test_an_allow_rule_naming_a_root_file_by_a_suffix_is_kept(self):
        self.assertEqual(judged("NOTES.md", doc=document(allow_rule(paths=["*.md"]), CATCH_ALL)).problems, ())

    def test_an_allow_rule_with_a_class_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["docs/[ab]/*"]), "plain glob")

    def test_an_allow_rule_with_a_dot_segment_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["docs/../src/*"]), "`..`")

    def test_an_allow_rule_with_a_negation_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["!docs/*"]), "plain glob")

    def test_an_allow_rule_with_a_partial_double_star_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["docs/a**b"]), "`**`")

    def test_an_allow_rule_with_too_many_double_stars_is_refused(self):
        self.assert_not_an_allow_rule(allow_rule(paths=["a/**/b/**/c/**/d/**/e"]), "`**`")

    def test_a_bad_merger_login_is_refused(self):
        verdict = judged("docs/guide.md", merger="bad name!")

        self.assertIn("not an App login", verdict.problems[0])

    def test_no_agent_login_is_refused(self):
        verdict = judged("docs/guide.md", agent="")

        self.assertTrue(any("no agent login" in p for p in verdict.problems), verdict.problems)

    def test_the_verdict_does_not_depend_on_the_order_of_the_rules(self):
        other = {"paths": ["src/**"], "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{TOKEN}",
                                                                                  f"!{AGENT}"]}]}}
        forward = judged("docs/guide.md", "src/app.py", doc=document(ALLOW, other, CATCH_ALL))
        backward = judged("docs/guide.md", "src/app.py", doc=document(CATCH_ALL, other, ALLOW))

        self.assertEqual(set(forward.problems), set(backward.problems))


class TheChangedPaths(unittest.TestCase):
    def assert_refused(self, *paths, says, **kwargs):
        verdict = judged(*paths, **kwargs)

        self.assertEqual(len(verdict.problems), 1, verdict.problems)
        self.assertIn(says, verdict.problems[0])

    def test_a_docs_edit_and_the_readme_pass(self):
        self.assertEqual(judged("docs/guide.md", "README.md").problems, ())

    def test_a_deleted_doc_passes(self):
        gone = planscope.Change("D", "docs/old.md", "000000")

        self.assertEqual(judged(gone).problems, ())

    def test_a_path_no_allow_rule_covers_is_refused(self):
        self.assert_refused("src/app.py", says="no allow rule")

    def test_a_path_another_rule_also_names_is_refused(self):
        other = {"paths": ["docs/guide.md"], "verdict": {"seats": [{"count": 1, "from": ["humans", f"!{TOKEN}",
                                                                                         f"!{AGENT}"]}]}}

        self.assert_refused("docs/guide.md", doc=document(ALLOW, other, CATCH_ALL), says="another rule also names")

    def test_an_admin_only_path_is_refused(self):
        self.assert_refused("docs/guide.md", held=lambda path: True, says="admin-only")

    def test_an_adr_is_refused_though_the_policy_covers_it(self):
        self.assert_refused("docs/adr/records.md", owned=CodeOwners(("nothing/",)), says="ADR or a plan")

    def test_a_plan_is_refused_though_the_policy_covers_it(self):
        self.assert_refused(PLANS + "/progress/x.md", owned=CodeOwners(("nothing/",)), says="ADR or a plan")

    def test_an_adr_in_another_case_is_refused(self):
        self.assert_refused("Docs/ADR/records.md", owned=CodeOwners(("nothing/",)), says="ADR or a plan")

    def test_a_path_codeowners_owns_is_refused(self):
        self.assert_refused("docs/guide.md", owned=CodeOwners(("docs/guide.md",)), says="CODEOWNERS owns")

    def test_a_symlink_is_refused(self):
        self.assert_refused(planscope.Change("M", "docs/link.md", "120000"), says="not a plain file edit")

    def test_a_submodule_is_refused(self):
        self.assert_refused(planscope.Change("A", "docs/sub", "160000"), says="not a plain file edit")

    def test_a_type_change_is_refused(self):
        self.assert_refused(planscope.Change("T", "docs/a.md", "100644"), says="not a plain file edit")

    def test_a_dotfile_under_a_wildcard_is_refused(self):
        self.assert_refused("docs/.hidden.md", says="no allow rule")

    def test_a_path_in_another_case_is_refused(self):
        self.assert_refused("Docs/guide.md", says="no allow rule")

    def test_a_path_over_the_length_bound_is_refused(self):
        self.assert_refused("docs/" + "a" * mergepolicy.PATH_LIMIT, says="characters")

    def test_a_path_of_exactly_the_length_bound_passes(self):
        path = "docs/" + "a" * (mergepolicy.PATH_LIMIT - len("docs/"))

        self.assertEqual((len(path), judged(path).problems), (mergepolicy.PATH_LIMIT, ()))

    def test_a_pr_that_changes_nothing_is_refused(self):
        self.assert_refused(says="changes no path")

    def test_codeowners_problems_are_carried(self):
        verdict = judged("docs/guide.md", owned=None, owned_problems=["no CODEOWNERS at the base commit"])

        self.assertEqual(verdict.problems, ("no CODEOWNERS at the base commit",))

    def test_every_refused_path_is_named_once_per_reason(self):
        verdict = judged("src/a.py", "src/b.py", "src/c.py", "src/d.py", "src/e.py", "src/f.py")

        self.assertEqual(len(verdict.problems), 1)
        self.assertIn("and 1 more", verdict.problems[0])

    def test_a_path_with_a_newline_is_printed_escaped(self):
        verdict = judged("src/a\nb.py")

        self.assertNotIn("\n", verdict.problems[0])


class TheGlobs(unittest.TestCase):
    def test_a_double_star_directory_may_match_no_segment(self):
        self.assertTrue(mergepolicy.wide("a/**/b", "a/b"))
        self.assertTrue(mergepolicy.wide("**/x", "x"))

    def test_a_double_star_directory_still_matches_a_deeper_path(self):
        self.assertTrue(mergepolicy.wide("a/**/b", "a/c/d/b"))

    def test_a_pattern_does_not_match_a_different_path(self):
        self.assertFalse(mergepolicy.wide("a/**/b", "a/c"))

    def test_a_wide_pattern_without_a_slash_matches_at_any_depth(self):
        self.assertTrue(mergepolicy.wide("*.md", "docs/deep/a.md"))

    def test_a_wide_pattern_opening_with_a_slash_is_anchored(self):
        self.assertEqual((mergepolicy.wide("/src/", "src/x"), mergepolicy.wide("/src/", "a/src/x")), (True, False))

    def test_a_wide_pattern_ignores_case(self):
        self.assertTrue(mergepolicy.wide("DOCS/ADR/", "docs/adr/x"))

    def test_a_wide_pattern_reads_a_class_as_any_character(self):
        self.assertTrue(mergepolicy.wide("docs/[ab]dr/", "docs/zdr/x"))

    def test_a_wide_pattern_takes_in_what_is_beneath_a_name(self):
        self.assertTrue(mergepolicy.wide("docs", "docs/a/b.md"))

    def test_a_wide_star_reaches_a_dotfile(self):
        self.assertTrue(mergepolicy.wide("docs/*", "docs/.hidden"))

    def test_a_pathological_pattern_is_matched_in_time(self):
        self.assertFalse(mergepolicy.wide("*a" * 40 + "b", "a" * 400))

    def test_an_allow_pattern_is_anchored_and_stays_in_its_segment(self):
        self.assertEqual((mergepolicy.narrow("docs/*.md", "docs/a.md"), mergepolicy.narrow("docs/*.md", "docs/x/a.md"),
                          mergepolicy.narrow("docs/*.md", "other/docs/a.md")), (True, False, False))

    def test_an_allow_double_star_reaches_any_depth_below_its_folder(self):
        self.assertEqual((mergepolicy.narrow("docs/**", "docs/a/b/c.md"), mergepolicy.narrow("docs/**", "docs")),
                         (True, False))

    def test_an_allow_double_star_between_folders_may_match_none(self):
        self.assertTrue(mergepolicy.narrow("docs/**/x.md", "docs/x.md"))

    def test_an_allow_wildcard_never_reaches_a_dotfile(self):
        self.assertEqual((mergepolicy.narrow("docs/*", "docs/.hidden"), mergepolicy.narrow("docs/**", "docs/.d/a.md"),
                          mergepolicy.narrow("docs/.*", "docs/.hidden")), (False, False, True))

    def test_an_allow_pattern_is_case_sensitive(self):
        self.assertFalse(mergepolicy.narrow("README.md", "readme.md"))

    def test_an_allow_pattern_with_a_trailing_slash_takes_the_contents(self):
        self.assertEqual((mergepolicy.narrow("docs/", "docs/a.md"), mergepolicy.narrow("docs/", "docs")),
                         (True, False))

    def test_an_allow_question_mark_is_one_character(self):
        self.assertEqual((mergepolicy.narrow("docs/a?c.md", "docs/abc.md"),
                          mergepolicy.narrow("docs/a?c.md", "docs/abbc.md")), (True, False))


class TheAllowPatternRules(unittest.TestCase):
    def test_a_plain_pattern_is_allowed(self):
        self.assertEqual([mergepolicy.narrow_problem(p) for p in ("docs/**", "README.md", "docs/", "*.md")],
                         [""] * 4)

    def test_an_empty_pattern_is_refused(self):
        self.assertIn("plain glob", mergepolicy.narrow_problem(""))

    def test_a_pattern_over_the_length_bound_is_refused_and_exactly_the_bound_is_allowed(self):
        self.assertEqual(mergepolicy.narrow_problem("a" * mergepolicy.PATTERN_LIMIT), "")
        self.assertIn("plain glob", mergepolicy.narrow_problem("a" * (mergepolicy.PATTERN_LIMIT + 1)))

    def test_a_bare_star_is_refused(self):
        self.assertIn("whole tree", mergepolicy.narrow_problem("*"))

    def test_an_empty_segment_is_refused(self):
        self.assertIn("empty", mergepolicy.narrow_problem("docs//a"))
        self.assertIn("empty", mergepolicy.narrow_problem("docs//"))

    def test_a_dot_segment_is_refused_wherever_it_is(self):
        for pattern in ("./docs", "docs/./a", "docs/.", "docs/../a"):
            with self.subTest(pattern=pattern):
                self.assertIn("`.` or `..`", mergepolicy.narrow_problem(pattern))


class TheCodeOwners(unittest.TestCase):
    PATH = mergepolicy.CODEOWNERS_PATHS[0]
    LIST = ("/.github/ @owner\n/.claude/ @owner\n/CODEOWNERS @owner\n/docs/adr/ @owner  # records\n"
            + PLANS + "/ @owner\n")

    def parse(self, text, path=None):
        path = path or self.PATH
        return mergepolicy.parse_codeowners({path: text}, frozenset({path}))

    def test_an_exclusion_list_parses(self):
        owned, problems = self.parse(self.LIST)

        self.assertEqual(problems, [])
        self.assertTrue(owned.owns("docs/adr/records.md"))
        self.assertFalse(owned.owns("docs/guide.md"))

    def test_the_union_of_every_file_is_read(self):
        files = {self.PATH: self.LIST, "docs/CODEOWNERS": "docs/legal/ @lawyer\n"}

        owned, problems = mergepolicy.parse_codeowners(files, frozenset(files))

        self.assertEqual(problems, [])
        self.assertTrue(owned.owns("docs/legal/x.md"))

    def test_none_at_all_is_refused(self):
        owned, problems = mergepolicy.parse_codeowners({}, frozenset())

        self.assertIsNone(owned)
        self.assertIn("no CODEOWNERS", problems[0])

    def test_a_file_that_is_not_a_regular_file_is_refused(self):
        owned, problems = mergepolicy.parse_codeowners({self.PATH: None}, frozenset({self.PATH}))

        self.assertIsNone(owned)
        self.assertIn("not a regular file", problems[0])

    def test_a_line_with_no_owner_is_refused(self):
        owned, problems = self.parse(self.LIST + "docs/\n")

        self.assertIsNone(owned)
        self.assertIn("names no owner", problems[0])

    def test_an_owner_that_is_no_account_is_refused(self):
        owned, problems = self.parse(self.LIST + "docs/guide.md owner\n")

        self.assertIsNone(owned)
        self.assertIn("names no owner", problems[0])

    def test_a_section_is_refused(self):
        owned, problems = self.parse("[Docs]\n" + self.LIST)

        self.assertIsNone(owned)
        self.assertIn("section", problems[0])

    def test_a_negation_is_refused(self):
        owned, problems = self.parse(self.LIST + "!docs/guide.md @owner\n")

        self.assertIsNone(owned)
        self.assertIn("negation", problems[0])

    def test_an_escape_is_refused(self):
        owned, problems = self.parse(self.LIST + "docs/a\\ b.md @owner\n")

        self.assertIsNone(owned)
        self.assertIn("escape", problems[0])

    def test_a_list_that_owns_nothing_of_the_controls_is_refused(self):
        owned, problems = self.parse("src/ @owner\n")

        self.assertIsNone(owned)
        self.assertTrue(all("not an exclusion list" in p for p in problems))

    def test_a_list_that_owns_every_path_is_one_and_leaves_nothing_eligible(self):
        owned, problems = self.parse("* @owner\n")

        self.assertEqual(problems, [])
        self.assertEqual(judged("docs/guide.md", owned=owned).problems[0].split(":")[0],
                         "the PR changes a path CODEOWNERS owns")

    def test_a_file_of_exactly_the_line_bound_is_read_and_one_line_more_is_refused(self):
        padding = "#\n" * (mergepolicy.CODEOWNERS_LINES - self.LIST.count("\n"))
        exact = self.LIST + padding

        self.assertEqual(exact.count("\n"), mergepolicy.CODEOWNERS_LINES)
        self.assertEqual(self.parse(exact)[1], [])
        owned, problems = self.parse(exact + "#\n")
        self.assertIsNone(owned)
        self.assertIn("too long", problems[0])

    def test_a_file_over_the_size_bound_is_refused(self):
        owned, problems = self.parse("# " + "x" * mergepolicy.FILE_LIMIT)

        self.assertIsNone(owned)
        self.assertIn("too long", problems[0])


def inputs(policy=None, siblings=(), codeowners=None):
    """PolicyInputs for a base holding the given texts."""
    path = TheCodeOwners.PATH
    owners = TheCodeOwners.LIST if codeowners is None else codeowners
    present = {mergepolicy.POLICY_PATH, path} if policy is not None else {path}
    return PolicyInputs(policy, frozenset(present), tuple(siblings), {path: owners})


POLICY = dump(document())


def tp_observe():
    return dump(document(mode="observe"))


class TheBaseJudgedWhole(unittest.TestCase):
    def assess(self, base):
        return mergepolicy.assess(base, [change("docs/guide.md")], MERGER, AGENT, lambda path: False)

    def test_a_base_with_a_policy_and_an_exclusion_list_passes(self):
        self.assertEqual(self.assess(inputs(POLICY)), Judgement((), True, (1,), True))

    def test_no_approvals_file_at_the_base_is_refused(self):
        verdict = self.assess(inputs())

        self.assertEqual(verdict.problems[0], f"no {mergepolicy.POLICY_PATH} at the base commit")
        self.assertFalse(verdict.would_pass)

    def test_an_approvals_file_that_is_not_a_regular_file_is_refused(self):
        base = inputs(POLICY)
        base = PolicyInputs(None, base.present, base.siblings, base.codeowners)

        self.assertIn("not a regular file", self.assess(base).problems[0])

    def test_another_approvals_file_closes_the_route(self):
        verdict = self.assess(inputs(POLICY, siblings=[".claude/approvals.yml"]))

        self.assertIn("another approvals file", verdict.problems[0])
        self.assertFalse(verdict.would_pass)

    def test_a_stray_sibling_does_not_change_what_the_files_own_mode_says(self):
        verdict = self.assess(inputs(POLICY, siblings=[".claude/approvals.yml"]))

        self.assertEqual((verdict.armed, verdict.would_pass), (True, False))

    def test_a_stray_sibling_beside_an_observe_file_reads_as_not_armed(self):
        verdict = self.assess(inputs(tp_observe(), siblings=[".claude/approvals.yml"]))

        self.assertEqual(verdict.armed, False)

    def test_a_policy_that_does_not_parse_is_refused(self):
        verdict = self.assess(inputs("rules: ["))

        self.assertIn("not one YAML document", verdict.problems[0])

    def test_a_broken_exclusion_list_is_refused(self):
        verdict = self.assess(inputs(POLICY, codeowners="src/ @owner\n"))

        self.assertTrue(any("not an exclusion list" in p for p in verdict.problems), verdict.problems)
        self.assertFalse(verdict.would_pass)


class ReadsTheBase(unittest.TestCase):
    """Real git: what the base commit holds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.repo = root / "repo"
        env = isolated_git_env({k: v for k, v in os.environ.items() if k != "TRIMTAB_INSTANCE"}, root)
        env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self):
        for args in (("add", "-A"), ("commit", "-q", "-m", "base")):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True).stdout.strip()

    def test_the_policy_and_the_exclusion_list_are_read_from_the_commit(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write(TheCodeOwners.PATH, TheCodeOwners.LIST)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual((read.policy, read.siblings, read.codeowners[TheCodeOwners.PATH]),
                         (POLICY, (), TheCodeOwners.LIST))
        self.assertEqual(read.present, frozenset({mergepolicy.POLICY_PATH, TheCodeOwners.PATH}))

    def test_a_working_tree_edit_is_not_read(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        base = self.commit()
        self.write(mergepolicy.POLICY_PATH, "version: 1\n")

        self.assertEqual(mergepolicy.read_policy_inputs(str(self.repo), base).policy, POLICY)

    def test_a_base_with_no_policy_reads_none_and_none_present(self):
        self.write("README.md", "x\n")

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual((read.policy, read.present, read.siblings), (None, frozenset(), ()))

    def test_another_approvals_file_is_a_sibling(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write(".claude/approvals.yml", POLICY)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual(read.siblings, (".claude/approvals.yml",))

    def test_an_approvals_file_in_another_case_is_a_sibling(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write(".claude/Approvals.yaml", POLICY)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual(read.siblings, (".claude/Approvals.yaml",))

    def test_a_nested_approvals_file_is_a_sibling(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write("docs/.claude/approvals.yaml", POLICY)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual(read.siblings, ("docs/.claude/approvals.yaml",))

    def test_an_approvals_file_with_no_extension_is_a_sibling(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write(".claude/approvals", POLICY)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual(read.siblings, (".claude/approvals",))

    def test_a_folder_named_approvals_is_a_sibling(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write(".claude/approvals/policy.yaml", POLICY)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual(read.siblings, (".claude/approvals/policy.yaml",))

    def test_other_files_are_not_siblings(self):
        self.write(mergepolicy.POLICY_PATH, POLICY)
        self.write(".claude/notes.md", "x\n")
        self.write("docs/approvals.md", "x\n")

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual(read.siblings, ())

    def test_a_tree_of_exactly_the_bound_is_listed_and_one_path_over_is_an_error(self):
        for name in ("a.md", "b.md", "c.md"):
            self.write(name, "x\n")
        base = self.commit()

        self.assertEqual(planscope.all_names(str(self.repo), base, 3), ("a.md", "b.md", "c.md"))
        with self.assertRaises(planscope.PlanScopeError):
            planscope.all_names(str(self.repo), base, 2)

    def test_a_tree_with_more_paths_than_can_be_read_is_an_error(self):
        self.write("a.md", "x\n")
        base = self.commit()

        with mock.patch.object(mergepolicy, "TREE_LIMIT", 0), self.assertRaises(ReadError):
            mergepolicy.read_policy_inputs(str(self.repo), base)

    def test_a_policy_that_is_a_symlink_reads_as_none_but_present(self):
        (self.repo / ".claude").mkdir()
        os.symlink("../elsewhere", self.repo / mergepolicy.POLICY_PATH)

        read = mergepolicy.read_policy_inputs(str(self.repo), self.commit())

        self.assertEqual((read.policy, mergepolicy.POLICY_PATH in read.present), (None, True))

    def test_an_unknown_commit_is_an_error(self):
        self.write("README.md", "x\n")
        self.commit()

        with self.assertRaises(ReadError):
            mergepolicy.read_policy_inputs(str(self.repo), "d" * 40)


def event(kind, login, minutes_ago, now=NOW):
    return {"event": kind, "actor": {"login": login} if login else None,
            "created_at": (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def merged(minutes_ago, login=MERGER):
    return event("merged", login, minutes_ago)


def counted(*pages, now=NOW, merger=MERGER):
    gh = FakeGh({EVENTS: [json.dumps(page) for page in pages]})
    return mergepolicy.read_merge_events(GhApi(gh), REPOSITORY, merger, now), gh


class TheMergeCount(unittest.TestCase):
    def test_only_the_mergers_merges_in_the_window_count(self):
        page = [merged(10), merged(20, "someone-else"), event("labeled", MERGER, 30), merged(40),
                merged(25 * 60), merged(26 * 60)]

        self.assertEqual(counted(page)[0], 2)

    def test_the_login_is_matched_without_case(self):
        self.assertEqual(counted([merged(10, MERGER.upper())])[0], 1)

    def test_an_event_with_no_actor_is_not_the_mergers(self):
        self.assertEqual(counted([event("merged", None, 10)])[0], 0)

    def test_an_event_just_inside_the_window_counts_and_just_outside_does_not(self):
        self.assertEqual(counted([merged(24 * 60 - 1), merged(24 * 60 + 1)])[0], 1)

    def test_an_event_at_exactly_twenty_four_hours_counts_and_one_second_older_does_not(self):
        self.assertEqual(counted([merged(24 * 60)])[0], 1)
        self.assertEqual(counted([merged(24 * 60 + 1 / 60)])[0], 0)

    def test_a_full_page_followed_by_an_empty_one_is_all_there_is(self):
        full = [merged(m) for m in range(1, PER_PAGE + 1)]

        count, gh = counted(full, [])

        self.assertEqual((count, len(gh.calls)), (PER_PAGE, 2))

    def assert_row_is_an_error(self, row):
        with self.assertRaises(ReadError):
            counted([row])

    def test_an_event_name_that_is_not_text_is_an_error(self):
        self.assert_row_is_an_error({**merged(10), "event": 5})

    def test_an_actor_login_that_is_not_text_is_an_error(self):
        self.assert_row_is_an_error({**merged(10), "actor": {"login": 7}})

    def test_an_actor_that_is_not_a_mapping_is_an_error(self):
        self.assert_row_is_an_error({**merged(10), "actor": "the-merger"})

    def test_a_timestamp_with_an_offset_is_an_error(self):
        self.assert_row_is_an_error({**merged(10), "created_at": "2026-12-01T10:00:00+00:00"})

    def test_a_timestamp_with_fractional_seconds_is_an_error(self):
        self.assert_row_is_an_error({**merged(10), "created_at": "2026-12-01T10:00:00.123Z"})

    def test_a_row_that_is_not_a_mapping_is_an_error(self):
        self.assert_row_is_an_error("merged")

    def test_every_page_of_the_window_is_read(self):
        first = [merged(m) for m in range(1, 101)]

        count, gh = counted(first, [merged(200)])

        self.assertEqual(count, 101)
        self.assertEqual([query_of(a)["page"] for a in gh.argvs()], ["1", "2"])

    def test_reading_stops_at_the_first_event_older_than_the_window(self):
        page = [merged(m) for m in range(1, PER_PAGE)] + [merged(26 * 60)]

        count, gh = counted(page)

        self.assertEqual((len(gh.calls), count), (1, PER_PAGE - 1))

    def test_a_window_with_more_events_than_can_be_read_is_an_error(self):
        gh = FakeGh({EVENTS: json.dumps([event("labeled", "a", 5)] * PER_PAGE)})

        with self.assertRaises(ReadError):
            mergepolicy.read_merge_events(GhApi(gh), REPOSITORY, MERGER, NOW)
        self.assertEqual(len(gh.calls), mergepolicy.EVENT_PAGES)

    def test_a_list_that_is_not_newest_first_is_an_error(self):
        with self.assertRaises(ReadError):
            counted([merged(10), merged(20), merged(5)])

    def test_a_row_without_a_time_is_an_error(self):
        with self.assertRaises(ReadError):
            counted([{"event": "merged", "actor": {"login": MERGER}}])

    def test_an_answer_that_is_not_a_list_is_an_error(self):
        gh = FakeGh({EVENTS: json.dumps({"message": "no"})})

        with self.assertRaises(ReadError):
            mergepolicy.read_merge_events(GhApi(gh), REPOSITORY, MERGER, NOW)

    def test_a_failed_call_is_an_error(self):
        gh = FakeGh(returncode=1, stderr="HTTP 500")

        with self.assertRaises(ReadError):
            mergepolicy.read_merge_events(GhApi(gh), REPOSITORY, MERGER, NOW)

    def test_a_clock_with_no_timezone_is_an_error(self):
        with self.assertRaises(ReadError):
            counted([merged(10)], now=datetime(2026, 12, 1, 12, 0, 0))

    def test_the_read_is_of_the_repositorys_events_only(self):
        _, gh = counted([merged(10)])

        self.assertEqual([path_of(a) for a in gh.argvs()], [EVENTS])


class TheLimit(unittest.TestCase):
    def test_one_below_the_limit_may_merge(self):
        self.assertEqual(mergepolicy.limit_problems(mergepolicy.MERGE_LIMIT - 1), [])

    def test_the_limit_itself_may_not(self):
        self.assertIn("limit is 20", mergepolicy.limit_problems(mergepolicy.MERGE_LIMIT)[0])

    def test_the_limit_is_twenty_in_twenty_four_hours(self):
        self.assertEqual((mergepolicy.MERGE_LIMIT, mergepolicy.WINDOW), (20, timedelta(hours=24)))

    def test_the_bot_name_is_the_login_without_its_suffix(self):
        self.assertEqual((mergepolicy.bot_token("policy-merger[bot]"), mergepolicy.bot_token("policy-merger")),
                         (TOKEN, TOKEN))

    def test_a_login_that_is_no_app_name_has_no_token(self):
        self.assertEqual([mergepolicy.bot_token(x) for x in ("", "a b", "a;b", "-a", "a/b", "[bot]")], [None] * 6)


if __name__ == "__main__":
    unittest.main()
