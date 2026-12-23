#!/usr/bin/env python3
"""Deterministic review triage (ADR 0085): `trimtab review-triage`.

Maps harness item IDs and diff signals to review types. The model reports the
result; it does not choose. Standard library only (ENG-3). Read-only: it runs
`git diff` and prints a plan, as JSON or as the text of a PR comment. It writes
nothing: no file, no log. The evaluation record is a comment on the PR, which
the operator asks for and the skill posts.

What the package owns: the default rows (the former AGW-2 floor), the review types, the signals and the
fail-closed rules. What the instance owns, in `review-triage.json`
(`trimtab.review_triage_config`): the skills that answer each non-floor row and
the harness-item-to-row map. The file cannot name a default row's skill.

Fail closed (SEC-2.5): an unrecognised path, an item ID with no mapping, a
package checkout inside the tree under review, an invalid config, or any error
selects code correctness, test, harness and security review (rows 1a, 2, 3, 6),
plus the default rows. The floor itself is off (ADR 0109). An instance with no
config file runs the default rows only, and that is not an error.

The code must come from the installed snapshot, never from the tree under
review (AGW-2 prohibits executing reviewed code); it refuses when its own file
lies inside the checkout it is asked to triage.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Sequence

from trimtab import review_triage_config as triage_config
from trimtab import roots
from trimtab.review_triage_config import TriageConfig, TriageConfigError

FAIL_CLOSED_ROWS = ("1a", "2", "3", "6")

# AGW-2 delegates the choice to triage (the instance's ADR 0054), so the floor
# is off: diff signals and harness items choose (ADR 0109). The floor rows still
# run where triage cannot choose: a failed run, or an instance with no config.
AGW2_FLOOR_ROWS = triage_config.FLOOR_ROWS
# A constant, on purpose: a setting the agent could reach (a flag, the
# environment, a policy file) would let it loosen a REQUIRE (ADR 0085).
AGW2_FLOOR = False

COMMENT_MARKER = "<!-- review-triage-log -->"


class TriageError(Exception):
    """Raised for input the triage cannot interpret."""


# --------------------------------------------------------------------------
# Review types (ADR 0085).
# `recommended` skills each run; `alternatives` are used only when none of the
# recommended skills resolves and `substitution` allows it. `undetected`
# names the signals this module does not implement, so a skipped row never
# implies they were checked. The skills of the floor rows (1a, 2, 3, 4, 6) are
# constants here; every other row's skills come from the instance's
# review-triage.json (`effective_type`), so the package names no plugin.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewType:
    row: str
    name: str
    recommended: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    scope: str = ""
    rule: str = ""  # the rule that selects it, named when it is skipped
    # "yes": an alternative may replace a missing skill. "never": AGW-2 names
    # the pass, so a missing skill is a gap to report, not to substitute. There
    # is no per-project setting: nothing the agent can reach may loosen a
    # required pass (ADR 0085).
    substitution: str = "yes"
    undetected: str = ""


REVIEW_TYPES: dict[str, ReviewType] = {
    t.row: t
    for t in (
        ReviewType("1a", "Code: correctness", ("code-review",),
                   rule="any code change", substitution="never"),
        ReviewType("1b", "Code: spec conformance",
                   scope="Spec axis only", rule="a spec exists (--spec)"),
        # Rows 2, 3 and 4 are the three passes of `/trimtab-review`, which AGW-2
        # requires by that name. They run as that skill (so its citations check
        # and PR-body outputs come with it), and its absence is the gap to name,
        # not the absence of the agents it calls (ADR 0085).
        ReviewType("2", "Test coverage and quality", ("trimtab-review",),
                   scope="test-coverage pass", rule="any code change",
                   substitution="never"),
        ReviewType("3", "Harness conformance", ("trimtab-review",),
                   scope="harness pass",
                   rule="a path-scoped or plan-cited harness item applies; "
                        "rules/, CLAUDE.md, skills/, agents/, hooks or .claude/ "
                        "changed; SQL migration; or fail-closed",
                   substitution="never"),
        ReviewType("4", "Error handling / silent failure",
                   ("trimtab-review",), scope="silent-failure pass",
                   rule="ENG-2 or REL-5 item; try/except/catch, retry, fallback "
                        "or error-suppression signal",
                   substitution="never"),
        ReviewType("5", "Architecture", scope="ARC items",
                   rule="ARC item; new module or package",
                   undetected="cross-module imports"),
        ReviewType("6", "Security", ("security-review",),
                   rule="SEC item; auth, secrets, network, subprocess or open() "
                        "signal; SEC-7 path; infrastructure; or fail-closed",
                   substitution="never",
                   undetected="file I/O other than open()"),
        ReviewType("7", "Accessibility", rule="UI file changed"),
        ReviewType("8", "Observability", scope="REL-4",
                   rule="REL-4 item; logging, metrics or tracing calls",
                   undetected="a new cross-boundary operation without a log call"),
        ReviewType("9", "Reliability", scope="REL items",
                   rule="REL-1/2/3 item; handler, queue, Pub/Sub, outbox or "
                        "scheduled-job signal"),
        ReviewType("10", "Performance",
                   rule="ENG-6 item; unbounded select or new concurrency",
                   undetected="queries inside loops"),
        ReviewType("11", "Dependencies",
                   rule="ENG-3 item; manifest or lockfile changed"),
        ReviewType("12", "API / contract versioning", scope="ENG-4",
                   rule="ENG-4 item; public route, event schema, response model "
                        "or SQL migration"),
        ReviewType("13", "Infrastructure",
                   rule="Terraform, Docker, Cloud Run/Build, workflow or k8s file"),
        ReviewType("14", "Documentation",
                   rule="docs/**, README* or other prose docs changed",
                   undetected="docstring changes on public APIs"),
        ReviewType("15", "Agent-facing docs",
                   rule="rules/, CLAUDE.md, skills/, agents/, hooks or .claude/ changed"),
        ReviewType("16", "Code simplification (report-only)",
                   rule="offered when the diff is large or adds a module; "
                        "never run by default"),
    )
}
assert set(REVIEW_TYPES) == triage_config.ALL_ROWS


def effective_type(row: str, config: TriageConfig | None) -> ReviewType:
    """The review type with the instance's skills for a non-floor row.

    A floor row keeps its constant skills: the config cannot name it. With no
    config a non-floor row has no skill."""
    rt = REVIEW_TYPES[row]
    if config is None or row in triage_config.FLOOR_ROWS:
        return rt
    configured = config.skills(row)
    return replace(rt, recommended=configured.recommended, alternatives=configured.alternatives)


# --------------------------------------------------------------------------
# Item IDs -> review rows. Only IDs the instance's HARNESS.md lists map, and
# the instance's review-triage.json says to which rows. An ID with an unknown
# prefix, a number HARNESS.md does not list, or no covering key in the file is
# unmapped and fails closed (SEC-2.5). `trimtab instance --check` requires the
# file to cover every listed ID, so a new item cannot go unmapped unnoticed.
# --------------------------------------------------------------------------

PREFIX_RE = re.compile(r"[A-Z][A-Z0-9]{1,11}")
# `PREFIX-N[.N]` for a base item, `PREFIX-SLUG[-SLUG]-N[.N]` for a project item
# (`CT-LAYERING-3`). Whether it is known is decided by `map_item`.
ITEM_RE = re.compile(r"^([A-Z][A-Z0-9]{1,11})((?:-[A-Z][A-Z0-9]*)*)-(\d+)(?:\.\d+)*$")
# One `id:` line: a bare, single- or double-quoted ID and nothing else but a
# comment. Anything else that looks like an id line is a problem, not a skip.
ITEM_LINE_RE = re.compile(
    r"^\s*(?:-\s*)?id:\s*(?:\"([^\"\s#]+)\"|'([^'\s#]+)'|([^\s\"'#]+))(\s*)(#.*)?$"
)
# Anything that resembles an id key, in any case and with any bullet, brace,
# quote or emphasis around it. If it does not parse strictly it is a problem.
# List markers (`-`, `*`, `+`, `1.`, `1)`), blockquote `>`, table `|`, brackets
# and braces may all precede the key.
_LEAD = r"(?:[\s>|\-*+\[{(]|\d+[.)]\s)*"
ID_LOOKING_RE = re.compile(
    rf"^{_LEAD}[*_`\"']*(?:ids?|items?)[*_`\"']*\s*[:|]", re.IGNORECASE
)
# An item-ID-shaped word anywhere in a line. A line that holds one but is not an
# `id:` line (`- SEC-2.5`, `- **ARC-1**`, `- SEC-2, ARC-1`, `| SEC-2 | why |`,
# `- item_id: X`) would be dropped beside valid `id:` lines, so it is a problem.
#
# The shape is deliberately loose, so that a slip is caught and not dropped: any
# case, any dash (hyphen, non-breaking hyphen, en or em dash, minus), no boundary
# against `_` or `*`, nothing required after the digits. A false match, such as
# `x86-64`, only fails closed.
_DASH = "[-\u2010-\u2015\u2212\uFF0D\u00AD\uFE58\uFE63]"
ID_TOKEN_RE = re.compile(
    rf"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]{{1,11}}(?:{_DASH}[A-Za-z][A-Za-z0-9]*)*{_DASH}+\d"
)
# The line kinds an items file or a plan's `## Harness items applied` block may
# hold besides `id:` lines. Every other line is a problem (an allowlist, because
# each denylist of "ways to write an item" was found to miss the next one):
#   - blank lines and code fences;
#   - a free-text key line (`why: ...`), which may name IDs but may not also hold
#     an `id` key later on the line (`- why: auth, id: ARC-1`, `"id": "ARC-1"`);
#   - a heading or comment line (`#`, `//`, `<!--`) that names no ID.
FENCE_RE = re.compile(r"^\s*(?:```|~~~)\s*[\w+.#]*\s*$")  # a fence and a language tag only (no dash: an ID is not a tag)
FREE_TEXT_KEY_RE = re.compile(
    r"^\s*(?:-\s+)?(why|reason|rationale|evidence|note|notes|description|comment|"
    r"summary|kind|scope|severity|files|paths|applies_to|refs|links)\s*:", re.IGNORECASE
)
COMMENT_LINE_RE = re.compile(r"^\s*(?:#|<!--|//)")
# An id or item key later on a line, with any wrapper and whatever follows it
# (`"id": "SEC-2"`, `**id**: ARC-1`, `| id: ARC-1`, `items: [ARC-1]`, `itemId: X`,
# `item_id: X`): the value is not inspected, so a slug, a space or a bracket in it
# cannot hide the key. Prose such as `the id: field` fails closed too.
LATER_ID_KEY_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])[*_`\"']{0,3}(?i:ids?|items?)"
    r"|(?<=[a-z0-9])(?:Id|ID|Item|ITEM)s?|(?<=[A-Z])(?:ID|ITEM)S?|_(?i:ids?|items?))"
    r"[*_`\"']{0,3}\s{0,3}[:=|]"
)
# The key is anchored on its last word: `id` or `item` as a word of its own, an
# `Id` or `Item` hump after a lowercase letter or digit (`subItemId`, `item2Id`),
# an upper-case `ID` or `ITEM` tail (`ITEMID`), or an `_id` suffix. Every
# quantifier is bounded, so a run of `_` or `*` cannot make the pattern
# backtrack, and `valid:`, `avoid:` and `Android:` (no capital hump) are not keys.
# A wrapped line that starts as a list entry or a table row and names an ID
# (`  - SEC-2.5`, `  | SEC-2 |`) is an item written in the wrong place.
CONTINUATION_ITEM_RE = re.compile(r"^\s*(?:[-*+|>]|\d+[.)])\s")
# Keys whose wrapped lines are paths or links, where `item-01-part1.md` is not an ID.
PATH_VALUED_KEYS = frozenset({"files", "paths", "applies_to", "refs", "links"})
MAX_ITEMS_LINE = 2000  # a longer line is a problem, and no pattern runs on it
TRIMTAB_LOCK = ".claude/trimtab.json"


def base_prefixes(config: TriageConfig) -> frozenset[str]:
    """The prefixes of the items the instance's HARNESS.md lists."""
    found = (ITEM_RE.match(i) for i in config.harness_ids)
    return frozenset(m.group(1) for m in found if m)


def reserved_prefixes(config: TriageConfig) -> frozenset[str]:
    # `SKL` is reserved so a project cannot claim it, though no item uses it.
    return base_prefixes(config) | {"SKL"}


def is_project_item(item: str, config: TriageConfig, project_prefixes: Iterable[str]) -> bool:
    m = ITEM_RE.match(item)
    return (bool(m) and m.group(1) not in base_prefixes(config)
            and m.group(1) in set(project_prefixes))


def map_item(item: str, config: TriageConfig,
             project_prefixes: Iterable[str] = ()) -> frozenset[str] | None:
    """Rows an item selects besides row 3, or None when the ID is unmapped.

    A base item must be one the instance's HARNESS.md lists and one a key of
    review-triage.json covers. A project item is accepted on its prefix alone
    (no source lists a project's numbers), and `select` reports those as
    unvalidated. A project prefix never changes a base item's mapping.
    """
    m = ITEM_RE.match(item)
    if not m:
        return None
    if m.group(1) not in base_prefixes(config):
        return frozenset() if is_project_item(item, config, project_prefixes) else None
    if item not in config.harness_ids:
        return None
    rows = config.rows_for(item)
    return None if rows is None else frozenset(rows)


def shown_item(item: str) -> str:
    """An item value as the report may show it: only when it is shaped like an ID.

    An id value is whatever the items file held. Only a value of the shape of a
    harness or project ID (or a short typo of one: `sec-2`, `ENG`, `SKL-x`) is
    quoted; anything else is described by its length and never quoted."""
    if (ITEM_RE.match(item) and len(item) <= 32) or re.fullmatch(
        r"[A-Za-z]{2,12}-\d{1,4}(?:\.\d{1,3})*|[A-Z]{1,12}|[A-Za-z]{2,12}-[a-z]{1,8}", item
    ):
        return item
    return f"(an item value that is not an ID, {len(item)} characters)"


def parse_items_text(text: str) -> tuple[list[str], list[str]]:
    """(item IDs, problems) from `id:` keys only (the plan block, an items file).

    Only `id:` lines make items: `ADR-0085`, `UTF-8` or a path-scoped item list
    in prose never become one. `id: none` means no item. The file may hold only
    `id:` lines and the kinds listed at `FENCE_RE` (blank lines, fences,
    free-text key lines, headings and comments that name no ID); any other line,
    an id line that does not parse, and a non-blank text with no id line at all
    are problems. They fail closed instead of reading as "no item" or dropping
    an item.
    """
    seen: dict[str, None] = {}
    problems: list[str] = []
    saw_id_line = False
    # A problem names the line by number and says why. It never quotes the line:
    # the file is whatever `--items-file` pointed at, and the report is printed
    # and may be posted, so a rejected line must not carry its text out.
    in_free_text = False  # the previous line was a free-text key, so an indented one continues it
    path_valued = False   # and that key holds paths, whose wrapped lines may look like IDs
    for number, line in enumerate(text.replace("﻿", "").split("\n"), start=1):
        if len(line) > MAX_ITEMS_LINE:
            problems.append(f"line {number}: longer than {MAX_ITEMS_LINE} characters")
            in_free_text = False
            continue
        if not line.strip() or FENCE_RE.match(line):
            continue
        if not ID_LOOKING_RE.match(line):
            free = FREE_TEXT_KEY_RE.match(line)
            if free:
                in_free_text = True
                path_valued = free.group(1).lower() in PATH_VALUED_KEYS
                if LATER_ID_KEY_RE.search(line[free.end():]):
                    problems.append(f"line {number}: id key inside a free-text line")
            elif in_free_text and line[:1] in " \t":
                # A wrapped value: it may name IDs, and may not hold an id key.
                if LATER_ID_KEY_RE.search(line):
                    problems.append(f"line {number}: id key inside a free-text line")
                elif (not path_valued and CONTINUATION_ITEM_RE.match(line)
                      and ID_TOKEN_RE.search(line)):
                    problems.append(f"line {number}: a list or table line naming an ID inside a free-text value")
            elif COMMENT_LINE_RE.match(line):
                in_free_text = False
                if ID_TOKEN_RE.search(line) or LATER_ID_KEY_RE.search(line):
                    problems.append(f"line {number}: item ID in a heading or comment")
            else:
                in_free_text = False
                problems.append(f"line {number}: not an `id:` line")
            continue
        in_free_text = False
        saw_id_line = True
        m = ITEM_LINE_RE.match(line)
        if not m:
            problems.append(f"line {number}: unparsed id line")
            continue
        spaces, comment = m.group(4), m.group(5)
        if comment and not spaces:
            problems.append(f"line {number}: a comment glued to the id value")
        elif comment and (
            ID_TOKEN_RE.search(comment) or LATER_ID_KEY_RE.search(comment)
            or re.search(r"\d", comment)
        ):
            problems.append(f"line {number}: the comment on an id line names an ID or a number")
        value = m.group(1) or m.group(2) or m.group(3)
        if value.lower() != "none":
            seen.setdefault(value, None)
    if text.strip() and not saw_id_line:
        problems.append("items file has no `id:` lines")
    return list(seen), problems


def extract_item_ids(text: str) -> list[str]:
    """Just the IDs of `parse_items_text`."""
    return parse_items_text(text)[0]


def project_prefixes_from(lock_text: str | None, config: TriageConfig) -> list[str]:
    """The project's item prefix from `.claude/trimtab.json` at the base revision.

    Read by the script from the base revision, never from the tree under review
    and never from the command line, so the agent cannot supply or alter it.
    A prefix that collides with a base prefix is an error, not a shadow.
    """
    if lock_text is None:
        return []
    try:
        data = json.loads(lock_text)
    except json.JSONDecodeError as exc:
        raise TriageError(f"{TRIMTAB_LOCK} at the base revision is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise TriageError(f"{TRIMTAB_LOCK} at the base revision must be an object")
    if "id_prefix" not in data:
        return []
    prefix = data["id_prefix"]
    if not isinstance(prefix, str) or not PREFIX_RE.fullmatch(prefix):
        raise TriageError(
            f"id_prefix in {TRIMTAB_LOCK} must be 2-12 upper-case letters or digits, "
            f"starting with a letter (got {prefix!r})"
        )
    if prefix in reserved_prefixes(config):
        raise TriageError(f"id_prefix {prefix!r} in {TRIMTAB_LOCK} collides with a base prefix")
    return [prefix]


REF_RE = re.compile(r"[A-Za-z0-9._/~^@{}+-]+")
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def validate_ref(ref: str) -> str:
    """A ref that cannot be read by git as an option or split into arguments."""
    if not isinstance(ref, str) or ref.startswith("-") or not REF_RE.fullmatch(ref):
        raise TriageError(f"unsafe git ref {ref!r}: no leading '-', spaces or control characters")
    return ref


# --------------------------------------------------------------------------
# Diff signals.
# --------------------------------------------------------------------------

CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".java",
            ".rb", ".sh", ".bash", ".php", ".kt", ".cs", ".sql"}
CONFIG_EXT = {".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".lock", ".txt"}
UI_EXT = {".html", ".htm", ".tsx", ".jsx", ".vue", ".css", ".scss", ".svelte"}
STYLE_EXT = {".css", ".scss"}  # UI, but no logic to review for correctness
DOC_EXT = {".md", ".rst", ".adoc"}
INFRA_EXT = {".tf", ".tfvars"}
AGENT_ROOTS = {"rules", "skills", "agents", "hooks"}
KNOWN_NAMES = {"Dockerfile", "Makefile", "LICENSE", "CODEOWNERS", ".gitignore",
               ".gitattributes", ".editorconfig", ".gitleaks.toml", ".trivyignore",
               ".bandit-allowlist.yml", "write-allowlist", "Pipfile", "Procfile"}
MANIFESTS = {"requirements.txt", "pyproject.toml", "package.json",
             "package-lock.json", "poetry.lock", "uv.lock", "Pipfile",
             "Pipfile.lock", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock",
             "yarn.lock", "pnpm-lock.yaml", "setup.py", "setup.cfg"}
MODULE_MARKERS = {"__init__.py", "go.mod", "Cargo.toml", "mod.rs", "index.ts"}
SEC7_NAMES = {"CODEOWNERS", ".gitleaks.toml", ".trivyignore", ".bandit-allowlist.yml"}
LARGE_DIFF_LINES = 400
SELECT_WINDOW_LINES = 8


class _HunkBreak(str):
    """The marker between the added lines of two hunks of one file.

    It is recognised by identity (`is HUNK_BREAK`), never by its text, so no
    line of content can be mistaken for it."""


HUNK_BREAK = _HunkBreak("")


def _unbounded_select(lines: Sequence[str]) -> bool:
    """A SELECT ... FROM statement (up to ';' or a few lines) with no LIMIT n."""
    for i, line in enumerate(lines):
        if not re.search(r"\bselect\b", line, re.I):
            continue
        # A statement ends at `;` and never runs across a hunk boundary.
        window: list[str] = []
        for ln in lines[i:i + SELECT_WINDOW_LINES]:
            if ln is HUNK_BREAK:
                break
            window.append(ln)
        stmt = "\n".join(window).split(";")[0]
        if re.search(r"\bfrom\b", stmt, re.I) and not re.search(
            r"\blimit\s+(\d+|%s|\?|:\w+|\$\d+|\{\w+\})", stmt, re.I
        ):
            return True
    return False


@dataclass(frozen=True)
class Signal:
    label: str
    rows: frozenset[str]
    pattern: re.Pattern[str] | None = None
    predicate: Callable[[Sequence[str]], bool] | None = None
    on_removed: bool = False  # also fires when matching lines are deleted

    def fires(self, lines: Sequence[str], removed: bool = False) -> bool:
        if removed and not self.on_removed:
            return False
        if self.pattern is not None and any(self.pattern.search(ln) for ln in lines):
            return True
        return bool(self.predicate and not removed and self.predicate(lines))


CONTENT_SIGNALS: tuple[Signal, ...] = (
    Signal("error-handling", frozenset({"4"}), re.compile(
        r"\b(except|catch|retry|retries|backoff|fallback)\b|\btry\s*[:{]|"
        r"\.catch\(|\|\|\s*true\b|\bset\s+\+e\b|contextlib\.suppress|2>\s*/dev/null",
        re.I), on_removed=True),
    Signal("security", frozenset({"6"}), re.compile(
        r"\b(subprocess|os\.system|Popen|requests|httpx|urllib|aiohttp|socket|"
        r"fetch|oauth|auth|authz|authn|authenticat\w*|authoriz\w*|secret|secrets|"
        r"token|password|credential\w*|api_key)\b|\bopen\(", re.I), on_removed=True),
    Signal("observability", frozenset({"8"}), re.compile(
        r"\b(logger|logging|structlog|opentelemetry|tracer|prometheus\w*)\b|"
        r"\blog\.(debug|info|warn\w*|error)\b|\bmetrics?\.", re.I)),
    Signal("reliability", frozenset({"9"}), re.compile(
        r"\b(pubsub|outbox|dead.?letter|dlq|idempoten\w*|scheduler|cron)\b|"
        r"\bqueue\b|def handle_|message handler|pub/sub", re.I), on_removed=True),
    Signal("concurrency", frozenset({"10"}), re.compile(
        r"asyncio\.gather|ThreadPoolExecutor|ProcessPoolExecutor|create_task",
        re.I)),
    Signal("unbounded-select", frozenset({"10"}), predicate=_unbounded_select),
    Signal("contract", frozenset({"12"}), re.compile(
        r"@(app|router)\.(get|post|put|patch|delete)\b|\bAPIRouter\b|"
        r"\bBaseModel\b")),
)


@dataclass(frozen=True)
class FileChange:
    path: str
    status: str = "M"  # git name-status letter: A, M, D, R, C, or ? if malformed
    old_path: str = ""  # source of a rename; classified too (copies are not)
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()


@dataclass(frozen=True)
class DiffInfo:
    files: tuple[FileChange, ...]
    # Lines git output could not attribute to a file (and, in unit tests, a
    # flat pool). Scanned whenever any non-prose file changed.
    added_lines: tuple[str, ...] = ()
    changed_line_count: int = 0
    removed_lines: tuple[str, ...] = ()
    # Paths git reports as binary (numstat `-\t-`). A code or config file that
    # git calls binary hides its content from every signal, so it fails closed.
    binary: tuple[str, ...] = ()

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(p for f in self.files for p in (f.path, f.old_path) if p)


@dataclass
class Selection:
    rows: dict[str, list[str]] = field(default_factory=dict)  # row -> reasons
    unmapped: list[str] = field(default_factory=list)
    unvalidated: list[str] = field(default_factory=list)  # project items, prefix only
    fail_closed: bool = False
    offered: dict[str, list[str]] = field(default_factory=dict)
    # False for a run that failed before looking: its unselected rows were not
    # checked, so the report must not say they had no signal.
    evaluated: bool = True
    # Why a run that did not fail still looked at nothing beyond the floor (no
    # config): its unselected rows read "not evaluated", never "no signal".
    unevaluated_why: str = ""
    # True once any unmapped entry was not scanned for signals (a binary or
    # malformed one). An unmapped text file is scanned and does not set it.
    unscanned: bool = False
    # Rows the docs-only rule removed (row -> why they had been selected).
    suppressed: dict[str, list[str]] = field(default_factory=dict)

    def add(self, row: str, reason: str) -> None:
        reasons = self.rows.setdefault(row, [])
        if reason not in reasons:
            reasons.append(reason)

    def add_unmapped(self, what: str, scanned: bool = False) -> None:
        """Record an unmapped entry. Unless the caller scanned its content it
        counts as unscanned, so the report never claims a look it did not take."""
        if not scanned:
            self.unscanned = True
        if what not in self.unmapped:
            self.unmapped.append(what)


def classify_path(path: str) -> set[str]:
    """Classes of a path; empty means unrecognised (fail closed)."""
    p = PurePosixPath(path)
    parts = p.parts
    name, ext = p.name, p.suffix.lower()
    classes: set[str] = set()

    if ".github" in parts and "workflows" in parts:
        classes |= {"infra", "sec7"}
    if name in SEC7_NAMES:
        classes.add("sec7")
    if ".claude" in parts:
        # Project settings, rules, agents, overrides, lock and the write
        # allowlist: harness and security-control territory.
        classes |= {"agent_docs", "sec7"}
    # Root HARNESS.md is the registry `trimtab registry` generates on every rules
    # change: agent-facing prose. Only that exact path; a nested or renamed file
    # is unknown markdown and fails closed.
    if (parts and parts[0] in AGENT_ROOTS) or name in {"CLAUDE.md", "SKILL.md"} or path == "HARNESS.md":
        classes.add("agent_docs")
        if parts and parts[0] in AGENT_ROOTS and not ext:
            # An extensionless file here is an executable (a hook, a script):
            # review it as code and as a security-control candidate.
            classes |= {"code", "sec7"}
    if name == "Dockerfile" or name.startswith("Dockerfile.") or ext in INFRA_EXT:
        classes.add("infra")
    if (re.match(r"(cloudbuild|docker-compose|cloudrun)", name)
            or re.fullmatch(r"service\.ya?ml", name)
            or {"k8s", "kubernetes"} & set(parts)):
        classes.add("infra")
    if name in MANIFESTS:
        classes.add("manifest")
    if ext == ".sql" or "migrations" in parts:
        classes.add("migration")
    if ext in UI_EXT or "templates" in parts:
        classes.add("ui")
        if ext not in STYLE_EXT:
            classes.add("code")  # templates and components hold logic
    # Prose. Only docs/** and README* count as plain docs (and so as eligible
    # for the docs-only shortcut); a rules/ or skills/ file stays agent-facing.
    # Any other markdown is unrecognised and fails closed.
    # A README is prose only when it is a prose file: no extension or a prose
    # one. README.pl or README.exe is unrecognised and fails closed.
    stem = name[: len(name) - len(ext)] if ext else name
    is_readme = stem.upper() == "README" and ext in (DOC_EXT | {""})
    if ext in DOC_EXT or is_readme:
        if "agent_docs" in classes:
            classes.add("prose")
        elif (parts and parts[0] == "docs") or is_readme:
            classes |= {"doc", "prose"}
    if "agent_docs" in classes and "prose" not in classes:
        # Anything under rules/, skills/, agents/, hooks/ or .claude/ that is not
        # prose is executable or configuration, whatever its extension (.pl, .lua,
        # .c, none): review it as code rather than as an unknown kind of document.
        classes.add("code")
    if ext in CODE_EXT and ext not in DOC_EXT:
        classes.add("code")
    if ext in CONFIG_EXT:
        classes.add("config")
    if name in KNOWN_NAMES and not classes:
        classes.add("config")
    if name in MODULE_MARKERS:
        classes.add("module_marker")
    return classes


def select(
    diff: DiffInfo,
    config: TriageConfig,
    item_ids: Iterable[str] = (),
    spec_exists: bool = False,
    floor: bool = False,
    project_prefixes: Iterable[str] = (),
    unparsed: Iterable[str] = (),
) -> Selection:
    sel = Selection()
    items = list(dict.fromkeys(item_ids))
    for problem in unparsed:  # a mangled items line is never read as "no item"
        sel.add_unmapped(problem)

    # Items: unmapped (unknown prefix, or a number the harness lacks) -> fail closed.
    for item in items:
        rows = map_item(item, config, project_prefixes)
        if rows is None:
            # Name the item only when it is shaped like one: an id value is
            # whatever the file held, and a report must not carry its text out.
            sel.add_unmapped(shown_item(item))
            continue
        if is_project_item(item, config, project_prefixes):
            sel.unvalidated.append(item)
        sel.add("3", f"harness item {item} applies")
        for row in sorted(rows):
            sel.add(row, f"item {item}")

    all_classes: list[set[str]] = []
    scan_added: list[str] = []
    scan_removed: list[str] = []
    per_file_added: list[tuple[str, ...]] = []
    for fc in diff.files:
        if fc.status == "?":
            sel.add_unmapped(fc.path or "(malformed name-status line)")
            continue
        if any("\x00" in ln for ln in (*fc.added, *fc.removed)):
            # Git showed a file as text although a line holds a NUL byte (it only
            # looks at the start of a file): its content is not what it seems.
            sel.add_unmapped(f"{fc.path} (a changed line holds a NUL byte; content unseen)")
        classes = classify_path(fc.path)
        if not classes:
            # Scanned only when git showed text; a binary file has no lines.
            sel.add_unmapped(fc.path, scanned=fc.path not in diff.binary)
            # An unrecognised text file still has lines: scan them, so a run
            # that fails closed on it still picks up the signal rows. A binary
            # one has none to scan and stays reported as unseen.
            all_classes.append({"unmapped"})
            scan_added += fc.added
            scan_removed += fc.removed
            per_file_added.append(fc.added)
            continue
        if fc.old_path and fc.status.startswith("R"):
            # A rename's source counts; a copy's source did not change.
            old_classes = classify_path(fc.old_path)
            if not old_classes:
                sel.add_unmapped(fc.old_path)
            classes = classes | old_classes
        all_classes.append(classes)
        if fc.path in diff.binary or (fc.old_path and fc.old_path in diff.binary):
            # Whatever its class: git cannot show a binary file's content, and
            # prose has no reason to be binary.
            sel.add_unmapped(f"{fc.path} (git reports it as binary; its content is unseen)")
        if classes - {"prose", "doc"}:  # content signals only on non-prose files
            scan_added += fc.added
            scan_removed += fc.removed
            per_file_added.append(fc.added)
        if classes & {"code", "config"} or "migration" in classes:
            sel.add("1a", f"code change: {fc.path}")
            sel.add("2", f"code change: {fc.path}")
        if "ui" in classes:
            sel.add("7", f"UI file: {fc.path}")
        if "manifest" in classes:
            sel.add("11", f"manifest/lockfile: {fc.path}")
        if "infra" in classes:
            sel.add("13", f"infrastructure file: {fc.path}")
            sel.add("6", f"infrastructure file: {fc.path}")
        if "sec7" in classes:
            sel.add("6", f"SEC-7 path: {fc.path}")
        if "migration" in classes:
            sel.add("3", f"SQL migration (no review skill; gap): {fc.path}")
            sel.add("12", f"SQL migration (no review skill; gap): {fc.path}")
        if "agent_docs" in classes:
            sel.add("15", f"agent-facing file: {fc.path}")
            sel.add("3", f"agent-facing file: {fc.path}")
        if "doc" in classes:
            sel.add("14", f"prose docs: {fc.path}")
        if fc.status == "A" and "module_marker" in classes:
            sel.add("5", f"new module: {fc.path}")
            sel.offered.setdefault("16", []).append(f"new module: {fc.path}")

    # A binary numstat path that is not the name of any changed file means the
    # two outputs disagree about what changed: its content is unseen, so fail.
    known_paths = {p for fc in diff.files for p in (fc.path, fc.old_path) if p}
    for path in diff.binary:
        if path not in known_paths:
            sel.add_unmapped(f"{path} (git reports it as binary, but no changed file has "
                             "that name)")

    # Content signals run whenever any non-prose file changed (code, config, UI
    # templates, manifests, infra); lines are pooled per non-prose file, plus
    # any lines git output could not attribute to a file. A signal that reads
    # statements across lines (the unbounded select) is judged one file at a
    # time, so the end of one file cannot join the start of the next.
    if any("\x00" in ln for ln in (*diff.added_lines, *diff.removed_lines)):
        sel.add_unmapped("(a changed line git could not attribute to a file holds a NUL byte)")
    if any(c - {"prose", "doc"} for c in all_classes):
        scan_added += diff.added_lines
        scan_removed += diff.removed_lines
        groups = [*per_file_added, tuple(diff.added_lines)]
        for sig in CONTENT_SIGNALS:
            added_fires = (
                any(sig.fires(g) for g in groups) if sig.predicate is not None
                else sig.fires(scan_added)
            )
            if added_fires:
                for row in sorted(sig.rows):
                    sel.add(row, f"{sig.label} signal in added code")
            # Deleting a guard is as risky as adding a call.
            if sig.fires(scan_removed, removed=True):
                for row in sorted(sig.rows):
                    sel.add(row, f"{sig.label} signal in removed code")

    if spec_exists:
        sel.add("1b", "a spec exists for this branch")
    if diff.changed_line_count > LARGE_DIFF_LINES:
        sel.offered.setdefault("16", []).append(
            f"diff of {diff.changed_line_count} lines exceeds {LARGE_DIFF_LINES}"
        )

    # Prose-docs-only and no harness item: row 14 only.
    docs_only = (
        bool(all_classes)
        and not sel.unmapped
        and all("doc" in c and c <= {"doc", "prose"} for c in all_classes)
        and not items
    )
    if docs_only:
        # Say what the rule removed, so the report does not call it "no signal".
        sel.suppressed = {r: why for r, why in sel.rows.items() if r != "14"}
        sel.rows = {"14": sel.rows.get("14", [])}

    if floor:
        for row in AGW2_FLOOR_ROWS:
            sel.add(row, "AGW-2 floor: the three required passes always run")

    if sel.unmapped or not diff.files:
        sel.fail_closed = True
        why = (
            "unmapped: " + ", ".join(sel.unmapped) if sel.unmapped else "empty diff"
        )
        # The floor rows too, though the floor is off: a run that could not judge
        # the change never asks for less than it did with the floor on.
        for row in FAIL_CLOSED_ROWS + AGW2_FLOOR_ROWS:
            sel.add(row, f"fail closed ({why})")
    return sel


def effort_level(selection: Selection, changed_lines: int) -> str:
    """Effort for /code-review from diff size and risk. Never max or ultra:
    those are the operator's to ask for."""
    # AGW-2 requires `/code-review` on every review, so it never runs at the
    # shallowest depth: a small diff gets `medium`, a large one `high`.
    levels = ["low", "medium", "high"]
    idx = 1 if changed_lines <= LARGE_DIFF_LINES else 2  # the same bound as the row-16 offer
    # Only a real security signal raises effort. Row 6 is always present with
    # the AGW-2 floor on (or fail closed), and that must not inflate every run.
    if any(not r.startswith(("AGW-2 floor", "fail closed"))
           for r in selection.rows.get("6", [])):
        idx = min(idx + 1, 2)
    if not selection.evaluated:
        idx = 2  # the run failed before it measured the diff: assume a large one
    return levels[idx]


# --------------------------------------------------------------------------
# Skill resolution and report.
# --------------------------------------------------------------------------


UNCONFIGURED = "(no skill configured for this row)"


def substitutes(rt: ReviewType) -> tuple[str, ...]:
    """The alternatives that may stand in for the row's recommended skills: none where AGW-2 names the pass.
    `resolve` and the review loop's recompute (`trimtab review-round`) both read it, so they cannot differ."""
    return rt.alternatives if rt.substitution == "yes" else ()


def resolve(
    rt: ReviewType,
    available: frozenset[str] | None,
) -> tuple[list[str], list[str], str]:
    """(skills to run, names that did not resolve, how).

    A row with no skill configured is a gap, never a silent pass: `how` is
    "unconfigured" and the report names it under the unresolved skills."""
    if not rt.recommended:
        return [], [UNCONFIGURED], "unconfigured"
    if available is None:
        return list(rt.recommended), [], "unverified"
    ok = [s for s in rt.recommended if s in available]
    missing = [s for s in rt.recommended if s not in available]
    if ok:
        return ok, missing, "resolved"
    alts = substitutes(rt)
    alt = next((s for s in alts if s in available), None)
    if alt:
        return [alt], missing, "alternative"
    return [], missing + [s for s in alts if s not in available], "unresolved"


def build_report(
    selection: Selection,
    diff: DiffInfo,
    available: frozenset[str] | None = None,
    add_rows: Iterable[str] = (),
    run_all: bool = False,
    config: TriageConfig | None = None,
) -> dict:
    overrides: list[str] = []
    rows = dict(selection.rows)
    if run_all:
        overrides.append("operator asked for all review types")
        for row in REVIEW_TYPES:
            rows.setdefault(row, ["operator override: all"])
    for row in add_rows:
        if row not in REVIEW_TYPES:
            raise TriageError(f"unknown review row {row!r}")
        overrides.append(f"operator added row {row}")
        rows.setdefault(row, ["operator override: added"])

    order = sorted(REVIEW_TYPES, key=lambda r: (int(re.match(r"\d+", r).group()), r))
    selected, skipped, unresolved = [], [], []
    for row in order:
        rt = effective_type(row, config)
        if row in rows:  # row 16 is only ever here by operator override
            skills, missing, how = resolve(rt, available)
            entry = {
                "row": row, "type": rt.name, "skills": skills, "scope": rt.scope,
                "resolution": how, "reasons": rows[row],
            }
            if row == "1a":
                entry["effort"] = effort_level(selection, diff.changed_line_count)
            selected.append(entry)
            if missing:
                unresolved.append({"row": row, "names": missing, "how": how})
        elif row == "16" and row in selection.offered:
            continue  # reported under "offered", not "skipped"
        else:
            if row in selection.suppressed:
                rule = ("dropped by the docs-only rule (trimtab-core ADR 0085: prose docs only selects "
                        f"row 14 only): {rt.rule}")
            elif selection.unevaluated_why:
                rule = f"not evaluated ({selection.unevaluated_why}): {rt.rule}"
            elif not selection.evaluated:
                rule = f"not evaluated (the run failed): {rt.rule}"
            elif selection.unmapped and selection.unscanned:
                rule = ("no signal in the scanned input (a binary or malformed unmapped "
                        f"entry was not scanned): {rt.rule}")
            elif selection.unmapped:
                rule = f"no signal (unmapped text files were scanned): {rt.rule}"
            else:
                rule = f"no signal: {rt.rule}"
            if rt.undetected:
                rule += f" (not detected by this script: {rt.undetected})"
            skipped.append({"row": row, "type": rt.name, "rule": rule})

    return {
        "fail_closed": selection.fail_closed,
        "unmapped": selection.unmapped,
        # Project items are accepted on their prefix alone: no source lists a
        # project's numbers, so a typo among them is not caught here.
        "unvalidated_items": selection.unvalidated,
        "overrides": overrides,
        "selected": selected,
        "skipped": skipped,
        "offered": [
            {"row": r, "type": REVIEW_TYPES[r].name, "reasons": why}
            for r, why in selection.offered.items()
            if r not in {e["row"] for e in selected}
        ],
        "unresolved_skills": unresolved,
        "skills_verified": available is not None,
        "changed_lines": diff.changed_line_count,
    }


# Anchored, so a repository path such as `web/home/x` is left alone; the known
# prefixes under which a home directory also lives (`/var/home`, `/mnt/home`,
# macOS's `/System/Volumes/Data/Users`) are named, because the anchor would
# otherwise let them through.
_HOME_PATH_RE = re.compile(
    r"(?<![\w.~-])(?:/System/Volumes/Data/Users/[^/\s:]+|/(?:var|mnt)/home/[^/\s:]+|"
    r"/(?:home|Users)/[^/\s:]+|/root(?=[/\s:]|$))"
)


def _redact_paths(text: str) -> str:
    """Error text goes into a public PR comment: a home directory is not for it."""
    return _HOME_PATH_RE.sub("~", text)


def fail_closed_report(
    error: str,
    context: dict | None = None,
    add_rows: Iterable[str] = (),
    run_all: bool = False,
) -> dict:
    """The report for a failed run. It always carries the AGW-2 floor.

    `context` holds the SHAs the run had resolved when it failed, so the record
    still names the range, and the config when it had loaded (the skills of a
    row the operator added). The operator's `--all` and `--add` only widen, so
    they are kept. A row that is not a review type is dropped on its own, named
    in `overrides` (and by the caller on stderr); the others stay selected and
    the run still fails closed.
    """
    error = _redact_paths(error)
    sel = Selection(fail_closed=True, evaluated=False)
    for row in FAIL_CLOSED_ROWS + AGW2_FLOOR_ROWS:
        sel.add(row, f"fail closed (triage error: {error})")
    wanted = list(add_rows)
    known = [r for r in wanted if r in REVIEW_TYPES]
    report = build_report(sel, DiffInfo(files=()), add_rows=known, run_all=run_all,
                          config=(context or {}).get("config"))
    report["overrides"] += [
        f"operator row {r!r} is not a review type; dropped" for r in wanted if r not in REVIEW_TYPES
    ]
    report["error"] = error
    report["floor"] = True
    report["changed_lines"] = None  # never measured: not 0
    for key in ("base_sha", "head_sha"):
        if context and context.get(key):
            report[key] = context[key]
    return report


# --------------------------------------------------------------------------
# Edges: git, files, CLI. Each is injectable (Edges) so the logic above and
# the wiring below are testable without git or the filesystem.
# --------------------------------------------------------------------------

GitRunner = Callable[..., "subprocess.CompletedProcess[bytes]"]


GIT_TIMEOUT_SECONDS = 60


# The only environment git ever sees. The agent writes the environment of every
# command it runs, so none of it is passed on: not `PATH` (which `git` would be
# looked up on), not `HOME` or `XDG_CONFIG_HOME` (which select a global config
# that can define a textconv driver or an attributes file), and no `GIT_*`
# (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_EXTERNAL_DIFF` ...). A repository's own
# `.git/config` still applies; the diff flags below neutralise what it can do.
GIT_ENV = {
    # Root-owned system directories only, so git is found where a distribution
    # or a site installs it, and never where the agent can put a `git` of its own.
    "PATH": "/usr/bin:/bin:/usr/local/bin",
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
}
# Config for every diff call: no attributes file, no fsmonitor, paths unquoted.
GIT_DIFF_CONFIG = ["-c", "core.attributesFile=/dev/null", "-c", "core.fsmonitor=false",
                   "-c", "core.quotePath=false"]


def _git(args: list[str], run: GitRunner = subprocess.run) -> str:
    """Run git read-only and return stdout. Git's own error text is kept.

    Runs with the fixed `GIT_ENV`, a checked exit and a timeout, so a failed
    step is an error and never an empty result.
    """
    cmd = " ".join(args)
    try:
        out = run(["git", *args], check=True, capture_output=True,
                  timeout=GIT_TIMEOUT_SECONDS, env=dict(GIT_ENV))
    except subprocess.CalledProcessError as exc:
        err = exc.stderr
        err = err.decode("utf-8", "replace") if isinstance(err, bytes) else (err or "")
        raise TriageError(
            f"git {cmd} failed (exit {exc.returncode}): {err.strip()[:300] or 'no stderr'}"
        ) from exc
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise TriageError(f"git {cmd} failed: {exc}") from exc
    data = out.stdout
    return data.decode("utf-8", "replace") if isinstance(data, bytes) else data


def parse_name_status(text: str) -> list[FileChange]:
    """`git diff --name-status` output; a rename or copy keeps both paths.

    Split on "\\n" only: other separators can occur inside a path.
    """
    files: list[FileChange] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        status, *paths = line.split("\t")
        if not paths:
            # Malformed: keep it so it fails closed rather than vanish.
            files.append(FileChange(path=line.strip(), status="?"))
            continue
        old = paths[0] if len(paths) == 2 else ""
        files.append(FileChange(path=paths[-1], status=status[0], old_path=old))
    return files


def parse_patch_by_file(
    text: str,
) -> tuple[dict[str, tuple[list[str], list[str]]], tuple[list[str], list[str]]]:
    """Per-file (added, removed) lines of a `git diff -U0` patch, plus the
    lines that could not be attributed to a file.

    Stateful: `---`/`+++` are headers only between a file's `diff --git` line
    and its first `@@`. Inside a hunk every line is classified by its first
    character, so content such as `-- sql comment` or `++counter` is kept.
    Split on "\\n" only: form feed, NEL, bare CR and the like are content, and
    splitting on them would drop the text after them from the scan.
    """
    by_file: dict[str, tuple[list[str], list[str]]] = {}
    loose: tuple[list[str], list[str]] = ([], [])
    current: str | None = None
    in_hunk = False

    def bucket() -> tuple[list[str], list[str]]:
        if current is None:
            return loose
        return by_file.setdefault(current, ([], []))

    def header_path(raw: str, prefix: str) -> str | None:
        raw = raw.split("\t")[0]
        if raw == "/dev/null" or raw.startswith('"'):
            return None  # deleted/added side, or a quoted path we cannot parse
        return raw[2:] if raw.startswith(prefix) else raw

    for ln in text.split("\n"):
        if ln.startswith("diff --git "):
            in_hunk, current = False, None
        elif not in_hunk and ln.startswith("+++ "):
            current = header_path(ln[4:], "b/") or current
        elif not in_hunk and ln.startswith("--- "):
            current = header_path(ln[4:], "a/")
        elif ln.startswith("@@"):
            in_hunk = True
            # A boundary between hunks of one file, so a statement-window
            # signal (the unbounded select) never reads across two hunks.
            added = bucket()[0]
            if added and added[-1] is not HUNK_BREAK:
                added.append(HUNK_BREAK)
        elif in_hunk and ln.startswith("+"):
            bucket()[0].append(ln[1:])
        elif in_hunk and ln.startswith("-"):
            bucket()[1].append(ln[1:])
    for added_lines, _removed in [*by_file.values(), loose]:
        while added_lines and added_lines[-1] is HUNK_BREAK:
            added_lines.pop()  # a trailing marker separates nothing
    return by_file, loose


def parse_patch(text: str) -> tuple[list[str], list[str]]:
    """(added lines, removed lines) of a `git diff -U0` patch, all files."""
    by_file, loose = parse_patch_by_file(text)
    added = [ln for a, _ in by_file.values() for ln in a if ln is not HUNK_BREAK]
    added += [ln for ln in loose[0] if ln is not HUNK_BREAK]
    removed = [ln for _, r in by_file.values() for ln in r] + loose[1]
    return added, removed


def git_resolve_ref(ref: str, git: Callable[[list[str]], str] = _git) -> str:
    """The commit SHA a ref names. `--end-of-options` keeps it a revision."""
    validate_ref(ref)
    sha = git(["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"]).strip()
    if not SHA_RE.fullmatch(sha):
        raise TriageError(f"git ref {ref!r} did not resolve to a commit SHA")
    return sha


def git_show(sha: str, path: str, git: Callable[[list[str]], str] = _git) -> str | None:
    """A file's content at a commit, or None when the commit has no such file."""
    # `--full-tree`: the path is from the repository root, not the current directory.
    if not git(["ls-tree", "--full-tree", "--name-only", sha, "--", path]).strip():
        return None
    return git(["show", f"{sha}:{path}"])


def collect_diff(base: str, head: str, git: Callable[[list[str]], str] = _git) -> DiffInfo:
    validate_ref(base)
    validate_ref(head)
    rng = f"{base}...{head}"
    files = parse_name_status(
        git([*GIT_DIFF_CONFIG, "diff", "--name-status", "-M", "-C", "--ignore-submodules=none",
             "--end-of-options", rng])
    )
    total = 0
    binary: list[str] = []
    # No rename detection here: every entry is then a literal path, so a file
    # whose name contains ` => ` or `{ => }` is never mistaken for a rename and
    # a binary entry can be matched to a changed file by exact name.
    numstat = git([*GIT_DIFF_CONFIG, "diff", "--numstat", "--no-renames", "--no-textconv",
                   "--ignore-submodules=none", "--no-ext-diff", "--end-of-options", rng])
    for line in numstat.split("\n"):
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            raise TriageError(f"malformed git numstat line: {line!r}")
        a, d, entry = parts
        total += (int(a) if a.isdigit() else 0) + (int(d) if d.isdigit() else 0)
        if a == "-" and d == "-":
            binary.append(entry)
    by_file, loose = parse_patch_by_file(
        git([*GIT_DIFF_CONFIG, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv",
             "--ignore-submodules=none", "--src-prefix=a/", "--dst-prefix=b/",
             "--end-of-options", rng])
    )
    named = {fc.path for fc in files}
    unattached_added, unattached_removed = list(loose[0]), list(loose[1])
    merged = [
        FileChange(fc.path, fc.status, fc.old_path, *map(tuple, by_file.get(fc.path, ([], []))))
        for fc in files
    ]
    for path, (add, rem) in by_file.items():
        if path not in named:  # a path the patch named but name-status did not
            unattached_added += add
            unattached_removed += rem
    return DiffInfo(
        tuple(merged), tuple(unattached_added), total, tuple(unattached_removed),
        tuple(dict.fromkeys(binary)),
    )


def git_toplevel() -> str:
    return _git(["rev-parse", "--show-toplevel"]).strip()


def read_text_file(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def load_instance_config() -> TriageConfig | None:
    """The config of the instance named by TRIMTAB_INSTANCE (no fallback, ADR 0008)."""
    try:
        instance = roots.instance_root()
    except roots.InstanceError as err:
        raise TriageConfigError(str(err)) from err
    return triage_config.load(instance)


def instance_dir_or_none() -> str | None:
    """The instance's root, or None when none is named (the config load reports that)."""
    try:
        return str(roots.instance_root())
    except roots.InstanceError:
        return None


@dataclass(frozen=True)
class Edges:
    """Everything the CLI touches outside this process. Nothing here writes."""

    diff_source: Callable[[str, str], DiffInfo] = collect_diff  # takes commit SHAs
    resolve_ref: Callable[[str], str] = git_resolve_ref
    read_base_file: Callable[[str, str], str | None] = git_show
    read_text: Callable[[str], str] = read_text_file
    tree_root: Callable[[], str] = git_toplevel
    # The instance's config, or None when it has no file. Raises
    # TriageConfigError when the file or the instance cannot be read or is invalid.
    load_config: Callable[[], TriageConfig | None] = lambda: load_instance_config()
    instance_dir: Callable[[], str | None] = instance_dir_or_none
    # This module's file inside the code root (the installed snapshot).
    script_path: Path = roots.code_root() / "trimtab" / "review_triage.py"


MD_FIELD_LIMIT = 160
MAX_COMMENT_CHARS = 60000  # GitHub refuses a comment over 65,536 characters
REASONS_SHOWN = 5  # per row in the visible text and in the abbreviated JSON
LIST_SHOWN = 20
_MD_ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}


def md_safe(value: object) -> str:
    """An untrusted value as one inline code span, safe to put in a PR comment.

    Changed paths, item IDs and error text come from the diff or the agent's
    input. A code span is not autolinked, makes no `@mention`, `#123` reference
    or emphasis, and renders no HTML. Around that: control characters and
    newlines become spaces (the value stays on its own line and cannot start a
    heading or a second marker); `<`, `>` and `&` become entities so the marker
    text can never appear twice; the rendered value is capped at
    `MD_FIELD_LIMIT` characters without cutting an entity; and the delimiter is
    longer than any backtick run inside, padded when the value touches one.
    """
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())
    pieces = [_MD_ENTITIES.get(ch, ch) for ch in text] or ["(empty)"]
    if sum(map(len, pieces)) > MD_FIELD_LIMIT:
        kept: list[str] = []
        total = 0
        for piece in pieces:
            if total + len(piece) > MD_FIELD_LIMIT - 1:
                break
            kept.append(piece)
            total += len(piece)
        pieces = kept + ["…"]
    inner = "".join(pieces)
    longest = max((len(run) for run in re.findall(r"`+", inner)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if inner.startswith("`") or inner.endswith("`") else ""
    return f"{fence}{pad}{inner}{pad}{fence}"


def _short_reasons(entry: dict) -> dict:
    reasons = entry.get("reasons")
    if isinstance(reasons, list) and len(reasons) > REASONS_SHOWN:
        entry = dict(entry, reasons=reasons[:REASONS_SHOWN], reasons_total=len(reasons))
    return entry


def _compact(report: dict) -> dict:
    """The report with long lists cut to the first few entries and their counts."""
    out = dict(report)
    for key in ("selected", "offered"):
        out[key] = [_short_reasons(e) for e in report.get(key, [])]
    for key in ("items", "unmapped", "unvalidated_items"):
        values = report.get(key, [])
        if len(values) > LIST_SHOWN:
            out[key], out[f"{key}_total"] = values[:LIST_SHOWN], len(values)
    return out


def _render(report: dict, json_mode: str) -> str:
    """One rendering of the comment; `json_mode` is full, abbreviated or omitted.

    Only `reasons` (they hold changed paths), errors, unmapped names and skill
    names can carry untrusted text, and each goes through `md_safe`. Row names,
    types, rules and resolutions are this file's own constants.
    """
    def reasons_text(entry: dict) -> str:
        reasons = entry.get("reasons") or []
        text = "; ".join(md_safe(r) for r in reasons[:REASONS_SHOWN])
        more = len(reasons) - REASONS_SHOWN
        return text + (f"; and {more} more reasons" if more > 0 else "")

    def selected_line(entry: dict) -> str:
        skills = ", ".join(md_safe(s) for s in entry.get("skills", [])) or "none resolved"
        return (f"- **{entry['row']}** {entry['type']} [{skills}: {entry.get('resolution', '?')}]: "
                + reasons_text(entry))

    def skipped_line(entry: dict) -> str:
        return f"- **{entry['row']}** {entry['type']}: {entry.get('rule', '')}"

    def listing(values: list) -> list[str]:
        shown = [f"- {md_safe(x)}" for x in values[:LIST_SHOWN]]
        more = len(values) - LIST_SHOWN
        return shown + ([f"- and {more} more"] if more > 0 else [])

    status = "fail closed" if report.get("fail_closed") else "ok"
    if report.get("error"):
        status += f" ({md_safe(report['error'])})"
    verified = "yes" if report.get("skills_verified") else "no (nothing was checked for existence)"
    lines = [
        COMMENT_MARKER,
        "### review-triage record",
        "",
        f"- range: {md_safe(report.get('base_sha', '?'))}...{md_safe(report.get('head_sha', '?'))}",
        f"- status: {status}",
        f"- AGW-2 floor: {'on' if report.get('floor') else 'off'}",
        f"- config: {report.get('config', 'unknown')}"
        + (" (floor only: no other review type or signal was considered, --spec was "
           "ignored, and /code-review effort comes from the line count only)"
           if report.get("config") == "absent" else ""),
        *(["- config read from the checkout under review: a change to it shapes which rows "
           "this review selects (diff signals are unaffected)"]
          if report.get("config_in_reviewed_tree") else []),
        *([f"- items: {int(report['items_not_mapped'])} given, none mapped to a row (no config)"]
          if report.get("items_not_mapped") else []),
        f"- skills verified: {verified}",
        "- changed lines: "
        + ("unknown (the run failed before it measured the diff)"
           if report.get("changed_lines") is None and report.get("error")
           else str(int(report.get("changed_lines") or 0))),
    ]
    if json_mode == "abbreviated":
        lines.append("- report JSON abbreviated (the comment was too large for the full report)")
    elif json_mode == "omitted":
        lines.append("- report JSON omitted (the comment was too large)")
    lines += [
        "",
        "**Selected**",
        "\n".join(selected_line(e) for e in report.get("selected", [])) or "- none",
        "",
        "**Skipped**",
        "\n".join(skipped_line(e) for e in report.get("skipped", [])) or "- none",
    ]
    for key, title in (("unmapped", "Unmapped"), ("unvalidated_items", "Unvalidated items")):
        if report.get(key):
            lines += ["", f"**{title}**"] + listing(report[key])
    if report.get("unresolved_skills"):
        # Rows that miss the same skills are one gap (rows 2, 3 and 4 share one skill).
        grouped: dict[tuple, list[str]] = {}
        for u in report["unresolved_skills"]:
            grouped.setdefault(tuple(u["names"]), []).append(str(u["row"]))
        lines += ["", "**Unresolved skills**"] + [
            f"- {'row' if len(rows_) == 1 else 'rows'} {', '.join(rows_)}: "
            + ", ".join(md_safe(n) for n in names)
            for names, rows_ in grouped.items()
        ]
    if report.get("overrides"):
        lines += ["", "**Operator overrides**"] + listing(report["overrides"])
    if report.get("offered"):
        lines += ["", "**Offered**"] + [
            f"- **{o['row']}** {o['type']}: "
            + "; ".join(md_safe(r) for r in (o.get("reasons") or [])[:REASONS_SHOWN])
            for o in report["offered"]
        ]
    if json_mode != "omitted":
        shown = report if json_mode == "full" else _compact(report)
        body = json.dumps(shown, indent=2, sort_keys=True)
        # `<`, `>` and `&` only occur inside JSON strings, where \uXXXX is the same
        # value: the JSON parses back unchanged, and no forged marker or tag can
        # appear in the text a search for the marker would match.
        body = body.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        longest = max((len(run) for run in re.findall(r"`+", body)), default=0)
        fence = "`" * max(3, longest + 1)
        lines += ["", "<details><summary>report JSON</summary>", "", f"{fence}json", body,
                  fence, "", "</details>"]
    return "\n".join(lines)


def render_comment(report: dict) -> str:
    """The evaluation record as the text of one PR comment.

    The script only prints it. Posting it is a GitHub write that the operator
    asks for and the skill performs (ADR 0085); nothing is written to disk.
    The full report is inside a code fence longer than any backtick run it
    holds, so it cannot close the fence. A comment over GitHub's limit is
    rendered again with the JSON abbreviated, then without it, and as a last
    resort cut, with its header (which says so) kept.
    """
    limit = MAX_COMMENT_CHARS - 1  # `print` adds a newline
    for mode in ("full", "abbreviated", "omitted"):
        text = _render(report, mode)
        if len(text) <= limit:
            return text
    note = "\n… comment truncated to fit GitHub's limit"
    return text[:limit - len(note)] + note


def _inside(path: str | None, tree_root: str) -> bool:
    if not path:
        return False
    root, inner = Path(tree_root).resolve(), Path(path).resolve()
    return inner == root or root in inner.parents


def check_not_in_reviewed_tree(
    script: Path,
    tree_root: str,
    resolve: Callable[[Path], Path] = lambda p: Path(p).resolve(),
) -> None:
    """AGW-2 PROHIBITS executing reviewed code: refuse to run from the tree.

    Both paths are resolved first (symlinks, relative roots), so a script that
    is a symlink into the checkout, or a root that is a symlink to the script's
    directory, is still caught. `resolve` is injectable for the tests.
    """
    root = resolve(Path(tree_root))
    script = resolve(Path(script))
    if script == root or root in script.parents:
        raise TriageError(
            f"{script} is inside the tree under review ({root}); run "
            "`trimtab review-triage` from the installed snapshot, never from the "
            "checkout being reviewed (AGW-2)"
        )


def read_available(path: str | None, read_text: Callable[[str], str]) -> frozenset[str] | None:
    if path is None:
        return None
    try:
        return frozenset(ln.strip() for ln in read_text(path).split("\n") if ln.strip())
    except UnicodeDecodeError as exc:
        raise TriageError(f"cannot read --available {Path(path).name}: not UTF-8") from exc
    except OSError as exc:
        raise TriageError(
            f"cannot read --available {Path(path).name}: {exc.strerror or type(exc).__name__}"
        ) from exc


def read_items(
    items: str | None, items_file: str | None, read_text: Callable[[str], str]
) -> tuple[list[str], list[str]]:
    """(item IDs, problems). A problem fails closed; it is never a skipped item."""
    ids: list[str] = []
    problems: list[str] = []
    if items is not None:
        pieces = [i.strip() for i in items.split(",") if i.strip()]
        ids += [i for i in pieces if i.lower() != "none"]  # `none` as in an items file
        if not pieces:
            problems.append("--items has no item IDs: write `- id: none` in --items-file "
                            "if no item applies")
    if items_file is not None:
        try:
            content = read_text(items_file)
        except UnicodeDecodeError as exc:
            raise TriageError(f"cannot read --items-file {Path(items_file).name}: not UTF-8") from exc
        except OSError as exc:
            # The file's name only: the directory can hold a user or project name.
            raise TriageError(
                f"cannot read --items-file {Path(items_file).name}: {exc.strerror or type(exc).__name__}"
            ) from exc
        if not content.strip():
            # A failed or truncated write looks exactly like "no items".
            problems.append("items file is empty: write `- id: none` if no item applies")
        else:
            file_ids, file_problems = parse_items_text(content)
            ids += file_ids
            problems += file_problems
    if items is None and items_file is None:
        # A forgotten flag looks exactly like "no items", as an empty file does.
        problems.append("no items input given: pass --items-file "
                        "(write `- id: none` if no item applies)")
    return ids, problems


def parse_args(argv: list[str]) -> argparse.Namespace:
    # No abbreviations: `--form comment` is a bad argument, not a quiet `--format`.
    ap = argparse.ArgumentParser(prog="trimtab review-triage",
                                 description="Choose which reviews run (trimtab-core ADR 0085).",
                                 allow_abbrev=False)
    ap.add_argument("--base", default="origin/main", help="base ref or SHA to diff against")
    ap.add_argument("--head", default="HEAD", help="head ref or SHA (pin the SHA under review)")
    ap.add_argument("--items", help="comma-separated harness item IDs")
    ap.add_argument("--items-file", help="file of `id:` lines: the plan's "
                    "`## Harness items applied` block and path-scoped items")
    ap.add_argument("--spec", action="store_true", help="a spec exists (plan item, issue, ADR)")
    ap.add_argument("--available", help="file listing the skill/agent names this session has")
    ap.add_argument("--add", default="", help="comma-separated review rows to add")
    ap.add_argument("--all", action="store_true", help="run every review type")
    ap.add_argument("--format", choices=("json", "comment"), default="json",
                    help="print the report as JSON, or as the text of a PR comment")
    return ap.parse_args(argv)


def floor_only_selection(why: str, unparsed: Iterable[str] = ()) -> Selection:
    """What a run selects when the instance has no config: the AGW-2 floor and nothing else.

    A fault in the items input still fails the run closed, as it does with a
    config: a forgotten flag or a mangled file is never read as "no items"."""
    sel = Selection(unevaluated_why=f"{why}; the diff was not scanned")
    for problem in unparsed:
        sel.add_unmapped(problem)
    sel.fail_closed = bool(sel.unmapped)
    for row in AGW2_FLOOR_ROWS:
        sel.add(row, f"AGW-2 floor: {why}")
    return sel


def triage(args: argparse.Namespace, edges: Edges, context: dict | None = None) -> dict:
    check_not_in_reviewed_tree(edges.script_path, edges.tree_root())
    base, head = validate_ref(args.base), validate_ref(args.head)  # both, before any git
    base_sha = edges.resolve_ref(base)
    if context is not None:  # a later failure still names what was resolved
        context["base_sha"] = base_sha
    head_sha = edges.resolve_ref(head)
    if context is not None:
        context["head_sha"] = head_sha
    try:
        config = edges.load_config()
    except TriageConfigError as err:  # the floor runs, and the report says why
        raise TriageError(str(err)) from err
    if context is not None:
        context["config"] = config
    diff = edges.diff_source(base_sha, head_sha)
    add_rows = [r.strip() for r in args.add.split(",") if r.strip()]
    available = read_available(args.available, edges.read_text)
    if config is None:
        # Another consumer's instance has no review-triage.json: not an error,
        # and nothing but the floor is selected (ADR 0085).
        items, item_problems = read_items(args.items, args.items_file, edges.read_text)
        selection = floor_only_selection(
            f"the instance has no {triage_config.FILE}, so only the floor runs",
            unparsed=item_problems)
        report = build_report(selection, diff, available=available, add_rows=add_rows,
                              run_all=args.all)
        report["config"] = "absent"
        if items:  # read and shown, but nothing maps them to a row without the file
            report["items_not_mapped"] = len(set(items))
    else:
        items, item_problems = read_items(args.items, args.items_file, edges.read_text)
        # The prefix is read here from the base revision, never from the command
        # line and never from the tree under review.
        prefixes = project_prefixes_from(edges.read_base_file(base_sha, TRIMTAB_LOCK), config)
        # AGW2_FLOOR is a constant, off since ADR 0109. Nothing the agent can reach
        # (arguments, environment, the config file) changes it.
        selection = select(
            diff, config, items, spec_exists=args.spec, floor=AGW2_FLOOR,
            project_prefixes=prefixes, unparsed=item_problems,
        )
        report = build_report(selection, diff, available=available, add_rows=add_rows,
                              run_all=args.all, config=config)
        report["config"] = "loaded"
        if _inside(edges.instance_dir(), edges.tree_root()):
            # The config was read from the checkout under review: a change to it
            # shapes which rows its own review selects. Diff signals are unaffected.
            report["config_in_reviewed_tree"] = True
    report["items"] = [shown_item(i) for i in items]
    report["floor"] = AGW2_FLOOR or config is None  # with no config the floor rows run
    # The exact range this report is about, so a record of it (the PR comment)
    # can be tied to the commits it triaged.
    report["base_sha"], report["head_sha"] = base_sha, head_sha
    return report


def _emit(report: dict, fmt: str = "json") -> int:
    if fmt == "comment":
        print(render_comment(report))
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    return 0


def _requested_format(argv: list[str]) -> str:
    """`comment` when the arguments ask for it, however the rest of them parse."""
    for i, arg in enumerate(argv):
        if arg == "--format=comment" or (
            arg == "--format" and argv[i + 1:i + 2] == ["comment"]
        ):
            return "comment"
    return "json"


def _widening_from(argv: list[str]) -> tuple[list[str], bool]:
    """`--add` rows and `--all` from arguments that did not parse as a whole."""
    rows_: list[str] = []
    run_all = False
    for i, arg in enumerate(argv):
        if arg == "--all":
            run_all = True
        elif arg == "--add" and i + 1 < len(argv):
            rows_ += [r.strip() for r in argv[i + 1].split(",") if r.strip()]
        elif arg.startswith("--add="):
            rows_ += [r.strip() for r in arg[len("--add="):].split(",") if r.strip()]
    return rows_, run_all


def _say_dropped_rows(report: dict) -> None:
    for note in report.get("overrides", []):
        if note.endswith("; dropped"):
            print(f"review-triage: {note}", file=sys.stderr)


def main(argv: list[str] | None = None, edges: Edges | None = None) -> int:
    edges = edges or Edges()
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parse_args(argv)
    except SystemExit as exc:
        if exc.code in (0, None):  # --help
            raise
        print("review-triage: bad arguments; failing closed", file=sys.stderr)
        # The floor stays on, and the asked-for format is honoured so the post
        # step never receives unmarked JSON where it expects the marked comment.
        # The operator's --all and --add only widen, so they are kept.
        add_rows, run_all = _widening_from(argv)
        report = fail_closed_report("bad arguments", None, add_rows, run_all)
        _say_dropped_rows(report)
        return _emit(report, _requested_format(argv))

    context: dict = {}
    widening = {
        "add_rows": [r.strip() for r in args.add.split(",") if r.strip()],
        "run_all": args.all,
    }
    try:
        report = triage(args, edges, context)
    except TriageError as exc:
        print(f"review-triage: {exc}; failing closed", file=sys.stderr)
        report = fail_closed_report(str(exc), context, **widening)
        _say_dropped_rows(report)
    except Exception as exc:  # noqa: BLE001 - any failure must fail closed, loudly
        where = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"review-triage: unexpected {type(exc).__name__}: {exc} "
              f"(at {where.filename}:{where.lineno}); failing closed", file=sys.stderr)
        report = fail_closed_report(f"{type(exc).__name__}: {exc}", context, **widening)
        _say_dropped_rows(report)
    return _emit(report, args.format)


if __name__ == "__main__":
    sys.exit(main())
