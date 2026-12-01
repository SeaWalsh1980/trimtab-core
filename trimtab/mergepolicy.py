"""The merge policy: what the approvals file at the base lets the policy merger merge (ADR 0086).

A later merge policy may let a separate GitHub App, the policy merger, merge some PRs that are not a plan run's. This
module is the whole of what the checker knows about that. It reads `.claude/approvals.yaml` and CODEOWNERS from the
base commit, never the PR's head, and judges a PR's changed paths against them. Nothing here arms anything: with no
`--policy-merger` the checker never reads either file, and the file's `mode` must be `enforce` before a verdict can
pass.

The file's seats are the allowlist. An allow rule is the one shape that lets the policy merger fill a seat: no `if`,
one seat of one, whose `from` names `bot:<merger>` and nothing positive besides, over plain globs that are not the
whole tree. Every other rule's every seat must exclude `!bot:<merger>` and `!<agent>`, and a rule over `**` alone must
exist, so a path no allow rule names falls to a person. A changed path passes only if an allow rule covers it, no other
rule but that catch-all touches it, it is not an admin-only path, an ADR or a plan, and CODEOWNERS does not own it.
Allow rules are matched narrowly (anchored, case-sensitive, `*` stays in a segment, no dotfile wildcard) and every
exclusion widely (any depth, any case, `*` crosses `/`), so a doubt can only refuse. The result does not depend on how
the file orders its rules, which this module does not know (ADR 0086, "Options considered").

The file's schema is unverified: it was relayed second-hand from the vendor's public beta (ADR 0086, "Context"). A
key this module does not know closes the route. The `bot:<name>` spelling and the `!<account>` exclusion are one
function each (`bot_token`, `excluded`) so a correction is one line.

The merger's merges are counted from the server's record of them, by its login, over a rolling 24 hours. That count
is read when the merge is about to be made (`policymerge`), and a read that cannot be completed is an error, never a
smaller number.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase

import yaml

from trimtab import planscope
from trimtab.capture.sources import PER_PAGE, GhApi, SourceError

POLICY_PATH = ".claude/approvals.yaml"
POLICY_DIR = ".claude"
TREE_LIMIT = 200_000  # paths in the base tree read to find approvals files below the root
POLICY_STEM = "approvals."
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
# A CODEOWNERS that does not own these is not the exclusion list this route needs (ADR 0086, "Decision").
PROBES = (".github/workflows/x.yml", POLICY_PATH, "docs/adr/x.md", "CODEOWNERS")
NEVER = ("docs/adr", "docs/plans")  # a record or a plan can never be policy-merged: it could authorise its own merge
ENFORCE, OBSERVE = "enforce", "observe"
# Bounded (ENG-6.2): past these the answer is a refusal, never a part judged as whole.
FILE_LIMIT = 64 * 1024
RULE_LIMIT = 50
PATH_PATTERN_LIMIT = 20
SEAT_LIMIT = 10
SOURCE_LIMIT = 30
PATTERN_LIMIT = 200
PATH_LIMIT = 512
CODEOWNERS_LINES = 2000
WILD_LIMIT = 3  # `**` segments in one allow pattern
WIDE_SYNTAX = re.compile(r"[A-Za-z0-9._*?/\[\]-]+")  # what `wide` reads; any other spelling may mean more than it reads
SHOWN = 5
# Constants, changed only by a PR the admin merges and a decision record (ADR 0086): no input can move them.
MERGE_LIMIT = 20
WINDOW = timedelta(hours=24)
EVENT_PAGES = 10
TOP_KEYS = frozenset({"version", "mode", "rules", "nested"})
RULE_KEYS = frozenset({"purpose", "paths", "verdict", "if", "nested"})
VERDICT_KEYS = frozenset({"claude", "seats"})
SEAT_KEYS = frozenset({"count", "from"})
NESTED = ("overwrite", "inherit")
CATCH_ALL = ("**",)
BOT_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
NARROW = re.compile(r"[A-Za-z0-9._*?/-]+")
OWNER = re.compile(r"@[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?|[^@\s]+@[^@\s]+")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
REGULAR_STATUS = ("A", "M", "D")


class ReadError(Exception):
    """Git or GitHub cannot answer, so nothing is vouched for."""


class PolicyError(ValueError):
    """The approvals file is not the strict YAML this module reads."""


@dataclass(frozen=True)
class Seat:
    count: int
    sources: tuple[str, ...]  # the `from` list


@dataclass(frozen=True)
class Rule:
    paths: tuple[str, ...]
    seats: tuple[Seat, ...]
    claude: str | None
    conditional: bool  # the rule has an `if`


@dataclass(frozen=True)
class Policy:
    mode: str  # ENFORCE or OBSERVE; "" when the file names none, which arms nothing
    rules: tuple[Rule, ...]


@dataclass(frozen=True)
class CodeOwners:
    patterns: tuple[str, ...]

    def owns(self, path: str) -> bool:
        return any(wide(pattern, path) for pattern in self.patterns)


@dataclass(frozen=True)
class Judgement:
    problems: tuple[str, ...]  # every reason the PR is not eligible, the file not being armed among them
    would_pass: bool  # nothing but arming stands in the way: what an observe run reports
    rules: tuple[int, ...]  # 1-based numbers of the allow rules that covered the changed paths
    armed: bool = False  # the file's mode is enforce


@dataclass(frozen=True)
class PolicyInputs:
    """What the base commit holds of the policy, as git reports it."""

    policy: str | None  # None where `.claude/approvals.yaml` is not a regular file
    present: frozenset[str]  # which of the policy and CODEOWNERS paths exist at all
    siblings: tuple[str, ...]  # any other approvals file under a `.claude` folder at any depth, nested ones included
    codeowners: Mapping[str, str | None]


# ---- the approvals file --------------------------------------------------

class _Strict(yaml.SafeLoader):
    """SafeLoader that refuses a duplicate key, a merge key and a key that is not text."""

    def construct_mapping(self, node, deep=False):
        seen: set[str] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise PolicyError("a merge key")
            key = self.construct_object(key_node, deep=True)
            if type(key) is not str:
                raise PolicyError("a key that is not text")
            if key in seen:
                raise PolicyError(f"the key {key!r} twice")
            seen.add(key)
        return super().construct_mapping(node, deep)


def _scan(text: str) -> None:
    """No anchor, no alias: a policy a person reads top to bottom is the one the checker judges."""
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise PolicyError("an anchor or an alias")


def _why(err: Exception) -> str:
    """What a loader error says, bounded: its type, and for a YAML error what and where in the file."""
    mark = getattr(err, "problem_mark", None)
    problem = getattr(err, "problem", None)
    said = f": {problem[:80]}" if isinstance(problem, str) else ""
    where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
    return f"{type(err).__name__}{said}{where}"


def parse_policy(text: str) -> tuple[Policy | None, list[str]]:
    """The approvals file as a typed policy, or why it is not one. Closed key sets: a key this module does not
    know may mean something it does not judge."""
    if len(text.encode("utf-8")) > FILE_LIMIT:
        return None, [f"{POLICY_PATH} is over {FILE_LIMIT} bytes"]
    try:
        _scan(text)
        data = yaml.load(text, Loader=_Strict)  # a SafeLoader subclass
    except PolicyError as err:
        return None, [f"{POLICY_PATH} holds {err}"]
    except (yaml.YAMLError, RecursionError, ValueError, KeyError, TypeError) as err:
        # SafeLoader's own constructors raise a bare ValueError or KeyError for a scalar such as an impossible
        # date or `!!bool maybe`: the file is refused, never a traceback.
        return None, [f"{POLICY_PATH} is not one YAML document ({_why(err)})"]
    if not isinstance(data, dict):
        return None, [f"{POLICY_PATH} is not a mapping"]
    problems = [f"{POLICY_PATH} has the key {k!r}, which is not read" for k in sorted(set(data) - TOP_KEYS)]
    if type(data.get("version")) is not int or data.get("version") != 1:
        problems.append(f"{POLICY_PATH} is not `version: 1`")
    mode = data.get("mode", "")
    if mode not in ("", ENFORCE, OBSERVE):
        problems.append(f"{POLICY_PATH} has a mode that is neither {ENFORCE} nor {OBSERVE}")
        mode = ""
    if "nested" in data and data["nested"] not in NESTED:
        problems.append(f"{POLICY_PATH}'s top-level nested is not one of {', '.join(NESTED)}")
    raw = data.get("rules")
    rules: list[Rule] = []
    if not isinstance(raw, list) or not 1 <= len(raw) <= RULE_LIMIT:
        problems.append(f"{POLICY_PATH}'s rules is not a list of 1 to {RULE_LIMIT}")
    else:
        for number, entry in enumerate(raw, 1):
            rule, found = _rule(entry, number)
            problems += found
            if rule:
                rules.append(rule)
    return (None, problems) if problems else (Policy(mode, tuple(rules)), [])


def _rule(entry, number: int) -> tuple[Rule | None, list[str]]:
    where = f"rule {number}"
    if not isinstance(entry, dict):
        return None, [f"{where} is not a mapping"]
    problems = [f"{where} has the key {k!r}, which is not read" for k in sorted(set(entry) - RULE_KEYS)]
    paths = entry.get("paths")
    if not (isinstance(paths, list) and 1 <= len(paths) <= PATH_PATTERN_LIMIT
            and all(type(p) is str and 0 < len(p) <= PATTERN_LIMIT for p in paths)):
        problems.append(f"{where}'s paths is not a list of 1 to {PATH_PATTERN_LIMIT} patterns")
    if "nested" in entry and entry["nested"] not in NESTED:
        problems.append(f"{where}'s nested is not one of {', '.join(NESTED)}")
    verdict = entry.get("verdict")
    claude = None
    seats: list[Seat] = []
    if not isinstance(verdict, dict):
        problems.append(f"{where} has no verdict mapping")
    else:
        problems += [f"{where}'s verdict has the key {k!r}, which is not read"
                     for k in sorted(set(verdict) - VERDICT_KEYS)]
        claude = verdict.get("claude")
        if claude is not None and type(claude) is not str:
            problems.append(f"{where}'s claude is not text")
            claude = None
        listed = verdict.get("seats", [])
        if not (isinstance(listed, list) and len(listed) <= SEAT_LIMIT):
            problems.append(f"{where}'s seats is not a list of at most {SEAT_LIMIT}")
        else:
            for seat in listed:
                parsed = _seat(seat)
                if parsed is None:
                    problems.append(f"{where} has a seat that is not {{count: N, from: [...]}}")
                else:
                    seats.append(parsed)
    if problems:
        return None, problems
    return Rule(tuple(paths), tuple(seats), claude, "if" in entry), []


def _seat(seat) -> Seat | None:
    if not isinstance(seat, dict) or set(seat) != SEAT_KEYS:
        return None
    count, sources = seat["count"], seat["from"]
    if type(count) is not int or count < 1:
        return None
    if not (isinstance(sources, list) and 1 <= len(sources) <= SOURCE_LIMIT
            and all(type(s) is str and s.strip() and len(s) <= 100 for s in sources)):
        return None
    return Seat(count, tuple(s.strip() for s in sources))


# ---- globs ---------------------------------------------------------------

def narrow_problem(pattern: str) -> str:
    """Why a pattern may not name what the policy merger can merge; "" when it may. Plain globs only: a spelling
    this module is unsure of must not widen what is allowed."""
    if not pattern or len(pattern) > PATTERN_LIMIT or not NARROW.fullmatch(pattern):
        return "not a plain glob (letters, digits, `. _ - * ? /` only)"
    body = pattern.removesuffix("/")
    parts = body.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "an empty, `.` or `..` segment"
    if all(c in "*?" for c in parts[0]):
        return "it would cover the whole tree: its first segment names nothing"
    if parts.count("**") > WILD_LIMIT or any("**" in p and p != "**" for p in parts):
        return "`**` is not a whole segment, or there are too many"
    return ""


def narrow(pattern: str, path: str) -> bool:
    """Whether an allow pattern covers a path: anchored at the root, case-sensitive, `*` and `?` inside one segment,
    a wildcard never reaching a dotfile, `**` as a whole segment for any run of segments."""
    contents = pattern.endswith("/")
    parts = pattern.removesuffix("/").split("/") + (["**"] if contents else [])
    segments = path.split("/")
    states = {0}
    for position, part in enumerate(parts):
        last = position == len(parts) - 1
        following: set[int] = set()
        for start in states:
            if part == "**":
                for end in range(start + (1 if last else 0), len(segments) + 1):
                    if all(not s.startswith(".") for s in segments[start:end]):
                        following.add(end)
            elif start < len(segments) and _segment(part, segments[start]):
                following.add(start + 1)
        states = following
    return len(segments) in states


def _segment(pattern: str, segment: str) -> bool:
    return not (segment.startswith(".") and not pattern.startswith(".")) and fnmatchcase(segment, pattern)


_STAR, _ANY = None, ""


def _tokens(pattern: str) -> list[str | None]:
    """A glob as literals, one-character wildcards and runs of `*`; a class or an escape reads as any one character,
    so it can only match more."""
    found: list[str | None] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            while i + 1 < len(pattern) and pattern[i + 1] == "*":
                i += 1
            found.append(_STAR)
        elif c == "?":
            found.append(_ANY)
        elif c == "\\":
            found.append(_ANY)
            i += 1
        elif c == "[":
            end = pattern.find("]", i + 2)
            found.append(_ANY)
            i = end if end != -1 else i
        else:
            found.append(c)
        i += 1
    return found


def _glob(pattern: str, text: str) -> bool:
    """Whole-string match, `*` crossing `/`, in time proportional to the two lengths."""
    toks = _tokens(pattern)
    i = j = mark = 0
    star = -1
    while j < len(text):
        if i < len(toks) and toks[i] is not _STAR and (toks[i] == _ANY or toks[i] == text[j]):
            i += 1
            j += 1
        elif i < len(toks) and toks[i] is _STAR:
            star, mark = i, j
            i += 1
        elif star != -1:
            i = star + 1
            mark += 1
            j = mark
        else:
            return False
    return all(t is _STAR for t in toks[i:])


def wide(pattern: str, path: str) -> bool:
    """Whether a pattern may cover a path, over-reading everything: any case, at any depth unless it opens with `/`,
    the contents of what it names, `*` across `/` and dotfiles. For an exclusion a doubt is a yes."""
    text = pattern.strip()
    anchored = text.startswith("/")
    # `**/` may match no segment at all (`a/**/b` names `a/b`), and `*` already crosses `/`, so it reads as `*`: it
    # also matches `ab`, which only over-reads.
    core = text.lstrip("/").rstrip("/").replace("**/", "*")
    if not core:
        return True
    forms = [core, f"{core}/*"] + ([] if anchored else [f"*/{core}", f"*/{core}/*"])
    return any(_glob(form.casefold(), path.casefold()) for form in forms)


# ---- CODEOWNERS ----------------------------------------------------------

def parse_codeowners(files: Mapping[str, str | None], present: frozenset[str]) -> tuple[CodeOwners | None, list[str]]:
    """The union of the CODEOWNERS files at the base, as an exclusion list, or why it can't be one. Closed on
    anything this module reads less strictly than GitHub: a file that isn't regular, a line with no owner (which
    would un-own a path), a section, a negation, an escape, a bracket."""
    found = sorted(p for p in CODEOWNERS_PATHS if p in present)
    if not found:
        return None, ["no CODEOWNERS at the base commit, so there is no exclusion list"]
    problems: list[str] = []
    patterns: list[str] = []
    for path in found:
        text = files.get(path)
        if text is None:
            problems.append(f"{path} at the base commit is not a regular file")
            continue
        if len(text.encode("utf-8")) > FILE_LIMIT or text.count("\n") > CODEOWNERS_LINES:
            problems.append(f"{path} is too long to read in full")
            continue
        for number, line in enumerate(text.splitlines(), 1):
            body = line.split("#", 1)[0].strip()
            if not body:
                continue
            tokens = body.split()
            pattern, owners = tokens[0], tokens[1:]
            if body.startswith(("[", "^[")) or pattern.startswith("!") or any(c in pattern for c in "\\[]"):
                problems.append(f"{path} line {number} uses a section, negation, escape or class, which is not read")
            elif not owners or not all(OWNER.fullmatch(o) for o in owners):
                problems.append(f"{path} line {number} names no owner, or one that is not an account or email")
            else:
                patterns.append(pattern)
    if problems:
        return None, problems
    owned = CodeOwners(tuple(patterns))
    problems = [f"CODEOWNERS does not own {probe}, so it is not an exclusion list" for probe in PROBES
                if not owned.owns(probe)]
    return (None, problems) if problems else (owned, [])


# ---- judging the diff ----------------------------------------------------

def bot_token(login: str) -> str | None:
    """The policy file's spelling of the App whose login is `login`; None where the login is not an App's name.
    UNVERIFIED against the vendor's schema (ADR 0086, "Context"): one place to correct."""
    name = login.strip().removesuffix("[bot]")
    return f"bot:{name}" if BOT_NAME.fullmatch(name) else None


def excluded(account: str) -> str:
    """The policy file's spelling of excluding an account from a seat. UNVERIFIED (ADR 0086, "Context")."""
    return f"!{account}"


def judge(policy: Policy, owned: CodeOwners | None, owned_problems: list[str], changes: list[planscope.Change],
          merger: str, agent: str, held: Callable[[str], bool]) -> Judgement:
    """Whether the policy lets the merger merge a PR with these changes. `held` is true for an admin-only path."""
    token = bot_token(merger)
    if token is None:
        return Judgement((f"{merger!r} is not an App login the policy can name",), False, ())
    structural: list[str] = []
    if not agent:
        structural.append("no agent login is configured, so the policy's exclusion of it cannot be checked")
    allow, other, catch_all = _classify(policy, token, agent, structural)
    if not allow:
        structural.append(f"no rule in {POLICY_PATH} at the base lets {token} fill a seat (soft stop)")
    if not catch_all:
        structural.append(f"no rule in {POLICY_PATH} covers `**` alone, so a path no rule names is not sent to a person")
    structural += owned_problems
    used: set[int] = set()
    if allow and owned is not None:
        structural += _path_problems(policy, changes, allow, other, owned, held, used)
    problems = list(structural)
    armed = policy.mode == ENFORCE
    if not armed:
        problems.append(f"{POLICY_PATH} at the base is not armed: its mode is {policy.mode or 'absent'}, "
                        f"and only {ENFORCE} arms it")
    return Judgement(tuple(problems), not structural, () if structural else tuple(sorted(used)), armed)


def _classify(policy: Policy, token: str, agent: str, problems: list[str]) -> tuple[list[int], list[int], bool]:
    """Which rules are allow rules, which are others, and whether a catch-all exists; faults go to `problems`."""
    allow: list[int] = []
    other: list[int] = []
    catch_all = False
    for index, rule in enumerate(policy.rules):
        where = f"rule {index + 1}"
        named = any(s.casefold() == token.casefold() for seat in rule.seats for s in seat.sources)
        if named:
            why = _allow_problem(rule, token)
            if why:
                problems.append(f"{where} names {token} but is not a plain allow rule: {why}")
            else:
                allow.append(index)
            continue
        for pattern in rule.paths:
            if not WIDE_SYNTAX.fullmatch(pattern):
                problems.append(f"{where}'s pattern {pattern!r} uses a syntax this module does not read, so what it "
                                "names cannot be told")
        for seat in rule.seats:
            have = {s.casefold() for s in seat.sources}
            missing = [e for e in (excluded(token), excluded(agent)) if e.casefold() not in have]
            if missing:
                problems.append(f"{where} has a seat that does not exclude {' and '.join(missing)}")
                break
        if rule.paths == CATCH_ALL:
            why = _catch_all_problem(rule)
            if why:
                problems.append(f"{where} covers `**` alone but {why}")
            else:
                catch_all = True
        else:
            other.append(index)
    return allow, other, catch_all


def _catch_all_problem(rule: Rule) -> str:
    """Why a rule over `**` alone does not send a path no allow rule names to a person; "" when it does."""
    if rule.conditional:
        return "has an `if`, so it may not apply"
    if rule.claude not in (None, "comments"):
        return "lets the model fill or block a seat"
    if not rule.seats:
        return "has no seat, so it asks nobody"
    return ""


def _allow_problem(rule: Rule, token: str) -> str:
    if rule.conditional:
        return "it has an `if`"
    if rule.claude not in (None, "comments"):
        return "the model may fill or block a seat"
    if len(rule.seats) != 1 or rule.seats[0].count != 1:
        return "it is not exactly one seat of one"
    positive = [s.casefold() for s in rule.seats[0].sources if not s.startswith("!")]
    if positive != [token.casefold()]:
        return f"its seat names something besides {token}"
    for pattern in rule.paths:
        why = narrow_problem(pattern)
        if why:
            return f"the pattern {pattern!r} is {why}"
    return ""


def _path_problems(policy: Policy, changes: list[planscope.Change], allow: list[int], other: list[int],
                   owned: CodeOwners, held: Callable[[str], bool], used: set[int]) -> list[str]:
    reasons: dict[str, list[str]] = {}

    def refuse(reason: str, path: str) -> None:
        reasons.setdefault(reason, []).append(path)

    if not changes:
        refuse("changes no path", "(none)")
    for change in changes:
        path = change.path
        folded = path.casefold()
        if len(path) > PATH_LIMIT:
            refuse(f"has a path over {PATH_LIMIT} characters", path[:40])
        elif change.status not in REGULAR_STATUS or (change.status != "D"
                                                     and change.mode not in planscope.REGULAR_MODES):
            refuse("changes a path that is not a plain file edit", path)
        elif held(path):
            refuse("changes an admin-only path", path)
        elif any(folded == n or folded.startswith(f"{n}/") for n in NEVER):
            refuse("changes an ADR or a plan, which can never be policy-merged", path)
        elif owned.owns(path):
            refuse("changes a path CODEOWNERS owns", path)
        else:
            covering = [i for i in allow if any(narrow(p, path) for p in policy.rules[i].paths)]
            also = [i + 1 for i in other if any(wide(p, path) for p in policy.rules[i].paths)]
            if not covering:
                refuse(f"changes a path no allow rule in {POLICY_PATH} covers", path)
            elif also:
                refuse(f"changes a path another rule also names (rule {also[0]})", path)
            else:
                used.update(i + 1 for i in covering)
    return [f"the PR {reason}: {_listed(paths)}" for reason, paths in reasons.items()]


def _listed(paths: list[str]) -> str:
    shown = ", ".join(planscope.shown(p) for p in paths[:SHOWN])
    return shown + (f" and {len(paths) - SHOWN} more" if len(paths) > SHOWN else "")


def assess(inputs: PolicyInputs, changes: list[planscope.Change], merger: str, agent: str,
           held: Callable[[str], bool]) -> Judgement:
    """The whole judgement from what the base commit holds: the approvals file, its siblings and CODEOWNERS."""
    structural: list[str] = []
    if inputs.siblings:
        structural.append("the base commit has another approvals file, "
                          f"{', '.join(planscope.shown(s) for s in inputs.siblings[:SHOWN])}; only {POLICY_PATH} is read")
    if POLICY_PATH not in inputs.present:
        structural.append(f"no {POLICY_PATH} at the base commit")
    elif inputs.policy is None:
        structural.append(f"{POLICY_PATH} at the base commit is not a regular file")
    policy = None
    if inputs.policy is not None:
        policy, found = parse_policy(inputs.policy)
        structural += found
    owned, owned_problems = parse_codeowners(inputs.codeowners, inputs.present)
    if policy is None:
        return Judgement((*structural, *owned_problems), False, ())
    verdict = judge(policy, owned, owned_problems, changes, merger, agent, held)
    if not structural:
        return verdict
    # `armed` is the file's own mode: a stray sibling is no reason to log an enforce file as observe.
    return Judgement((*structural, *verdict.problems), False, (), verdict.armed)


# ---- git and GitHub ------------------------------------------------------

def read_policy_inputs(repo: str, base: str) -> PolicyInputs:
    """The approvals file, any other approvals file under a `.claude` folder at any depth (a nested one is a policy
    this module does not read, and `nested` would make the vendor read it), and CODEOWNERS, as the base commit
    holds them. A path that is there but not a regular file reads as None, so it cannot pass for an empty one."""
    wanted = [POLICY_PATH, *CODEOWNERS_PATHS]
    try:
        listed = planscope.all_names(repo, base, TREE_LIMIT)
        files = planscope.read_files(repo, base, wanted)
        present = planscope.present(repo, base, wanted)
    except planscope.PlanScopeError as err:
        raise ReadError(str(err)) from err
    siblings = tuple(sorted(n for n in listed if n != POLICY_PATH and _under_approvals(n)))
    return PolicyInputs(files[POLICY_PATH], present, siblings, {p: files[p] for p in CODEOWNERS_PATHS})


def _under_approvals(path: str) -> bool:
    """Whether a path is, or sits in something named for, an approvals file below a `.claude` folder, in any case."""
    parts = [p.casefold() for p in path.split("/")]
    return any(p == POLICY_DIR and any(q.startswith(POLICY_STEM[:-1]) for q in parts[i + 1:])
               for i, p in enumerate(parts))


def read_merge_events(api: GhApi, repository: str, merger: str, now: datetime) -> int:
    """How many PRs `merger` merged in the 24 hours before `now`, from the server's issue events (newest first), by
    the merger's own login. Bounded at EVENT_PAGES pages: a window with more events than that, a list out of order
    or a bad row is an error, never a smaller count."""
    what = "gh api issues events"
    if now.tzinfo is None:
        raise ReadError("the clock given is not timezone-aware")
    cutoff = (now.astimezone(timezone.utc) - WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ")
    counted = 0
    newest = ""
    for page in range(1, EVENT_PAGES + 1):
        try:
            rows = api.json("GET", f"repos/{repository}/issues/events", what,
                            query={"per_page": PER_PAGE, "page": page})
        except SourceError as err:
            raise ReadError(str(err)) from err
        if not isinstance(rows, list):
            raise ReadError(f"{what} returned unexpected JSON")
        for row in rows:
            try:
                kind, at, actor = row["event"], row["created_at"], row["actor"]
                login = actor["login"] if actor else ""
            except (KeyError, TypeError) as err:
                raise ReadError(f"{what} returned unexpected JSON") from err
            if not (isinstance(kind, str) and isinstance(login, str) and isinstance(at, str) and TIME.fullmatch(at)):
                raise ReadError(f"{what} returned unexpected JSON")
            if newest and at > newest:
                raise ReadError(f"{what} is not newest first, so the window cannot be read in part")
            newest = at
            if at < cutoff:
                return counted
            if kind == "merged" and login.casefold() == merger.casefold():
                counted += 1
        if len(rows) < PER_PAGE:
            return counted
    raise ReadError(f"{what} holds more than {EVENT_PAGES * PER_PAGE} events in the window; refusing a partial count")


def limit_problems(count: int, limit: int = MERGE_LIMIT) -> list[str]:
    """Why the merger may merge no more: it has merged `limit` PRs in the window already."""
    if count >= limit:
        return [f"the policy merger has merged {count} PRs in the last 24 hours; the limit is {limit}"]
    return []
