"""Behaviour of the review-triage selection (ADR 0085), through its public API.

Hermetic: diffs are built in memory; git, file reads, ref resolution and the
instance's config are injected through `review_triage.Edges` (which has no
writing edge), so no test touches git, a file or the network.
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

if __name__ == "__main__":  # run as a script: import the package from this checkout
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:  # sibling modules when run from tests/trimtab; the package form from the repository root
    from parametrized import build_tests, parametrize, raises  # noqa: F401
    from review_triage_fixture import CONFIG
except ModuleNotFoundError:
    from tests.trimtab.parametrized import build_tests, parametrize, raises  # noqa: F401
    from tests.trimtab.review_triage_fixture import CONFIG
from trimtab import review_triage as triage

FAIL_CLOSED = {"1a", "2", "3", "6"}
FLOOR = {"1a", "2", "3", "4", "6"}
INSTALLED_SCRIPT = "/opt/trimtab/trimtab/review_triage.py"
CHECKOUT = "/work/repo"


def select(d, items=(), config=CONFIG, **kw):
    return triage.select(d, config, items, **kw)


def map_item(item, prefixes=(), config=CONFIG):
    return triage.map_item(item, config, prefixes)


def prefixes_from(text, config=CONFIG):
    return triage.project_prefixes_from(text, config)


def build_report(selection, d, **kw):
    kw.setdefault("config", CONFIG)
    return triage.build_report(selection, d, **kw)


# --- builders -----------------------------------------------------------------


def diff(*paths, added=(), removed=(), lines=10, status="M"):
    files = tuple(
        p if isinstance(p, triage.FileChange)
        else triage.FileChange(p, status) if isinstance(p, str)
        else triage.FileChange(*p)
        for p in paths
    )
    return triage.DiffInfo(files, tuple(added), lines, tuple(removed))


def rows(d, items=(), spec=False, **kw):
    return set(select(d, items, spec_exists=spec, **kw).rows)


def report_for(d, items=(), **kw):
    return build_report(select(d, items), d, **kw)


def chosen(report):
    return {e["row"] for e in report["selected"]}


class World:
    """In-memory stand-ins for git and the filesystem. Nothing in it can write."""

    def __init__(self, d=None, files=None, script=INSTALLED_SCRIPT, root=CHECKOUT,
                 diff_error=None, trimtab_json=None, config=CONFIG, config_error=None,
                 instance_dir=None):
        self.instance_dir = instance_dir
        self.trimtab_json = trimtab_json
        self.config, self.config_error = config, config_error
        self.resolved = []
        self.shown = []
        self.diff = d if d is not None else diff("app/a.py")
        self.files = dict(files or {})
        self.diff_calls = []
        self._diff_error = diff_error
        self._script, self._root = script, root

    def edges(self):
        return triage.Edges(
            diff_source=self._diff, read_text=self._read,
            tree_root=lambda: self._root, script_path=Path(self._script),
            resolve_ref=self._resolve, read_base_file=self._show,
            load_config=self._load_config, instance_dir=lambda: self.instance_dir,
        )

    def _load_config(self):
        if self.config_error:
            raise self.config_error
        return self.config

    def _resolve(self, ref):
        self.resolved.append(ref)
        return f"sha-of-{ref}"  # distinct from the ref, so a leaked raw ref shows

    def _show(self, sha, path):
        self.shown.append((sha, path))
        return self.trimtab_json if path == ".claude/trimtab.json" else None

    def _diff(self, base, head):
        self.diff_calls.append((base, head))
        if self._diff_error:
            raise self._diff_error
        return self.diff

    def _read(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]


def run_main(argv, world, capsys, default_items=True):
    """Run `main`. Unless the test is about it, supply the items input the script now requires."""
    if default_items and not {"--items", "--items-file"} & set(argv):
        world.files.setdefault("none.txt", "- id: none\n  why: nothing applies\n")
        argv = [*argv, "--items-file", "none.txt"]
    rc = triage.main(argv, world.edges())
    out, err = capsys.readouterr()
    return rc, (json.loads(out) if out.strip() else None), err


# --- selection signals ----------------------------------------------------------


def test_plain_code_change_selects_correctness_and_tests_only():
    assert rows(diff("app/service.py", added=["x = 1"])) == {"1a", "2"}


def test_spec_selects_spec_conformance():
    assert "1b" in rows(diff("app/service.py"), spec=True)
    assert "1b" not in rows(diff("app/service.py"))


@parametrize("item", ["SEC-2.4", "SEC-7"])
def test_security_items_select_security_review(item):
    assert "6" in rows(diff("app/a.py"), [item])


@parametrize("item, row", [
    ("ENG-2", "4"), ("REL-5", "4"), ("ARC-3", "5"), ("REL-4", "8"),
    ("REL-1", "9"), ("REL-3", "9"), ("ENG-6.2", "10"), ("ENG-3", "11"),
    ("ENG-4", "12"),
])
def test_item_selects_its_review_type(item, row):
    assert row in rows(diff("app/a.py"), [item])


@parametrize("item", ["TST-2", "ENG-1", "ENG-5", "ENG-7", "AGW-1", "NRM-1"])
def test_any_mapped_item_selects_harness_review_only_beyond_its_rows(item):
    got = rows(diff("app/a.py"), [item])
    assert "3" in got and got <= {"1a", "2", "3"}


def test_a_skill_citation_is_unmapped_because_no_source_defines_one():
    sel = select(diff("app/a.py"), ["SKL-pdf"])
    assert sel.fail_closed and sel.unmapped == ["SKL-pdf"]


@parametrize("line, row", [
    ("    try:", "4"), ("    try {", "4"), ("    except ValueError:", "4"),
    ("} catch (e) {", "4"), ("p.catch(() => {})", "4"), ("cmd || true", "4"),
    ("set +e", "4"), ("with contextlib.suppress(OSError):", "4"),
    ("cmd 2>/dev/null", "4"), ("for attempt in retries:", "4"),
    ("backoff = 2", "4"), ("use a fallback value", "4"),
    ("subprocess.run(cmd)", "6"), ("os.system(cmd)", "6"), ("Popen(cmd)", "6"),
    ("client = httpx.Client()", "6"), ("requests.get(u)", "6"),
    ("import urllib.request", "6"), ("s = socket.socket()", "6"),
    ("fetch(url)", "6"), ("oauth = OAuth()", "6"), ("use oauth here", "6"),
    ("if not auth:", "6"), ("token = get_token()", "6"), ("secret = read()", "6"),
    ("password = ask()", "6"), ("api_key = load()", "6"), ("with open(p) as f:", "6"),
    ("credentials = load()", "6"),
    ("logger.info('x')", "8"), ("import logging", "8"), ("structlog.get_logger()", "8"),
    ("tracer.start_span('x')", "8"), ("import prometheus_client", "8"),
    ("log.error(x)", "8"), ("metrics.incr('x')", "8"),
    ("pubsub.publish(m)", "9"), ("publish to the outbox", "9"),
    ("send to dead_letter", "9"), ("dlq.send(m)", "9"), ("idempotency_key = k", "9"),
    ("scheduler.start()", "9"), ("cron: '* * * * *'", "9"), ("queue.put(x)", "9"),
    ("def handle_event(e):", "9"), ("message handler", "9"), ("a pub/sub topic", "9"),
    ("await asyncio.gather(*jobs)", "10"), ("ThreadPoolExecutor(4)", "10"),
    ("ProcessPoolExecutor()", "10"), ("asyncio.create_task(f())", "10"),
    ("SELECT id FROM orders", "10"),
    ("@router.get('/orders')", "12"), ("@app.post('/x')", "12"),
    ("class Out(BaseModel):", "12"), ("r = APIRouter()", "12"),
])
def test_added_line_signal_selects_review_type(line, row):
    assert row in rows(diff("app/a.py", added=[line]))


@parametrize("line, row", [
    ("an exception occurred", "4"), ("retrying later", "4"),
    ("authors = []", "6"), ("tokenizer = make()", "6"), ("subprocesses", "6"),
    ("catalog = 1", "8"), ("scheduled = True", "9"), ("Semaphore(5)", "10"),
    ("SELECT id FROM orders LIMIT 50", "10"), ("SELECT id FROM t LIMIT %s", "10"),
    ("SELECT 1", "10"), ("def basemodel():", "12"),
])
def test_innocent_lines_do_not_select_the_review_type(line, row):
    assert row not in rows(diff("app/a.py", added=[line]))


def test_multiline_unbounded_select_selects_performance_review():
    d = diff("app/q.py", added=['q = """', "SELECT *", "FROM orders", "WHERE x = 1", '"""'])
    assert "10" in rows(d)


def test_multiline_select_with_limit_on_a_later_line_is_bounded():
    d = diff("app/q.py", added=["SELECT *", "FROM orders", "LIMIT 50"])
    assert "10" not in rows(d)


def test_a_limit_word_that_is_not_a_limit_clause_does_not_suppress_the_signal():
    assert "10" in rows(diff("app/q.py", added=["SELECT id FROM t WHERE rate_limit > 3"]))


def test_signals_fire_in_config_files_too():
    assert "6" in rows(diff("deploy/app.yml", added=["token: abc"]))


def test_bounded_select_does_not_select_performance():
    assert "10" not in rows(diff("app/a.py", added=["SELECT id FROM orders LIMIT 50"]))


def test_signals_in_prose_files_are_ignored():
    assert "6" not in rows(diff("docs/x.md", added=["subprocess.run(cmd)"]))


def test_signals_are_matched_per_file_so_prose_words_do_not_fire_code_reviews():
    code = triage.FileChange("app/a.py", added=("x = 1",))
    prose = triage.FileChange("docs/design.md", added=("the queue handler retries with a fallback",))

    got = rows(diff(code, prose))

    assert got == {"1a", "2", "14"}


def test_a_signal_in_a_code_files_own_lines_fires():
    code = triage.FileChange("app/a.py", added=("subprocess.run(cmd)",))
    assert "6" in rows(diff(code, "docs/a.md"))


def test_lines_git_could_not_attribute_are_scanned_when_a_code_file_changed():
    assert "6" in rows(diff("app/a.py", "docs/a.md", added=["subprocess.run(cmd)"]))


@parametrize("removed, row", [
    ("    if not authenticated(request):", "6"),
    ("    except ValueError:", "4"),
    ("    await outbox.send(event)", "9"),
])
def test_removed_lines_select_the_review_that_guards_them(removed, row):
    assert row in rows(diff("app/a.py", removed=[removed]))


def test_removed_lines_do_not_select_unrelated_reviews():
    assert "8" not in rows(diff("app/a.py", removed=["logger.info('x')"]))


@parametrize("path", ["web/Button.tsx", "web/index.html", "web/App.vue",
                                  "web/App.svelte", "templates/page.j2.html"])
def test_ui_files_with_logic_select_accessibility_correctness_and_tests(path):
    assert {"7", "1a", "2"} <= rows(diff(path))


def test_stylesheets_select_accessibility_only():
    assert rows(diff("web/site.css")) == {"7"}


@parametrize("path", ["web/index.html", "web/App.vue", "web/App.svelte",
                                  "templates/page.j2.html"])
def test_executable_ui_files_get_content_signals(path):
    assert "6" in rows(diff(path, added=["fetch(url)"]))


def test_manifest_selects_dependencies():
    assert "11" in rows(diff("pyproject.toml"))


@parametrize("path", ["infra/main.tf", "Dockerfile", "cloudbuild.yaml",
                                  "k8s/deploy.yaml", ".github/workflows/ci.yml",
                                  "deploy/service.yaml", "cloudrun.yml"])
def test_infrastructure_selects_infra_and_security(path):
    assert {"13", "6"} <= rows(diff(path))


@parametrize("path", ["CODEOWNERS", ".gitleaks.toml", ".trivyignore",
                                  ".bandit-allowlist.yml", ".claude/settings.json",
                                  ".claude/settings.local.json", ".claude/hooks/guard.sh"])
def test_security_control_paths_select_security_with_the_sec7_reason(path):
    sel = select(diff(path))
    assert "6" in sel.rows
    assert any("SEC-7 path" in r for r in sel.rows["6"])


def test_workflow_files_are_security_controls_not_only_infrastructure():
    sel = select(diff(".github/workflows/ci.yml"))
    assert any("SEC-7 path" in r for r in sel.rows["6"])


@parametrize("path", [".claude/rules/overrides.md", ".claude/agents/a.md",
                                  ".claude/write-allowlist", ".claude/trimtab.json"])
def test_claude_directory_selects_security_and_harness_review(path):
    got = rows(diff(path))
    assert {"6", "3"} <= got
    assert got != {"14"}


def test_sql_migration_selects_harness_and_contract_review():
    assert {"3", "12"} <= rows(diff("db/migrations/001_init.sql"))


@parametrize("path", ["rules/Security.md", "CLAUDE.md",
                                  "skills/x/SKILL.md", "agents/a.md"])
def test_agent_facing_files_select_agent_docs_and_harness(path):
    assert {"15", "3"} <= rows(diff(path))


@parametrize("path", ["hooks/guard-foo", "agents/runner", "rules/tool"])
def test_extensionless_files_under_agent_directories_are_reviewed_as_code_and_security(path):
    assert {"1a", "2", "6", "3", "15"} <= rows(diff(path))


def test_shell_hook_with_an_extension_is_code_but_not_a_security_control():
    got = rows(diff("hooks/guard.sh"))
    assert {"1a", "2", "3", "15"} <= got and "6" not in got


# --- documentation ------------------------------------------------------------


def test_prose_docs_only_selects_documentation_only():
    assert rows(diff("docs/guide.md", "README.md")) == {"14"}


def test_docs_only_shortcut_drops_the_spec_row():
    assert rows(diff("docs/guide.md"), spec=True) == {"14"}


def test_docs_only_shortcut_drops_other_rows_the_diff_selected():
    d = diff("docs/guide.md", added=["subprocess"], lines=500)
    assert rows(d, spec=True) == {"14"}


def test_readme_and_docs_markdown_stay_docs_only():
    assert rows(diff("docs/a/b.md", "pkg/README.md")) == {"14"}


def test_prose_docs_with_a_harness_item_also_selects_harness_review():
    assert rows(diff("docs/guide.md"), ["ENG-7"]) >= {"14", "3"}


def test_markdown_outside_the_prose_locations_fails_closed():
    sel = select(diff("notes/todo.md"))
    assert sel.fail_closed and FAIL_CLOSED <= set(sel.rows)


# --- modules, size, renames, copies, deletes -----------------------------------


@parametrize("marker", ["pkg/__init__.py", "svc/go.mod", "crate/Cargo.toml",
                                    "src/mod.rs", "web/index.ts"])
def test_new_module_selects_architecture_and_offers_simplification(marker):
    sel = select(diff((marker, "A")))
    assert "5" in sel.rows
    assert "16" in sel.offered and "16" not in sel.rows


def test_editing_an_existing_module_marker_is_not_a_new_module():
    assert "5" not in rows(diff(("pkg/__init__.py", "M")))


def test_renaming_a_module_marker_is_not_a_new_module():
    assert "5" not in rows(diff(triage.FileChange("pkg/__init__.py", "R", "old/__init__.py")))


def test_large_diff_offers_simplification_without_running_it():
    sel = select(diff("app/a.py", lines=triage.LARGE_DIFF_LINES + 1))
    assert "16" in sel.offered and "16" not in sel.rows


def test_diff_at_the_threshold_does_not_offer_simplification():
    assert "16" not in select(diff("app/a.py", lines=triage.LARGE_DIFF_LINES)).offered


def renamed(old, new, status="R"):
    return triage.FileChange(new, status, old_path=old)


def test_rename_out_of_a_security_control_path_selects_security_review():
    got = rows(diff(renamed("CODEOWNERS", "docs/owners.md")))
    assert "6" in got and got != {"14"}


def test_rename_out_of_agent_facing_path_selects_harness_review():
    assert {"3", "15"} <= rows(diff(renamed("rules/Security.md", "docs/Security.md")))


def test_rename_from_an_unrecognised_path_fails_closed():
    assert select(diff(renamed("blob.xyz", "docs/a.md"))).fail_closed


def test_copy_does_not_classify_the_unchanged_source():
    assert rows(diff(renamed("CODEOWNERS", "docs/owners.md", status="C"))) == {"14"}


def test_copy_from_an_unrecognised_source_does_not_fail_closed():
    assert not select(diff(renamed("blob.xyz", "docs/a.md", status="C"))).fail_closed


def test_deleting_a_security_control_selects_security_review():
    assert "6" in rows(diff(("CODEOWNERS", "D")))


def test_deleting_a_code_file_selects_correctness_and_tests():
    assert {"1a", "2"} <= rows(diff(("app/a.py", "D")))


def test_deleting_an_unrecognised_file_fails_closed():
    assert select(diff(("blob.xyz", "D"))).fail_closed


# --- fail closed --------------------------------------------------------------


def test_unrecognised_path_fails_closed():
    sel = select(diff("blob.xyz"))
    assert sel.fail_closed
    assert FAIL_CLOSED <= set(sel.rows)
    assert sel.unmapped == ["blob.xyz"]


def test_the_same_unrecognised_path_is_listed_once():
    assert select(diff("blob.xyz", "blob.xyz")).unmapped == ["blob.xyz"]


@parametrize("item", ["ZZZ-9", "REL-6", "ENG-99", "SEC-8", "sec-2", "ADR-0085",
                                  "ENG", "TT-3"])
def test_item_without_a_mapping_fails_closed(item):
    sel = select(diff("app/a.py"), [item])
    assert sel.fail_closed and sel.unmapped == [item]
    assert FAIL_CLOSED <= set(sel.rows)


def test_project_prefix_items_map_to_harness_review_without_failing_closed():
    sel = select(diff("app/a.py"), ["TT-3"], project_prefixes=["TT"])
    assert "3" in sel.rows and not sel.fail_closed


def test_empty_diff_fails_closed():
    assert select(diff()).fail_closed


def test_unrecognised_path_among_docs_prevents_docs_only_shortcut():
    assert FAIL_CLOSED <= rows(diff("docs/a.md", "blob.xyz"))


def test_malformed_name_status_line_fails_closed_instead_of_vanishing():
    files = triage.parse_name_status("garbage-without-a-tab\nM\tapp/a.py\n")
    sel = select(triage.DiffInfo(tuple(files)))
    assert sel.fail_closed and "garbage-without-a-tab" in sel.unmapped


# --- the AGW-2 floor ------------------------------------------------------------


def test_floor_adds_the_three_required_passes_to_any_change():
    assert rows(diff("docs/guide.md"), floor=True) == FLOOR | {"14"}


def test_floor_is_off_unless_asked_for_at_the_pure_level():
    assert not FLOOR & rows(diff("docs/guide.md"))



def test_other_rows_may_use_their_alternatives():
    rt = triage.effective_type("5", CONFIG)
    skills, _missing, how = triage.resolve(rt, frozenset({"agent-skills:api-and-interface-design"}))
    assert how == "alternative" and skills == ["agent-skills:api-and-interface-design"]


# --- items --------------------------------------------------------------------


PLAN_BLOCK = (
    "## Harness items applied\n```yaml\n- id: ENG-7\n  why: per ADR-0085, UTF-8 safe, see PR-257\n"
    "- id: SEC-2.5\n  why: x\n- id: ENG-7\n- id: none\n  why: nothing\n- id: SKL-pdf\n```\n"
)
RULES_FOR_OUTPUT = (
    "always loaded: CLAUDE.md (2164 bytes)\napp/a.py: (no path-scoped rule)\n\n"
    "8 rule file(s), 55861 bytes, to read in full:\n  base:rules/Security.md  (16471 bytes)  [always]\n\n"
    "55 item(s) in scope; cite these IDs:\n  AGW-1  PROHIBIT  Definitions\n  ENG-2  REQUIRE   Error Handling\n"
    "  SEC-7  REQUIRE   Security Controls\n"
)


def test_item_ids_come_from_id_keys_once_each_in_order():
    assert triage.extract_item_ids(PLAN_BLOCK) == ["ENG-7", "SEC-2.5", "SKL-pdf"]


def test_free_text_tokens_are_never_items():
    assert triage.extract_item_ids("see ADR-0085 and UTF-8, SHA-256, PR-257") == []


def test_rules_for_listing_is_not_an_item_source():
    assert triage.extract_item_ids(RULES_FOR_OUTPUT) == []


def test_docs_only_diff_stays_narrow_with_realistic_rules_for_output():
    items = triage.extract_item_ids(RULES_FOR_OUTPUT)
    assert rows(diff("docs/guide.md"), items) == {"14"}


@parametrize("item, expected", [
    ("SEC-2.4", {"6"}), ("ARC-1", {"5"}), ("REL-1", {"9"}), ("REL-4", {"8"}),
    ("REL-5", {"4"}), ("ENG-2", {"4"}), ("ENG-3", {"11"}), ("ENG-4", {"12"}),
    ("ENG-6.3", {"10"}), ("ENG-1", set()), ("TST-4", set()),
])
def test_item_mapping(item, expected):
    assert map_item(item) == frozenset(expected)


def test_selection_is_deterministic():
    d = diff("app/a.py", added=["try:", "logger.info('x')"])
    assert report_for(d, ["ENG-2"]) == report_for(d, ["ENG-2"])


# --- parsing git output -------------------------------------------------------


def test_name_status_parser_keeps_both_sides_of_a_rename():
    files = triage.parse_name_status("R100\told/a.py\tnew/a.py\nM\tb.py\nA\tc.py\n")
    assert files[0] == triage.FileChange("new/a.py", "R", "old/a.py")
    assert [f.path for f in files[1:]] == ["b.py", "c.py"]


def test_name_status_parser_does_not_split_a_path_on_control_characters():
    files = triage.parse_name_status("M\ta\x0cb.py\nM\tc d.py\n")
    assert [f.path for f in files] == ["a\x0cb.py", "c d.py"]


def test_patch_parser_splits_added_and_removed_lines():
    patch = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old_line\n+new_line\n"
    assert triage.parse_patch(patch) == (["new_line"], ["old_line"])


def test_patch_parser_keeps_content_lines_that_look_like_headers():
    patch = (
        "diff --git a/q.sql b/q.sql\nindex 1..2 100644\n--- a/q.sql\n+++ b/q.sql\n"
        "@@ -1,2 +1,2 @@\n"
        "--- check auth here\n"   # removed line whose text is '-- check auth here'
        "+++counter\n"            # added line whose text is '++counter'
    )
    assert triage.parse_patch(patch) == (["++counter"], ["-- check auth here"])


def test_patch_parser_skips_headers_of_every_file_and_no_newline_markers():
    patch = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
        "\\ No newline at end of file\n"
        "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-p\n+q\n"
    )
    assert triage.parse_patch(patch) == (["y", "q"], ["x", "p"])


@parametrize("sep", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ",
                                 " ", "\r"])
def test_patch_parser_keeps_a_line_whole_when_it_contains_a_line_separator(sep):
    patch = f"--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n+ok = 1;{sep}subprocess.run(cmd)\n+next\n"

    added, _removed = triage.parse_patch(patch)

    assert added == [f"ok = 1;{sep}subprocess.run(cmd)", "next"]
    assert "6" in rows(diff("x.py", added=added))


def test_a_header_lookalike_after_a_separator_does_not_end_the_hunk():
    patch = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n+a\x0cdiff --git x y\n+kept\n"
    assert triage.parse_patch(patch)[0] == ["a\x0cdiff --git x y", "kept"]


PATCH = (
    "diff --git a/app/a.py b/app/a.py\nindex 1..2 100644\n--- a/app/a.py\n+++ b/app/a.py\n"
    "@@ -1 +1 @@\n-old\n+subprocess.run(x)\n"
    "diff --git a/docs/d.md b/docs/d.md\n--- a/docs/d.md\n+++ b/docs/d.md\n@@ -1 +1 @@\n-x\n+the queue\n"
    "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n"
    "@@ -1 +0,0 @@\n-removed_line\n"
    "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n"
    "@@ -0,0 +1 @@\n+brand_new\n"
)


def test_patch_by_file_attributes_lines_to_new_deleted_and_added_files():
    by_file, loose = triage.parse_patch_by_file(PATCH)

    assert by_file["app/a.py"] == (["subprocess.run(x)"], ["old"])
    assert by_file["gone.py"] == ([], ["removed_line"])
    assert by_file["new.py"] == (["brand_new"], [])
    assert loose == ([], [])


def make_git(name_status, numstat, patch):
    calls = []

    def git(args):
        calls.append(args)
        if "--name-status" in args:
            return name_status
        if "--numstat" in args:
            return numstat
        return patch

    git.calls = calls
    return git


def test_collect_diff_pins_the_range_and_attributes_lines_per_file():
    git = make_git("M\tapp/a.py\nM\tdocs/d.md\n", "1\t1\tapp/a.py\n-\t-\timg.png\n1\t1\tdocs/d.md\n", PATCH)

    d = triage.collect_diff("BASE", "HEADSHA", git=git)

    assert all("BASE...HEADSHA" in args for args in git.calls)
    assert d.changed_line_count == 4  # the binary '-' file counts zero
    assert d.files[0].added == ("subprocess.run(x)",)
    assert "6" in rows(d) and "9" not in rows(d)


def test_collect_diff_keeps_patch_only_paths_as_unattributed_lines():
    git = make_git("M\tapp/a.py\n", "1\t1\tapp/a.py\n", PATCH)

    d = triage.collect_diff("B", "H", git=git)

    assert "the queue" in d.added_lines  # docs/d.md is not in name-status


def test_collect_diff_rejects_a_malformed_numstat_line():
    git = make_git("M\ta.py\n", "garbage\n", "")
    with raises(triage.TriageError):
        triage.collect_diff("B", "H", git=git)


# --- git boundary -----------------------------------------------------------------


class Completed:
    def __init__(self, stdout):
        self.stdout = stdout


def test_git_returns_decoded_stdout():
    assert triage._git(["status"], run=lambda *a, **k: Completed(b"caf\xc3\xa9\n")) == "café\n"


def test_git_keeps_the_error_text_of_a_failed_command():
    def run(*_a, **_k):
        raise subprocess.CalledProcessError(128, ["git"], stderr=b"fatal: bad revision 'origin/main'")

    with raises(triage.TriageError) as err:
        triage._git(["diff", "origin/main...HEAD"], run=run)

    assert "fatal: bad revision" in str(err.value) and "exit 128" in str(err.value)


@parametrize("exc", [subprocess.TimeoutExpired(["git"], 60), OSError("no git")])
def test_git_timeout_and_missing_binary_are_typed_errors(exc):
    def run(*_a, **_k):
        raise exc

    with raises(triage.TriageError):
        triage._git(["status"], run=run)


# --- the script must not run from the tree under review ------------------------------


def test_refuses_to_run_from_inside_the_tree_under_review(capsys):
    world = World(script=f"{CHECKOUT}/skills/review-triage/triage.py")

    rc, report, err = run_main([], world, capsys)

    assert rc == 0 and report["fail_closed"] is True
    assert "inside the tree under review" in report["error"] and "AGW-2" in err
    assert world.diff_calls == []  # it never even read the diff


def test_runs_from_an_installed_copy_outside_the_tree(capsys):
    _rc, report, _err = run_main([], World(), capsys)
    assert report["fail_closed"] is False


def test_a_sibling_directory_with_the_same_prefix_is_not_inside_the_tree():
    triage.check_not_in_reviewed_tree(Path("/work/repo2/triage.py"), "/work/repo")


def test_the_pinned_base_and_head_reach_the_diff_source(capsys):
    world = World()
    run_main(["--base", "BASESHA", "--head", "HEADSHA"], world, capsys)
    assert world.diff_calls == [("sha-of-BASESHA", "sha-of-HEADSHA")]


def test_default_range_is_origin_main_to_head(capsys):
    world = World()
    run_main([], world, capsys)
    assert world.diff_calls == [("sha-of-origin/main", "sha-of-HEAD")]


# --- main: fail closed loudly -------------------------------------------------------


def test_main_fails_closed_loudly_when_the_diff_cannot_be_read(capsys):
    world = World(diff_error=triage.TriageError("git exploded"))

    rc, report, err = run_main([], world, capsys)

    assert rc == 0 and report["fail_closed"] is True
    assert chosen(report) == FAIL_CLOSED | FLOOR
    assert "git exploded" in report["error"] and "failing closed" in err


def test_main_fails_closed_on_an_unexpected_exception_and_names_where(capsys):
    world = World(diff_error=RuntimeError("boom"))

    _rc, report, err = run_main([], world, capsys)

    assert report["fail_closed"] is True
    assert "RuntimeError" in err and "test_review_triage.py" in err  # the raising frame


def test_main_fails_closed_on_unknown_override_row(capsys):
    _rc, report, err = run_main(["--add", "99"], World(), capsys)

    assert report["fail_closed"] is True and "unknown review row '99'" in err


def test_bad_arguments_fail_closed(capsys):
    rc, report, err = run_main(["--bogus"], World(), capsys)

    assert rc == 0 and report["fail_closed"] is True and report["error"] == "bad arguments"
    assert "bad arguments" in err


def test_help_exits_without_failing_closed():
    with raises(SystemExit) as exit_info:
        triage.main(["--help"], World().edges())
    assert exit_info.value.code == 0


# --- main: argument wiring ------------------------------------------------------------


def test_items_file_and_items_flag_combine_and_report_the_items(capsys):
    world = World(files={"plan.txt": PLAN_BLOCK})

    _rc, report, _err = run_main(["--items", " REL-4 , ,ARC-1", "--items-file", "plan.txt"], world, capsys)

    assert report["items"] == ["REL-4", "ARC-1", "ENG-7", "SEC-2.5", "SKL-pdf"]
    assert {"8", "5", "6"} <= chosen(report)
    assert report["unmapped"] == ["SKL-pdf"]  # no source defines a skill item


def test_unreadable_items_file_fails_closed(capsys):
    _rc, report, err = run_main(["--items-file", "missing.txt"], World(), capsys)

    assert report["fail_closed"] is True and "cannot read --items-file" in err


def test_unmapped_item_from_the_items_flag_fails_closed(capsys):
    _rc, report, _err = run_main(["--items", "sec-2"], World(), capsys)

    assert report["fail_closed"] is True and report["unmapped"] == ["sec-2"]


def test_project_prefix_comes_from_the_base_revisions_lock_file(capsys):
    world = World(trimtab_json=json.dumps({"id_prefix": "TT"}))

    _rc, report, _err = run_main(["--items", "TT-3"], world, capsys)

    assert report["fail_closed"] is False and "3" in chosen(report)
    assert world.shown == [("sha-of-origin/main", ".claude/trimtab.json")]


def test_available_file_marks_skills_verified_and_names_missing_ones(capsys):
    world = World(files={"skills.txt": "\ncode-review\n\ntrimtab-test-analyzer\n"})

    _rc, report, _err = run_main(["--available", "skills.txt", "--add", "3,4,6"], world, capsys)

    assert report["skills_verified"] is True
    assert {u["row"] for u in report["unresolved_skills"]} >= {"3", "4", "6"}


def test_unreadable_available_file_fails_closed(capsys):
    _rc, report, err = run_main(["--available", "missing.txt"], World(), capsys)

    assert report["fail_closed"] is True and "cannot read --available" in err


def test_spec_flag_selects_spec_conformance(capsys):
    _rc, report, _err = run_main(["--spec"], World(), capsys)
    assert "1b" in chosen(report)


def test_add_flag_tolerates_whitespace_and_empty_entries(capsys):
    _rc, report, _err = run_main(["--add", " 7 , ,10"], World(), capsys)
    assert {"7", "10"} <= chosen(report)


def test_all_flag_selects_every_review_type(capsys):
    _rc, report, _err = run_main(["--all"], World(), capsys)
    assert chosen(report) == set(triage.REVIEW_TYPES)


def test_floor_is_off_so_only_the_diff_and_items_choose(capsys):
    _rc, report, _e = run_main([], World(d=diff("docs/guide.md")), capsys)

    assert report["floor"] is False
    assert chosen(report) == {"14"}


def test_the_process_environment_does_not_change_the_floor(capsys, monkeypatch):
    monkeypatch.setenv("TRIMTAB_TRIAGE_FLOOR", "1")

    _rc, report, _e = run_main([], World(d=diff("docs/guide.md")), capsys)

    assert report["floor"] is False and chosen(report) == {"14"}


@parametrize("planted", [
    {"agw2_floor": False}, {"superpowers_named": True}, "not json",
])
def test_a_policy_file_beside_the_script_or_in_the_checkout_is_never_read(planted, capsys):
    raw = planted if isinstance(planted, str) else json.dumps(planted)
    beside = f"{INSTALLED_SCRIPT.rsplit('/', 1)[0]}/policy.json"
    in_checkout = f"{CHECKOUT}/skills/review-triage/policy.json"
    reads = []
    world = World(d=diff("docs/guide.md"), files={beside: raw, in_checkout: raw})
    original = world._read
    world._read = lambda path: (reads.append(path), original(path))[1]

    _rc, report, _e = run_main([], world, capsys)

    assert report["fail_closed"] is False and chosen(report) == {"14"}
    assert not any(path.endswith("policy.json") for path in reads)


@parametrize("row", ["1a", "2", "3", "4", "6"])
def test_no_required_pass_can_be_replaced_by_an_alternative_skill(row):
    rt = triage.effective_type(row, CONFIG)
    available = frozenset(
        s for other in (triage.effective_type(r, CONFIG) for r in triage.REVIEW_TYPES)
        for s in other.alternatives
    ) - set(rt.recommended)

    skills, _missing, how = triage.resolve(rt, available)

    assert skills == [] and how == "unresolved"
    assert rt.substitution == "never"


def test_the_report_has_no_policy_or_substitution_fields(capsys):
    _rc, report, _e = run_main([], World(), capsys)
    assert {"policy_source", "superpowers_named", "floor_dropped", "floor_dropped_by"}.isdisjoint(report)


@parametrize("flag", ["--no-floor", "--superpowers-named"])
def test_loosening_flags_are_not_accepted_on_the_command_line(flag, capsys):
    world = World(d=diff("docs/guide.md"))

    rc, report, err = run_main([flag], world, capsys)

    assert rc == 0 and report["fail_closed"] is True and report["error"] == "bad arguments"
    assert FLOOR <= chosen(report) and "bad arguments" in err


def test_running_from_the_reviewed_checkout_never_reads_its_policy(capsys):
    script = f"{CHECKOUT}/skills/review-triage/triage.py"
    reads = []
    world = World(script=script,
                  files={f"{CHECKOUT}/skills/review-triage/policy.json":
                         json.dumps({"agw2_floor": False})})
    original = world._read
    world._read = lambda path: (reads.append(path), original(path))[1]

    _rc, report, _e = run_main([], world, capsys)

    assert report["fail_closed"] is True and "inside the tree under review" in report["error"]
    assert chosen(report) == FAIL_CLOSED | FLOOR
    assert reads == []  # the failure path consulted no policy at all


# --- the report is loud -----------------------------------------------------------------


def test_every_unselected_type_is_listed_as_skipped_with_its_rule():
    rep = report_for(diff("app/a.py"))

    skipped = {e["row"]: e["rule"] for e in rep["skipped"]}
    assert chosen(rep) | set(skipped) | {e["row"] for e in rep["offered"]} == set(triage.REVIEW_TYPES)
    assert skipped["7"].startswith("no signal:") and "UI" in skipped["7"]


@parametrize("row, undetected", [
    ("14", "docstring"), ("10", "queries inside loops"), ("8", "cross-boundary"),
    ("5", "cross-module"), ("6", "file I/O"),
])
def test_skipped_rule_names_the_signals_the_script_cannot_detect(row, undetected):
    skipped = {e["row"]: e["rule"] for e in report_for(diff("app/a.py"))["skipped"]}
    assert "not detected by this script" in skipped[row] and undetected in skipped[row]


def test_operator_can_add_a_review():
    rep = report_for(diff("app/a.py"), add_rows=["7"])

    assert "7" in chosen(rep)
    assert rep["overrides"] == ["operator added row 7"]


def test_adding_the_same_row_twice_selects_it_once():
    rep = report_for(diff("app/a.py"), add_rows=["7", "7"])
    assert [e["row"] for e in rep["selected"]].count("7") == 1


def test_operator_can_ask_for_all_reviews():
    assert chosen(report_for(diff("app/a.py"), run_all=True)) == set(triage.REVIEW_TYPES)


def test_selected_reviews_are_in_row_order():
    rows_in_order = [e["row"] for e in report_for(diff("app/a.py"), run_all=True)["selected"]]
    assert rows_in_order == ["1a", "1b", "2", "3", "4", "5", "6", "7", "8", "9", "10",
                             "11", "12", "13", "14", "15", "16"]


def test_simplification_runs_only_when_the_operator_asks():
    rep = report_for(diff("app/a.py", lines=900))
    assert "16" not in chosen(rep)
    assert [e["row"] for e in rep["offered"]] == ["16"]


def test_adding_simplification_moves_it_from_offered_to_selected():
    rep = report_for(diff("app/a.py", lines=900), add_rows=["16"])
    assert "16" in chosen(rep) and rep["offered"] == []


def test_unmapped_paths_are_reported():
    assert report_for(diff("blob.xyz"))["unmapped"] == ["blob.xyz"]


def test_adding_an_unknown_review_row_is_rejected_by_name():
    with raises(triage.TriageError, match="unknown review row '99'"):
        report_for(diff("app/a.py"), add_rows=["99"])


# --- skill resolution -------------------------------------------------------------------


def test_skills_are_marked_unverified_when_no_available_list_is_given():
    rep = report_for(diff("app/a.py"))

    assert rep["skills_verified"] is False
    assert {e["resolution"] for e in rep["selected"]} == {"unverified"}


def test_unresolvable_skill_is_named():
    rep = report_for(diff("app/a.py"), available=frozenset({"trimtab-test-analyzer"}))

    unresolved = {u["row"]: u["names"] for u in rep["unresolved_skills"]}
    assert "code-review" in unresolved["1a"]
    row_1a = next(e for e in rep["selected"] if e["row"] == "1a")
    assert row_1a["skills"] == [] and row_1a["resolution"] == "unresolved"


def test_partly_resolved_row_runs_what_resolves_and_names_the_rest():
    rt = triage.effective_type("5", CONFIG)

    skills, missing, how = triage.resolve(rt, frozenset({"trimtab-reviewer"}))

    assert (skills, missing, how) == (["trimtab-reviewer"], ["mattpocock-skills:codebase-design"], "resolved")


def test_empty_available_list_leaves_every_row_unresolved():
    rep = report_for(diff("app/a.py"), available=frozenset())
    assert {e["resolution"] for e in rep["selected"]} == {"unresolved"}


# --- code-review effort ------------------------------------------------------------------


def effort(d, items=()):
    return next(e for e in report_for(d, items)["selected"] if e["row"] == "1a")["effort"]


@parametrize("lines, expected", [
    (0, "medium"), (79, "medium"), (80, "medium"), (399, "medium"), (400, "medium"), (401, "high"), (900, "high"),
])
def test_effort_follows_diff_size_at_each_boundary(lines, expected):
    assert effort(diff("app/a.py", lines=lines)) == expected


def test_security_risk_raises_effort_one_level_from_the_medium_minimum():
    assert effort(diff("app/a.py", lines=10), ["SEC-2.4"]) == "high"


def test_security_risk_from_a_sec7_path_raises_effort_too():
    assert effort(diff("app/a.py", ".github/workflows/ci.yml", lines=10)) == "high"


def test_security_risk_cannot_raise_effort_past_high():
    assert effort(diff("app/a.py", lines=900), ["SEC-7"]) == "high"


def test_an_unrecognised_file_alone_gets_medium_effort():
    assert effort(diff("blob.xyz", lines=1)) == "medium"


def test_effort_is_never_max_or_ultra_even_for_enormous_risky_diffs():
    assert effort(diff("app/a.py", lines=10**6), ["SEC-7"]) == "high"


# --- H8: the floor must not inflate the effort ---------------------------------------


def floored_effort(d, items=()):
    sel = select(d, items, floor=True)
    rep = build_report(sel, d)
    return next(e for e in rep["selected"] if e["row"] == "1a")["effort"]


def test_the_floor_alone_does_not_raise_code_review_effort_above_medium():
    assert floored_effort(diff("app/a.py", lines=10)) == "medium"


def test_a_real_security_signal_still_raises_effort_when_the_floor_is_on():
    assert floored_effort(diff("app/a.py", lines=10), ["SEC-2.4"]) == "high"
    assert floored_effort(diff("app/a.py", added=["subprocess.run(x)"], lines=10)) == "high"


def test_an_unrecognised_file_with_the_floor_gets_medium_effort_for_a_small_diff():
    assert floored_effort(diff("blob.xyz", lines=1)) == "medium"


# --- H3: refs cannot smuggle git options -----------------------------------------------


@parametrize("ref", ["origin/main", "HEAD", "feature/x-1", "v1.2^", "a" * 40, "HEAD~3"])
def test_ordinary_refs_are_accepted(ref):
    assert triage.validate_ref(ref) == ref


@parametrize("ref", ["--output=/tmp/x", "-x", "", "a b", "a\nb", "a\x00b", "--base=1"])
def test_option_like_or_malformed_refs_are_refused(ref):
    with raises(triage.TriageError, match="ref"):
        triage.validate_ref(ref)


@parametrize("flag", ["--base=--output=/tmp/x", "--head=-x", "--base=", "--head=a b"])
def test_main_refuses_a_bad_ref_before_git_runs(flag, capsys):
    world = World()

    _rc, report, _err = run_main([flag], world, capsys)

    assert report["fail_closed"] is True and "ref" in report["error"]
    assert world.resolved == [] and world.diff_calls == []


def test_refs_are_resolved_with_end_of_options_to_a_commit_sha():
    sha = "a1" * 20
    calls = []

    def git(args):
        calls.append(args)
        return sha + "\n"

    assert triage.git_resolve_ref("origin/main", git=git) == sha
    assert calls == [["rev-parse", "--verify", "--end-of-options", "origin/main^{commit}"]]


@parametrize("out", ["", "not-a-sha\n", "--output=x\n", "abc\n"])
def test_a_ref_that_does_not_resolve_to_a_sha_is_an_error(out):
    with raises(triage.TriageError):
        triage.git_resolve_ref("origin/main", git=lambda args: out)


def test_the_diff_calls_use_the_resolved_shas_and_end_of_options():
    git = make_git("M\ta.py\n", "1\t1\ta.py\n", "")

    triage.collect_diff("b" * 40, "c" * 40, git=git)

    assert all("--end-of-options" in args for args in git.calls)
    assert all(f"{'b' * 40}...{'c' * 40}" in args for args in git.calls)


# --- H6: content cannot be hidden from the signals --------------------------------------


def run_git_and_capture(monkeypatch, agent_env):
    for key, value in agent_env.items():
        monkeypatch.setenv(key, value)
    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs, cmd=cmd)
        return Completed(b"ok")

    triage._git(["status"], run=run)
    return seen


def test_git_is_run_with_a_checked_exit_and_a_timeout(monkeypatch):
    seen = run_git_and_capture(monkeypatch, {})

    assert seen["check"] is True and seen["capture_output"] is True
    assert isinstance(seen["timeout"], int) and 0 < seen["timeout"] <= 600
    assert seen["cmd"][0] == "git" and "shell" not in seen


def test_git_gets_a_fixed_environment_whatever_the_agents_environment_holds(monkeypatch):
    seen = run_git_and_capture(monkeypatch, {
        "PATH": "/evil/bin", "HOME": "/evil/home", "XDG_CONFIG_HOME": "/evil/cfg",
        "GIT_DIR": "/x", "GIT_WORK_TREE": "/y", "GIT_CONFIG_GLOBAL": "/evil/gitconfig",
        "GIT_EXTERNAL_DIFF": "/evil/diff", "GIT_ATTR_SOURCE": "evil",
    })

    assert seen["env"] == triage.GIT_ENV
    assert seen["env"]["PATH"] == "/usr/bin:/bin:/usr/local/bin"
    assert {"HOME", "XDG_CONFIG_HOME", "GIT_DIR", "GIT_WORK_TREE"}.isdisjoint(seen["env"])
    assert seen["env"]["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert seen["env"]["GIT_CONFIG_NOSYSTEM"] == "1"


def test_every_diff_call_ignores_attributes_textconv_and_config_prefixes():
    git = make_git("M\ta.py\n", "1\t1\ta.py\n", "")

    triage.collect_diff("b" * 40, "c" * 40, git=git)

    for args in git.calls:
        assert args[:4] == ["-c", "core.attributesFile=/dev/null", "-c", "core.fsmonitor=false"]
        assert "core.quotePath=false" in args
    patch = next(args for args in git.calls if "-U0" in args)
    numstat = next(args for args in git.calls if "--numstat" in args)
    assert {"--no-textconv", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"} <= set(patch)
    assert "--no-textconv" in numstat and "--no-ext-diff" in numstat


def test_git_show_returns_none_when_the_commit_has_no_such_file():
    calls = []

    def git(args):
        calls.append(args)
        return ""  # ls-tree lists nothing

    assert triage.git_show("a" * 40, ".claude/trimtab.json", git=git) is None
    assert calls == [["ls-tree", "--full-tree", "--name-only", "a" * 40, "--", ".claude/trimtab.json"]]


def test_git_show_reads_the_file_at_exactly_the_given_commit():
    sha = "a" * 40
    calls = []

    def git(args):
        calls.append(args)
        return ".claude/trimtab.json\n" if args[0] == "ls-tree" else '{"id_prefix": "TT"}'

    assert triage.git_show(sha, ".claude/trimtab.json", git=git) == '{"id_prefix": "TT"}'
    assert calls[1] == ["show", f"{sha}:.claude/trimtab.json"]


def test_git_show_lets_a_git_failure_propagate_instead_of_reading_as_absent():
    def git(args):
        raise triage.TriageError("git ls-tree failed")

    with raises(triage.TriageError):
        triage.git_show("a" * 40, ".claude/trimtab.json", git=git)


# --- item IDs are an exact set (H6) -------------------------------------------------


@parametrize("item", ["SEC-2.99", "ENG-1.7", "REL-4.7", "SEC-0", "ENG-6.5",
                                  "SEC-4.7", "AGW-1.1", "SKL-pdf", "SKL-3"])
def test_an_id_the_harness_does_not_define_is_unmapped(item):
    assert map_item(item) is None
    assert select(diff("app/a.py"), [item]).fail_closed


@parametrize("item", ["SEC-2.4", "SEC-4.6", "ENG-6.4", "ENG-7.3", "REL-4"])
def test_a_defined_sub_item_is_mapped(item):
    assert map_item(item) is not None


def test_project_items_are_accepted_but_reported_as_unvalidated():
    sel = select(diff("app/a.py"), ["TT-3", "TT-4.2", "ENG-7"], project_prefixes=["TT"])

    assert not sel.fail_closed and sel.unvalidated == ["TT-3", "TT-4.2"]


def test_the_report_lists_unvalidated_project_items(capsys):
    world = World(trimtab_json=json.dumps({"id_prefix": "TT"}))

    _rc, report, _e = run_main(["--items", "TT-9999,ENG-7"], world, capsys)

    assert report["unvalidated_items"] == ["TT-9999"] and report["fail_closed"] is False


def test_numstat_marks_binary_entries():
    git = make_git("M\tapp/a.py\n", "-\t-\tapp/a.py\n", "")
    assert triage.collect_diff("b" * 40, "c" * 40, git=git).binary == ("app/a.py",)


@parametrize("path", ["app/a.py", "web/App.vue", "deploy/app.yml", "pyproject.toml",
                                  "infra/main.tf", "db/migrations/1.sql"])
def test_a_code_or_config_file_git_reports_as_binary_fails_closed(path):
    d = triage.DiffInfo((triage.FileChange(path),), binary=(path,))

    sel = select(d)

    assert sel.fail_closed and any(path in u and "binary" in u for u in sel.unmapped)


def test_a_genuine_binary_asset_alone_is_not_special_beyond_being_unrecognised():
    d = triage.DiffInfo((triage.FileChange("logo.png"),), binary=("logo.png",))
    assert select(d).unmapped == ["logo.png"]


# --- H4: the project prefix comes from the base revision, and cannot shadow ---------------


@parametrize("item", ["SEC-2.4", "ENG-3"])
def test_a_project_prefix_cannot_shadow_a_base_prefix_in_mapping(item):
    assert map_item(item, ["SEC", "ENG"]) == map_item(item)


def test_a_project_prefix_does_not_make_an_undefined_base_item_known():
    assert map_item("SEC-99", ["SEC"]) is None


@parametrize("prefix", ["TT", "CT2", "CTRLPLANE"])
def test_project_prefixes_of_other_lengths_and_digits_are_valid(prefix):
    assert map_item(f"{prefix}-4", [prefix]) == frozenset()


@parametrize("prefix", ["SEC", "ENG", "SKL", "tt", "T", "T-T", "", "ABCDEFGHIJKLM", 5])
def test_an_invalid_or_colliding_project_prefix_is_an_error(prefix):
    with raises(triage.TriageError, match="id_prefix"):
        prefixes_from(json.dumps({"id_prefix": prefix}))


def test_lock_file_without_a_prefix_gives_no_prefixes():
    assert prefixes_from(json.dumps({"trimtab_sha": "x"})) == []
    assert prefixes_from(None) == []


@parametrize("raw", ["not json", "[]", '"x"'])
def test_a_malformed_lock_file_is_an_error(raw):
    with raises(triage.TriageError, match="trimtab.json"):
        prefixes_from(raw)


def test_a_colliding_prefix_in_the_lock_file_fails_closed(capsys):
    world = World(trimtab_json=json.dumps({"id_prefix": "SEC"}))

    _rc, report, _err = run_main(["--items", "SEC-2.4"], world, capsys)

    assert report["fail_closed"] is True and "id_prefix" in report["error"]


def test_a_project_item_without_a_lock_file_prefix_fails_closed(capsys):
    _rc, report, _err = run_main(["--items", "TT-3"], World(), capsys)
    assert report["fail_closed"] is True and report["unmapped"] == ["TT-3"]


def test_the_project_prefix_flag_no_longer_exists(capsys):
    _rc, report, _err = run_main(["--project-prefix", "SEC"], World(), capsys)
    assert report["error"] == "bad arguments"


# --- H5: a mangled id line is never silently dropped --------------------------------------


@parametrize("line", [
    "id: SEC-2 (path-scoped)", "- id: SEC-2 SEC-3", "ids: [SEC-2]", "- ids: SEC-2, SEC-3",
    "  - id:", "id: 'SEC-2", "- id: SEC-2 and more",
])
def test_an_id_looking_line_that_does_not_parse_is_reported(line):
    ids, problems = triage.parse_items_text(f"## Harness items applied\n{line}\n  why: x\n")
    assert ids == [] and len(problems) == 1
    assert "line 2" in problems[0] and "unparsed id line" in problems[0]
    assert line.strip() not in problems[0]


def test_well_formed_lines_parse_with_quotes_and_comments():
    text = "- id: ENG-7\n- id: 'SEC-2.5'\n  id: \"REL-4\"  # note\nid: SKL-pdf\n"
    assert triage.parse_items_text(text) == (["ENG-7", "SEC-2.5", "REL-4", "SKL-pdf"], [])


def test_blank_items_text_is_no_items_and_no_problem():
    assert triage.parse_items_text("") == ([], []) == triage.parse_items_text("\n  \n")


def test_only_id_none_is_no_items_and_no_problem():
    assert triage.parse_items_text("- id: none\n  why: nothing applies\n") == ([], [])
    assert triage.parse_items_text("- id: None\n") == ([], [])


def test_text_with_no_id_lines_at_all_is_a_problem():
    ids, problems = triage.parse_items_text("Applied: ENG-7 and SEC-2.5, see the plan.\n")
    assert ids == [] and "items file has no `id:` lines" in problems


def test_a_table_shaped_items_file_is_a_problem_not_a_list_of_items():
    ids, problems = triage.parse_items_text("| item | why |\n| ENG-7 | x |\n")
    assert ids == [] and problems


def test_main_fails_closed_on_a_mangled_items_line_and_names_it(capsys):
    world = World(files={"p.txt": "- id: ENG-7\n- id: SEC-2 (path-scoped)\n"})

    _rc, report, _err = run_main(["--items-file", "p.txt"], world, capsys)

    assert report["fail_closed"] is True
    assert any("line 2" in u and "unparsed id line" in u for u in report["unmapped"])
    assert not any("path-scoped" in u for u in report["unmapped"])
    assert "ENG-7" in report["items"]


def test_main_fails_closed_on_an_items_file_with_no_id_lines(capsys):
    world = World(files={"p.txt": "just some prose\n"})

    _rc, report, _err = run_main(["--items-file", "p.txt"], world, capsys)

    assert report["fail_closed"] is True and "items file has no `id:` lines" in report["unmapped"]


# --- item 1: the floor rows run as /trimtab-review, and its absence is a gap -----------


AGENTS = {"trimtab-test-analyzer", "trimtab-reviewer", "trimtab-silent-failure-hunter"}
REQUIRED_SKILLS = {"code-review", "security-review"}


@parametrize("row", ["2", "3", "4"])
def test_the_floor_rows_run_as_the_trimtab_review_skill(row):
    rt = triage.REVIEW_TYPES[row]
    assert rt.recommended == ("trimtab-review",) and rt.substitution == "never"


def floored_report(d, **kw):
    return build_report(select(d, floor=True), d, **kw)


def test_a_missing_trimtab_review_is_a_named_gap_even_when_its_agents_exist():
    available = frozenset(AGENTS | REQUIRED_SKILLS)

    rep = floored_report(diff("app/a.py"), available=available)

    gaps = {u["row"]: u["names"] for u in rep["unresolved_skills"]}
    assert all("trimtab-review" in gaps[row] for row in ("2", "3", "4"))
    assert {e["row"]: e["resolution"] for e in rep["selected"]}["3"] == "unresolved"


def test_trimtab_review_present_resolves_the_three_floor_rows():
    available = frozenset({"trimtab-review"} | REQUIRED_SKILLS)

    rep = floored_report(diff("app/a.py"), available=available)

    by_row = {e["row"]: e for e in rep["selected"]}
    assert all(by_row[r]["resolution"] == "resolved" and by_row[r]["skills"] == ["trimtab-review"]
               for r in ("2", "3", "4"))
    assert rep["unresolved_skills"] == []


def test_scoped_harness_rows_still_call_the_reviewer_agent_with_their_scope():
    for row in ("5", "9"):
        assert "trimtab-reviewer" in triage.effective_type(row, CONFIG).recommended
        assert triage.REVIEW_TYPES[row].scope


# --- logging is a PR comment, never a file --------------------------------------------


@parametrize("argv", [
    ["--log", "eval.jsonl"], ["--append-findings", "eval.jsonl"], ["--findings", "f.json"],
])
def test_there_are_no_file_logging_flags(argv, capsys):
    rc, report, err = run_main(argv, World(), capsys)

    assert rc == 0 and report["error"] == "bad arguments" and "bad arguments" in err
    assert FLOOR <= chosen(report)


def test_the_edges_have_no_way_to_write_a_file():
    names = {f.name for f in __import__("dataclasses").fields(triage.Edges)}
    assert not {n for n in names if "append" in n or "write" in n or "log" in n}


def test_the_report_names_the_exact_range_it_triaged(capsys):
    _rc, report, _e = run_main(["--base", "BASE", "--head", "HEAD1"], World(), capsys)
    assert report["base_sha"] == "sha-of-BASE" and report["head_sha"] == "sha-of-HEAD1"


def comment_for(world, capsys, argv=()):
    if not {"--items", "--items-file"} & set(argv):
        world.files.setdefault("none.txt", "- id: none\n  why: nothing applies\n")
        argv = [*argv, "--items-file", "none.txt"]
    triage.main([*argv, "--format", "comment"], world.edges())
    return capsys.readouterr().out


def test_comment_format_prints_markdown_carrying_the_range_and_the_selection(capsys):
    out = comment_for(World(d=diff("app/a.py", "docs/x.md")), capsys, ["--base", "B", "--head", "H"])

    assert out.startswith("<!-- review-triage-log -->")
    assert "sha-of-B" in out and "sha-of-H" in out
    assert "Selected" in out and "Skipped" in out
    assert "1a" in out and "Code: correctness" in out


def test_comment_format_embeds_the_full_report_as_json_that_parses_back(capsys):
    world = World()
    out = comment_for(world, capsys)

    start = out.index("```json\n") + len("```json\n")
    embedded = json.loads(out[start:out.index("\n```", start)])

    assert embedded["floor"] is False and embedded["fail_closed"] is False
    assert {e["row"] for e in embedded["selected"]} >= {"1a", "2"}


def test_comment_format_works_for_a_failed_run_and_says_why(capsys):
    world = World(diff_error=triage.TriageError("git exploded"))

    out = comment_for(world, capsys)

    assert out.startswith("<!-- review-triage-log -->")
    assert "fail closed" in out.lower() and "git exploded" in out


def test_comment_format_lists_unmapped_inputs(capsys):
    out = comment_for(World(d=diff("blob.xyz")), capsys)
    assert "blob.xyz" in out


def test_the_default_format_is_still_json(capsys):
    rc, report, _e = run_main([], World(), capsys)
    assert rc == 0 and report["floor"] is False


def test_an_unknown_format_fails_closed_as_bad_arguments(capsys):
    _rc, report, _e = run_main(["--format", "html"], World(), capsys)
    assert report["error"] == "bad arguments"


# --- the comment is built from untrusted strings and must not be forgeable -------------


HOSTILE_PATH = ("docs/x`<img src=x onerror=alert(1)>[click](http://evil.example)@octocat"
                "<!-- review-triage-log -->\n# Injected heading ```.md")
HOSTILE_UNMAPPED = "evil`</details><script>@everyone</script>.xyz"
HOSTILE_ERROR = "boom <b>@octocat</b> `code`\n## forged section\n<!-- review-triage-log -->"
EXPECTED_MARKUP = ("<!-- review-triage-log -->", "<details><summary>report JSON</summary>", "</details>")


def outside_json(out):
    """The markdown the reader sees: the comment without its fenced JSON block."""
    fence = re.search(r"(`{3,})json\n", out)
    start = fence.start()
    end = out.index("\n" + fence.group(1) + "\n", fence.end())
    text = out[:start] + out[end + len(fence.group(1)) + 2:]
    for markup in EXPECTED_MARKUP:
        text = text.replace(markup, "", 1)
    return text


def test_the_json_fence_is_longer_than_any_backtick_run_in_the_report(capsys):
    out = comment_for(World(d=diff(HOSTILE_PATH)), capsys)

    fence = re.search(r"(`{3,})json\n", out).group(1)
    longest_in_report = max(len(run) for run in re.findall(r"`+", json.dumps(
        {"p": HOSTILE_PATH})))
    assert len(fence) > longest_in_report


def test_the_embedded_json_still_parses_back_to_the_report_for_hostile_input(capsys):
    out = comment_for(World(d=diff(HOSTILE_PATH)), capsys)

    m = re.search(r"(`{3,})json\n(.*?)\n\1\n", out, re.S)
    embedded = json.loads(m.group(2))

    assert any(HOSTILE_PATH in r for e in embedded["selected"] for r in e["reasons"])


# === remediation round: H1, H2, H4, H5 and the MEDIUM items ==============================


def outside_code_spans(text):
    """The text with every inline code span (and its delimiters) removed."""
    out, i = [], 0
    while i < len(text):
        if text[i] != "`":
            out.append(text[i])
            i += 1
            continue
        n = 1
        while i + n < len(text) and text[i + n] == "`":
            n += 1
        close = text.find("`" * n, i + n)
        while close != -1 and (text[close - 1] == "`" or text[close + n:close + n + 1] == "`"):
            close = text.find("`" * n, close + 1)
        if close == -1:
            out.append(text[i:i + n])
            i += n
        else:
            i = close + n
    return "".join(out)


HOSTILE_VALUES = [
    HOSTILE_PATH, HOSTILE_UNMAPPED, HOSTILE_ERROR,
    "https://evil.example/phish", "www.evil.example", "other-org/other-repo#1", "#123",
    "**bold** _it_ ~~gone~~", "[x](javascript:alert(1))", "@everyone", "```json",
]


def visible_text(out):
    return outside_code_spans(outside_json(out))


@parametrize("hostile", HOSTILE_VALUES)
def test_untrusted_text_only_ever_appears_inside_code_spans(hostile, capsys):
    worlds = [World(d=diff("blob.xyz", hostile + ".xyz")),
              World(diff_error=triage.TriageError(hostile))]
    for world in worlds:
        out = comment_for(world, capsys)
        visible = visible_text(out)

        assert out.count("<!-- review-triage-log -->") == 1
        for needle in ("http", "www.", "@", "<", ">", "](", "#1", "~~", "evil", "alert"):
            assert needle not in visible, needle
        headings = [ln for ln in visible.split("\n") if ln.lstrip().startswith("#")]
        assert headings == ["### review-triage record"]


def test_a_code_span_stays_on_its_own_line_whatever_the_value_holds(capsys):
    out = comment_for(World(d=diff(HOSTILE_PATH)), capsys)
    lines = visible_text(out).split("\n")
    assert not any(ln.startswith(("Injected heading", "# ", "## ")) for ln in lines)


def test_a_code_span_value_is_wrapped_and_stripped_of_control_characters():
    out = triage.md_safe("a\x00b\x0cc\nd\re")
    assert out == "`a b c d e`"


def test_a_code_span_delimiter_is_longer_than_any_backtick_run_in_the_value():
    out = triage.md_safe("a``b```c")
    assert out.startswith("```` ") is False and outside_code_spans(out) == ""
    assert out.startswith("````") and out.endswith("````")


@parametrize("value", ["`start", "end`", "`both`"])
def test_a_value_touching_a_backtick_is_padded_so_the_span_stays_closed(value):
    assert outside_code_spans(triage.md_safe(value)) == ""


def test_angle_brackets_and_ampersands_become_entities_inside_the_span():
    assert triage.md_safe("<a&b>") == "`&lt;a&amp;b&gt;`"


def test_the_cap_applies_to_the_rendered_value_not_the_raw_one():
    out = triage.md_safe("<" * 500)
    inner = out.strip("`").strip()
    assert len(inner) <= triage.MD_FIELD_LIMIT
    assert not inner.rstrip("…").endswith(("&", "&l", "&lt"))  # never cuts an entity


def test_a_short_value_is_not_truncated():
    assert triage.md_safe("x" * triage.MD_FIELD_LIMIT) == "`" + "x" * triage.MD_FIELD_LIMIT + "`"


# --- H1: a run that did not look must not say it looked ---------------------------------


def skipped_rules(report):
    return {e["row"]: e["rule"] for e in report["skipped"]}


def test_a_failed_run_reports_unexamined_rows_as_not_evaluated(capsys):
    world = World(diff_error=triage.TriageError("git exploded"))

    _rc, report, _e = run_main([], world, capsys)

    rules = skipped_rules(report)
    assert rules["7"].startswith("not evaluated (the run failed)")
    assert not any(r.startswith("no signal") for r in rules.values())


def test_unmapped_input_says_no_signal_only_in_what_was_scanned():
    rep = report_for(triage.DiffInfo(
        (triage.FileChange("blob.xyz"), triage.FileChange("app/a.py")), binary=("blob.xyz",)))

    assert all(r.startswith("no signal in the scanned input") for r in skipped_rules(rep).values())


def test_a_clean_run_still_says_plain_no_signal():
    rules = skipped_rules(report_for(diff("app/a.py")))
    assert rules["7"].startswith("no signal: ")


def test_the_comment_repeats_the_not_evaluated_label(capsys):
    out = comment_for(World(diff_error=triage.TriageError("boom")), capsys)
    assert "not evaluated (the run failed)" in visible_text(out)


# --- H2: a binary file cannot hide behind a rename-looking name ---------------------------


def test_numstat_is_run_without_rename_detection():
    git = make_git("M\ta.py\n", "1\t1\ta.py\n", "")

    triage.collect_diff("b" * 40, "c" * 40, git=git)

    numstat = next(args for args in git.calls if "--numstat" in args)
    assert "--no-renames" in numstat
    name_status = next(args for args in git.calls if "--name-status" in args)
    assert "-M" in name_status and "--no-renames" not in name_status


@parametrize("name", ["src/handler => x.py", "lib/a{b => c}.py", "a => b.py",
                                  "x{a => b}.py"])
def test_a_binary_file_whose_name_looks_like_a_rename_still_fails_closed(name):
    d = triage.collect_diff("b" * 40, "c" * 40,
                            git=make_git(f"A\t{name}\n", f"-\t-\t{name}\n", ""))

    sel = select(d)

    assert d.binary == (name,)
    assert sel.fail_closed and any(name in u and "binary" in u for u in sel.unmapped)


def test_a_binary_rename_shows_up_as_a_delete_and_an_add():
    git = make_git("R100\told/a.py\tnew/a.py\n", "-\t-\told/a.py\n-\t-\tnew/a.py\n", "")

    d = triage.collect_diff("b" * 40, "c" * 40, git=git)

    assert set(d.binary) == {"old/a.py", "new/a.py"}
    assert select(d).fail_closed


def test_a_binary_path_that_no_changed_file_matches_fails_closed():
    d = triage.DiffInfo((triage.FileChange("a.py"),), binary=("zzz.py",))

    sel = select(d)

    assert sel.fail_closed and any("zzz.py" in u for u in sel.unmapped)


# --- H5: every id-looking key is parsed strictly or reported -------------------------------


@parametrize("line", [
    "- ID: SEC-2", "- **id**: SEC-2", '"id": "SEC-2"', "- {id: SEC-2}", "- - id: SEC-2",
    "* id: SEC-2", "  Id: SEC-2", "- `id`: SEC-2", "ids: [SEC-2]", "- __id__: SEC-2",
])
def test_an_id_key_variant_is_reported_and_never_dropped(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and len(problems) == 1 and "unparsed id line" in problems[0]


def test_a_why_line_with_an_id_key_in_its_prose_fails_closed():
    # `why: the id: field ...` reads as a key: the value is not inspected, so a
    # slug, a space or a bracket in it cannot hide one (ADR 0085). Prose avoids it.
    text = "- id: ENG-7\n  why: the id: field names the item\n"
    ids, problems = triage.parse_items_text(text)
    assert ids == ["ENG-7"] and len(problems) == 1 and "line 2" in problems[0]


@parametrize("content", ["", "   ", "\n\n", "\t \n"])
def test_an_empty_items_file_fails_closed_instead_of_meaning_no_items(content, capsys):
    world = World(files={"p.txt": content})

    _rc, report, _e = run_main(["--items-file", "p.txt"], world, capsys)

    assert report["fail_closed"] is True
    assert any("items file is empty" in u for u in report["unmapped"])


def test_an_items_file_saying_none_explicitly_is_not_a_problem(capsys):
    world = World(files={"p.txt": "- id: none\n  why: nothing applies\n"})

    _rc, report, _e = run_main(["--items-file", "p.txt"], world, capsys)

    assert report["fail_closed"] is False and report["items"] == []


# --- H4: project item IDs carry a slug ------------------------------------------------------


@parametrize("item", ["CT-LAYERING-3", "CT-LAYERING-3.2", "CT-DATA-MODEL-4", "CT-1"])
def test_project_item_ids_with_a_slug_are_accepted_and_unvalidated(item):
    sel = select(diff("app/a.py"), [item], project_prefixes=["CT"])

    assert not sel.fail_closed and sel.unvalidated == [item] and "3" in sel.rows


@parametrize("item", ["SEC-FOO-3", "ENG-LAYERING-1", "XX-LAYERING-3", "CT-layering-3",
                                  "CT--3", "CT-LAYERING-", "CT-LAYERING-x"])
def test_ids_that_are_not_a_project_slug_item_stay_unmapped(item):
    assert map_item(item, ["CT"]) is None


def test_a_slug_cannot_turn_a_base_prefix_into_a_project_item():
    assert select(diff("app/a.py"), ["SEC-FOO-3"], project_prefixes=["CT"]).fail_closed


# --- M1: the visible record says what was verified ---------------------------------------------


def test_the_comment_says_skills_were_not_verified_when_none_were_checked(capsys):
    visible = visible_text(comment_for(World(), capsys))
    assert "skills verified: no" in visible


def test_the_comment_lists_unresolved_skills_in_its_visible_text(capsys):
    world = World(files={"s.txt": "code-review\nsecurity-review\n"})

    out = comment_for(world, capsys, ["--available", "s.txt"])

    visible = visible_text(out)
    assert "skills verified: yes" in visible and "Unresolved skills" in visible
    assert "trimtab-review" in out.split("Unresolved skills", 1)[1].split("<details>")[0]


def test_the_comment_lists_each_rows_skill_and_resolution(capsys):
    world = World(files={"s.txt": "code-review\n"})

    out = comment_for(world, capsys, ["--available", "s.txt"])

    row = next(ln for ln in out.split("\n") if "Code: correctness" in ln)
    assert "code-review" in row and "resolved" in row


def test_the_comment_shows_unmapped_and_unvalidated_and_skip_rules_as_visible_text(capsys):
    world = World(d=diff("blob.xyz", "app/a.py"), trimtab_json=json.dumps({"id_prefix": "TT"}))

    out = comment_for(world, capsys, ["--items", "TT-9"])

    visible_with_spans = outside_json(out)
    assert "Unmapped" in visible_with_spans and "blob.xyz" in visible_with_spans
    assert "Unvalidated items" in visible_with_spans and "TT-9" in visible_with_spans
    assert "no signal (unmapped text files were scanned)" in visible_with_spans


# --- M3: the comment fits GitHub's limit -------------------------------------------------------


def test_a_huge_diff_still_produces_a_postable_comment(capsys):
    files = [f"src/mod{i}/handler.py" for i in range(4000)]

    out = comment_for(World(d=diff(*files, lines=99999)), capsys)

    assert len(out) <= triage.MAX_COMMENT_CHARS and out.startswith("<!-- review-triage-log -->")
    assert "more reasons" in out and "report JSON abbreviated" in out


def test_the_abbreviated_json_keeps_the_counts_and_still_parses(capsys):
    files = [f"src/mod{i}/handler.py" for i in range(4000)]

    out = comment_for(World(d=diff(*files, lines=99999)), capsys)

    m = re.search(r"(`{3,})json\n(.*?)\n\1\n", out, re.S)
    embedded = json.loads(m.group(2))
    row_1a = next(e for e in embedded["selected"] if e["row"] == "1a")
    assert row_1a["reasons_total"] >= 4000 and len(row_1a["reasons"]) <= 5


def test_a_comment_over_the_limit_even_abbreviated_drops_the_json_and_says_so(monkeypatch, capsys):
    monkeypatch.setattr(triage, "MAX_COMMENT_CHARS", 1500)

    out = comment_for(World(), capsys)

    assert len(out) <= 1500 and "report JSON omitted" in out


def test_a_small_report_keeps_its_full_json_unabbreviated(capsys):
    out = comment_for(World(), capsys)
    assert "abbreviated" not in out and "omitted" not in out and "reasons_total" not in out


# --- M4: a bad flag still honours the requested comment format -------------------------------


@parametrize("argv", [
    ["--bogus", "--format", "comment"], ["--format=comment", "--bogus"],
    ["--format", "comment", "--base"],
])
def test_bad_arguments_still_print_the_marked_comment_when_one_was_asked_for(argv, capsys):
    rc = triage.main(argv, World().edges())
    out = capsys.readouterr().out

    assert rc == 0 and out.startswith("<!-- review-triage-log -->")
    assert "bad arguments" in outside_json(out)


@parametrize("argv", [["--bogus"], ["--bogus", "--format", "html"], ["--bogus", "--format"]])
def test_bad_arguments_without_a_comment_request_print_json(argv, capsys):
    triage.main(argv, World().edges())
    assert json.loads(capsys.readouterr().out)["error"] == "bad arguments"


# --- M5: git is found on a fixed, root-owned path list ----------------------------------------


def test_git_is_looked_up_only_on_a_fixed_list_of_system_directories(monkeypatch):
    seen = run_git_and_capture(monkeypatch, {"PATH": "/evil/bin"})
    assert seen["env"]["PATH"] == "/usr/bin:/bin:/usr/local/bin"


# --- M6: tests that pin what the earlier ones only appeared to ---------------------------------


def test_removed_lines_attached_to_a_file_select_the_review_that_guards_them():
    guard = triage.FileChange("app/a.py", removed=("    except ValueError:", "    if not auth:"))
    assert {"4", "6"} <= rows(diff(guard))


def test_removed_lines_of_a_prose_file_are_ignored_even_when_code_changed_too():
    code = triage.FileChange("app/a.py", added=("x = 1",))
    prose = triage.FileChange("docs/a.md", removed=("except ValueError:", "auth token"))
    assert rows(diff(code, prose)) == {"1a", "2", "14"}


def test_removed_lines_git_could_not_attribute_still_select_when_code_changed():
    d = triage.DiffInfo((triage.FileChange("app/a.py"),), removed_lines=("    except ValueError:",))
    assert "4" in rows(d)


def test_collect_diff_attaches_removed_lines_to_their_file():
    git = make_git("M\tapp/a.py\n", "1\t1\tapp/a.py\n", PATCH)

    d = triage.collect_diff("b" * 40, "c" * 40, git=git)

    assert d.files[0].removed == ("old",) and d.files[0].added == ("subprocess.run(x)",)


@parametrize("line", [
    "asyncio.gather(*jobs)", "@router.get('/x')", "SELECT * FROM t", "class A(BaseModel):",
])
def test_deleting_a_signal_that_only_matters_when_added_selects_nothing(line):
    got = rows(diff("app/a.py", removed=[line]))
    assert got == {"1a", "2"}


def test_the_default_wiring_resolves_pins_and_reads_the_base_through_the_real_functions(capsys):
    calls = []
    base_sha, head_sha = "a" * 40, "b" * 40
    shas = {"origin/main": base_sha, "feature": head_sha}
    lock = json.dumps({"id_prefix": "TT"})

    def git(args):
        calls.append(args)
        if args[0] == "rev-parse":
            return shas[args[-1].removesuffix("^{commit}")] + "\n"
        if args[0] == "ls-tree":
            return ".claude/trimtab.json\n"
        if args[0] == "show":
            assert args[1] == f"{base_sha}:.claude/trimtab.json"
            return lock
        flags = args
        if "--name-status" in flags:
            return "M\tapp/a.py\n"
        if "--numstat" in flags:
            return "1\t1\tapp/a.py\n"
        return "diff --git a/app/a.py b/app/a.py\n--- a/app/a.py\n+++ b/app/a.py\n@@ -1 +1 @@\n-x\n+y\n"

    edges = triage.Edges(
        diff_source=lambda b, h: triage.collect_diff(b, h, git=git),
        resolve_ref=lambda r: triage.git_resolve_ref(r, git=git),
        read_base_file=lambda s, p: triage.git_show(s, p, git=git),
        read_text=lambda p: "", tree_root=lambda: CHECKOUT, script_path=Path(INSTALLED_SCRIPT),
        load_config=lambda: CONFIG,  # the real one reads the environment, which a test must not
    )

    rc = triage.main(["--base", "origin/main", "--head", "feature", "--items", "TT-3"], edges)
    report = json.loads(capsys.readouterr().out)

    assert rc == 0 and report["fail_closed"] is False
    assert report["base_sha"] == base_sha and report["head_sha"] == head_sha
    diff_calls = [a for a in calls if "diff" in a]
    assert diff_calls and all(f"{base_sha}...{head_sha}" in a for a in diff_calls)
    assert not any("origin/main" in a or "feature" in a for a in diff_calls)


def test_the_default_wiring_fails_closed_when_the_repository_cannot_be_read(capsys):
    def git(args):
        raise triage.TriageError("fatal: not a git repository")

    edges = triage.Edges(
        diff_source=lambda b, h: triage.collect_diff(b, h, git=git),
        resolve_ref=lambda r: triage.git_resolve_ref(r, git=git),
        read_base_file=lambda s, p: triage.git_show(s, p, git=git),
        tree_root=lambda: git([]), script_path=Path(INSTALLED_SCRIPT),
    )

    triage.main([], edges)
    report = json.loads(capsys.readouterr().out)

    assert report["fail_closed"] is True and "not a git repository" in report["error"]
    assert FLOOR <= chosen(report)


def resolver(mapping):
    return lambda p: mapping.get(str(p), Path(p))


def test_a_script_that_is_a_symlink_into_the_reviewed_tree_is_refused():
    link = Path("/opt/link/triage.py")
    real = Path("/work/repo/skills/review-triage/triage.py")

    with raises(triage.TriageError, match="inside the tree under review"):
        triage.check_not_in_reviewed_tree(link, "/work/repo", resolve=resolver({str(link): real}))


def test_a_tree_root_that_is_a_symlink_to_the_scripts_directory_is_refused():
    script = Path("/srv/skill/triage.py")
    root = "/work/link"

    with raises(triage.TriageError):
        triage.check_not_in_reviewed_tree(
            script, root, resolve=resolver({root: Path("/srv/skill")}))


def test_the_script_being_the_tree_root_itself_is_refused():
    with raises(triage.TriageError):
        triage.check_not_in_reviewed_tree(Path("/work/repo"), "/work/repo", resolve=resolver({}))


def test_a_script_outside_the_tree_with_a_shared_prefix_is_allowed():
    triage.check_not_in_reviewed_tree(Path("/work/repo-tools/triage.py"), "/work/repo",
                                      resolve=resolver({}))


def test_a_relative_tree_root_is_resolved_before_comparing():
    script = Path("/work/repo/skills/triage.py")
    with raises(triage.TriageError):
        triage.check_not_in_reviewed_tree(
            script, "repo", resolve=resolver({"repo": Path("/work/repo")}))


@parametrize("filler, bounded", [(6, True), (7, False)])
def test_a_limit_beyond_the_eighth_line_does_not_bound_the_select(filler, bounded):
    lines = ["SELECT *", "FROM t"] + ["WHERE x = 1"] * (filler - 1) + ["LIMIT 5"]
    # SELECT is line 1; LIMIT lands on line filler+2 (8 when filler is 6, 9 when 7)
    assert triage._unbounded_select(lines) is (not bounded)


def test_a_limit_in_a_later_statement_does_not_bound_an_earlier_select():
    assert triage._unbounded_select(["SELECT * FROM a;", "SELECT 1 FROM b LIMIT 5"]) is True


@parametrize("limit", ["LIMIT 10", "LIMIT %s", "LIMIT ?", "LIMIT :n", "LIMIT $1",
                                   "LIMIT {n}", "limit 3"])
def test_every_limit_form_bounds_a_select(limit):
    assert triage._unbounded_select([f"SELECT * FROM t {limit}"]) is False


# --- M7: the select heuristic judges one file at a time -----------------------------------------


def test_unbounded_select_is_judged_per_file_not_across_the_pooled_lines():
    a = triage.FileChange("a.py", added=("# select the user",))
    b = triage.FileChange("b.py", added=("from app import x",))
    assert "10" not in rows(diff(a, b))


def test_an_unbounded_select_inside_one_file_still_selects_performance_review():
    a = triage.FileChange("a.py", added=("SELECT *", "FROM t"))
    assert "10" in rows(diff(a))


# --- M8: the docs-only rule says what it dropped -------------------------------------------------


def test_the_docs_only_rule_names_the_spec_row_it_dropped():
    sel = select(diff("docs/a.md"), spec_exists=True)

    rep = build_report(sel, diff("docs/a.md"))

    assert "1b" not in {e["row"] for e in rep["selected"]}
    assert "docs-only" in skipped_rules(rep)["1b"] and "no signal" not in skipped_rules(rep)["1b"]


# --- classification under the agent roots ---------------------------------------------------------


@parametrize("path", ["rules/tool.pl", "skills/x/run.lua", "agents/a.ps1",
                                  ".claude/hooks/run.c", ".claude/hooks/guard-x", "hooks/guard-y"])
def test_non_prose_files_under_the_agent_roots_are_reviewed_as_code(path):
    assert {"1a", "2"} <= rows(diff(path))


@parametrize("path", ["rules/Security.md", "skills/x/SKILL.md", ".claude/rules/a.md",
                                  "CLAUDE.md"])
def test_prose_under_the_agent_roots_is_not_reviewed_as_code(path):
    assert not {"1a", "2"} & rows(diff(path))



# --- an omitted items input fails closed (ADR 0085) ----------------------------------------


def test_no_items_input_at_all_fails_closed_and_keeps_the_floor(capsys):
    rc, report, _err = run_main([], World(), capsys, default_items=False)

    assert rc == 0 and report["fail_closed"] is True
    assert FLOOR <= {e["row"] for e in report["selected"]}
    assert any("no items input" in u for u in report["unmapped"])


def test_an_explicit_none_item_is_not_an_omitted_input(capsys):
    _rc, report, _err = run_main([], World(), capsys)

    assert report["fail_closed"] is False


def test_an_items_value_alone_counts_as_an_items_input(capsys):
    _rc, report, _err = run_main(["--items", "ENG-7"], World(), capsys, default_items=False)

    assert report["fail_closed"] is False


# --- README-named files are prose only when they are prose files -------------------------------


@parametrize("path", ["README.pl", "README.exe", "README.so", "pkg/README.lua",
                                  "README.ps1", "README.bin"])
def test_a_readme_named_non_prose_file_is_not_docs_only(path):
    sel = select(diff(path), ())

    assert set(sel.rows) != {"14"}
    assert sel.fail_closed


@parametrize("path", ["README", "README.md", "README.rst", "pkg/README.adoc"])
def test_a_readme_prose_file_stays_docs_only(path):
    assert rows(diff(path)) == {"14"}


@parametrize("path", ["README", "README.md", "docs/guide.md", "pkg/README.rst"])
def test_a_binary_prose_file_fails_closed(path):
    d = triage.DiffInfo((triage.FileChange(path, "M"),), (), 0, (), binary=(path,))
    sel = select(d, ())

    assert sel.fail_closed and any("binary" in u for u in sel.unmapped)
    assert set(sel.rows) != {"14"}


@parametrize("path", ["README-run", "README_setup", "READMEx", "pkg/README-install",
                                  "readme-x"])
def test_an_extensionless_name_that_only_starts_with_readme_is_not_prose(path):
    sel = select(diff(path), ())

    assert sel.fail_closed and set(sel.rows) != {"14"}


@parametrize("path", ["readme.md", "pkg/readme.rst", "ReadMe.adoc"])
def test_a_readme_in_any_case_is_prose(path):
    assert rows(diff(path)) == {"14"}


@parametrize("path", ["README.txt", "README.py"])
def test_a_readme_with_another_known_extension_is_reviewed_as_that_kind(path):
    sel = select(diff(path), ())

    assert {"1a", "2"} <= set(sel.rows) and not sel.fail_closed


def test_a_readme_under_an_agent_root_is_not_docs_only():
    assert rows(diff("skills/x/README.md")) != {"14"}


# --- a blank --items value is not "no items" ------------------------------------------------------


@parametrize("value", [" ", ",", " , ,", ""])
def test_a_blank_items_value_fails_closed_and_keeps_the_floor(value, capsys):
    rc, report, _err = run_main(["--items", value], World(), capsys, default_items=False)

    assert rc == 0 and report["fail_closed"] is True
    assert FLOOR <= {e["row"] for e in report["selected"]}
    assert any("no item IDs" in u for u in report["unmapped"])


def test_a_blank_items_value_beside_an_items_file_still_fails_closed(capsys):
    world = World(files={"p.txt": "- id: ENG-7\n"})

    _rc, report, _err = run_main(["--items", ",", "--items-file", "p.txt"], world, capsys)

    assert report["fail_closed"] is True


# --- more id-line shapes are problems, never dropped -----------------------------------------------


@parametrize("line", [
    "+ id: SEC-2", "1. id: SEC-2", "2) id: SEC-2", "> - id: SEC-2", "| id: SEC-2 |",
    "| id | SEC-2 |", "[{id: SEC-2}]", "- item: ARC-1", "- items: [ARC-1]", "\t- id: SEC-2 x",
])
def test_an_id_line_in_another_markup_is_a_problem_beside_a_valid_one(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and problems


@parametrize("line", ["- SEC-2.5", "* ARC-1: layering", "1. REL-4", "- `SEC-7`"])
def test_a_bare_item_bullet_beside_valid_id_lines_is_a_problem(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert problems


def test_a_byte_order_mark_does_not_hide_the_first_item():
    ids, problems = triage.parse_items_text("﻿- id: SEC-2\n- id: ENG-7\n")

    assert ids == ["SEC-2", "ENG-7"] and not problems


@parametrize("line", ["  why: see SEC-2.5 and ARC-1", 
                                  "  why: ids are checked"])
def test_ordinary_lines_beside_id_lines_are_not_problems(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- a failed run keeps the range and the operator's widening ------------------------------------


def test_a_run_that_fails_after_the_refs_resolve_keeps_the_range(capsys):
    _rc, report, _err = run_main(["--items-file", "missing.txt"], World(), capsys)

    assert report["fail_closed"] is True
    assert report["base_sha"] == "sha-of-origin/main" and report["head_sha"] == "sha-of-HEAD"


def test_a_failed_run_comment_shows_the_range_not_question_marks(capsys):
    out = comment_for(World(), capsys, ["--items-file", "missing.txt"])

    assert "sha-of-origin/main" in out and "?...?" not in out


def test_a_run_that_fails_before_the_refs_resolve_has_no_range(capsys):
    _rc, report, _err = run_main(["--base", "-x"], World(), capsys)

    assert report["fail_closed"] is True and "base_sha" not in report


def test_a_failed_run_still_honours_all(capsys):
    _rc, report, _err = run_main(["--items-file", "missing.txt", "--all"], World(), capsys)

    assert report["fail_closed"] and "operator asked for all review types" in report["overrides"]


def test_a_failed_run_still_honours_add(capsys):
    _rc, add, _err = run_main(["--items-file", "missing.txt", "--add", "7"], World(), capsys)

    assert "7" in {e["row"] for e in add["selected"]}
    assert FLOOR <= {e["row"] for e in add["selected"]}


def test_a_failed_run_with_a_bad_add_row_still_fails_closed_with_the_floor(capsys):
    _rc, report, _err = run_main(["--items-file", "missing.txt", "--add", "99"], World(), capsys)

    assert report["fail_closed"] is True and FLOOR <= {e["row"] for e in report["selected"]}


# --- comment size and list caps -------------------------------------------------------------------


def test_the_last_resort_cut_keeps_the_header_and_says_so(monkeypatch):
    monkeypatch.setattr(triage, "MAX_COMMENT_CHARS", 400)
    report = {"base_sha": "a" * 40, "head_sha": "b" * 40, "error": "e" * 400,
              "unmapped": [f"p{i}" for i in range(30)]}

    out = triage.render_comment(report)

    assert len(out) <= 399 and out.startswith(triage.COMMENT_MARKER)
    assert out.endswith("comment truncated to fit GitHub's limit")


@parametrize("count,more", [(20, False), (21, True)])
def test_a_visible_list_is_capped_at_twenty_with_a_count(count, more):
    out = triage.render_comment({"unmapped": [f"p{i}" for i in range(count)]})

    assert (f"- and {count - 20} more" in out) is more


def test_an_entry_past_the_cap_is_not_rendered_outside_the_json():
    entries = [f"p{i}" for i in range(20)] + ["@evil-past-the-cap"]

    out = triage.render_comment({"unmapped": entries, "unvalidated_items": entries})

    assert "@evil-past-the-cap" not in outside_json(out)


def test_abbreviated_json_counts_every_capped_list(monkeypatch):
    report = {"unmapped": [f"p{i}" for i in range(60)], "items": [f"X-{i}" for i in range(60)],
              "unvalidated_items": [f"Y-{i}" for i in range(60)]}
    full = triage._render(report, "full")
    monkeypatch.setattr(triage, "MAX_COMMENT_CHARS", len(full) - 200)

    out = triage.render_comment(report)

    m = re.search(r"(`{3,})json\n(.*?)\n\1\n", out, re.S)
    embedded = json.loads(m.group(2))
    assert embedded["unmapped_total"] == embedded["items_total"] == 60
    assert embedded["unvalidated_items_total"] == 60 and len(embedded["items"]) == 20


def test_md_safe_marks_an_empty_value():
    assert triage.md_safe("  ") == "`(empty)`"


def test_md_safe_keeps_a_value_at_the_limit_and_cuts_one_over_it():
    exact, over = "x" * triage.MD_FIELD_LIMIT, "x" * (triage.MD_FIELD_LIMIT + 1)

    assert triage.md_safe(exact) == f"`{exact}`"
    assert triage.md_safe(over).endswith("…`")
    assert len(triage.md_safe(over)) == triage.MD_FIELD_LIMIT + 2


# --- a failed run keeps each valid --add row and names the dropped ones -------------------------


def test_a_failed_run_keeps_the_valid_add_rows_beside_a_bad_one(capsys):
    rc, report, err = run_main(["--items-file", "missing.txt", "--add", "7,99,10"], World(), capsys)

    assert rc == 0 and report["fail_closed"] is True
    chosen_rows = {e["row"] for e in report["selected"]}
    assert {"7", "10"} <= chosen_rows and FLOOR <= chosen_rows
    assert any("'99'" in o and "dropped" in o for o in report["overrides"])
    assert "'99'" in err


def test_a_failed_run_with_a_bad_add_row_still_reports_the_original_error(capsys):
    _rc, report, _err = run_main(["--items-file", "missing.txt", "--add", "99"], World(), capsys)

    assert "missing.txt" in report["error"] and report["overrides"]


def test_a_failed_run_keeps_all_beside_a_bad_add_row(capsys):
    _rc, report, _err = run_main(
        ["--items-file", "missing.txt", "--all", "--add", "99"], World(), capsys)

    assert "operator asked for all review types" in report["overrides"]
    assert len({e["row"] for e in report["selected"]}) == len(triage.REVIEW_TYPES)


def test_an_unexpected_error_keeps_the_range_and_the_widening(capsys):
    world = World(diff_error=RuntimeError("boom"))

    _rc, report, _err = run_main(["--all", "--add", "99"], world, capsys)

    assert report["fail_closed"] is True and "RuntimeError" in report["error"]
    assert report["base_sha"] == "sha-of-origin/main" and report["head_sha"] == "sha-of-HEAD"
    assert "operator asked for all review types" in report["overrides"]


def test_a_failure_after_only_the_base_resolves_keeps_the_base_sha(capsys):
    class HeadFails(World):
        def _resolve(self, ref):
            if ref == "HEAD":
                raise triage.TriageError("head does not resolve")
            return super()._resolve(ref)

    _rc, report, _err = run_main([], HeadFails(), capsys)

    assert report["base_sha"] == "sha-of-origin/main" and "head_sha" not in report


def test_a_failed_run_error_does_not_carry_a_home_directory(capsys):
    world = World(diff_error=triage.TriageError("cannot open /home/alice/work/repo/x: denied"))

    _rc, report, _err = run_main([], world, capsys)

    assert "alice" not in json.dumps(report) and "~/work/repo/x" in report["error"]


# --- an item ID anywhere but an `id:` line is a problem, never dropped ---------------------------


@parametrize("line", [
    "- **SEC-2** applies", "- [ARC-1]", "- (REL-3)", "- SEC-2, ARC-1", "- SEC-2.", "- see SEC-2",
    "| SEC-2 | applies |", "- item_id: ARC-1", "- id = ARC-1", "- applies: ARC-1", "ADR-0085 says",
])
def test_an_id_shaped_word_outside_an_id_line_is_a_problem(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and problems


@parametrize("line", [
    "  why: see SEC-2.5 and ARC-1", "- why: ENG-7 applies", "  evidence: REL-4 breached",
    "  kind: gap", "",
])
def test_free_text_keys_and_comments_may_name_ids(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


@parametrize("value", ["none", "None", "NONE"])
def test_items_none_means_no_item_as_in_an_items_file(value, capsys):
    _rc, report, _err = run_main(["--items", value], World(), capsys, default_items=False)

    assert report["fail_closed"] is False and report["items"] == []


def test_blank_beside_a_real_id_in_items_is_fine(capsys):
    _rc, report, _err = run_main(["--items", "ENG-7, "], World(), capsys, default_items=False)

    assert report["fail_closed"] is False and report["items"] == ["ENG-7"]


# --- unmapped text files are still scanned for signals --------------------------------------


def test_an_unmapped_text_file_still_selects_signal_rows_and_fails_closed():
    d = triage.DiffInfo((triage.FileChange("lib/mod.cjs", "A", None, ("queue.publish(x)",)),), (), 5)
    sel = select(d, ())

    assert sel.fail_closed and "9" in sel.rows
    assert sel.unmapped == ["lib/mod.cjs"]



def test_the_skipped_label_says_what_was_not_scanned_when_input_is_unmapped():
    rep = report_for(triage.DiffInfo((triage.FileChange("lib/a.bin"),), binary=("lib/a.bin",)))

    assert all(r.startswith("no signal in the scanned input") for r in skipped_rules(rep).values())
    assert "binary or malformed" in next(iter(skipped_rules(rep).values()))


# --- the diff calls never ignore a submodule change; git_show reads from the root ---------------


def test_every_diff_call_shows_submodule_changes():
    git = make_git("M\ta.py\n", "1\t1\ta.py\n", "")

    triage.collect_diff("b" * 40, "c" * 40, git=git)

    assert len(git.calls) == 3
    assert all("--ignore-submodules=none" in args for args in git.calls)


# --- /code-review is never run at the shallowest depth ----------------------------------------



# --- the visible record shows overrides and offers ---------------------------------------------


def test_the_visible_comment_names_the_operators_widening_and_the_offers(capsys):
    out = comment_for(World(d=diff("app/a.py", lines=900)), capsys)
    widened = comment_for(World(), capsys, ["--all"])

    assert "**Operator overrides**" in outside_json(widened)
    assert "operator asked for all review types" in outside_json(widened)
    assert "**Offered**" in outside_json(out)


def test_a_hostile_override_text_is_a_code_span_outside_the_json(capsys):
    _rc, report, _err = run_main(["--items-file", "missing.txt", "--add", "@evil"], World(), capsys)

    out = triage.render_comment(report)

    assert "@evil" not in outside_code_spans(outside_json(out))


# --- boundaries the review passes found untested ------------------------------------------------


def test_a_binary_old_path_alone_fails_closed():
    d = triage.DiffInfo((triage.FileChange("src/new.py", "R100", "src/old.py"),), (), 0, (),
                        binary=("src/old.py",))

    assert select(d, ()).fail_closed


@parametrize("count,cut", [(5, False), (6, True)])
def test_a_row_shows_five_reasons_and_counts_the_rest(count, cut):
    entry = {"row": "1a", "type": "t", "skills": [], "reasons": [f"p{i}" for i in range(count)]}

    out = triage.render_comment({"selected": [entry]})

    assert ("and 1 more reasons" in outside_json(out)) is cut


@parametrize("count,counted", [(20, False), (21, True)])
def test_the_compact_json_counts_a_list_only_past_twenty(count, counted):
    out = triage._compact({"unmapped": [f"p{i}" for i in range(count)]})

    assert ("unmapped_total" in out) is counted


def test_a_comment_exactly_at_the_limit_is_kept_and_one_over_is_cut_down(monkeypatch):
    report = {"unmapped": ["x"]}
    size = len(triage._render(report, "full")) + 1  # print adds a newline
    monkeypatch.setattr(triage, "MAX_COMMENT_CHARS", size)
    whole = triage.render_comment(report)
    assert "report JSON abbreviated" not in whole and "report JSON omitted" not in whole

    monkeypatch.setattr(triage, "MAX_COMMENT_CHARS", size - 1)
    cut = triage.render_comment(report)
    assert "report JSON abbreviated" in cut or "report JSON omitted" in cut


@parametrize("ch", ["‮", "​", "⁦"])
def test_md_safe_removes_bidirectional_and_zero_width_characters(ch):
    out = triage.md_safe(f"a{ch}b")

    assert ch not in out


@parametrize("path,docs_only", [("docs/README.pl", False), ("skills/x/README", False)])
def test_readme_edge_names_are_not_docs_only(path, docs_only):
    assert (rows(diff(path)) == {"14"}) is docs_only


# --- a free-text key line cannot hide an item on the same line ------------------------------------


@parametrize("line", [
    "- why: covers auth, id: ARC-1", "- note: x; id: REL-2", "  why: see it {id: SEC-7}",
    "- kind: gap, ids: [ARC-1]", "- scope: x id = ARC-1",
])
def test_a_free_text_line_that_also_holds_an_id_key_is_a_problem(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and problems


@parametrize("key", ["why", "reason", "rationale", "evidence", "note", "notes",
                                 "description", "comment", "summary", "kind", "scope", "severity"])
def test_every_free_text_key_may_name_an_id_without_an_id_key(key):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n  {key}: relates to ARC-1 and SEC-7\n")

    assert ids == ["ENG-7"] and not problems


# --- looser spellings of an ID are problems, never dropped ------------------------------------------


@parametrize("line", [
    "- _ARC-1_", "- SEC-2_x", "- SEC-2-3", "- sec-2", "- Sec-2", "- sec-2.5, arc-1",
    "- SEC‑2", "- SEC–2", "- item_id: sec-2", "- *SEC-2*", "- ~~REL-4~~",
])
def test_a_loosely_spelled_id_outside_an_id_line_is_a_problem(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and problems


# --- a failed run says it never measured the diff -------------------------------------------------


def test_a_failed_run_does_not_claim_a_line_count_and_asks_for_high_effort(capsys):
    _rc, report, _err = run_main(["--items-file", "missing.txt"], World(), capsys)

    row_1a = next(e for e in report["selected"] if e["row"] == "1a")
    assert report["changed_lines"] is None and row_1a["effort"] == "high"


def test_a_failed_run_comment_says_the_changed_lines_are_unknown(capsys):
    out = comment_for(World(), capsys, ["--items-file", "missing.txt"])

    assert "- changed lines: unknown" in outside_json(out)


def test_a_successful_run_still_reports_its_changed_lines(capsys):
    out = comment_for(World(d=diff("app/a.py", lines=123)), capsys)

    assert "- changed lines: 123" in outside_json(out)


# --- redaction -----------------------------------------------------------------------------------------


@parametrize("text,expected", [
    ("cannot open /Users/bob/work/x", "cannot open ~/work/x"),
    ("a /home/al/x and /home/al/y", "a ~/x and ~/y"),
    ("/home/al: denied", "~: denied"),
    ("path /root/work/x", "path ~/work/x"),
    ("cannot open /var/home/al/x", "cannot open ~/x"),
    ("cannot open /mnt/home/al/x", "cannot open ~/x"),
    ("cannot open /System/Volumes/Data/Users/bob/x", "cannot open ~/x"),
    ("'/home/al/x' not found", "'~/x' not found"),
    ("web/home/index.html", "web/home/index.html"),
    ("src/Users/a.py", "src/Users/a.py"),
])
def test_home_directories_are_redacted_from_error_text_and_nothing_else(text, expected):
    assert triage._redact_paths(text) == expected


def test_an_unexpected_error_does_not_carry_a_home_directory_either(capsys):
    world = World(diff_error=RuntimeError("cannot open /home/alice/work/x"))

    _rc, report, _err = run_main([], world, capsys)

    assert "alice" not in json.dumps(report) and "RuntimeError" in report["error"]


# --- the dropped-row notice is loud on both failure paths, and only for dropped rows ---------------


def test_a_dropped_row_is_named_on_stderr_when_the_failure_is_unexpected(capsys):
    _rc, _report, err = run_main(["--add", "99"], World(diff_error=RuntimeError("boom")), capsys)

    assert "'99'" in err and "dropped" in err


def test_widening_that_was_kept_is_not_reported_as_dropped(capsys):
    _rc, _report, err = run_main(
        ["--items-file", "missing.txt", "--all", "--add", "7"], World(), capsys)

    assert "dropped" not in err


# --- unmapped text files: removed lines and per-file windows are scanned too ---------------------------


def test_removed_lines_of_an_unmapped_text_file_still_fire_the_guards():
    d = triage.DiffInfo(
        (triage.FileChange("lib/mod.cjs", "M", None, (), ("verifyToken(req)",)),), (), 5)

    assert "6" in select(d, ()).rows


def test_the_unbounded_select_is_judged_per_file_for_an_unmapped_text_file():
    d = triage.DiffInfo(
        (triage.FileChange("lib/a.cjs", "A", None, ("SELECT id FROM orders",)),
         triage.FileChange("lib/b.cjs", "A", None, ("LIMIT 10",))), (), 5)

    assert "10" in select(d, ()).rows


# --- the Offered section is a code span for every reason -------------------------------------------------


def test_an_offered_reason_with_a_hostile_path_stays_in_a_code_span():
    report = {"offered": [{"row": "16", "type": "Simplification",
                           "reasons": ["new module: @evil/[x](http://e)/__init__.py"]}]}

    out = outside_json(triage.render_comment(report))

    assert "**Offered**" in out and "@evil" not in outside_code_spans(out)


# --- the items parser accepts only the line kinds a plan block holds (ADR 0085) ----------------------

REALISTIC_PLAN_BLOCK = """## Harness items applied
```yaml
- id: ENG-7
  why: implements docs/adr/0085-review-triage-is-a-base-command.md; see ADR-0085 and SEC-2.5
- id: AGW-2
  why: Review mode stays read-only
- id: none
```
"""


def test_a_realistic_plan_block_parses_with_no_problem():
    ids, problems = triage.parse_items_text(REALISTIC_PLAN_BLOCK)

    assert ids == ["ENG-7", "AGW-2"] and not problems


@parametrize("line", [
    "", "   ", "```yaml", "```", "~~~", "## Harness items applied", "<!-- trimtab-block: 1 -->",
    "  why: x", "- why: relates to ARC-1", "  evidence: z", "  files: [docs/notes/0013-x.md]",
    "// plain note", "# a note without an identifier",
])
def test_these_line_kinds_beside_valid_id_lines_are_accepted(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


@parametrize("line", [
    "### SEC-4 applies to the guard", "<!-- note --> - id: SEC-2", "# SEC-2 is noted",
    "// ARC-1 note", "<!-- SEC-7 -->",
    '- why: x, "id": "SEC-2"', "- why: x, **id**: ARC-1", "- why: x | id: ARC-1",
    "- why: x, items: [ARC-1]", "- why: x, id: **ARC-1**", "- why: x, `id`: SEC_2",
    "- SEC_2", "- SEC 2", "- SEC2", "- SEC.2", "- SEC－2", "- SE​C-2", "- 1SEC-2",
    "Applied: ENG-7", "identifier: x", "valid: yes", "Dates: 2026-11-30", "  applied: see ADR-0085",
    "plain prose", "- see the plan",
])
def test_any_other_line_beside_valid_id_lines_is_a_problem(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and problems


@parametrize("dash", ["-", "‐", "‑", "‒", "–", "—", "―",
                                  "−", "--"])
def test_every_dash_character_in_a_loose_id_is_caught(dash):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n- SEC{dash}2\n")

    assert problems


def test_a_utf_8_or_x86_64_word_is_a_problem_and_that_is_accepted():
    _ids, problems = triage.parse_items_text("- id: ENG-7\nsaved as UTF-8 and x86-64\n")

    assert problems


# --- the unbounded SELECT window stops at a hunk boundary ----------------------------------------------

TWO_HUNKS = (
    "diff --git a/app/a.py b/app/a.py\n--- a/app/a.py\n+++ b/app/a.py\n"
    "@@ -1,0 +2 @@\n+rows = db.execute(\"SELECT * FROM orders\")\n"
    "@@ -9,0 +10 @@\n+# limit 10 per page\n"
)
ONE_HUNK = (
    "diff --git a/app/a.py b/app/a.py\n--- a/app/a.py\n+++ b/app/a.py\n"
    "@@ -1,0 +2,2 @@\n+rows = db.execute(\"SELECT * FROM orders\"\n+  \" LIMIT 10\")\n"
)


def test_a_limit_in_a_later_hunk_does_not_bound_an_earlier_select():
    git = make_git("M\tapp/a.py\n", "2\t0\tapp/a.py\n", TWO_HUNKS)

    assert "10" in rows(triage.collect_diff("BASE", "HEAD", git=git))


def test_a_limit_in_the_same_hunk_still_bounds_the_select():
    git = make_git("M\tapp/a.py\n", "2\t0\tapp/a.py\n", ONE_HUNK)

    assert "10" not in rows(triage.collect_diff("BASE", "HEAD", git=git))


def test_the_flat_patch_parser_does_not_expose_the_hunk_marker():
    added, _removed = triage.parse_patch(TWO_HUNKS)

    assert added == ['rows = db.execute("SELECT * FROM orders")', "# limit 10 per page"]


# --- effort: one boundary, never low ---------------------------------------------------------------------


@parametrize("lines", [0, 1, 79, 80, 399, 400, 401, 5000])
def test_code_review_effort_is_never_low_at_any_size(lines):
    assert effort(diff("app/a.py", lines=lines)) != "low"


@parametrize("lines,expected", [(400, "medium"), (401, "high")])
def test_the_effort_boundary_matches_the_large_diff_offer(lines, expected):
    assert effort(diff("app/a.py", lines=lines)) == expected
    assert ("16" in select(diff("app/a.py", lines=lines), ()).offered) is (lines > 400)


# --- a failed run, whichever way it fails, reports the size as unknown ---------------------------------


def test_bad_arguments_report_the_size_as_unknown_at_high_effort(capsys):
    _rc, report, _err = run_main(["--bogus"], World(), capsys)

    assert report["changed_lines"] is None
    assert next(e for e in report["selected"] if e["row"] == "1a")["effort"] == "high"


def test_an_unexpected_error_reports_the_size_as_unknown(capsys):
    _rc, report, _err = run_main([], World(diff_error=RuntimeError("boom")), capsys)

    assert report["changed_lines"] is None


def test_a_report_with_no_size_and_no_error_renders_zero():
    assert "- changed lines: 0" in triage._render({"changed_lines": None}, "full")


# --- bad arguments keep the operator's widening --------------------------------------------------------


@parametrize("argv", [["--bogus", "--all"], ["--all", "--bogus"]])
def test_bad_arguments_still_honour_all(argv, capsys):
    _rc, report, _err = run_main(argv, World(), capsys)

    assert "operator asked for all review types" in report["overrides"]


@parametrize("argv", [["--bogus", "--add", "7"], ["--add=7", "--bogus"]])
def test_bad_arguments_still_honour_add(argv, capsys):
    _rc, report, _err = run_main(argv, World(), capsys)

    assert "7" in {e["row"] for e in report["selected"]}


def test_an_abbreviated_flag_is_a_bad_argument_and_fails_closed(capsys):
    rc, report, _err = run_main(["--form", "comment"], World(), capsys)

    assert rc == 0 and report["fail_closed"] is True and FLOOR <= {e["row"] for e in report["selected"]}


# --- redaction edges ----------------------------------------------------------------------------------


@parametrize("text,expected", [
    ("cannot open /root", "cannot open ~"),
    ("cannot open /root: denied", "cannot open ~: denied"),
    ("cannot open /rootfs/x", "cannot open /rootfs/x"),
    ("cannot open /root-dir/x", "cannot open /root-dir/x"),
    ("a ~/home/x", "a ~/home/x"),
    ("a ../home/x", "a ../home/x"),
])
def test_root_is_redacted_only_as_a_whole_path_segment(text, expected):
    assert triage._redact_paths(text) == expected


def test_an_unreadable_items_file_error_names_the_file_not_its_directory(capsys):
    world = World()

    _rc, report, _err = run_main(["--items-file", "/tmp/x/-home-user-secret/items.txt"], world, capsys)

    assert "items.txt" in report["error"] and "-home-user-secret" not in json.dumps(report)


def test_a_non_utf8_items_file_is_a_clear_input_error(capsys):
    class Latin1(World):
        def _read(self, path):
            raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    _rc, report, _err = run_main(["--items-file", "p.txt"], Latin1(), capsys)

    assert "not UTF-8" in report["error"] and "unexpected" not in report["error"]


def test_a_non_utf8_available_file_is_a_clear_input_error(capsys):
    class Latin1(World):
        def _read(self, path):
            if path == "skills.txt":
                raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")
            return super()._read(path)

    _rc, report, _err = run_main(["--available", "skills.txt"], Latin1(), capsys)

    assert "not UTF-8" in report["error"]


# --- one missing skill is one gap, not three ----------------------------------------------------------


def test_the_comment_groups_rows_that_share_an_unresolved_skill():
    report = {"unresolved_skills": [
        {"row": "2", "names": ["trimtab-review"], "how": "unresolved"},
        {"row": "3", "names": ["trimtab-review"], "how": "unresolved"},
        {"row": "4", "names": ["trimtab-review"], "how": "unresolved"},
    ]}

    out = outside_json(triage.render_comment(report))

    assert out.count("trimtab-review") == 1 and "rows 2, 3, 4" in out


# --- a content line can never pass for the hunk marker -------------------------------------------------


def test_a_nul_byte_in_a_select_line_does_not_cut_the_statement_short():
    d = triage.DiffInfo(
        (triage.FileChange("app/a.py", "M", None, ("rows = q('SELECT a\x00 FROM t')",)),), (), 1)

    assert "10" in select(d, ()).rows


def test_a_changed_line_with_a_nul_byte_fails_closed():
    d = triage.DiffInfo((triage.FileChange("app/a.py", "M", None, ("x = 1\x00",)),), (), 1)
    sel = select(d, ())

    assert sel.fail_closed and any("NUL" in u for u in sel.unmapped)


def test_the_hunk_marker_is_recognised_by_identity_not_by_text():
    added = ["SELECT * FROM t", triage.HUNK_BREAK, "LIMIT 5"]

    assert triage._unbounded_select(added) is True
    assert triage._unbounded_select(["SELECT * FROM t", "", "LIMIT 5"]) is False


# --- an id line's own comment may name no ID ---------------------------------------------------------


@parametrize("line", [
    "- id: SEC-2  # ARC-3", "- id: ENG-7#ENG-6", "- id: 'SEC-2.5' # see REL-4",
    "- id: ARC-1 # id: REL-2", "- id: ARC-1 #SEC_3",
])
def test_an_id_line_whose_comment_names_an_id_is_a_problem(line):
    ids, problems = triage.parse_items_text(f"{line}\n")

    assert problems


@parametrize("line", ["- id: REL-4  # note", "- id: ENG-7 #why", "id: none # none"])
def test_an_id_line_with_a_plain_comment_is_fine(line):
    _ids, problems = triage.parse_items_text(f"{line}\n")

    assert not problems


def test_a_comment_glued_to_the_value_is_a_problem_even_without_an_id():
    _ids, problems = triage.parse_items_text("- id: ENG-7#note\n")

    assert problems


# --- the report never echoes the text of a line it rejected ---------------------------------------------


def test_a_rejected_line_is_named_by_number_and_never_echoed():
    _ids, problems = triage.parse_items_text("- id: ENG-7\nSECRET_TOKEN=abc123\n- id ENG\n")

    assert problems and not any("abc123" in p or "SECRET" in p for p in problems)
    assert any("line 2" in p for p in problems)


@parametrize("text", [
    "SECRET_TOKEN=abc123", "password: hunter2", "# api_key=sk-123 ARC-1", "- why: x, id: tok-9",
    "```yaml - id: SEC-2 token123", "- id: SECRET_TOKEN=abc123",
])
def test_no_part_of_a_rejected_file_reaches_the_report(text, capsys):
    world = World(files={"p.txt": f"- id: ENG-7\n{text}\n"})

    _rc, report, _err = run_main(["--items-file", "p.txt"], world, capsys)
    out = triage.render_comment(report)

    assert report["fail_closed"] is True
    for needle in ("abc123", "hunter2", "sk-123", "tok-9", "token123"):
        assert needle not in json.dumps(report) and needle not in out


def test_an_unmapped_item_value_that_is_not_shaped_like_an_id_is_not_echoed():
    sel = select(diff("app/a.py"), ["SECRET_TOKEN=abc123"])

    assert sel.fail_closed and not any("abc123" in u for u in sel.unmapped)


def test_an_unmapped_item_shaped_like_an_id_is_still_named():
    sel = select(diff("app/a.py"), ["SEC-2.99"])

    assert sel.unmapped == ["SEC-2.99"]


# --- a fence line carries nothing but the fence --------------------------------------------------------


@parametrize("line", ["```id: ARC-1", "```yaml - id: SEC-2", "~~~ id: REL-1",
                                  "``` why: x, id: ARC-1"])
def test_a_fence_line_that_carries_content_is_a_problem(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert problems


@parametrize("line", ["```", "```yaml", "``` yaml", "~~~", "```json5", "```c++"])
def test_a_bare_fence_with_a_language_tag_is_fine(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- a later id key with a short or letter-digit prefix is seen -------------------------------------------


@parametrize("line", ["- why: x, id: A1-2", "- why: x, id: A-2", "- note: y; id: T2-9"])
def test_a_later_id_key_with_a_short_prefix_is_a_problem(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert problems


# --- NUL bytes on lines git could not attribute to a file, and on removed lines ----------------------------


def test_an_unattributed_changed_line_with_a_nul_byte_fails_closed():
    d = triage.DiffInfo((triage.FileChange("app/a.py", "M"),), ("x = 1\x00",), 1)
    sel = select(d, ())

    assert sel.fail_closed and any("NUL" in u for u in sel.unmapped)


def test_a_removed_line_with_a_nul_byte_fails_closed():
    d = triage.DiffInfo((triage.FileChange("app/a.py", "M", None, (), ("x = 1\x00",)),), (), 1)

    assert any("NUL" in u for u in select(d, ()).unmapped)


def test_a_file_with_a_nul_byte_still_has_its_signals_scanned():
    d = triage.DiffInfo(
        (triage.FileChange("app/a.py", "M", None, ("queue.publish(x)", "y\x00")),), (), 2)

    assert "9" in select(d, ()).rows


# --- the hunk marker, through the real patch parser ----------------------------------------------------


def test_the_parser_puts_a_marker_between_two_hunks_of_one_file():
    by_file, _loose = triage.parse_patch_by_file(TWO_HUNKS)

    added = by_file["app/a.py"][0]
    assert len(added) == 3 and added[1] is triage.HUNK_BREAK


def test_a_removal_only_hunk_after_an_add_hunk_leaves_no_trailing_marker():
    patch = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,0 +2 @@\n+x = 1\n"
             "@@ -9 +9,0 @@\n-y = 2\n")

    by_file, _loose = triage.parse_patch_by_file(patch)

    assert by_file["a.py"] == (["x = 1"], ["y = 2"])


def test_consecutive_hunk_headers_add_one_marker_at_most():
    patch = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,0 +2 @@\n+x = 1\n"
             "@@ -5 +5,0 @@\n@@ -9,0 +10 @@\n+z = 3\n")

    by_file, _loose = triage.parse_patch_by_file(patch)

    assert by_file["a.py"][0] == ["x = 1", triage.HUNK_BREAK, "z = 3"]


def test_hunks_before_any_file_header_go_to_the_loose_bucket_with_a_marker():
    patch = "@@ -1,0 +2 @@\n+x = 1\n@@ -5,0 +6 @@\n+y = 2\n"

    _by_file, loose = triage.parse_patch_by_file(patch)

    assert loose[0] == ["x = 1", triage.HUNK_BREAK, "y = 2"]


def test_an_added_empty_line_is_content_not_a_hunk_boundary():
    patch = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,0 +2,3 @@\n"
             "+rows = db.execute('SELECT * FROM t'\n+\n+  ' LIMIT 5')\n")
    git = make_git("M\ta.py\n", "3\t0\ta.py\n", patch)

    assert "10" not in rows(triage.collect_diff("BASE", "HEAD", git=git))


# --- bad arguments: the edges of reading --add from the raw arguments ---------------------------------------


@parametrize("argv", [["--bogus", "--add"], ["--bogus", "--add="], ["--add", ",,", "--bogus"]])
def test_a_dangling_or_blank_add_on_bad_arguments_still_fails_closed(argv, capsys):
    rc, report, _err = run_main(argv, World(), capsys)

    assert rc == 0 and report["fail_closed"] is True
    assert FLOOR <= {e["row"] for e in report["selected"]}


def test_add_and_all_together_on_bad_arguments_are_both_kept(capsys):
    _rc, report, _err = run_main(["--bogus", "--add", "7", "--all"], World(), capsys)

    assert "operator asked for all review types" in report["overrides"]
    assert "7" in {e["row"] for e in report["selected"]}


# --- file-name-only errors for --available and the UTF-8 branches ------------------------------------------


def test_an_unreadable_available_file_error_names_the_file_not_its_directory(capsys):
    _rc, report, _err = run_main(["--available", "/tmp/x/-home-user-secret/skills.txt"], World(), capsys)

    assert "skills.txt" in report["error"] and "-home-user-secret" not in json.dumps(report)


def test_the_utf8_errors_do_not_name_the_directory(capsys):
    class Latin1(World):
        def _read(self, path):
            raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    _rc, items, _err = run_main(["--items-file", "/d/-home-user-secret/p.txt"], Latin1(), capsys)
    _rc, avail, _err = run_main(["--available", "/d/-home-user-secret/s.txt"], Latin1(), capsys)

    assert "-home-user-secret" not in json.dumps(items) + json.dumps(avail)


# --- grouped unresolved skills ---------------------------------------------------------------------------------


def test_a_single_unresolved_row_renders_in_the_singular():
    report = {"unresolved_skills": [{"row": "5", "names": ["trimtab-reviewer"], "how": "unresolved"}]}

    assert "- row 5:" in outside_json(triage.render_comment(report))


def test_rows_missing_different_skills_stay_in_separate_groups_in_order():
    report = {"unresolved_skills": [
        {"row": "2", "names": ["trimtab-review"], "how": "unresolved"},
        {"row": "5", "names": ["trimtab-reviewer"], "how": "unresolved"},
        {"row": "3", "names": ["trimtab-review"], "how": "unresolved"},
    ]}

    out = outside_json(triage.render_comment(report))

    assert "- rows 2, 3:" in out and "- row 5:" in out
    assert out.index("rows 2, 3") < out.index("row 5")


# --- which problem a line raises -----------------------------------------------------------------------------


@parametrize("line,fragment", [
    ("- why: x, id: ARC-1", "id key inside a free-text line"),
    ("### SEC-4 applies", "item ID in a heading or comment"),
    ("plain prose", "not an `id:` line"),
])
def test_each_rejected_shape_raises_its_own_problem(line, fragment):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert len(problems) == 1 and fragment in problems[0]


# --- the plan block as the repository writes it, and what its keys may hold ----------------------------

STAGE1_PLAN_BLOCK = """## Harness items applied
```yaml
- id: ENG-7
  why: the split is costly to reverse and rejected credible options; ADR 0013 records context
  files: [docs/notes/0013-split-base-and-instance.md]
- id: SEC-7
  why: controls C7-C11 are named in section 3b and deferred to their own authorised PRs; none is changed here
  files: [docs/notes/0009-trimtab.md]
- id: AGW-2
  why: "reviews run per AGW-2: three passes"
  files: [docs/notes/0013-trimtab-split-stage1-plan.md]
```
"""


def test_a_plan_block_as_the_repository_writes_it_parses_with_no_problem():
    ids, problems = triage.parse_items_text(STAGE1_PLAN_BLOCK)

    assert ids == ["ENG-7", "SEC-7", "AGW-2"] and not problems


@parametrize("key", ["files", "paths", "applies_to", "refs", "links"])
def test_the_list_valued_keys_of_a_plan_block_may_name_ids_in_paths(key):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n  {key}: [docs/notes/0013-SEC-2-x.md]\n")

    assert ids == ["ENG-7"] and not problems


def test_a_wrapped_why_value_is_accepted_and_may_name_ids():
    text = "- id: ENG-7\n  why: path-scoped rule reaches\n    the changed hook, see SEC-2.5\n"

    ids, problems = triage.parse_items_text(text)

    assert ids == ["ENG-7"] and not problems


def test_a_wrapped_value_may_not_hold_an_id_key():
    text = "- id: ENG-7\n  why: path-scoped rule\n    and id: ARC-1 as well\n"

    _ids, problems = triage.parse_items_text(text)

    assert len(problems) == 1 and "line 3" in problems[0]


def test_an_indented_line_after_an_id_line_is_not_a_continuation():
    text = "- id: ENG-7\n    plain prose that is indented\n"

    _ids, problems = triage.parse_items_text(text)

    assert any("line 2" in p for p in problems)


def test_an_indented_line_after_a_comment_is_not_a_continuation():
    text = "- id: ENG-7\n  why: x\n# heading\n    indented prose\n"

    _ids, problems = triage.parse_items_text(text)

    assert any("line 4" in p for p in problems)


# --- the later id key is found whatever follows it -----------------------------------------------------


@parametrize("line", [
    "- why: x, id: CT-LAYERING-3", "- why: x, id: CT-DATA-MODEL-4", 'why: x, id: " ARC-1"',
    "why: x, id: [ ARC-1 ]", "why: x, id: <ARC-1>", "why: x, itemId: ARC-1",
    "why: x, harnessItem: ARC-1", "why: x, item_id: ARC-1", "why: x, ITEM_ID: ARC-1",
    "why: x, id: AVERYLONGPREFIXNAME-1", "why: x, id: @ARC-1", "why: x, items: !ARC-1",
])
def test_a_later_id_key_is_found_whatever_its_value_looks_like(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert len(problems) == 1 and "id key inside a free-text line" in problems[0]


@parametrize("line", ["why: valid reason", "why: the android stack", "why: paid for it",
                                  "why: covers the idle path"])
def test_words_that_merely_end_in_id_or_start_with_item_are_not_keys(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- a fence tag is a language, never an ID -----------------------------------------------------------------


@parametrize("line", ["```ARC-1", "``` SEC-2.5", "~~~REL-4", "```SEC‑2", "~~~rel-4"])
def test_a_fence_tag_that_is_an_id_is_a_problem(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert any("line 2" in p for p in problems)


@parametrize("line", ["```yaml", "```json5", "```c++", "```py", "```C#", "~~~text"])
def test_the_usual_language_tags_are_fences(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- an item value is quoted only when it is shaped like an ID --------------------------------------------


@parametrize("value", ["hunter2", "Passw0rd123", "sk-abc123xyz456", "password-hunter2",
                                   "token-abc123456789", "a" * 40, "AB-" + "A" * 40 + "-1"])
def test_a_value_that_is_not_shaped_like_an_id_is_described_by_length(value):
    shown = triage.shown_item(value)

    assert value not in shown and "characters" in shown


@parametrize("value", ["SEC-2", "SEC-2.99", "sec-2", "ZZZ-9", "ENG", "SKL-x", "SKL-pdf",
                                   "ADR-0085", "CT-LAYERING-3", "TT-3"])
def test_a_value_shaped_like_an_id_is_named(value):
    assert triage.shown_item(value) == value


def test_an_id_value_that_is_a_secret_shape_is_not_echoed_in_the_report(capsys):
    world = World(files={"p.txt": "- id: hunter2\n- id: sk-abc123xyz456\n"})

    _rc, report, _err = run_main(["--items-file", "p.txt"], world, capsys)
    out = triage.render_comment(report)

    for needle in ("hunter2", "sk-abc123xyz456"):
        assert needle not in json.dumps(report) and needle not in out


# --- a very long line is a problem, and no pattern runs on it ---------------------------------------------


def test_a_very_long_line_is_a_problem_and_is_not_scanned():
    line = "*" * (triage.MAX_ITEMS_LINE + 1)

    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert len(problems) == 1 and "longer than" in problems[0] and "line 2" in problems[0]


def test_a_line_at_the_length_limit_is_judged_by_its_shape():
    line = "  why: " + "x" * (triage.MAX_ITEMS_LINE - 7)

    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- a digit-only comment, and NUL on an unattributed removed line ------------------------------------------


@parametrize("line", ["- id: SEC-2 # 3", "- id: SEC-2 # 2026", "- id: SEC-2 # PR 12"])
def test_a_comment_on_an_id_line_with_only_a_number_is_a_problem(line):
    _ids, problems = triage.parse_items_text(f"{line}\n")

    assert len(problems) == 1 and "names an ID or a number" in problems[0]


def test_an_unattributed_removed_line_with_a_nul_byte_fails_closed():
    d = triage.DiffInfo((triage.FileChange("app/a.py", "M"),), (), 1, ("x = 1\x00",))
    sel = select(d, ())

    assert any("could not attribute" in u for u in sel.unmapped)


def test_a_nul_on_an_unattributed_line_fails_closed_in_a_docs_only_diff():
    d = triage.DiffInfo((triage.FileChange("docs/a.md", "M"),), ("x\x00",), 1)

    sel = select(d, ())

    assert sel.fail_closed and set(sel.rows) != {"14"}


# --- a later key in any case, and a list line inside a wrapped value ---------------------------------------------


@parametrize("line", [
    "why: x, itemID: ARC-1", "why: x, ItemId: ARC-1", "why: x, HarnessItem: ARC-1",
    "why: x, harnessID: ARC-1", "why: x, ITEMS: ARC-1", "why: x, Item_Id: ARC-1",
])
def test_a_later_key_is_found_in_any_case_and_with_any_prefix(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert len(problems) == 1 and "id key inside a free-text line" in problems[0]


@parametrize("line", [
    "    - SEC-2.5", "    * ARC-1", "    + REL-4 applies", "    | SEC-2 | why |", "    1. ARC-1",
    "    2) ENG-7", "    > SEC-7",
])
def test_a_list_or_table_line_naming_an_id_inside_a_wrapped_value_is_a_problem(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n  why: reaches the hook\n{line}\n")

    assert len(problems) == 1 and "line 3" in problems[0]


@parametrize("line", ["    - covers the hook", "    1. the changed hook", "    see SEC-2.5 for the rule"])
def test_a_wrapped_value_may_use_a_list_marker_without_naming_an_id(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n  why: reaches the hook\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- a pathological line cannot stall the parser, and ordinary words are not keys --------------------------------


def unbounded_repeats(pattern):
    """The quantifiers of a compiled pattern that have no upper bound (`*`, `+`, `{n,}`)."""
    from re import _constants, _parser  # CPython's own parse tree: the structure, not a timing
    found = []

    def walk(items):
        for op, arg in items:
            if op in (_constants.MAX_REPEAT, _constants.MIN_REPEAT):
                _low, high, sub = arg
                if high == _constants.MAXREPEAT:
                    found.append(op)
                walk(sub)
            elif op is _constants.SUBPATTERN:
                walk(arg[-1])
            elif op is _constants.BRANCH:
                for branch in arg[1]:
                    walk(branch)
            elif op in (_constants.ASSERT, _constants.ASSERT_NOT):
                walk(arg[1])

    walk(_parser.parse(pattern.pattern, pattern.flags))
    return found


def test_the_pattern_that_once_stalled_has_only_bounded_quantifiers():
    # The old pattern took seconds on a run of `_` or `*`. The bound is the
    # pattern's structure, which does not vary with the machine the test runs on
    # (core CI runs four modules at once, so a wall-clock bound would be a flake).
    assert unbounded_repeats(triage.LATER_ID_KEY_RE) == []


def test_a_line_is_cut_off_before_any_pattern_reads_it():
    assert triage.MAX_ITEMS_LINE <= 2000
    ids, problems = triage.parse_items_text("- id: ENG-7\n" + "_" * (triage.MAX_ITEMS_LINE + 1) + "\n")
    assert ids == ["ENG-7"] and any("longer than" in p for p in problems)


@parametrize("ch", ["_", "*", "-", " ", ">", "`", "a", "1"])
@parametrize("prefix", ["# ", "why: ", "  ", "- id: ENG-7 # ", ""])
def test_a_line_of_the_maximum_length_is_judged_and_the_item_survives(prefix, ch):
    line = prefix + ch * (triage.MAX_ITEMS_LINE - len(prefix))
    text = "- id: ENG-7\n" + (("  why: x\n" + line + "\n") * 20)

    ids, _problems = triage.parse_items_text(text)

    assert ids == ["ENG-7"]


@parametrize("line", ["why: only valid: inputs are accepted", "why: avoid: retries",
                                  "why: paid: nothing", "why: Android: not used", "why: rapid: path",
                                  "why: invalid: input rejected", "why: Valid: yes"])
def test_a_word_ending_in_id_followed_by_a_colon_is_not_a_key(line):
    ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert ids == ["ENG-7"] and not problems


# --- a block list of paths may hold names that look like IDs ------------------------------------------------------


def test_a_block_list_of_files_with_progress_record_names_parses():
    text = ("- id: ENG-7\n  why: x\n  files:\n"
            "    - docs/notes/progress/0013-x/item-01-part1.md\n"
            "    - docs/notes/0013-split-base-and-instance.md\n")

    ids, problems = triage.parse_items_text(text)

    assert ids == ["ENG-7"] and not problems


def test_a_path_valued_key_does_not_exempt_the_next_key_from_the_continuation_rule():
    text = ("- id: ENG-7\n  files:\n    - docs/a/item-01-part1.md\n  why: reaches\n    - SEC-2.5\n")

    _ids, problems = triage.parse_items_text(text)

    assert len(problems) == 1 and "line 5" in problems[0]


def test_a_path_valued_key_still_may_not_hold_an_id_key():
    text = "- id: ENG-7\n  files:\n    - docs/a.md, id: ARC-1\n"

    _ids, problems = triage.parse_items_text(text)

    assert len(problems) == 1 and "line 3" in problems[0]


@parametrize("key", ["subItemId", "relatedItemIds", "item2Id", "securityReviewItemId",
                                 "ITEMID", "harnessITEM", "relatedID", "sub_item_id", "my.itemId"])
@parametrize("where", ["why", "wrapped"])
def test_a_multi_word_or_digit_key_is_found_on_a_free_text_or_wrapped_line(key, where):
    line = f"  why: x, {key}: ARC-1\n" if where == "why" else f"  why: x\n    y {key}: ARC-1\n"

    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}")

    assert len(problems) == 1 and "id key inside a free-text line" in problems[0]


@parametrize("line", ["why: VALID: all inputs", "why: PAID: nothing"])
def test_an_upper_case_word_ending_in_id_before_a_colon_fails_closed_and_that_is_accepted(line):
    _ids, problems = triage.parse_items_text(f"- id: ENG-7\n{line}\n")

    assert problems


# --- root HARNESS.md is a known agent-facing file --------------------------------------------


def test_a_harness_md_only_diff_is_not_fail_closed_and_selects_harness_rows():
    sel = select(diff("HARNESS.md"), (), floor=True)

    assert not sel.fail_closed and sel.unmapped == []
    assert {"3", "15"} <= set(sel.rows) and set(sel.rows) >= FLOOR


def test_a_harness_md_only_diff_is_not_the_docs_only_shortcut():
    sel = select(diff("HARNESS.md"), ())

    assert set(sel.rows) == {"3", "15"} and sel.suppressed == {}


def test_a_rules_pr_that_regenerates_harness_md_is_not_fail_closed():
    d = diff("HARNESS.md", "rules/AgentWorkflows.md", "rules/AuthorisedPlanRuns.md")
    sel = select(d, ["AGW-4", "NRM-3", "SEC-7", "ENG-7"], floor=True)

    assert not sel.fail_closed and sel.unmapped == []
    assert {"3", "15", "6"} <= set(sel.rows)


@parametrize("path", ["sub/HARNESS.md", "NOTES.md", "harness.md", "HARNESS.md.bak"])
def test_other_markdown_outside_the_known_roots_stays_unmapped_and_fails_closed(path):
    sel = select(diff("HARNESS.md", path), (), floor=True)

    assert sel.fail_closed and sel.unmapped == [path]
    assert FAIL_CLOSED <= set(sel.rows)


def test_the_skipped_label_for_an_unmapped_text_file_does_not_claim_it_was_unscanned():
    rep = report_for(diff("NOTES.md", added=["queue.publish(x)"]))

    rules = skipped_rules(rep)
    assert not any("binary or malformed" in r for r in rules.values())
    assert all(r.startswith("no signal (unmapped text files were scanned)") for r in rules.values())


def test_the_skipped_label_for_an_unmapped_binary_file_still_says_it_was_unscanned():
    rep = report_for(triage.DiffInfo((triage.FileChange("NOTES.md"),), binary=("NOTES.md",)))

    assert all("binary or malformed" in r for r in skipped_rules(rep).values())


def test_a_nul_byte_in_an_unmapped_text_file_keeps_the_unscanned_label():
    d = triage.DiffInfo((triage.FileChange("NOTES.md", "M", None, ("a\x00b",)),))

    assert all("binary or malformed" in r for r in skipped_rules(report_for(d)).values())


def test_a_deleted_root_harness_md_is_not_fail_closed():
    sel = select(diff("HARNESS.md", status="D"), ())

    assert not sel.fail_closed and {"3", "15"} <= set(sel.rows)


def test_a_rename_into_root_harness_md_is_not_fail_closed():
    sel = select(diff(("HARNESS.md", "R100", "docs/old.md")), ())

    assert not sel.fail_closed and {"3", "15"} <= set(sel.rows)


def test_a_rename_out_of_root_harness_md_to_an_unknown_name_fails_closed():
    sel = select(diff(("NOTES.md", "R100", "HARNESS.md")), ())

    assert sel.fail_closed and sel.unmapped == ["NOTES.md"]


def test_an_unmapped_rename_source_keeps_the_unscanned_label():
    d = diff(("docs/new.md", "R100", "NOTES.md"))

    assert all("binary or malformed" in r for r in skipped_rules(report_for(d)).values())


def test_an_unmapped_item_id_keeps_the_unscanned_label_on_a_clean_text_diff():
    rep = report_for(diff("app/a.py"), ["ZZZ-9"])

    assert rep["unmapped"] and all(
        "binary or malformed" in r for r in skipped_rules(rep).values())


def test_one_unscanned_file_among_unmapped_text_keeps_the_unscanned_label():
    d = triage.DiffInfo((triage.FileChange("NOTES.md"), triage.FileChange("blob.xyz")),
                        binary=("blob.xyz",))

    assert all("binary or malformed" in r for r in skipped_rules(report_for(d)).values())


ReviewTriageTests = build_tests(globals(), "ReviewTriageTests")

if __name__ == "__main__":
    unittest.main()
