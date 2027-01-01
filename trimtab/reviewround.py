"""`trimtab review-round`'s decisions (ADR 0104): the round findings block, the RVL-1 round policy, the fix
limits and the one PR comment.

Pure: no I/O. `trimtab.reviewround_reader` reads the ledger, git and GitHub and calls these, as `planfacts`
does for `planreview` (ARC-3). The verdict is never stored: the command and the ready gate (PR B) call the
same `decide` on the same facts, so they cannot disagree. Standard library only (ENG-3), and it imports only
pure modules (`planreview`, `planrows`, `reviewfindings`, `reviewround_shape`), never the ledger's storage, so a
hook that runs Python with `-I -S` can load it. The caller passes the instance's markers, the dependency
manifests and the ledger's session events (as `SessionEvent`) in.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from trimtab.planreview import TEST_FILE, check_e18, thread_key
from trimtab.planrows import Change, FactsError, Refusal, own_records
from trimtab.reviewfindings import PATH, path_ok
# One source for the shape of a finding: the block and the ledger hold the same values (ENG-4).
from trimtab.reviewround_shape import (CATEGORY, MAX_ITEMS as MAX_ROWS, MAX_ROUNDS, MAX_RULE, MAX_TEXT, ORIGINS,
                                       PRE_EXISTING, PRINTABLE, RULE, SEVERITIES)

# Each contract's version (ADR 0104 decision 10): the command's JSON, the findings block, the PR comment. The
# ledger's lines carry their own (`reviewround_ledger.VERSION`).
OUTPUT_VERSION = 1
BLOCK_VERSION = 2
COMMENT_VERSION = 1
MANY_SESSIONS = "more than one session ran this loop"
OPEN = f"<!-- trimtab-round-findings v{BLOCK_VERSION} -->"
OLD_POINT = "pre_existing"  # the point `_classify` settles for a blocker the merge-base already has (ADR 0112)
DOC_POINT = "documentation"  # and for a HIGH about documentation the change made out of date (ADR 0115)
DOCUMENTATION = "documentation"  # the category such a finding has
CLOSE = "<!-- /trimtab-round-findings -->"
HEADER = ("| severity | path | line | category | rule | origin | finding | fix |", "|---|---|---|---|---|---|---|---|")
# Version 1 had no origin. It is still read, each finding's origin then unknown (ADR 0112).
OPEN_V1 = "<!-- trimtab-round-findings v1 -->"
HEADER_V1 = ("| severity | path | line | category | rule | finding | fix |", "|---|---|---|---|---|---|---|")
COMMENT_MARKER = f"<!-- trimtab-review-round v{COMMENT_VERSION} -->"
BLOCKING = ("critical", "high")
FIX_ALL_ROUNDS = 3  # rounds 1-3 fix every in-scope finding; 4-10 only CRITICAL and HIGH (RVL-1)
# The passes a round runs when triage fails or selects none (ADR 0107): the plan run's fixed three
# (`planledger.PASSES`), repeated here because this module imports no storage; a test holds the two equal.
FALLBACK_PASSES = frozenset({"trimtab-review", "security-review", "code-review"})
LINE = re.compile(r"[1-9][0-9]{0,6}")
MAX_PROBLEMS = 5  # problems one refusal of a findings block names
MAX_SHOWN = 80  # characters of a refused value it repeats
# A finding is withheld from a comment on a repository not known to be private when any pass that raised it is
# a security pass (matched on the skill's own name, any plugin prefix dropped) or its category reads as one.
SECURITY_SKILLS = ("security-review", "security-auditor", "security-and-hardening", "security-implementation")
# Two halves. Stems that cannot be mistaken match anywhere in the category (`remote-code-execution`,
# `insecure-default`, `sqlinjection`); short words that could (`auth` in `author`, `dos` in `dosage`) match only
# as whole words of it. Withholding too much costs detail; too little discloses it.
SECURITY_STEMS = re.compile(
    r"secur|inject|secret|authent|authori[sz]|unauth|crypt|travers|exec|deserial|privilege|privesc|escalat"
    r"|symlink|toctou|permission|credential|leak|disclos|exposure|vuln|sandbox|password|redirect|clickjack"
    r"|forger|spoof|tamper|overflow|xss|csrf|ssrf|sqli|ssti|xxe|idor|redos|traversal|pii|privacy|unsafe|tls|ssl"
    r"|saniti|hardcod|hash|escap|input-valid|untrusted|taint")
SECURITY_CATEGORIES = re.compile(
    r"(?:^|-)(?:secur\w*|inject\w*|secrets?|auth[nz]?|authenticat\w*|authori[sz]\w*|crypt\w*|xss|csrf|ssrf"
    r"|travers\w*|rce|exec|deserial\w*|privilege\w*|escalat\w*|symlinks?|toctou|permissions?|credentials?"
    r"|tokens?|leak\w*|exposure|disclosure|vuln\w*|sandbox\w*|sqli|ssti|xxe|idor|redos|pii|privacy|redirect\w*"
    r"|access|cors|csp|dos|race|eval|clickjack\w*|session\w*|csrf|password\w*|keys?)(?:-|$)")
# Dependency files a fix may not change, by name, beyond the caller's manifests (RVL-1: no new dependency).
DEPENDENCY_FILES = re.compile(
    r"(?:^|/)(?:requirements[\w.-]*\.(?:txt|in)|requirements/[^/]+\.(?:txt|in)|constraints[\w.-]*\.txt"
    r"|Pipfile(?:\.lock)?|pyproject\.toml|setup\.(?:py|cfg)|poetry\.lock|uv\.lock|pdm\.lock"
    r"|package(?:-lock)?\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?"
    r"|Gemfile(?:\.lock)?|[\w.-]+\.gemspec|go\.(?:mod|sum)|Cargo\.(?:toml|lock)|pom\.xml"
    r"|build\.gradle(?:\.kts)?|settings\.gradle(?:\.kts)?|gradle\.lockfile|composer\.(?:json|lock)"
    r"|[\w.-]+\.(?:csproj|fsproj|vbproj)|packages\.config|Directory\.Packages\.props|mix\.(?:exs|lock)"
    r"|Package\.(?:swift|resolved)|Podfile(?:\.lock)?|pubspec\.(?:yaml|lock)|environment\.ya?ml)$")
MAX_COMMENT_CHARS = 60_000  # GitHub refuses a comment over 65,536; as `review_triage` caps its comment
# Room the decisions for the reviewer have before any findings row (ADR 0107): about 100 lines of the session's
# longest, so the rows, which `verdict` lists in full, are what a long comment cuts.
MAX_DECISION_CHARS = 20_000
WITHHELD = "a security finding: detail withheld (repository not known to be private)"
# The instance repository's own harness, at its root (its `rules/` hold RVL-1 itself). Added when the change is
# in the instance repository; knowing that may only add protection, never lift any.
INSTANCE_PROTECTED = re.compile(
    r"^(?:rules|skills|agents|commands|hooks|guards|routines)/"
    r"|^(?:settings\.instance\.json|machine\.json|trimtab\.json|HARNESS\.md|write-allowlist|bootstrap\.sh)$")
# Paths no fix may touch (RVL-1), as a repository that uses Trimtab lays them out: SEC-7 controls, the
# instruction files, the harness under `.claude/` (settings, hooks, rules, skills, `trimtab.json`), authorised
# plans and instance configuration. The project's own rules directory is added by `check_fixes`. Anchored, so an
# application's `app/hooks/` or `src/settings.json` is not caught.
PROTECTED = re.compile(
    r"^(?:\.github/|\.claude/|docs/" r"plans/)"  # split, as the base cites no plans directory
    r"|(?:^|/)(?:CLAUDE\.md|AGENTS\.md)$"
    r"|^(?:\.github/|docs/)?CODEOWNERS$"
    r"|^(?:\.gitleaks\.toml|\.trivyignore|\.bandit-allowlist\.yml|instance\.json|review-triage\.json"
    r"|consumers\.json)$")
TEST_AFFIX = re.compile(r"^(?:test_)|(?:_test|\.test|\.spec|_spec)$")


@dataclass(frozen=True)
class Finding:
    skill: str
    severity: str
    path: str
    line: int
    category: str
    rule: str
    key: str
    text: str
    fix: str
    origin: str = "unknown"  # where the pass says it came from, one of `ORIGINS` (ADR 0112)


@dataclass(frozen=True)
class Requirement:
    """One triage row's passes: every `all_of` skill runs, or, where the row allows a substitute, any one
    `any_of` alternative does (`review_triage.resolve`). A bare name in `Round.required` is a row of one."""

    all_of: tuple[str, ...]
    any_of: tuple[str, ...] = ()


@dataclass(frozen=True)
class Round:
    """One round as the ledger and git show it."""

    number: int
    head: str
    required: frozenset[str | Requirement]  # what triage selects, recomputed from facts (ADR 0104 decision 3)
    recorded: frozenset[str]  # the passes the hook saw called on the head
    submitted: Mapping[str, tuple[Finding, ...]]  # each pass's findings, by the skill that submitted them
    added: Mapping[str, frozenset[int]]  # lines the change adds, merge-base to this head
    triage_failed: str = ""  # why the recomputed triage failed closed, or ""
    # The (path, line) at this head whose text the same file holds at the merge-base, read for the blockers off the
    # change's lines (ADR 0112). A place not here is not shown to be old.
    at_base: frozenset[tuple[str, int]] = frozenset()
    # The (path, line) at this head that holds documentation and no code (`prose`), read for the HIGH `documentation`
    # findings off the change's lines (ADR 0115). A place not here is not shown to hold none.
    prose: frozenset[tuple[str, int]] = frozenset()
    # A later session took the loop over and did no work in this round (ADR 0115). Where a pass is missing and the
    # head has moved, the round is then closed rather than a stop; the reader has put its findings in the next one.
    abandoned: bool = False
    # The (path, category) of each finding of the round before, left incomplete, whose line this head no longer holds.
    lost: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class SessionEvent:
    """One `session.jsonl` event as the decisions read it: `commit` (with `sha`), `call` or `unreviewed` (with
    `head`), or `resume` (with the session it `follows` and the `rounds` there were), by a session named by its
    hash."""

    type: str
    session: str
    head: str = ""
    sha: str = ""
    follows: str = ""
    rounds: int = 0
    time: str = ""


@dataclass(frozen=True)
class Ownership:
    """Who runs a loop, from its session events in order (ADR 0115)."""

    owner: str = ""  # the session of the loop's first call, then of the latest takeover from its owner; "" for none
    conflict: bool = False  # a session other than the owner at the time ran the loop
    owners: frozenset[str] = frozenset()  # every session that ran the loop, and each one a takeover followed
    commits: frozenset[str] = frozenset()  # each commit one of them made, before another took over from it
    takeovers: tuple[SessionEvent, ...] = ()


@dataclass(frozen=True)
class Authorship:
    commits: tuple[str, ...]  # merge-base to head
    session: frozenset[str]  # commits this session's hook recorded it making
    user: frozenset[str]  # commits the server shows the user pushed, or signed with a key it verifies
    unbound: str = ""  # why no session is bound to the head, or ""
    mismatch: str = ""  # why a session commit's author is not the agent's identity, or ""


@dataclass(frozen=True)
class Verdict:
    kind: str  # review | fix | done | stop
    round: int
    head: str
    to_fix: tuple[Finding, ...] = ()
    to_file: tuple[Finding, ...] = ()
    missing: tuple[str, ...] = ()
    reason: str = ""
    # A stable name for the reason, for a consumer that must branch on it (the gate, a plan run); the reason is
    # prose for people. Within OUTPUT_VERSION 1 a new code may appear and none is renamed; the one exception is
    # ADR 0107 decision 3, which stopped an interactive loop emitting six codes (a run still emits them).
    code: str = ""
    # Points the loop settled without the user, for the reviewer to decide on the PR (ADR 0107): outside a run,
    # a judgement point never stops the loop. Added within OUTPUT_VERSION 1.
    decisions: tuple[str, ...] = ()
    # Round ten's fixes after its one fix commit, by (key, line), since a key holds no line: "fixed (unreviewed)"
    # where the commit changes the finding's line, "filed" where it does not (ADR 0107), so the comment never
    # claims a fix `decide` did not.
    round_ten: tuple[tuple[str, int, str], ...] = ()


@dataclass
class _Replay:
    filed: set[str] = field(default_factory=set)
    last_fix: set[str] = field(default_factory=set)
    # what each finding listed to fix last round was, apart from its line's text: a fix that edits the line
    # changes the key, so a finding that comes back is matched on these too
    last_fix_kind: set[tuple[str, int, str, str]] = field(default_factory=set)
    outcomes: list[tuple[Round, tuple[Finding, ...], tuple[Finding, ...]]] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    closed: set[int] = field(default_factory=set)  # the rounds a takeover closed, with a round after each
    # (round, code, text) for each judgement point, in order: a run stops on the first (ADR 0107, RVL-1)
    points: list[tuple[int, str, str]] = field(default_factory=list)
    filed_at: set[tuple[str, int]] = field(default_factory=set)  # (key, line) of each filed finding
    # what each filed finding was, apart from its line's text, so an edit to the line cannot unfile it
    filed_kind: dict[tuple[str, int, str, str], str] = field(default_factory=dict)
    filed_blocking: set[str] = field(default_factory=set)  # keys filed at CRITICAL or HIGH: named once, at filing
    left_open: set[str] = field(default_factory=set)  # keys already named as a filed finding come back blocking
    # each blocker filed as older than the change, by (key, line): a key holds no line, so two may share one
    old: dict[tuple[str, int], Finding] = field(default_factory=dict)
    documentation: dict[tuple[str, int], Finding] = field(default_factory=dict)  # the same, for a DOC_POINT
    listed_keys: set[str] = field(default_factory=set)  # the keys both were filed under

    def filed_key(self, f: Finding, *, in_scope: bool) -> str | None:
        """The key `f` was filed under, matched on its key or on what it is apart from its line's text.

        On a line the change adds, a match by place alone could hide a new finding that only shares a line, so
        none is made there; and the key (which holds no line) matches a CRITICAL or HIGH only on the line it was
        filed at, so a new blocker with the same text elsewhere is judged afresh."""
        if f.key in self.filed and not (in_scope and f.severity in BLOCKING and (f.key, f.line) not in self.filed_at):
            return f.key
        if in_scope:
            return None
        return self.filed_kind.get((f.path, f.line, f.category, f.rule))

    def file(self, found: Sequence[Finding]) -> None:
        for f in found:
            self.filed.add(f.key)
            self.filed_at.add((f.key, f.line))
            self.filed_kind[(f.path, f.line, f.category, f.rule)] = f.key
            if f.severity in BLOCKING:
                self.filed_blocking.add(f.key)


# ---- the findings block --------------------------------------------------------------------------------------

Row = tuple[str, str, int, str, str, str, str, str]
FIELDS = ("severity", "path", "line", "category", "rule", "origin", "finding", "fix")  # a row's cells, in order


class ShapeError(FactsError):
    """The block or a row is out of shape, so whoever wrote the file may correct it. Any other refusal of a block
    is about what the pass said (a line that is not there, a severity that is none of the four, one finding given two
    answers, more rows than one pass may hold), and choosing its answer is not the session's (ADR 0114)."""


# A line number written another way (`L12`, `012`): one number, and only one, so correcting it chooses nothing.
LINE_SLIP = re.compile(r"[^0-9]*0*[1-9][0-9]{0,6}[^0-9]*")


def _needs_the_pass(raw: str, *, origins: bool) -> bool:
    """Whether only the pass can put a refused row right (ADR 0114): it left an answer out, or its severity, origin
    or line is not an accepted value written another way. An origin it did not give is `unknown`, and a rule it did
    not give is `-`, so neither needs it. A row with a cell too many holds a stray |, which is the text's: the cells
    before the finding are judged where they stand, and the rest must still open with a finding and end with a fix."""
    whole = raw.strip()
    fields = FIELDS if origins else tuple(f for f in FIELDS if f != "origin")
    cells = [c.strip() for c in whole.removeprefix("|").removesuffix("|").split("|")]
    if len(cells) < len(fields):
        return len(whole) > 1 and whole.startswith("|") and whole.endswith("|")
    said = dict(zip(fields[:-2], cells))
    rest = cells[len(fields) - 2:]
    return (not rest[0] or not rest[-1] or not said["path"] or not said["category"]
            or said["severity"].lower() not in SEVERITIES
            or said.get("origin", "").lower() not in (*ORIGINS, "", "-")
            or LINE_SLIP.fullmatch(said["line"]) is None)


def _row(raw: str, *, origins: bool) -> tuple[Row | None, list[str]]:
    """One row's values, or None and what is wrong with it: each field out of shape, its value and what the field
    accepts, so whoever wrote the row can correct it (ADR 0114)."""
    if not PRINTABLE.fullmatch(raw):
        return None, _unprintable(raw, FIELDS if origins else tuple(f for f in FIELDS if f != "origin"))
    if not (raw.startswith("| ") and raw.endswith(" |")):
        return None, ["is not a table row: it must start with '| ' and end with ' |'"]
    cells = [c.strip() for c in raw[2:-2].split(" | ")]
    want = 8 if origins else 7
    if len(cells) != want or any("|" in c for c in cells):
        return None, [f"must have exactly {want} cells, and no cell may hold a |"]
    origin = cells.pop(5) if origins else "unknown"
    severity, path, line, category, rule, text, fix = cells
    problems = [f"{name} {_shown(value)} is not accepted; it must be {accepted}" for name, value, ok, accepted in (
        ("severity", severity, severity in SEVERITIES, f"one of {', '.join(SEVERITIES)}"),
        ("path", path, path_ok(path),
         f"a repository-relative path matching {PATH.pattern}, with no empty, . or .. part"),
        ("line", line, LINE.fullmatch(line), f"a line number matching {LINE.pattern}"),
        ("category", category, CATEGORY.fullmatch(category), f"a match for {CATEGORY.pattern}"),
        ("rule", rule, RULE.fullmatch(rule), f"a rule ID or -, at most {MAX_RULE} characters, matching {RULE.pattern}"),
        ("origin", origin, origin in ORIGINS, f"one of {', '.join(ORIGINS)}")) if not ok]
    problems += [f"{name} holds {len(value)} characters; it must hold 1 to {MAX_TEXT}"
                 for name, value in (("finding", text), ("fix", fix)) if not 1 <= len(value) <= MAX_TEXT]
    return (None if problems else (severity, path, int(line), category, rule, origin, text, fix)), problems


def _unprintable(raw: str, fields: tuple[str, ...]) -> list[str]:
    """Each field of a row that holds a character other than printable ASCII, by code point and never as written."""
    cells = raw[2:-2].split(" | ")
    named = zip(fields, cells) if len(cells) == len(fields) else [("the row", raw)]
    out = []
    for name, cell in named:
        bad = next((c for c in cell if not PRINTABLE.fullmatch(c)), None)
        if bad is not None:
            out.append(f"{name} holds U+{ord(bad):04X}; it may hold printable ASCII only")
    return out or ["holds a character that is not printable ASCII outside its cells"]


def _shown(value: str) -> str:
    """A refused value as a message repeats it: quoted, and cut when long."""
    return repr(value if len(value) <= MAX_SHOWN else value[:MAX_SHOWN] + "...")


def _rows(raws: Sequence[str], *, origins: bool) -> list[Row]:
    """Every row read, or one refusal that names each problem by row, up to MAX_PROBLEMS of them. It is a
    ShapeError only when no row needs the pass's own answer."""
    rows, problems, refusal = [], [], ShapeError
    for n, raw in enumerate(raws, start=1):
        values, wrong = _row(raw, origins=origins)
        named = [f"row {n}: {what}" for what in wrong]
        if wrong and refusal is ShapeError and _needs_the_pass(raw, origins=origins):
            refusal, problems = FactsError, named + problems  # named first, so the cut never hides why it is a stop
        else:
            problems += named
        if values is not None:
            rows.append(values)
    if problems:
        more = len(problems) - MAX_PROBLEMS
        raise refusal("the round findings block has rows that are not accepted: " + "; ".join(problems[:MAX_PROBLEMS])
                      + (f"; and {more} more" if more > 0 else ""))
    return rows


def parse_findings(skill: str, body: str, read_line: Callable[[str, int], str | None]) -> list[Finding]:
    """The one block's findings, keyed at the reviewed head. Read strictly, as `reviewfindings.parse_block`:
    exactly one block, printable ASCII only, any row out of shape fails the whole read. A fault of shape raises
    ShapeError; a refusal of what the pass said raises plain FactsError."""
    lines = [line.removesuffix("\r") for line in body.split("\n")]
    opens = [i for i, line in enumerate(lines) if line in (OPEN, OPEN_V1)]
    if len(opens) != 1 or sum(line == CLOSE for line in lines) != 1:
        raise ShapeError(f"the submission must hold exactly one round findings block, from the line {OPEN} to the line "
                         f"{CLOSE}")
    try:
        end = lines.index(CLOSE, opens[0])
    except ValueError:
        raise ShapeError("the round findings block is not closed after it opens") from None
    inner = lines[opens[0] + 1:end]
    origins = lines[opens[0]] == OPEN
    if tuple(inner[:2]) != (HEADER if origins else HEADER_V1):
        raise ShapeError("the round findings block does not open with its header rows, "
                         + " then ".join(HEADER if origins else HEADER_V1))
    if len(inner) - 2 > MAX_ROWS:
        raise FactsError(f"the round findings block holds more than {MAX_ROWS} rows")
    out: dict[tuple[str, int], Finding] = {}
    first: dict[tuple[str, int], int] = {}  # the row each finding was first listed in
    for n, (severity, path, line, category, rule, origin, text, fix) in enumerate(
            _rows(inner[2:], origins=origins), start=1):
        anchored = read_line(path, line)
        if anchored is None:
            raise FactsError(f"row {n} names {path}:{line}, which is not at the reviewed head")
        key = thread_key(path, category, anchored)
        seen = out.setdefault((key, line),
                              Finding(skill, severity, path, line, category, rule, key, text, fix, origin))
        both = f"rows {first.setdefault((key, line), n)} and {n} list the {category} finding at {path}:{line}"
        if seen.severity != severity:
            raise FactsError(f"{both} at two severities, {seen.severity} and {severity}")
        if seen.origin != origin:
            raise FactsError(f"{both} with two origins, {seen.origin} and {origin}")
    return list(out.values())


def ledger_items(found: Sequence[Finding]) -> list[dict]:
    """A pass's findings as the ledger holds them (the skill is the file's, not each item's). An unknown origin
    is left out, so a version 1 submission keeps the digest it had (ADR 0112)."""
    return [{"severity": f.severity, "path": f.path, "line": f.line, "category": f.category, "rule": f.rule,
             "key": f.key, "text": f.text, "fix": f.fix,
             **({} if f.origin == "unknown" else {"origin": f.origin})} for f in found]


def submission_digest(items: Sequence[Mapping]) -> str:
    """What makes two submissions of one pass the same: the findings, not the file's bytes."""
    canonical = json.dumps(list(items), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---- the round policy ----------------------------------------------------------------------------------------

def widened(required: frozenset[str | Requirement], triage_failed: str) -> frozenset[str | Requirement]:
    """What a round must run: triage's rows, and the fixed passes on top where triage failed or selected none
    (ADR 0107). Only ever widened, so a failed triage never asks for less review than a clean one (SEC-2.5).
    A plan run does not use it: there a failed triage completes no round (ADR 0063 Amendment 9)."""
    return required | FALLBACK_PASSES if triage_failed or not required else required


def unrun(required: frozenset[str | Requirement], ran: Callable[[str], bool]) -> tuple[str, ...]:
    """The required skills still to run, given whether each one ran: a row is met by all it names, or by any
    one of its substitutes."""
    out: set[str] = set()
    for need in required:
        if isinstance(need, str):
            need = Requirement((need,))
        if all(ran(s) for s in need.all_of) or any(ran(s) for s in need.any_of):
            continue
        out.update(s for s in need.all_of if not ran(s))
    return tuple(sorted(out))


def selects(required: frozenset[str | Requirement], skill: str) -> bool:
    """Whether running `skill` counts towards a row, as one it names or as a substitute."""
    names = {s for need in required
             for s in ((need,) if isinstance(need, str) else (*need.all_of, *need.any_of))}
    return any(satisfies(frozenset({skill}), s) for s in names)


def satisfies(recorded: frozenset[str], required: str) -> bool:
    """A required pass is run by that skill, or by a plugin's skill of the same name as its plugin
    (`code-review:code-review`). Another plugin's skill of that name is another skill."""
    return required in recorded or (":" not in required and f"{required}:{required}" in recorded)


def _ran(r: Round, skill: str) -> bool:
    """Called on the head, and its findings submitted."""
    return satisfies(r.recorded, skill) and any(satisfies(frozenset({k}), skill) for k in r.submitted)


def _missing(r: Round) -> tuple[str, ...]:
    return unrun(r.required, lambda skill: _ran(r, skill))


def _findings(r: Round) -> list[Finding]:
    """Each finding once: the same key on the same line from two passes is one finding, at its highest
    severity, so a pass that rates it lower cannot file away another pass's blocker."""
    out: dict[tuple[str, int], Finding] = {}
    for skill in sorted(r.submitted):
        for f in r.submitted[skill]:
            seen = out.get((f.key, f.line))
            if seen is None or SEVERITIES.index(f.severity) < SEVERITIES.index(seen.severity):
                out[(f.key, f.line)] = f
    return sorted(out.values(), key=lambda f: (SEVERITIES.index(f.severity), f.path, f.line, f.category))


def _is_old(r: Round, f: Finding) -> bool:
    """Whether the merge-base has `f` and the change does not make it worse (ADR 0112): its line's text is in the
    same file at the merge-base, and every finding any pass raised at that place says `pre-existing`. One that
    says anything else, or nothing, leaves it undecided, which is not old."""
    return (f.path, f.line) in r.at_base and all(
        g.origin == PRE_EXISTING for found in r.submitted.values() for g in found
        if (g.path, g.line) == (f.path, f.line))


def _is_documentation(r: Round, f: Finding) -> bool:
    """Whether `f` is only about documentation (ADR 0115): its line holds no code at the head, and every finding any
    pass raised at that place is in that category and none is a security finding. Never a CRITICAL."""
    return f.severity == "high" and (f.path, f.line) in r.prose and all(
        g.category == DOCUMENTATION and not _secret(g) for found in r.submitted.values() for g in found
        if (g.path, g.line) == (f.path, f.line))


def _classify(r: Round, state: _Replay) -> tuple[tuple[Finding, ...], tuple[Finding, ...],
                                                 tuple[tuple[str, str], ...]]:
    """(to fix, to file, (code, decision) for the reviewer) for one complete round, given the rounds before it.

    Outside a run none of these is a stop (ADR 0107): a point no fix can settle is filed or left open and named
    as a decision for the reviewer, and the loop goes on. The code is the stop a run makes on it."""
    fix: list[Finding] = []
    file: list[Finding] = []
    # one decision per finding a round, by key and line, so no finding's point hides another's that shares its
    # key: a stuck one names why it was filed
    named: dict[tuple[str, int], tuple[str, str]] = {}
    for f in _findings(r):
        blocking, place = f.severity in BLOCKING, (f.key, f.line)
        in_scope = f.line in r.added.get(f.path, frozenset())
        filed = state.filed_key(f, in_scope=in_scope)
        old = blocking and not in_scope and _is_old(r, f)
        listed = old or blocking and not in_scope and _is_documentation(r, f)  # a plan run lists it and goes on
        listing = state.old if old else state.documentation
        before = listing.get(place)
        if in_scope and blocking and filed in state.listed_keys:
            filed = None  # it was filed as off the change's lines, and a fix has since put it on one: judged afresh
        if listed and (before is None or (before.severity, f.severity) == ("high", "critical")):
            listing[place] = f
            if old:
                state.documentation.pop(place, None)  # listed once, as old
            state.listed_keys.add(filed or f.key)
            what = "finding older than the change" if old else "finding about documentation the change made out of date"
            named[place] = (OLD_POINT if old else DOC_POINT,
                            f"round {r.number}: a {f.severity} {what} "
                            f"{'was filed' if filed is None else 'came back'}, not fixed: {f.category} at "
                            f"{f.path}:{f.line}")
        elif blocking and not in_scope and not listed and filed in state.listed_keys \
                and filed not in state.left_open:
            state.left_open.add(filed)
            named[place] = ("off_scope_blocker", f"round {r.number}: a {f.severity} finding filed as older than the "
                                                 "change, or as documentation alone, is no longer shown to be, and is "
                                                 f"left open: {f.category} at {f.path}:{f.line}")
        if filed is not None:
            # RVL-1: a filed finding is neither fixed nor filed again. Back as a blocker when it was filed lower,
            # the reviewer decides it; named once, never again each round.
            if blocking and filed not in state.filed_blocking and filed not in state.left_open \
                    and filed not in state.listed_keys:
                state.left_open.add(filed)
                named[place] = ("filed_blocker", f"round {r.number}: a filed finding came back {f.severity} and "
                                                 f"is left open: {f.category} at {f.path}:{f.line}")
            continue  # filed once, never filed again and never stuck (RVL-1)
        if not in_scope:
            if blocking and not listed:
                named[place] = ("off_scope_blocker", f"round {r.number}: a {f.severity} finding off the lines "
                                                     f"the change adds was filed, not fixed: {f.category} at "
                                                     f"{f.path}:{f.line}")
            file.append(f)
        elif blocking or r.number <= FIX_ALL_ROUNDS:
            fix.append(f)
        else:
            file.append(f)
    # a finding listed to fix last round that comes back, at any severity, is stuck: filed, never fixed again
    stuck = [f for f in (*fix, *file)
             if f.key in state.last_fix or (f.path, f.line, f.category, f.rule) in state.last_fix_kind]
    for f in stuck:
        named[(f.key, f.line)] = ("stuck", f"round {r.number}: a {f.severity} finding came back after its fix (stuck) "
                                 f"and was filed: {f.category} at {f.path}:{f.line}")
    fix = [f for f in fix if f not in stuck]
    file = [f for f in file if f not in stuck] + stuck
    return tuple(fix), tuple(file), tuple(named.values())


def left_incomplete(r: Round) -> bool:
    """Whether a takeover closed a round whose selected passes had not all run and returned."""
    needed = widened(r.required, r.triage_failed) if r.triage_failed or not r.required else r.required
    return r.abandoned and bool(_missing(replace(r, required=needed)))


def _replay(rounds: Sequence[Round], head: str) -> tuple[_Replay, Verdict | None]:
    """Walk the complete rounds in order. Returns the state and a stop or open-round verdict, if one applies
    before the last round's own outcome."""
    state = _Replay()
    for i, r in enumerate(rounds):
        last = i == len(rounds) - 1
        if r.number != i + 1 or (i and r.head == rounds[i - 1].head):
            return state, Verdict("stop", r.number, r.head, reason="the ledger's rounds are out of order",
                                  code="ledger_order")
        state.decisions += [f"round {r.number}: a finding recorded in round {r.number - 1}, left incomplete, was not "
                            f"judged, since its line is gone: {category} in {path}" for path, category in r.lost]
        if left_incomplete(r) and not (last and head == r.head):
            state.decisions.append(f"round {r.number}: the session that ran it stopped before its passes had all run; "
                                   "another took the loop over, and the next round judges the findings it recorded")
            if last and r.number >= MAX_ROUNDS:
                return state, Verdict("stop", r.number, head, code="rounds_used",
                                      reason=f"round {MAX_ROUNDS} was the last, and it was left incomplete")
            if last:
                return state, Verdict("review", r.number + 1, head, code="next_round",
                                      reason="an earlier session left the last round incomplete: run the next round")
            state.closed.add(r.number)
            continue
        if r.triage_failed or not r.required:  # never a stop (ADR 0107): the fixed passes are added
            why = f"triage failed ({r.triage_failed})" if r.triage_failed else "triage selected no pass"
            text = (f"round {r.number}: {why}; the fixed passes were required with every row it resolved: "
                    + ", ".join(sorted(FALLBACK_PASSES)) + ("" if r.required else " (it resolved none)"))
            state.decisions.append(text)
            state.points.append((r.number, "triage_failed" if r.triage_failed else "no_pass", text))
            r = replace(r, required=widened(r.required, r.triage_failed))
        missing = _missing(r)
        if missing:
            if last and head != r.head:
                return state, Verdict("stop", r.number, head, reason=f"the head moved while round {r.number} "
                                                                     "was incomplete", code="head_moved_incomplete")
            if last:
                return state, Verdict("review", r.number, r.head, missing=missing, code="passes_missing",
                                      reason="the round's selected passes have not all run and returned",
                                      decisions=tuple(state.decisions))
            return state, Verdict("stop", r.number, r.head, reason=f"round {r.number} was left incomplete",
                                  code="incomplete_round")
        fix, file, points = _classify(r, state)
        state.decisions += [text for _, text in points]
        state.points += [(r.number, code, text) for code, text in points]
        state.outcomes.append((r, fix, file))
        state.file(file)
        state.last_fix = {f.key for f in fix}
        state.last_fix_kind = {(f.path, f.line, f.category, f.rule) for f in fix}
    return state, None


def session_events(ledger: Sequence[Mapping]) -> list[SessionEvent]:
    """The ledger's session events, in order, as the decisions read them."""
    return [SessionEvent(type=e["type"], session=e["session"], head=e.get("head", ""), sha=e.get("sha", ""),
                         follows=e.get("follows", ""), rounds=e.get("rounds", 0), time=e["time"]) for e in ledger]


def ownership(events: Sequence[SessionEvent], heads: frozenset[str]) -> Ownership:
    """Who runs the loop with these `heads`. The verdict (`bind`), `status` and the hooks all ask this (ADR 0114),
    so they cannot disagree. A call on another head is an earlier loop's on a branch of the same name, and a takeover
    that does not follow the owner belongs to one too: neither counts. Nor does one by a session already
    replaced, or two live sessions could pass the loop back and forth."""
    owner, conflict = "", False
    owners: set[str] = set()
    replaced: set[str] = set()
    made: list[tuple[str, str]] = []
    takeovers: list[SessionEvent] = []
    for e in events:
        if e.type == "commit" and e.session not in replaced:
            made.append((e.session, e.sha))
        elif e.type == "resume" and owner in ("", e.follows, e.session) and e.session not in replaced:
            if owner != e.session:  # else the owner takes in a run that stopped before the loop began
                takeovers.append(e)
            owner = e.session
            owners |= {e.follows, e.session}
            replaced.add(e.follows)
        elif e.type == "call" and e.head in heads:
            owner = owner or e.session
            owners.add(owner)
            conflict = conflict or e.session != owner
    return Ownership(owner=owner, conflict=conflict, owners=frozenset(owners), takeovers=tuple(takeovers),
                     commits=frozenset(sha for session, sha in made if session in owners))


def predecessor(events: Sequence[SessionEvent], own: Ownership, session: str) -> str:
    """The session `session` would take over from: the loop's owner, or, where there is none or it is `session`
    itself, the last run that committed here before `session` began. "" when there is nobody to follow. A run that
    committed later is no predecessor: the two were at work at once."""
    if own.owner not in ("", session):
        return own.owner
    began = next((k for k, e in enumerate(events) if e.session == session), len(events))
    return next((e.session for e in reversed(events[:began])
                 if e.type == "commit" and e.session not in own.owners), "")


def bind(events: Sequence[SessionEvent], commits: tuple[str, ...], head: str,
         loop_heads: frozenset[str], *, user: frozenset[str] = frozenset(),
         authors: Mapping[str, tuple[str, str]] | None = None, agent: tuple[str, str] | None = None) -> Authorship:
    """Who wrote the change, from the ledger's session events (ADR 0104 decisions 5 and 6). The session is the
    loop's owner, with a `call` on `head`; a call from any other session on this loop's heads (its rounds' and
    `head`) is a stop. A `commit` event counts only for an owner (`ownership`). `user` holds the commits a server
    fact shows the admin wrote (ADR 0105 decision 10); a commit neither recorded nor in it stops the loop.

    `authors` maps each session commit to its (name, email), and `agent` is the instance's `accounts.agent_git`
    (ADR 0105 decision 5): a session commit with another author, or no identity to check against, is a
    mismatch. Names compare exactly, emails without case."""
    found = ownership(events, loop_heads | {head})
    on_head = any(e.type == "call" and e.head == head and e.session == found.owner for e in events)
    if found.conflict:
        unbound = MANY_SESSIONS
    elif not on_head:
        unbound = "no session call is recorded on this head (the recorder is ADR 0104 PR B)"
    else:
        unbound = ""
    mine = found.commits if on_head else frozenset()
    return Authorship(commits=commits, session=mine, user=user, unbound=unbound,
                      mismatch=_mismatch([c for c in commits if c in mine], authors or {}, agent))


def _mismatch(session: Sequence[str], authors: Mapping[str, tuple[str, str]], agent: tuple[str, str] | None) -> str:
    if not session:
        return ""
    if agent is None:
        return "the instance sets no accounts.agent_git, so the session's commits cannot be checked"
    for sha in session:
        found = authors.get(sha)
        if found is None or found[0] != agent[0] or found[1].casefold() != agent[1].casefold():
            return f"commit {sha[:12]}'s author is not accounts.agent_git"
    return ""


def decide(head: str, rounds: Sequence[Round], who: Authorship, breaches: Sequence[str], *, scan: str,
           touched: Mapping[str, frozenset[int]] | None = None, run: bool = False, plan: bool = False) -> Verdict:
    """The verdict on `head` (RVL-1). `breaches` are `check_fixes`'s, over every fix so far; `scan` is why the
    secret scan on the head failed or could not be read, or "" when it passed. `touched` holds the lines of the
    last round's head that its diff to `head` changes (`touched_lines`), read only after round ten; None is
    unread, and then no round-ten fix counts as made.

    `run`: the loop is part of an autonomous plan or issue run, which keeps the judgement stops (ADR 0107):
    the first point settled is a stop with its code, and a CRITICAL or HIGH in round ten is `round_ten_finding`.
    It only ever adds stops. `plan`: that run is a plan run, which files a blocker the merge-base already has and
    goes on (ADR 0112), and a HIGH about documentation alone (ADR 0115); an issue run stops on both as on any other
    off the change's lines.

    Every verdict after the rounds are replayed carries the points settled so far (ADR 0107), a stop included."""
    n = len(rounds)
    state, early = _replay(rounds, head) if rounds else (_Replay(), None)
    decisions = tuple(state.decisions)

    def stop(reason: str, code: str, at: int = n) -> Verdict:
        return Verdict("stop", at, head, reason=reason, code=code, decisions=decisions)

    if who.unbound:
        return stop(f"report only: {who.unbound}", "report_only")
    if not who.commits:
        return stop("the change has no commits", "no_commits")
    if who.mismatch:
        return stop(f"report only: {who.mismatch}", "author_mismatch")
    foreign = [c for c in who.commits if c not in who.session and c not in who.user]
    if foreign:
        return stop(f"report only: commit {foreign[0][:12]} was not written by this session or the user",
                    "report_only")
    if breaches:
        return stop(f"a fix breaks the limits: {breaches[0]}", "fix_limits")
    if n > MAX_ROUNDS:
        return stop(f"more than {MAX_ROUNDS} rounds", "too_many_rounds")
    if not rounds:
        return Verdict("review", 1, head, reason="no round yet: run /review-triage on the head", code="next_round")
    # A run keeps the judgement stops: the first point settled stops it. A plan run lists an old finding, and one
    # about documentation alone, instead.
    listed = (OLD_POINT, DOC_POINT)
    stops = [(at, "off_scope_blocker" if code in listed else code) for at, code, _ in state.points
             if not (plan and code in listed)]
    if run and stops:
        at, code = stops[0]  # the point itself is in `decisions`, flagged there when it is security
        return stop(f"a run stops on a judgement point in round {at} ({code}): see the decisions", code, at)
    if early is not None:
        return replace(early, decisions=decisions)
    r, fix, file = state.outcomes[-1]
    if run and fix and r.number >= MAX_ROUNDS:
        return stop(f"a CRITICAL or HIGH was found in round {MAX_ROUNDS}, the last", "round_ten_finding",
                    r.number)
    round_ten: tuple[tuple[str, int, str], ...] = ()
    if head != r.head:
        if n < MAX_ROUNDS:
            return Verdict("review", n + 1, head, reason="the head moved since the last round: run the next round",
                           code="next_round", decisions=decisions)
        if not fix:  # the loop had ended on round ten; a change after it is no fix of the loop's
            return stop(f"round {MAX_ROUNDS} was the last; the head moved after it", "round_ten_moved")
        # Round ten's fixes land in exactly one commit, whose parent is round ten's head, so nothing else rides
        # on them unreviewed: a rewritten history (round ten's head gone) or a second commit stops.
        if r.head not in who.commits:
            return stop(f"round {MAX_ROUNDS} was the last; its head is no longer on the branch", "round_ten_moved")
        after = tuple(who.commits[who.commits.index(r.head) + 1:])
        if after != (head,):
            return stop(f"round {MAX_ROUNDS} was the last; {len(after)} commits follow it, not one fix commit",
                        "round_ten_moved")
        # round ten's fixes are made and never reviewed: the reviewer decides them (ADR 0107). One counts as
        # made only where the fix commit changes its line; any other is filed, never claimed, so the hold on an
        # unfileable security finding applies to it.
        unmade = []
        for f in fix:
            made = touched is not None and f.line in touched.get(f.path, frozenset())
            if not made:
                unmade.append(f)
            round_ten += ((f.key, f.line, "fixed (unreviewed)" if made else "filed"),)
            decisions += ((f"round {MAX_ROUNDS}: a {f.severity} finding was fixed after the last round and stays "
                           f"unreviewed: {f.category} at {f.path}:{f.line}") if made else
                          (f"round {MAX_ROUNDS}: a {f.severity} finding listed to fix was filed, as the fix "
                           f"commit does not change its line: {f.category} at {f.path}:{f.line}"),)
        fix, file = (), (*file, *unmade)
    if not fix:
        if scan:  # `done` is the one verdict that lets a PR open, so the scan is checked on it
            return Verdict("stop", r.number, head, to_file=file, reason=f"secret scan: {scan}", code="secret_scan",
                           decisions=decisions, round_ten=round_ten)
        return Verdict("done", r.number, head, to_file=file, code="done", decisions=decisions, round_ten=round_ten)
    if r.number >= MAX_ROUNDS:
        return Verdict("fix", r.number, head, to_fix=fix, to_file=file, code="fix_final", decisions=decisions,
                       reason=f"round {MAX_ROUNDS} is the last: fix these and the loop ends, the fixes unreviewed")
    return Verdict("fix", r.number, head, to_fix=fix, to_file=file, code="fix", decisions=decisions)


# ---- scope ---------------------------------------------------------------------------------------------------

_HUNK = re.compile(r"@@ -[0-9]+(?:,[0-9]+)? \+(?P<start>[0-9]+)(?:,(?P<count>[0-9]+))? @@")


def added_lines(patch: str) -> dict[str, frozenset[int]]:
    """The lines each file gains, from `git diff -U0 --src-prefix=a/ --dst-prefix=b/` output: RVL-1's scope.
    A hunk header names the new lines; nothing is inferred from content lines."""
    out: dict[str, set[int]] = {}
    current: str | None = None
    in_header = False  # between a file's `diff --git` line and its first hunk: only there is `+++` a header
    for raw in patch.split("\n"):
        if raw.startswith("diff --git "):
            current, in_header = None, True
        elif in_header and raw.startswith("+++ "):
            target = raw[4:]
            if target.startswith('"'):
                raise FactsError("git diff named a file it had to quote; it cannot be judged")
            current = target[2:] if target.startswith("b/") else None  # /dev/null: a deleted file
        elif raw.startswith("@@ "):
            in_header = False
            if current is None:
                continue
            m = _HUNK.match(raw)
            if m is None:
                raise FactsError("git diff returned a hunk header out of shape")
            start, count = int(m["start"]), int(m["count"] if m["count"] is not None else 1)
            if count:
                out.setdefault(current, set()).update(range(start, start + count))
    return {path: frozenset(lines) for path, lines in out.items()}


_OLD_HUNK = re.compile(r"@@ -(?P<start>[0-9]+)(?:,(?P<count>[0-9]+))? \+[0-9]+(?:,[0-9]+)? @@")


def touched_lines(patch: str) -> dict[str, frozenset[int]]:
    """The lines of the old side each file's hunks change, from the same `git diff -U0` output as `added_lines`:
    what a round-ten fix commit touched (ADR 0107). A pure insertion touches the lines either side of it."""
    out: dict[str, set[int]] = {}
    current: str | None = None
    in_header = False
    for raw in patch.split("\n"):
        if raw.startswith("diff --git "):
            current, in_header = None, True
        elif in_header and raw.startswith("--- "):
            source = raw[4:]
            if source.startswith('"'):
                raise FactsError("git diff named a file it had to quote; it cannot be judged")
            current = source[2:] if source.startswith("a/") else None  # /dev/null: a new file
        elif raw.startswith("@@ "):
            in_header = False
            if current is None:
                continue
            m = _OLD_HUNK.match(raw)
            if m is None:
                raise FactsError("git diff returned a hunk header out of shape")
            start, count = int(m["start"]), int(m["count"] if m["count"] is not None else 1)
            out.setdefault(current, set()).update(range(start, start + count) if count else (start, start + 1))
    return {path: frozenset(lines) for path, lines in out.items()}


def old_findings(rounds: Sequence[Round]) -> tuple[Finding, ...]:
    """Every CRITICAL or HIGH filed as older than the change, over all the rounds (ADR 0112): what a plan run lists
    at the top of its PR body."""
    state, _ = _replay(rounds, rounds[-1].head) if rounds else (_Replay(), None)
    return tuple(state.old.values())


def documentation_findings(rounds: Sequence[Round]) -> tuple[Finding, ...]:
    """Every HIGH filed as about documentation the change made out of date, over all the rounds (ADR 0115): what a
    plan run lists in its PR body."""
    state, _ = _replay(rounds, rounds[-1].head) if rounds else (_Replay(), None)
    return tuple(state.documentation.values())


def told_to_fix(rounds: Sequence[Round]) -> tuple[Finding, ...]:
    """What the last round judged listed to fix. A session that takes the loop over fixes those that still stand before
    it opens a round: raised again there, one reads as stuck (ADR 0115)."""
    state, _ = _replay(rounds, rounds[-1].head) if rounds else (_Replay(), None)
    return state.outcomes[-1][1] if state.outcomes else ()


def secret_keys(rounds: Sequence[Round]) -> frozenset[str]:
    """Every finding any pass's copy of reads as security: `_findings` keeps one copy, which may be another
    pass's, so secrecy is decided over all of them, as the comment does."""
    return frozenset(f.key for r in rounds for found in r.submitted.values() for f in found if _secret(f))


def unfileable(v: Verdict, rounds: Sequence[Round]) -> bool:
    """Whether a security finding is, or was, due to be filed: in this verdict's `file`, or in any replayed
    round's, since a held round's findings are never filed and the hold must outlast the next round."""
    secret = secret_keys(rounds)
    state, _ = _replay(rounds, v.head) if rounds else (_Replay(), None)
    due = [*v.to_file, *(f for _, _, file in state.outcomes for f in file)]
    return any(f.key in secret or _secret(f) for f in due)


def hold_unfileable(v: Verdict, rounds: Sequence[Round], *, private: bool) -> Verdict:
    """A stop when a security finding is due to be filed on a tracker not known to be private (RVL-1, ADR
    0107): filing it discloses it, and asking first would pause the loop, so neither happens. The reason names
    no finding; nothing is listed to fix or file. It holds for every later verdict on the branch.

    A stop already reached (a secret scan, the fix limits, authorship) keeps its own code and reason: the hold
    is added to it as a decision, so it never hides why the loop stopped."""
    if private or not unfileable(v, rounds):
        return v
    held = "filing held: a security finding is due to be filed and the repository is not known to be private"
    if v.kind == "stop":
        return replace(v, to_file=(), decisions=(*v.decisions, held))
    return Verdict("stop", v.round, v.head, code="security_unfileable", decisions=(*v.decisions, held),
                   reason="a security finding is due to be filed and the repository is not known to be private: "
                          "detail withheld")


def decision_is_security(text: str, rounds: Sequence[Round]) -> bool:
    """Whether a decision's text is security detail, as the comment withholds it: it names a category a
    security finding has, or reads as security itself. The verdict JSON carries this beside each decision, so
    one copied into a PR body is withheld as the comment withholds it (RVL-1)."""
    hidden = {f.category for r in rounds for found in r.submitted.values() for f in found if _secret(f)}
    return reads_as_security(text) or any(c in text for c in hidden)


# ---- the fix limits ------------------------------------------------------------------------------------------

def _squash(text: str) -> str:
    return "".join(text.split()).lower()


def _stem(path: str) -> str:
    name = os.path.basename(path)
    return TEST_AFFIX.sub("", name.split(".", 1)[0] if not name.startswith(".") else name)


def check_fixes(changes: Sequence[Change], change_files: frozenset[str], base_lines: Mapping[str, frozenset[str]],
                *, markers: Sequence[str], thresholds: Sequence[str], manifests: frozenset[str],
                rules_dir: str, instance_repo: bool, branch: str = "") -> tuple[str, ...]:
    """Each way the fixes (round 1's head to the current head) break RVL-1's limits, or () when none.

    `change_files` are the paths the change touched by round 1's head; a test is "theirs" when it is one of
    them or its name, without test affixes, matches one's. `base_lines` holds, for each test file the fixes
    touch, its lines at the merge-base: changing or removing one weakens a test. The plan run's E18 rules apply
    as well, with no line excepted: no marker, no deleted test file, no fewer test definitions, no lowered
    threshold (the instance's `fix_limits.thresholds`), no binary test or threshold file.

    `branch` is the loop's. On a plan part's branch, what its run must write about itself after each round is no fix
    and breaks no limit (`planrows.own_records`, ADR 0115)."""
    own = own_records(changes, branch)
    changes = [c for c in changes if c.path not in own]
    stems = {_stem(p) for p in change_files if not TEST_FILE.search(p)}
    own_rules = rules_dir.strip("/") + "/"
    out: list[str] = []
    try:
        check_e18(changes, markers, thresholds, frozenset())
    except Refusal as err:
        out.append("the fixes" + str(err).removeprefix("E18: the push").removesuffix(" (ADR 0063 §5)"))
    for c in changes:
        is_test = bool(TEST_FILE.search(c.path))
        if PROTECTED.search(c.path) or c.path.startswith(own_rules) \
                or (instance_repo and INSTANCE_PROTECTED.search(c.path)):
            out.append(f"touches a protected path (SEC-7, harness, instance configuration or plans): {c.path}")
        if os.path.basename(c.path) in manifests or DEPENDENCY_FILES.search(c.path):
            out.append(f"changes a dependency manifest: {c.path}")
        if c.path not in change_files and not (is_test and _stem(c.path) in stems):
            out.append(f"edits outside the change's files and their tests: {c.path}")
        if is_test and c.status != "D" and any(line.strip() and line in base_lines.get(c.path, frozenset())
                                               for line in c.removed_lines):
            out.append(f"changes a test line present at the merge-base: {c.path}")
    return tuple(dict.fromkeys(out))


# ---- the PR comment ------------------------------------------------------------------------------------------

def is_security(f: Finding) -> bool:
    """Whether a finding is security detail: never in a comment, nor filed on a tracker, not known to be
    private (RVL-1)."""
    return _secret(f)


def _secret(f: Finding) -> bool:
    """A security pass raised it, its category reads as security, or it cites a rule whose ID does."""
    category = f.category.lower()
    return (f.skill.rpartition(":")[2] in SECURITY_SKILLS or bool(SECURITY_CATEGORIES.search(category))
            or bool(SECURITY_STEMS.search(category)) or _security_rule(f.rule))


def _security_rule(rule: str) -> bool:
    """Whether a rule ID names a security rule, in any case: a part of it is a security word, trailing digits
    aside (`SEC-2`, `CT-APPSEC-1`, `CT-OAUTH2-1`), or it reads as security as a category would
    (`CT-LOGGING-AND-PII-3`). Findings and the session's own prose both ask this (ADR 0114)."""
    lowered = rule.lower()
    return (any(part.rstrip("0123456789") in RULE_WORDS for part in lowered.split("-"))
            or bool(SECURITY_CATEGORIES.search(lowered) or SECURITY_STEMS.search(lowered)))


# Markdown a finding's text could use to link, embed an image, mention or reference, written as entities.
_MARKUP = str.maketrans({"[": "&#91;", "]": "&#93;", "!": "&#33;", "`": "&#96;", "#": "&#35;",
                         "\\": "&#92;", "|": "\\|", "@": "@\u200b", "*": "&#42;", "_": "&#95;",
                         "\r": " ", "\n": " "})
_LOCATION = re.compile(r"\S+:[0-9]+")
# A bare file path in prose: a word holding a slash, or a name with an extension (`app/db.py`, `Dockerfile.dev`).
_PATH = re.compile(r"[\w.-]*/[\w./-]+|\b[\w-]+\.[A-Za-z][\w]{0,7}\b")


def reads_as_security(text: str) -> bool:
    """Whether prose reads as security, as a category would: the unambiguous stems anywhere, the short words
    (`auth`, `token`, `keys`) as whole words of it, or a security rule ID in any case, inside a longer word too."""
    lowered = text.lower()
    return bool(SECURITY_STEMS.search(lowered) or set(re.split(r"[^a-z0-9]+", lowered)) & SECURITY_WORDS
                or re.search(r"\bsec-[0-9]", lowered)
                or any(_holds_security_rule(name.split("-")) for name in _HYPHENATED.findall(lowered)))


_HYPHENATED = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")


def _holds_security_rule(parts: list[str]) -> bool:
    """Whether a hyphenated word of prose, in its parts, starts with a security rule's ID: all of it up to its last
    part that opens with a digit (`ct-sec-log-3` in `ct-sec-log-3-related`). A word and a number alone is judged
    by the words that only security uses, so `session-2` stays plain."""
    last = max((i for i, part in enumerate(parts) if i and part[0].isdigit()), default=0)
    if last < 2:
        return last == 1 and parts[0].rstrip("0123456789") in RULE_WORDS
    return _security_rule("-".join(parts[:last + 1]))


# The category list's short words that prose uses only for security. `session`, `access`, `race` and `eval` are
# left out: a session writes "the session chose" about itself, and withholding every such line would empty the
# section on a public repository.
SECURITY_WORDS = frozenset({"auth", "authn", "authz", "rce", "token", "tokens", "key", "keys", "cors", "csp",
                            "dos", "ddos", "cve", "jwt", "oauth", "acl", "rbac"})
# What names a security rule as a part of its ID.
RULE_WORDS = SECURITY_WORDS | {"sec", "appsec", "infosec", "mfa", "login", "oidc"}
# What GitHub links without any markup: a URL scheme, `www.`, and a run of 7 to 40 hex digits (a commit). A zero
# width space breaks each.
_AUTOLINK = re.compile(r"(?<=:)(?=//)|(?i:(?<=\bwww)(?=\.))|(?<=\b[0-9a-fA-F]{6})(?=[0-9a-fA-F]+\b)")


def _cell(text: str) -> str:
    """Agent-written text as inert table-cell text: HTML escaped, then no link (marked up or bare), image, code
    span, reference, mention or cell break."""
    return _AUTOLINK.sub("\u200b", html.escape(text, quote=False).translate(_MARKUP))


# ---- the loop's self-report ----------------------------------------------------------------------------------

# The hook registrations the loop's enforcement needs: (file, event, tool). guard-paths on the write tools is
# what keeps the ledger out of the agent's reach.
NEEDED_HOOKS = (("guard-paths.sh", "PreToolUse", "Skill"), ("guard-paths.sh", "PostToolUse", "Skill"),
                *(("guard-paths.sh", "PreToolUse", tool) for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit",
                                                                      "Bash")),
                ("guard-github.sh", "PreToolUse", "Bash"), ("bash-writes.sh", "PostToolUse", "Bash"),
                ("guard-mcp.sh", "PreToolUse", "mcp__.*"))  # it denies the MCP ready mark (ADR 0105)
# The lifts that switch off a guard the loop relies on.
LIFTS = ("HOOK_ALLOW_HARNESS", "HOOK_ALLOW_BASH_WRITES", "HOOK_ALLOW_PATHS", "HOOK_ALLOW_GITHUB", "HOOK_ALLOW_MCP")


def _hook_file(command: object) -> str:
    """The file name of the script a hook command runs: its first word, as the shell would split it."""
    try:
        words = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return ""
    return words[0].rpartition("/")[2] if words else ""


def registered_commands(settings: Mapping | None, file: str, event: str, matcher: str) -> list[str]:
    """The hook commands that run `file` for `event` on `matcher` in `settings`."""
    hooks = settings.get("hooks") if settings else None
    entries = hooks.get(event) if isinstance(hooks, Mapping) else None
    out = []
    for entry in entries if isinstance(entries, list) else []:
        named = entry.get("matcher") if isinstance(entry, Mapping) else None
        if not isinstance(named, str) or matcher not in named.split("|"):
            continue
        for hook in entry.get("hooks") or []:
            if isinstance(hook, Mapping) and _hook_file(hook.get("command")) == file:
                out.append(hook["command"])
    return out


def _registered(settings: Mapping | None, file: str, event: str, matcher: str) -> bool:
    return bool(registered_commands(settings, file, event, matcher))


def enforcement_problems(*, recorders_built: bool, ledger_error: str, settings: Mapping | None, settings_name: str,
                         lifted: Sequence[str], settings_error: str = "",
                         layers: Sequence[tuple[str, Mapping | None, str]] = (),
                         hook_files: Mapping[str, str] | None = None, base: tuple[str, str] | None = None) -> list[str]:
    """Why the loop is not enforced (RVL-1's self-report), or [] when it is. `settings` is the user settings
    file as read (None when unreadable); `lifted` the `LIFTS` set in the environment.

    `layers` are the other settings files Claude Code reads (project, local, managed) as (name, data, error):
    a missing one is (name, None, ""), and any that cannot be read or switches the user's hooks off is a
    problem. `hook_files` maps each hook file the user settings register to why it cannot run, or "".
    `base` is (the snapshot this command runs from, the instance's pinned commit). ADR 0105 decision 10."""
    problems: list[str] = []
    for name, data, error in layers:
        if error:
            problems.append(f"{name} cannot be read: {error}")
        elif data and data.get("disableAllHooks") is True:
            problems.append(f"{name} disables all hooks")
        elif data and data.get("allowManagedHooksOnly") is True:
            problems.append(f"{name} allows managed hooks only, so the user's hooks do not run")
    for file, why in sorted((hook_files or {}).items()):
        if why:
            problems.append(f"the hook {file} cannot run: {why}")
    if base is not None and base[0] != base[1]:
        problems.append(f"this command runs from {base[0] or 'a checkout'}, not the pinned base {base[1][:12]}")
    if not recorders_built:
        problems.append("the round recorders and the ready gate are not in this base (ADR 0104 PR B)")
    if ledger_error:
        problems.append(f"the ledger is unreadable: {ledger_error}")
    if settings_error:
        problems.append(f"{settings_name} cannot be read: {settings_error}")
    if settings and settings.get("disableAllHooks") is True:
        problems.append(f"{settings_name} disables all hooks")
    for file, event, matcher in NEEDED_HOOKS:
        if not _registered(settings, file, event, matcher):
            problems.append(f"{file} is not registered for {event} {matcher} in {settings_name}")
    problems += [f"{name} is set, so a guard the loop relies on is lifted" for name in lifted]
    return problems


def render_comment(head: str, rounds: Sequence[Round], *, private: bool, verdict: Verdict | None = None,
                   decisions: Sequence[str] = ()) -> str:
    """The loop's one PR comment (RVL-1): the head, each round's passes, the rule IDs, each finding with
    whether it was fixed, filed or is open and how, the decisions for the reviewer (the verdict's, then the
    session's own `decisions`), and the verdict with its reason. Security detail (the finding, its fix, where
    it is and its rule) stays out unless the repository is known to be private."""
    state, _ = _replay(rounds, head)
    # Withheld when any pass's copy is secret, whichever copy `_findings` kept.
    secret = {f.key for r in rounds for found in r.submitted.values() for f in found if _secret(f)}
    # Each round judged, then the round the loop stopped on, if any, whose findings are all left open (RVL-1:
    # each finding is in the comment).
    shown: list[tuple[Round, tuple[Finding, ...], tuple[Finding, ...], tuple[Finding, ...]]] = \
        [(r, fix, file, ()) for r, fix, file in state.outcomes]
    settled_rounds = state.closed | {r.number for r, _, _ in state.outcomes}
    stopped = next((r for r in rounds if r.number not in settled_rounds), None)
    if stopped is not None and stopped.submitted:
        shown.append((stopped, (), (), tuple(_findings(stopped))))
    hidden = {f.category for r in rounds for found in r.submitted.values() for f in found if _secret(f)}
    ten = {(k, line): outcome for k, line, outcome in verdict.round_ten} if verdict else {}
    # the hold (ADR 0107) means no security finding was filed: say so, never "filed"
    holding = verdict is not None and any(d.startswith("filing held:") for d in verdict.decisions)

    def withheld(text: str) -> str:
        if not secret or private:
            return text
        if any(c in text for c in hidden):
            return WITHHELD
        return _LOCATION.sub("(location withheld)", text)

    def withheld_session(text: str) -> str:
        """The session's own text is prose, not a finding: on a repository not known to be private, anything
        that reads as security is withheld whole, whatever the ledger holds, and every location is masked."""
        if private:
            return text
        if reads_as_security(text) or any(c in text for c in hidden):
            return WITHHELD
        return _PATH.sub("(location withheld)", _LOCATION.sub("(location withheld)", text))

    lines = [COMMENT_MARKER, "## Review loop", "", f"Head: `{head}`", ""]
    # Every point settled without the user (ADR 0107): the loop's own (each verdict's, the replayed rounds'
    # included, so a stop keeps them), then the session's (a spec or plan deviation, a choice it thinks needs
    # sign-off). Listed first, inside a budget of their own, so findings rows are what a long comment cuts.
    settled = [withheld(d) for d in dict.fromkeys((*state.decisions, *(verdict.decisions if verdict else ())))]
    settled += [withheld_session(d) for d in decisions]
    if settled:
        lines += ["### Decisions for the reviewer", ""]
        room, cut = MAX_DECISION_CHARS, 0
        for d in settled:
            item = f"- {_cell(d)}"
            if len(item) + 1 > room:
                cut += 1
                continue
            lines.append(item)
            room -= len(item) + 1
        if cut:
            lines.append(f"- {cut} more decisions were left out to keep this comment within GitHub's size limit; "
                         "the command's `verdict` output lists the loop's own.")
        lines.append("")
    budget, left_out = MAX_COMMENT_CHARS - 2_000, 0  # room kept for the result and the note
    used = sum(len(x) + 1 for x in lines)
    for i, (r, fix, file, held) in enumerate(shown):
        later = shown[i + 1][0] if i + 1 < len(shown) else None
        back = {f.key for f in _findings(later)} if later else set()
        lines += [f"### Round {r.number} on `{r.head[:12]}`", "",
                  "Passes: " + ", ".join(f"`{_cell(s)}`" for s in sorted(r.recorded)), ""]
        if not fix and not file and not held:
            lines += ["No findings to fix or file.", ""]
            continue
        lines += ["| severity | where | rule | finding | outcome | how |", "|---|---|---|---|---|---|"]
        used += sum(len(x) + 1 for x in lines[-6:])
        for f in (*fix, *file, *held):
            hide = f.key in secret and not private
            if f in held:
                outcome = "open (the loop stopped)"
            elif f not in fix:
                outcome = "held, not filed" if hide and holding else "filed"
            elif later:
                outcome = "open" if f.key in back else "fixed"
            elif head == r.head:
                outcome = "open"
            elif r.number >= MAX_ROUNDS:  # only what `decide` judged made is claimed (ADR 0107)
                outcome = ten.get((f.key, f.line), "open (not judged)")
                outcome = "held, not filed" if outcome == "filed" and hide and holding else outcome
            else:
                outcome = "fixed (unreviewed)"
            text = "security finding: detail withheld (repository not known to be private)" if hide else f.text
            how = "-" if hide or f in file or f in held else f.fix
            where = "withheld" if hide else f"`{f.path}:{f.line}`"
            row = (f"| {f.severity} | {where} | {'-' if hide else f.rule} | {_cell(text)} | {outcome} | "
                   f"{_cell(how)} |")
            if used + len(row) + 1 > budget:
                left_out += 1
                continue
            lines.append(row)
            used += len(row) + 1
        lines.append("")
    if left_out:
        lines += [f"{left_out} findings were left out to keep this comment within GitHub's size limit; the "
                  "command's `verdict` output lists them all.", ""]
    if verdict is not None:
        reason = withheld(verdict.reason)
        lines += [f"**Result:** {verdict.kind}" + (f": {_cell(reason)}" if reason else ""), ""]
    return "\n".join(lines).rstrip() + "\n"
