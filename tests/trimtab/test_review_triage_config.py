"""review-triage.json: what the instance may say, and what a run does with it (ADR 0085).

The file adds rows and names skills; it never lowers the AGW-2 floor. Every
fault in it fails a run closed, and `trimtab instance --check` rejects it.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __name__ == "__main__":  # run as a script: import the package from this checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:  # sibling modules when run from tests/trimtab; the package form from the repository root
    import cli_fixture
    from instance_fixture import env_for, make_instance
    from parametrized import build_tests, parametrize, raises
    from review_triage_fixture import CONFIG, DOCUMENT, HARNESS_IDS, text
    from test_review_triage import CHECKOUT, FLOOR, World, chosen, diff, run_main
except ModuleNotFoundError:
    from tests.trimtab import cli_fixture
    from tests.trimtab.instance_fixture import env_for, make_instance
    from tests.trimtab.parametrized import build_tests, parametrize, raises
    from tests.trimtab.review_triage_fixture import CONFIG, DOCUMENT, HARNESS_IDS, text
    from tests.trimtab.test_review_triage import CHECKOUT, FLOOR, World, chosen, diff, run_main
from trimtab import review_triage as triage
from trimtab import review_triage_config as config
from trimtab import roots

TRIMTAB = roots.code_root() / "bin" / "trimtab"
BAD = config.TriageConfigError


def doc(**changes):
    return text(**changes)


def parses(raw):
    return config.parse(raw, HARNESS_IDS)


# --- what the file may hold ---------------------------------------------------------------------------


def test_the_table_the_move_began_from_is_a_valid_file_covering_every_item():
    assert CONFIG.uncovered() == []
    assert CONFIG.skills("5").recommended == ("trimtab-reviewer", "mattpocock-skills:codebase-design")


@parametrize("row", ["1a", "2", "3", "4", "6"])
def test_a_floor_row_cannot_be_named(row):
    rows = {**DOCUMENT["rows"], row: {"recommended": ["code-review"]}}

    with raises(BAD, "floor row"):
        parses(doc(rows=rows))


def test_row_1a_cannot_carry_an_alternative_that_would_never_be_used():
    with raises(BAD, "floor row"):
        parses(doc(rows={"1a": {"alternatives": ["some-other-review"]}}))


@parametrize("version", [0, 2, "1", True, None, 1.5])
def test_a_schema_version_other_than_1_is_an_error(version):
    with raises(BAD, "schema_version"):
        parses(json.dumps({**DOCUMENT, "schema_version": version}))


@parametrize("raw", [
    "not json", "", "[]", "null", '"text"', "{",
    '{"schema_version": 1, "rows": {}}',
    '{"schema_version": 1, "rows": {}, "items": {}, "extra": 1}',
    '{"schema_version": 1, "rows": [], "items": {}}',
    '{"schema_version": 1, "rows": {}, "items": []}',
])
def test_a_file_of_the_wrong_shape_is_an_error(raw):
    with raises(BAD):
        parses(raw)


@parametrize("raw", [
    '{"schema_version": 1, "schema_version": 1, "rows": {}, "items": {}}',
    '{"schema_version": 1, "rows": {"5": {"recommended": []}, "5": {}}, "items": {}}',
    '{"schema_version": 1, "rows": {}, "items": {"SEC": ["6"], "SEC": []}}',
])
def test_a_duplicate_key_is_an_error_where_it_sits(raw):
    with raises(BAD, "duplicate key"):
        parses(raw)


@parametrize("name", ["Upper", "-lead", "has space", "sl/ash", "", "x" * 65, "ünï", "a;b"])
def test_a_skill_name_outside_the_fixed_pattern_is_an_error(name):
    with raises(BAD, "skill name"):
        parses(doc(rows={"7": {"recommended": [name]}}))


@parametrize("value", ["a-skill", None, 7, {"a": 1}, [1], ["a", "a"], ["s%d" % n for n in range(9)]])
def test_a_skill_list_must_be_a_short_list_of_distinct_names(value):
    with raises(BAD):
        parses(doc(rows={"7": {"recommended": value}}))


def test_a_skill_cannot_be_both_recommended_and_its_own_alternative():
    with raises(BAD, "both"):
        parses(doc(rows={"7": {"recommended": ["x"], "alternatives": ["x"]}}))


@parametrize("rows", [{"99": {}}, {"7": {"unknown": []}}, {"7": []}, {"7": "skill"}])
def test_an_unknown_row_or_row_key_is_an_error(rows):
    with raises(BAD):
        parses(doc(rows=rows))


@parametrize("key", ["ZZZ", "SEC-99", "sec", "SEC-", "ENG-6.9", "S", "", "SE"])
def test_an_items_key_that_is_no_harness_prefix_or_id_is_an_error(key):
    with raises(BAD, "HARNESS.md"):
        parses(doc(items={**DOCUMENT["items"], key: ["6"]}))


@parametrize("value", [["99"], ["a"], [6], "6", None, ["6", "6"], ["6"] * 9])
def test_an_items_value_must_be_distinct_known_rows(value):
    with raises(BAD):
        parses(doc(items={**DOCUMENT["items"], "SEC": value}))


def test_a_file_over_64_kib_is_an_error():
    big = doc(rows={"7": {"recommended": ["x"]}}, items={**DOCUMENT["items"]})
    padded = big[:-1] + ', "schema_version_": "' + "a" * config.MAX_BYTES + '"}'

    with raises(BAD, "larger"):
        parses(padded)


def test_an_id_key_covers_its_sub_items_and_a_prefix_key_covers_the_prefix():
    c = parses(doc(items={**DOCUMENT["items"], "SEC-7": ["6", "3"]}))

    assert c.rows_for("SEC-7") == ("6", "3")      # the ID
    assert c.rows_for("ENG-6.2") == ("10",)        # its major
    assert c.rows_for("SEC-2.1") == ("6",)         # its prefix
    assert c.rows_for("ZZZ-1") is None


def test_an_item_no_key_covers_is_reported_by_name():
    items = {k: v for k, v in DOCUMENT["items"].items() if k != "TST"}

    c = parses(doc(items=items))

    assert c.uncovered() == ["TST-1", "TST-2", "TST-3", "TST-4"]


# --- a run with the file ---------------------------------------------------------------------------------


def test_a_file_that_maps_nothing_leaves_the_diff_signals(capsys):
    empty = parses(doc(rows={}, items={k: [] for k in DOCUMENT["items"]}))

    _rc, report, _e = run_main([], World(d=diff("docs/guide.md"), config=empty), capsys)

    assert report["fail_closed"] is False and chosen(report) == {"14"}


def test_the_file_decides_which_row_an_item_selects_and_the_skill_answering_it(capsys):
    custom = parses(doc(rows={"13": {"recommended": ["my-infra-review"]}},
                        items={**DOCUMENT["items"], "SEC": ["13"]}))
    world = World(d=diff("app/a.py"), config=custom)

    _rc, report, _e = run_main(["--items", "SEC-7"], world, capsys)

    by_row = {e["row"]: e for e in report["selected"]}
    assert by_row["13"]["skills"] == ["my-infra-review"]
    assert report["config"] == "loaded" and report["fail_closed"] is False


def test_an_item_the_instance_no_longer_lists_is_unmapped_and_fails_closed():
    fewer = config.parse(text(), HARNESS_IDS - {"SEC-7"})

    sel = triage.select(diff("app/a.py"), fewer, ["SEC-7"])

    assert sel.fail_closed and sel.unmapped == ["SEC-7"]


def test_a_listed_item_no_key_covers_is_unmapped_and_fails_closed():
    items = {k: v for k, v in DOCUMENT["items"].items() if k != "TST"}
    gap = parses(doc(items=items))

    sel = triage.select(diff("app/a.py"), gap, ["TST-2"])

    assert sel.fail_closed and sel.unmapped == ["TST-2"]


def test_a_row_with_no_skill_configured_is_named_as_a_gap_and_never_skipped_silently(capsys):
    bare = parses(doc(rows={}))

    _rc, report, _e = run_main(["--add", "7"], World(config=bare), capsys)

    gap = [u for u in report["unresolved_skills"] if u["row"] == "7"]
    assert gap and gap[0]["how"] == "unconfigured"


# --- a run with no file, or a bad one --------------------------------------------------------------------


def test_an_instance_with_no_file_runs_the_floor_only_and_that_is_no_error(capsys):
    world = World(d=diff("app/a.py", "docs/a.md", added=["subprocess.run(x)"]), config=None)

    rc, report, err = run_main([], world, capsys)

    assert rc == 0 and err == ""
    assert report["config"] == "absent" and report["fail_closed"] is False and "error" not in report
    assert chosen(report) == FLOOR and report["floor"] is True


def test_an_instance_with_no_file_shows_the_items_it_was_given_and_says_none_were_mapped(capsys):
    world = World(config=None, files={"i.txt": "- id: SEC-2.5\n  why: x\n"})

    rc, report, _e = run_main(["--items-file", "i.txt", "--items", "ARC-3"], world, capsys)

    assert rc == 0 and report["fail_closed"] is False and chosen(report) == FLOOR
    assert report["items"] == ["ARC-3", "SEC-2.5"] and report["items_not_mapped"] == 2


def test_the_comment_of_a_no_file_run_counts_the_items_it_did_not_map(capsys):
    world = World(config=None)

    _rc, report, _e = run_main(["--items", "SEC-2.5"], world, capsys)

    assert "- items: 1 given, none mapped to a row (no config)" in triage.render_comment(report)


def test_an_instance_with_no_file_fails_closed_when_no_items_input_is_given(capsys):
    world = World(config=None)

    _rc, report, _e = run_main([], world, capsys, default_items=False)

    assert report["fail_closed"] is True and FLOOR <= chosen(report)
    assert any("no items input" in u for u in report["unmapped"])


def test_an_instance_with_no_file_fails_closed_on_a_mangled_items_file(capsys):
    world = World(config=None, files={"i.txt": "- SEC-2.5\n"})

    _rc, report, _e = run_main(["--items-file", "i.txt"], world, capsys)

    assert report["fail_closed"] is True and FLOOR <= chosen(report)
    assert any(u.startswith("line 1:") for u in report["unmapped"])


def test_an_instance_with_no_file_fails_closed_on_an_unreadable_items_file(capsys):
    world = World(config=None)

    _rc, report, _e = run_main(["--items-file", "missing.txt"], world, capsys)

    assert report["fail_closed"] is True and "--items-file missing.txt" in report["error"]
    assert FLOOR <= chosen(report)


def test_an_instance_with_no_file_names_a_row_the_operator_added_as_a_gap(capsys):
    world = World(config=None)

    _rc, report, _e = run_main(["--add", "7"], world, capsys)

    gap = [u for u in report["unresolved_skills"] if u["row"] == "7"]
    assert gap and gap[0]["how"] == "unconfigured" and FLOOR <= chosen(report)


def test_all_on_an_instance_with_no_file_selects_every_row_and_names_every_gap(capsys):
    world = World(config=None)

    _rc, report, _e = run_main(["--all"], world, capsys)

    every_row = {"1a", "1b", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13",
                 "14", "15", "16"}
    assert chosen(report) == every_row
    unconfigured = {u["row"] for u in report["unresolved_skills"] if u["how"] == "unconfigured"}
    assert unconfigured == every_row - FLOOR


def test_the_count_of_items_not_mapped_counts_each_id_once(capsys):
    world = World(config=None, files={"i.txt": "- id: SEC-2.5\n- id: ARC-3\n"})

    _rc, report, _e = run_main(["--items", "SEC-2.5", "--items-file", "i.txt"], world, capsys)

    assert report["items_not_mapped"] == 2


def test_a_no_file_run_with_good_and_bad_item_lines_fails_closed_and_still_counts_the_good(capsys):
    world = World(config=None, files={"i.txt": "- id: ARC-3\n- SEC-2.5\n"})

    _rc, report, _e = run_main(["--items-file", "i.txt"], world, capsys)

    assert report["fail_closed"] is True and report["items_not_mapped"] == 1
    assert "- items: 1 given, none mapped to a row (no config)" in triage.render_comment(report)


def test_a_no_file_run_with_no_valid_item_has_no_items_line(capsys):
    world = World(config=None)

    _rc, report, _e = run_main(["--items", "none"], world, capsys)

    assert "items_not_mapped" not in report
    assert "none mapped to a row" not in triage.render_comment(report)


def test_a_no_file_comment_says_the_diff_was_not_scanned_and_spec_was_ignored(capsys):
    world = World(config=None)

    _rc, report, _e = run_main(["--spec"], world, capsys)

    text = triage.render_comment(report)
    assert "--spec was ignored" in text and "line count only" in text


@parametrize("argv, files, problem", [
    (["--items-file", "e.txt"], {"e.txt": ""}, "items file is empty"),
    (["--items", ""], {}, "--items has no item IDs"),
])
def test_a_no_file_run_fails_closed_on_an_empty_items_input(argv, files, problem, capsys):
    world = World(config=None, files=files)

    _rc, report, _e = run_main(argv, world, capsys)

    assert report["fail_closed"] is True and any(problem in u for u in report["unmapped"])


def test_a_no_file_run_fails_closed_on_an_items_file_that_is_not_utf8(capsys):
    class Latin1(World):
        def _read(self, path):
            raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    _rc, report, _e = run_main(["--items-file", "p.txt"], Latin1(config=None), capsys)

    assert report["fail_closed"] is True and "not UTF-8" in report["error"]


def test_a_config_read_from_the_checkout_under_review_is_said_so_in_the_report(capsys):
    world = World(instance_dir=CHECKOUT + "/instance")

    _rc, report, _e = run_main([], world, capsys)

    assert report["config_in_reviewed_tree"] is True and report["fail_closed"] is False
    assert chosen(report) >= {"1a", "2"}
    assert "config read from the checkout under review" in triage.render_comment(report)


def test_a_config_read_from_outside_the_checkout_carries_no_such_note(capsys):
    world = World(instance_dir="/elsewhere/instance")

    _rc, report, _e = run_main([], world, capsys)

    assert "config_in_reviewed_tree" not in report


def test_an_instance_with_no_file_still_runs_the_floor_when_nothing_changed(capsys):
    world = World(d=diff(), config=None)

    _rc, report, _e = run_main([], world, capsys)

    assert FLOOR <= chosen(report)


@parametrize("raw", [
    "not json", '{"schema_version": 2, "rows": {}, "items": {}}',
    '{"schema_version": 1, "rows": {"6": {}}, "items": {}}',
    '{"schema_version": 1, "rows": {}, "items": {"ZZZ": []}}',
    '{"schema_version": 1, "rows": {}, "items": {}, "extra": 1}',
    '{"schema_version": 1, "schema_version": 1, "rows": {}, "items": {}}',
])
def test_every_fault_in_the_file_fails_a_run_closed_with_the_floor_and_the_reason(raw, capsys):
    try:
        parses(raw)
    except BAD as err:
        failure = err
    world = World(d=diff("docs/guide.md"), config_error=failure)

    rc, report, err_text = run_main([], world, capsys)

    assert rc == 0 and report["fail_closed"] is True and report["floor"] is True
    assert str(failure) in report["error"] and "failing closed" in err_text
    assert FLOOR <= chosen(report)


def test_a_failed_config_load_does_not_widen_or_narrow_what_the_operator_asked_for(capsys):
    world = World(config_error=BAD("review-triage.json is not JSON"))

    _rc, report, _e = run_main(["--add", "7"], world, capsys)

    assert "7" in chosen(report) and FLOOR <= chosen(report)


# --- reading the instance's file ---------------------------------------------------------------------------


class InstanceFiles(unittest.TestCase):
    """The default edge: TRIMTAB_INSTANCE, HARNESS.md and review-triage.json on disk."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.inst = make_instance(Path(self.tmp.name), harness=True)
        self.file = self.inst / config.FILE
        self.fixture_ids = config.harness_ids(self.inst)

    def write(self, data):
        self.file.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def valid(self):
        return {"schema_version": 1, "rows": {}, "items": {"TST": [], "NRM": []}}

    def test_no_file_loads_as_none(self):
        self.assertIsNone(config.load(self.inst))

    def test_a_valid_file_loads_against_the_instances_harness_ids(self):
        self.write(self.valid())

        loaded = config.load(self.inst)

        self.assertEqual(loaded.harness_ids, self.fixture_ids)
        self.assertEqual(loaded.uncovered(), [])

    def test_a_symlink_is_refused(self):
        (self.inst / "elsewhere.json").write_text(json.dumps(self.valid()))
        self.file.symlink_to(self.inst / "elsewhere.json")

        with self.assertRaisesRegex(BAD, "regular file"):
            config.load(self.inst)

    def test_a_file_that_is_not_utf8_is_refused(self):
        self.file.write_bytes(b'{"schema_version": 1, "x": "\xff"}')

        with self.assertRaisesRegex(BAD, "UTF-8"):
            config.load(self.inst)

    def test_an_oversize_file_is_refused_without_reading_it_all(self):
        self.file.write_bytes(b" " * (config.MAX_BYTES + 10))

        with self.assertRaisesRegex(BAD, "larger"):
            config.load(self.inst)

    def test_a_missing_harness_index_is_an_error_not_an_empty_set(self):
        self.write(self.valid())
        (self.inst / "HARNESS.md").unlink()

        with self.assertRaisesRegex(BAD, "HARNESS.md"):
            config.load(self.inst)

    def test_check_accepts_an_instance_with_no_file(self):
        self.assertIsNone(config.check(self.inst))

    def test_a_dangling_symlink_is_refused_not_read_as_no_file(self):
        self.file.symlink_to(self.inst / "nowhere.json")

        with self.assertRaisesRegex(BAD, "regular file"):
            config.load(self.inst)

    def test_a_fault_examining_the_file_is_an_error_not_no_file(self):
        with mock.patch.object(os, "lstat", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(BAD, "cannot be examined"):
                config.load(self.inst)

    def test_a_fault_reading_the_file_is_an_error(self):
        self.write(self.valid())

        with mock.patch.object(Path, "open", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(BAD, "cannot be read"):
                config.load(self.inst)

    def test_a_harness_index_listing_no_items_is_an_error(self):
        self.write(self.valid())
        (self.inst / "HARNESS.md").write_text("# nothing listed\n", encoding="utf-8")

        with self.assertRaisesRegex(BAD, "lists no items"):
            config.load(self.inst)

    def test_a_harness_index_that_is_not_utf8_is_an_error(self):
        self.write(self.valid())
        (self.inst / "HARNESS.md").write_bytes(b"\xff\xfe")

        with self.assertRaisesRegex(BAD, "cannot be read"):
            config.load(self.inst)

    def test_check_counts_the_items_beyond_the_ten_it_names(self):
        ids = [f"ZZ-{n}" for n in range(1, 13)]
        (self.inst / "HARNESS.md").write_text(
            "".join(f"| `{i}` | x |\n" for i in ids), encoding="utf-8")
        self.write({"schema_version": 1, "rows": {}, "items": {"ZZ-1": []}})

        with self.assertRaisesRegex(BAD, "ZZ-2.*and 1 more"):
            config.check(self.inst)

    def test_check_names_the_items_no_key_covers(self):
        self.write({**self.valid(), "items": {"TST": []}})

        with self.assertRaisesRegex(BAD, "NRM-1"):
            config.check(self.inst)

    def test_the_default_edge_reads_the_instance_the_environment_names(self):
        self.write(self.valid())
        old = os.environ.get(roots.ENV)
        self.addCleanup(lambda: os.environ.__setitem__(roots.ENV, old) if old is not None
                        else os.environ.pop(roots.ENV, None))
        os.environ[roots.ENV] = str(self.inst)

        self.assertIsNotNone(triage.load_instance_config())

    def test_no_instance_named_is_an_error_a_run_fails_closed_on(self):
        old = os.environ.pop(roots.ENV, None)
        if old is not None:
            self.addCleanup(os.environ.__setitem__, roots.ENV, old)

        with self.assertRaisesRegex(BAD, "no instance"):
            triage.load_instance_config()


class InstanceCheckCommand(unittest.TestCase):
    """`trimtab instance --check` at the process boundary."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.inst = make_instance(Path(self.tmp.name), harness=True)
        (self.inst / "consumers.json").write_text(json.dumps({"consumers": [{"repo": "o/r"}]}))

    def check(self):
        return cli_fixture.run([str(TRIMTAB), "instance", "--check", "--instance", str(self.inst)],
                              capture_output=True, text=True, env=env_for(None))

    def test_an_instance_without_the_file_passes_and_says_triage_runs_the_floor_only(self):
        done = self.check()

        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("floor only", done.stdout)

    def test_an_invalid_file_fails_naming_it(self):
        (self.inst / config.FILE).write_text("{}")

        done = self.check()

        self.assertEqual(done.returncode, 2)
        self.assertIn(config.FILE, done.stderr)

    def test_a_file_that_leaves_a_harness_item_uncovered_fails_naming_the_item(self):
        (self.inst / config.FILE).write_text(json.dumps(
            {"schema_version": 1, "rows": {}, "items": {"TST": []}}))

        done = self.check()

        self.assertEqual(done.returncode, 2)
        self.assertIn("NRM-1", done.stderr)

    def test_a_file_covering_every_item_passes(self):
        (self.inst / config.FILE).write_text(json.dumps(
            {"schema_version": 1, "rows": {}, "items": {"TST": [], "NRM": []}}))

        done = self.check()

        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_review_triage_command_runs_the_floor_for_an_instance_with_no_file(self):
        env = env_for(self.inst)

        done = cli_fixture.run([str(TRIMTAB), "review-triage", "--bogus"], capture_output=True,
                              text=True, env=env)

        report = json.loads(done.stdout)
        self.assertEqual(done.returncode, 0)
        self.assertTrue(report["fail_closed"])
        self.assertEqual({e["row"] for e in report["selected"]}, FLOOR)


class ReviewTriageEndToEnd(unittest.TestCase):
    """`trimtab review-triage` as a process, over a real git repository and the default edges."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.inst = make_instance(Path(self.tmp.name) / "inst", harness=True)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "a.py").write_text("x = 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip()
        (self.repo / "a.py").write_text("x = 2\n")
        self.git("commit", "-qam", "change")
        self.head = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@t",
                               "-c", "user.name=t", *args], check=True, capture_output=True,
                              text=True).stdout

    def run_triage(self, instance, *extra):
        return cli_fixture.run([str(TRIMTAB), "review-triage", "--base", self.base, "--head", self.head,
                               "--items", "none", *extra], capture_output=True, text=True,
                              cwd=self.repo, env=env_for(instance))

    def test_an_instance_with_no_file_gets_the_floor_and_says_no_other_row_was_evaluated(self):
        done = self.run_triage(self.inst)

        report = json.loads(done.stdout)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((report["config"], report["fail_closed"]), ("absent", False))
        self.assertEqual({e["row"] for e in report["selected"]}, FLOOR)
        self.assertTrue(all(s["rule"].startswith("not evaluated") for s in report["skipped"]))

    def test_the_comment_of_a_floor_only_run_states_the_config_is_absent(self):
        done = self.run_triage(self.inst, "--format", "comment")

        self.assertIn("- config: absent", done.stdout)
        self.assertNotIn("no signal", done.stdout)

    def test_an_instance_with_a_file_is_loaded_and_its_rows_are_evaluated(self):
        (self.inst / config.FILE).write_text(json.dumps(
            {"schema_version": 1, "rows": {}, "items": {"TST": [], "NRM": []}}))

        done = self.run_triage(self.inst)

        report = json.loads(done.stdout)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((report["config"], report["fail_closed"]), ("loaded", False))
        self.assertTrue(any(s["rule"].startswith("no signal") for s in report["skipped"]))

    def test_an_instance_inside_the_repository_under_review_is_flagged(self):
        inner = make_instance(self.repo / "nested", harness=True)
        (inner / config.FILE).write_text(json.dumps(
            {"schema_version": 1, "rows": {}, "items": {"TST": [], "NRM": []}}))

        done = self.run_triage(inner)

        report = json.loads(done.stdout)
        self.assertEqual((report["config"], report.get("config_in_reviewed_tree")), ("loaded", True))

    def test_an_instance_outside_the_repository_under_review_is_not_flagged(self):
        (self.inst / config.FILE).write_text(json.dumps(
            {"schema_version": 1, "rows": {}, "items": {"TST": [], "NRM": []}}))

        report = json.loads(self.run_triage(self.inst).stdout)

        self.assertNotIn("config_in_reviewed_tree", report)

    def test_a_package_inside_the_tree_under_review_is_refused_with_the_floor(self):
        done = cli_fixture.run([str(TRIMTAB), "review-triage", "--base", self.base, "--head", self.head,
                               "--items", "none"], capture_output=True, text=True,
                              cwd=Path(TRIMTAB).parent.parent, env=env_for(self.inst))

        report = json.loads(done.stdout)
        self.assertTrue(report["fail_closed"])
        self.assertIn("inside the tree under review", report["error"])
        self.assertEqual({e["row"] for e in report["selected"]}, FLOOR)


ConfigTests = build_tests(globals(), "ConfigTests")

if __name__ == "__main__":
    unittest.main()
