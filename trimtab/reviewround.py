"""`trimtab review-round`'s decisions (ADR 0104): the round findings block, the RVL-1 round policy, the fix
limits and the one PR comment.

Pure: no I/O. `trimtab.reviewround_reader` reads the ledger, git and GitHub and calls these, as `planfacts`
does for `planreview` (ARC-3). The verdict is never stored: the command and the PR-create guard (PR B) call the
same `decide` on the same facts, so they cannot disagree. Standard library only (ENG-3), and it imports only
leaf modules (`planreview`, `planrows`, `reviewfindings`, `reviewround_ledger`), so a hook that runs Python with
`-I -S` can load it. The caller passes the instance's markers and the dependency manifests in.
"""

from __future__ import annotations

import html
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from trimtab.planreview import TEST_FILE, check_e18, thread_key
from trimtab.planrows import Change, FactsError, Refusal
from trimtab.reviewfindings import path_ok
# One source for the shape of a finding: the block and the ledger hold the same values (ENG-4).
from trimtab.reviewround_ledger import CATEGORY, MAX_ITEMS as MAX_ROWS, MAX_ROUNDS, MAX_TEXT, PRINTABLE, RULE, SEVERITIES

VERSION = 1  # of the command's JSON output, the block and the comment; ADR 0104 states the upgrade path
OPEN = "<!-- trimtab-round-findings v1 -->"
CLOSE = "<!-- /trimtab-round-findings -->"
HEADER = ("| severity | path | line | category | rule | finding | fix |", "|---|---|---|---|---|---|---|")
COMMENT_MARKER = "<!-- trimtab-review-round v1 -->"
BLOCKING = ("critical", "high")
FIX_ALL_ROUNDS = 3  # rounds 1-3 fix every in-scope finding; 4-10 only CRITICAL and HIGH (RVL-1)
LINE = re.compile(r"[1-9][0-9]{0,6}")
# A finding is withheld from a comment on a repository not known to be private when any pass that raised it is
# a security pass (matched on the skill's own name, any plugin prefix dropped) or its category reads as one.
SECURITY_SKILLS = ("security-review", "security-auditor", "security-and-hardening", "security-implementation")
SECURITY_CATEGORIES = re.compile(r"secur|inject|secret|auth|crypt|xss|csrf|ssrf|travers|rce|exec|deserial|privilege"
                                 r"|escalat|symlink|toctou|permission|credential|token|leak|exposure|vuln|sandbox")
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


@dataclass(frozen=True)
class Authorship:
    commits: tuple[str, ...]  # merge-base to head
    session: frozenset[str]  # commits this session's hook recorded it making
    user: frozenset[str]  # commits the server shows the user pushed, or signed with a key it verifies
    unbound: str = ""  # why no session is bound to the head, or ""


@dataclass(frozen=True)
class Verdict:
    kind: str  # review | fix | done | stop
    round: int
    head: str
    to_fix: tuple[Finding, ...] = ()
    to_file: tuple[Finding, ...] = ()
    missing: tuple[str, ...] = ()
    reason: str = ""


@dataclass
class _Replay:
    filed: set[str] = field(default_factory=set)
    last_fix: set[str] = field(default_factory=set)
    # what each finding listed to fix last round was, apart from its line's text: a fix that edits the line
    # changes the key, so a finding that comes back is matched on these too
    last_fix_kind: set[tuple[str, int, str, str]] = field(default_factory=set)
    outcomes: list[tuple[Round, tuple[Finding, ...], tuple[Finding, ...]]] = field(default_factory=list)


# ---- the findings block --------------------------------------------------------------------------------------

def _row(raw: str) -> tuple[str, str, int, str, str, str, str]:
    if not (raw.startswith("| ") and raw.endswith(" |")):
        raise FactsError("a findings row is not a table row")
    cells = [c.strip() for c in raw[2:-2].split(" | ")]
    if len(cells) != 7 or any("|" in c for c in cells):
        raise FactsError("a findings row must have exactly seven cells")
    severity, path, line, category, rule, text, fix = cells
    if severity not in SEVERITIES:
        raise FactsError(f"a findings row's severity {severity!r} is not one of {', '.join(SEVERITIES)}")
    if not path_ok(path) or not LINE.fullmatch(line) or not CATEGORY.fullmatch(category) \
            or not RULE.fullmatch(rule):
        raise FactsError("a findings row has a path, line, category or rule out of shape")
    if not text or not fix or len(text) > MAX_TEXT or len(fix) > MAX_TEXT:
        raise FactsError(f"a finding and its fix must each hold 1 to {MAX_TEXT} characters")
    return severity, path, int(line), category, rule, text, fix


def parse_findings(skill: str, body: str, read_line: Callable[[str, int], str | None]) -> list[Finding]:
    """The one block's findings, keyed at the reviewed head. Read strictly, as `reviewfindings.parse_block`:
    exactly one block, printable ASCII only, any row out of shape fails the whole read."""
    lines = [line.removesuffix("\r") for line in body.split("\n")]
    opens = [i for i, line in enumerate(lines) if line == OPEN]
    if len(opens) != 1 or sum(line == CLOSE for line in lines) != 1:
        raise FactsError("the submission must hold exactly one round findings block")
    try:
        end = lines.index(CLOSE, opens[0])
    except ValueError:
        raise FactsError("the round findings block is not closed after it opens") from None
    inner = lines[opens[0] + 1:end]
    for line in inner:
        if not PRINTABLE.fullmatch(line):
            bad = next(c for c in line if not PRINTABLE.fullmatch(c))
            raise FactsError(f"the round findings block holds U+{ord(bad):04X}; it may hold printable ASCII only")
    if tuple(inner[:2]) != HEADER:
        raise FactsError("the round findings block does not open with its header rows")
    if len(inner) - 2 > MAX_ROWS:
        raise FactsError(f"the round findings block holds more than {MAX_ROWS} rows")
    out: dict[tuple[str, int], Finding] = {}
    for severity, path, line, category, rule, text, fix in (_row(r) for r in inner[2:]):
        anchored = read_line(path, line)
        if anchored is None:
            raise FactsError(f"a finding names {path}:{line}, which is not at the reviewed head")
        key = thread_key(path, category, anchored)
        seen = out.setdefault((key, line), Finding(skill, severity, path, line, category, rule, key, text, fix))
        if seen.severity != severity:
            raise FactsError(f"the {category} finding at {path}:{line} is listed at two severities")
    return list(out.values())


# ---- the round policy ----------------------------------------------------------------------------------------

def _satisfies(recorded: frozenset[str], required: str) -> bool:
    """A required pass is run by that skill, or by a plugin's skill of the same name as its plugin
    (`code-review:code-review`). Another plugin's skill of that name is another skill."""
    return required in recorded or (":" not in required and f"{required}:{required}" in recorded)


def _ran(r: Round, skill: str) -> bool:
    """Called on the head, and its findings submitted."""
    return _satisfies(r.recorded, skill) and any(_satisfies(frozenset({k}), skill) for k in r.submitted)


def _missing(r: Round) -> tuple[str, ...]:
    out: set[str] = set()
    for need in r.required:
        if isinstance(need, str):
            need = Requirement((need,))
        if all(_ran(r, s) for s in need.all_of) or any(_ran(r, s) for s in need.any_of):
            continue
        out.update(s for s in need.all_of if not _ran(r, s))
    return tuple(sorted(out))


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


def _classify(r: Round, state: _Replay) -> tuple[tuple[Finding, ...], tuple[Finding, ...], str]:
    """(to fix, to file, stop reason) for one complete round, given the rounds before it."""
    fix: list[Finding] = []
    file: list[Finding] = []
    for f in _findings(r):
        if f.key in state.filed and f.severity not in BLOCKING:
            continue  # filed once, never filed again and never stuck (RVL-1); a blocker is always judged
        in_scope = f.line in r.added.get(f.path, frozenset())
        blocking = f.severity in BLOCKING
        if not in_scope:
            if blocking:
                return (), (), f"a {f.severity} finding off the lines the change adds: {f.path}:{f.line}"
            file.append(f)
        elif blocking or r.number <= FIX_ALL_ROUNDS:
            fix.append(f)
        else:
            file.append(f)
    stuck = [f for f in fix if f.key in state.last_fix or (f.path, f.line, f.category, f.rule) in state.last_fix_kind]
    if stuck:
        return (), (), f"stuck finding: {stuck[0].category} at {stuck[0].path}:{stuck[0].line} came back after its fix"
    return tuple(fix), tuple(file), ""


def _replay(rounds: Sequence[Round], head: str) -> tuple[_Replay, Verdict | None]:
    """Walk the complete rounds in order. Returns the state and a stop or open-round verdict, if one applies
    before the last round's own outcome."""
    state = _Replay()
    for i, r in enumerate(rounds):
        last = i == len(rounds) - 1
        if r.number != i + 1 or (i and r.head == rounds[i - 1].head):
            return state, Verdict("stop", r.number, r.head, reason="the ledger's rounds are out of order")
        if r.triage_failed:
            return state, Verdict("stop", r.number, r.head, reason=f"triage failed: {r.triage_failed}")
        if not r.required:
            return state, Verdict("stop", r.number, r.head, reason="triage selected no pass")
        missing = _missing(r)
        if missing:
            if last and head != r.head:
                return state, Verdict("stop", r.number, head, reason=f"the head moved while round {r.number} "
                                                                     "was incomplete")
            if last:
                return state, Verdict("review", r.number, r.head, missing=missing,
                                      reason="the round's selected passes have not all run and returned")
            return state, Verdict("stop", r.number, r.head, reason=f"round {r.number} was left incomplete")
        fix, file, why = _classify(r, state)
        if why:
            return state, Verdict("stop", r.number, r.head, reason=why)
        state.outcomes.append((r, fix, file))
        state.filed.update(f.key for f in file)
        state.last_fix = {f.key for f in fix}
        state.last_fix_kind = {(f.path, f.line, f.category, f.rule) for f in fix}
    return state, None


def bind(events: Sequence[Mapping[str, str]], commits: tuple[str, ...], head: str,
         loop_heads: frozenset[str]) -> Authorship:
    """Who wrote the change, from the ledger's session events (ADR 0104 decisions 5 and 6). The session is the
    one whose latest `call` is on `head`; calls from more than one session on this loop's heads (its rounds' and
    `head`) are a stop. A `commit` event counts only for the bound session. The user's commits are server facts,
    not read yet: none counts, so a commit no recorder saw stops the loop rather than passing it."""
    calls = [e for e in events if e["type"] == "call" and (e["head"] in loop_heads or e["head"] == head)]
    on_head = [e["session"] for e in calls if e["head"] == head]
    if len({e["session"] for e in calls}) > 1:
        unbound = "more than one session ran this loop"
    elif not on_head:
        unbound = "no session call is recorded on this head (the recorder is ADR 0104 PR B)"
    else:
        unbound = ""
    mine = frozenset(e["sha"] for e in events
                     if e["type"] == "commit" and on_head and e["session"] == on_head[-1])
    return Authorship(commits=commits, session=mine, user=frozenset(), unbound=unbound)


def decide(head: str, rounds: Sequence[Round], who: Authorship, breaches: Sequence[str], *, scan: str) -> Verdict:
    """The verdict on `head` (RVL-1). `breaches` are `check_fixes`'s, over every fix so far; `scan` is why the
    secret scan on the head failed or could not be read, or "" when it passed."""
    n = len(rounds)
    if who.unbound:
        return Verdict("stop", n, head, reason=f"report only: {who.unbound}")
    if not who.commits:
        return Verdict("stop", n, head, reason="the change has no commits")
    foreign = [c for c in who.commits if c not in who.session and c not in who.user]
    if foreign:
        return Verdict("stop", n, head, reason=f"report only: commit {foreign[0][:12]} was not written by this "
                                               "session or the user")
    if breaches:
        return Verdict("stop", n, head, reason=f"a fix breaks the limits: {breaches[0]}")
    if n > MAX_ROUNDS:
        return Verdict("stop", n, head, reason=f"more than {MAX_ROUNDS} rounds")
    if not rounds:
        return Verdict("review", 1, head, reason="no round yet: run /review-triage on the head")
    state, early = _replay(rounds, head)
    if early is not None:
        return early
    r, fix, file = state.outcomes[-1]
    if head != r.head:
        if n >= MAX_ROUNDS:
            return Verdict("stop", n, head, reason=f"round {MAX_ROUNDS} was the last; the head moved after it")
        return Verdict("review", n + 1, head, reason="the head moved since the last round: run the next round")
    if not fix:
        if scan:  # `done` is the one verdict that lets a PR open, so the scan is checked on it
            return Verdict("stop", r.number, head, to_file=file, reason=f"secret scan: {scan}")
        return Verdict("done", r.number, head, to_file=file)
    if r.number >= MAX_ROUNDS:
        return Verdict("stop", r.number, head, to_fix=fix, to_file=file,
                       reason=f"a {fix[0].severity} finding in round {MAX_ROUNDS}: fixed it stays unreviewed")
    return Verdict("fix", r.number, head, to_fix=fix, to_file=file)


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


# ---- the fix limits ------------------------------------------------------------------------------------------

def _squash(text: str) -> str:
    return "".join(text.split()).lower()


def _stem(path: str) -> str:
    name = os.path.basename(path)
    return TEST_AFFIX.sub("", name.split(".", 1)[0] if not name.startswith(".") else name)


def check_fixes(changes: Sequence[Change], change_files: frozenset[str], base_lines: Mapping[str, frozenset[str]],
                *, markers: Sequence[str], thresholds: Sequence[str], manifests: frozenset[str],
                rules_dir: str) -> tuple[str, ...]:
    """Each way the fixes (round 1's head to the current head) break RVL-1's limits, or () when none.

    `change_files` are the paths the change touched by round 1's head; a test is "theirs" when it is one of
    them or its name, without test affixes, matches one's. `base_lines` holds, for each test file the fixes
    touch, its lines at the merge-base: changing or removing one weakens a test. The plan run's E18 rules apply
    as well, with no line excepted: no marker, no deleted test file, no fewer test definitions, no lowered
    threshold (the instance's `fix_limits.thresholds`), no binary test or threshold file."""
    stems = {_stem(p) for p in change_files if not TEST_FILE.search(p)}
    own_rules = rules_dir.strip("/") + "/"
    out: list[str] = []
    try:
        check_e18(changes, markers, thresholds, frozenset())
    except Refusal as err:
        out.append("the fixes" + str(err).removeprefix("E18: the push").removesuffix(" (ADR 0063 §5)"))
    for c in changes:
        is_test = bool(TEST_FILE.search(c.path))
        if PROTECTED.search(c.path) or c.path.startswith(own_rules):
            out.append(f"touches a protected path (SEC-7, harness, instance configuration or plans): {c.path}")
        if os.path.basename(c.path) in manifests:
            out.append(f"changes a dependency manifest: {c.path}")
        if c.path not in change_files and not (is_test and _stem(c.path) in stems):
            out.append(f"edits outside the change's files and their tests: {c.path}")
        if is_test and c.status != "D" and any(line.strip() and line in base_lines.get(c.path, frozenset())
                                               for line in c.removed_lines):
            out.append(f"changes a test line present at the merge-base: {c.path}")
    return tuple(dict.fromkeys(out))


# ---- the PR comment ------------------------------------------------------------------------------------------

def _secret(f: Finding) -> bool:
    return f.skill.rpartition(":")[2] in SECURITY_SKILLS or bool(SECURITY_CATEGORIES.search(f.category))


# Markdown a finding's text could use to link, embed an image, mention or reference, written as entities.
_MARKUP = str.maketrans({"[": "&#91;", "]": "&#93;", "!": "&#33;", "`": "&#96;", "#": "&#35;",
                         "|": "\\|", "@": "@\u200b"})
_LOCATION = re.compile(r"\S+:[0-9]+")


def _cell(text: str) -> str:
    """Agent-written text as inert table-cell text: HTML escaped, then no link, image, code span, reference,
    mention or cell break."""
    return html.escape(text, quote=False).translate(_MARKUP)


def render_comment(head: str, rounds: Sequence[Round], *, private: bool, verdict: Verdict | None = None) -> str:
    """The loop's one PR comment (RVL-1): the head, each round's passes, the rule IDs, each finding with
    whether it was fixed, filed or is open and how, and the verdict with its reason. Security detail (the
    finding, its fix, where it is and its rule) stays out unless the repository is known to be private."""
    state, _ = _replay(rounds, head)
    # Withheld when any pass's copy is secret, whichever copy `_findings` kept.
    secret = {f.key for r in rounds for found in r.submitted.values() for f in found if _secret(f)}
    lines = [COMMENT_MARKER, "## Review loop", "", f"Head: `{head}`", ""]
    for i, (r, fix, file) in enumerate(state.outcomes):
        later = state.outcomes[i + 1][0] if i + 1 < len(state.outcomes) else None
        back = {f.key for f in _findings(later)} if later else set()
        lines += [f"### Round {r.number} on `{r.head[:12]}`", "",
                  "Passes: " + ", ".join(f"`{s}`" for s in sorted(r.recorded)), ""]
        if not fix and not file:
            lines += ["No findings to fix or file.", ""]
            continue
        lines += ["| severity | where | rule | finding | outcome | how |", "|---|---|---|---|---|---|"]
        for f in (*fix, *file):
            if f not in fix:
                outcome = "filed"
            elif later:
                outcome = "open" if f.key in back else "fixed"
            else:
                outcome = "open" if head == r.head else "fixed (unreviewed)"
            hide = f.key in secret and not private
            text = "security finding: detail withheld (repository not known to be private)" if hide else f.text
            how = "-" if hide or f in file else f.fix
            where = "withheld" if hide else f"`{f.path}:{f.line}`"
            lines.append(f"| {f.severity} | {where} | {'-' if hide else f.rule} | {_cell(text)} | {outcome} | "
                         f"{_cell(how)} |")
        lines.append("")
    if verdict is not None:
        reason = verdict.reason
        if secret and not private:
            reason = _LOCATION.sub("(location withheld)", reason)
        lines += [f"**Result:** {verdict.kind}" + (f": {_cell(reason)}" if reason else ""), ""]
    return "\n".join(lines).rstrip() + "\n"
