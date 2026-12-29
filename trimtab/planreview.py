"""The plan-run review, ready and resume rows E5-E10, E13, E18, E23 and K+1 as pure decisions (ADR 0063 §5, §6).

Everything here is a function of values handed in: the E3 facts lines (`Review`, `Thread`), the review's
comments and the agent's replies (`Comment`), the ledger's lists, the branch-activity events (`Activity`)
and the diff (`planrows.Change`). `planfacts.py` reads them from GitHub and git; the subcommands in
`planchecks.py` join the two. A row raises `Refusal` to refuse. A fact that could not be read is the
caller's `FactsError`, never a default here, so a missing input cannot pass a row (SEC-2.5).

Standard library only, and no import of the fact readers or adapters (ARC-3, ENG-3).
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from trimtab.planrows import Change, FactsError, Refusal

ZERO = "0" * 40
SHA = re.compile(r"[0-9a-f]{40}")
HIGH_OR_ABOVE = ("critical", "high")
SEVERITIES = ("critical", "high", "medium", "low")
MAX_PRE_DRAFT_ROUNDS = 10
TEST_DEFINITION = re.compile(r"^\s*(?:async\s+def\s+test_|def\s+test_|it\(|test\(|describe\(|func\s+Test|@Test\b)")
TEST_FILE = re.compile(r"(?:^|/)(?:tests?|__tests__|spec)/|(?:^|/)(?:test_[^/]*|tests\.py|conftest\.py)$|_test\.[a-z]+$|\.(?:test|spec)\.[a-z]+$")
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)*|\d+(?:\.\d+)*")  # a hyphen is a sign only after a non-word


@dataclass(frozen=True)
class Review:
    """One `TRIMTAB-REVIEW v1` line (ADR 0063 §4): an E2 run's head, tree and verdict."""

    run: str
    head: str
    tree: str
    verdict: str  # pass | fail | fail-closed


@dataclass(frozen=True)
class Thread:
    """One `TRIMTAB-THREAD v1` line: a finding, its anchor and its state at a run."""

    run: str
    id: int
    severity: str
    state: str  # open | resolved
    resolved_by: str  # "-" when open
    path: str
    line: int
    category: str
    key: str
    commit: str = ""  # the commit the review anchored the finding on


@dataclass(frozen=True)
class Comment:
    """A review comment on the PR."""

    id: int
    user: str
    body: str
    in_reply_to: int | None = None


@dataclass(frozen=True)
class Activity:
    """A branch-activity event: one push, who made it, and the head before and after."""

    before: str
    after: str
    actor: str
    when: str = ""  # the event's RFC 3339 time, which E12 compares with the PR's opening
    kind: str = ""  # the event's `activity_type` (push, force_push, ...); E22 reads E15 and E16 from it


@dataclass(frozen=True)
class LedgerPush:
    """A ledger `push` event, with the commits it introduced (`git rev-list old..new`)."""

    old: str
    new: str
    run: str
    commits: frozenset[str] = frozenset()


_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
PATH_CLASS = r"[A-Za-z0-9._/@+-]+"  # a path in a facts line; trimtab.reviewfindings shares it
_REVIEW_LINE = re.compile(r"TRIMTAB-REVIEW v1 run=(?P<run>\S+) head=(?P<head>[0-9a-f]{40}) tree=(?P<tree>[0-9a-f]{40}) "
                          r"verdict=(?P<verdict>pass|fail|fail-closed)")
_THREAD_LINE = re.compile(r"TRIMTAB-THREAD v1 run=(?P<run>\S+) id=(?P<id>[0-9]+) "
                          r"severity=(?P<severity>critical|high|medium|low) state=(?P<state>open|resolved) "
                          r"resolved_by=(?P<by>\S+) path=(?P<path>" + PATH_CLASS + r") line=(?P<line>[0-9]+) "
                          r"category=(?P<category>[a-z0-9-]+) key=(?P<key>[0-9a-f]{64})")


def fact_lines(log: str) -> Iterator[str]:
    """Each line of an Actions log with its timestamp and a final carriage return removed, for a facts reader.

    Split on "\n" only, as Actions logs do: str.splitlines() also splits on U+2028, \x0b, \x0c, \x85 and a
    bare \r, so a path holding one could start a forged facts line of its own."""
    for raw in log.split("\n"):
        yield _STAMP.sub("", raw.removesuffix("\r"), count=1)


def parse_facts(log: str) -> tuple[Review, list[Thread]]:
    """The E3 lines of the facts job's log: exactly one review line and its threads, each in the v1 shape.

    A line that opens with a facts marker but has any other shape, or another version, fails the read; so
    does a missing or repeated review line, or a thread of another run. A marker inside a longer line, a
    model's output echoed in the log for one, is not at a line's start and is not read (SEC-2.1)."""
    reviews: list[Review] = []
    threads: list[Thread] = []
    for line in fact_lines(log):
        if line.startswith("TRIMTAB-REVIEW"):
            m = _REVIEW_LINE.fullmatch(line)
            if m is None:
                raise FactsError("a TRIMTAB-REVIEW line is not in the v1 shape")
            reviews.append(Review(m["run"], m["head"], m["tree"], m["verdict"]))
        elif line.startswith("TRIMTAB-THREAD"):
            m = _THREAD_LINE.fullmatch(line)
            if m is None:
                raise FactsError("a TRIMTAB-THREAD line is not in the v1 shape")
            threads.append(Thread(m["run"], int(m["id"]), m["severity"], m["state"], m["by"], m["path"],
                                  int(m["line"]), m["category"], m["key"]))
    if len(reviews) != 1:
        raise FactsError("the facts log must hold exactly one TRIMTAB-REVIEW line")
    if len({t.id for t in threads}) != len(threads):
        raise FactsError("a thread id appears twice in one run's facts")
    if any((t.state == "resolved") == (t.resolved_by == "-") for t in threads):
        raise FactsError("a resolved thread must name who resolved it, and an open one must not")
    if any(t.run != reviews[0].run for t in threads):
        raise FactsError("a TRIMTAB-THREAD line names another run than the review line")
    return reviews[0], threads


def thread_key(path: str, category: str, line_text: str) -> str:
    """E8's key: SHA-256 of the path, the category and the anchored line with whitespace collapsed."""
    text = " ".join(line_text.split())
    return hashlib.sha256(f"{path}\x00{category}\x00{text}".encode()).hexdigest()


def root_id(comment: Comment) -> int:
    return comment.in_reply_to if comment.in_reply_to is not None else comment.id


def first_word(body: str) -> str:
    words = body.split(None, 1)
    return words[0] if words else ""


# ---- E5, E7 ------------------------------------------------------------------------------------

def check_e5(comments: Sequence[Comment], threads: Sequence[Thread], review_login: str) -> None:
    """E5: a review comment by the review's login whose root is in no E3 line refuses ready."""
    listed = {t.id for t in threads}
    login = review_login.casefold()
    for c in comments:
        if c.user.casefold() == login and root_id(c) not in listed:
            raise Refusal("E5: the review posted a comment that its facts job did not list; ready is refused "
                          "and the part stops (ADR 0063 §5)")


def check_e7(head: str, reviews: Sequence[Review], register_after: Callable[[str], bool]) -> None:
    """E7: ready needs an E2 run on the exact head with a `pass`, or a head that differs from a passed head
    only by the register-commit shape (`register_after(reviewed_head)`)."""
    latest: dict[str, str] = {}
    for r in reviews:  # oldest to newest: the latest verdict on a head decides, as in E6
        latest[r.head] = r.verdict
    passed = [h for h, verdict in latest.items() if verdict == "pass"]
    if head in passed:
        return
    if any(register_after(h) for h in dict.fromkeys(passed)):
        return
    raise Refusal("E7: no review run on this exact head passed, and the head is not a passed head plus a "
                  "register commit (ADR 0063 §5)")


# ---- E8, E9 ------------------------------------------------------------------------------------

def deferral_allowed(thread: Thread, *, outside_diff: bool, merge_base_keys: frozenset[str],
                     recomputed_key: str | None) -> bool:
    """A deferral reply is accepted only below HIGH, for a line outside the head side of the diff from the
    merge-base, whose key this base recomputed and an E2 run on the merge-base's tree also listed."""
    return (thread.severity not in HIGH_OR_ABOVE and outside_diff and recomputed_key is not None
            and thread.key == recomputed_key and thread.key in merge_base_keys)


def accepted_reply(thread: Thread, replies: Sequence[Comment], agent: str, tags: dict[str, str],
                   deferral_ok: Callable[[Thread], bool]) -> str | None:
    """The tag name of the first acceptable agent reply to the thread, else None."""
    if len({v for v in tags.values()}) != len(tags):
        raise FactsError("two outcome tags in the instance are the same word, so a reply cannot be placed")
    by_tag = {v: k for k, v in tags.items()}
    for reply in replies:
        if reply.in_reply_to != thread.id or reply.user.casefold() != agent.casefold():
            continue
        name = by_tag.get(first_word(reply.body))
        if name is None:
            continue
        if thread.severity in HIGH_OR_ABOVE and name != "fixed":
            continue
        if name == "deferred" and not deferral_ok(thread):
            continue
        return name
    return None


def check_e8(threads: Sequence[Thread], replies: Sequence[Comment], agent: str, tags: dict[str, str],
             deferral_ok: Callable[[Thread], bool]) -> None:
    """E8: ready needs every E3 thread answered by the agent with an instance tag; a CRITICAL or HIGH one
    accepts only the fixed tag, and a deferral only where `deferral_ok` holds."""
    for t in threads:
        if accepted_reply(t, replies, agent, tags, deferral_ok) is None:
            raise Refusal(f"E8: a {t.severity} finding has no acceptable reply by the agent with an outcome tag "
                          "(ADR 0063 §5)")


def fixed_commit(body: str) -> str | None:
    """The full SHA a fixed reply cites (the first full 40-hex word after the tag)."""
    for word in body.split()[1:]:
        if SHA.fullmatch(word):
            return word
    return None


def thread_closed(lines: Sequence[Thread], thread_id: int, agent: str) -> bool:
    """A thread is closed only when its latest E3 line says resolved, by someone other than the agent."""
    latest = [t for t in lines if t.id == thread_id]
    return bool(latest) and latest[-1].state == "resolved" and latest[-1].resolved_by.casefold() != agent.casefold()


def check_e9(threads: Sequence[Thread], lines: Sequence[Thread], replies: Sequence[Comment], agent: str,
             tags: dict[str, str], fix_valid: Callable[[Thread, str], bool]) -> None:
    """E9: a fixed reply cites a commit that `fix_valid` accepts (descends from the thread's commit, is on the
    branch, changes a line in its hunk), and the thread is closed by a later E3 line, not by the agent."""
    fixed = tags["fixed"]
    for t in threads:
        claims = [r for r in replies if r.in_reply_to == t.id and r.user.casefold() == agent.casefold()
                  and first_word(r.body) == fixed]
        if not claims:
            continue
        # One valid citation is enough: a corrected reply may follow a bad one. No anchor commit: nothing to descend from.
        if not t.commit or not any((sha := fixed_commit(r.body)) is not None and fix_valid(t, sha) for r in claims):
            raise Refusal("E9: a fixed reply does not cite a commit that fixes its finding (ADR 0063 §5)")
        if not thread_closed(lines, t.id, agent):
            raise Refusal("E9: a fixed finding is not closed by a later review line; a resolution by the "
                          "agent does not count (ADR 0063 §5)")


# ---- E6, E10 -----------------------------------------------------------------------------------

def check_e6(head: str, reviews: Sequence[Review], reran_heads: Sequence[str]) -> None:
    """E6: a re-request needs a head no E2 run reviewed, except the latest verdict on it being `fail-closed`
    with no earlier `rerequest` for it in the ledger (`reran_heads`)."""
    on_head = [r for r in reviews if r.head == head]
    if not on_head:
        return
    if on_head[-1].verdict == "fail-closed" and head not in reran_heads:
        return
    raise Refusal("E6: this head was already reviewed; a re-request needs a new head (ADR 0063 §5)")


def check_e10(commits: Sequence[str], complete_heads: Sequence[str], last_answer: str | None,
              pushes: Sequence[LedgerPush]) -> None:
    """E10: a re-request needs a complete in-session round on a head H at or after the last commit answering a
    CI review or failing check, and at most one ledger push after H. `commits` run oldest to newest."""
    index = {c: i for i, c in enumerate(commits)}
    floor = index.get(last_answer, -1) if last_answer is not None else -1
    if last_answer is not None and last_answer not in index:
        raise Refusal("E10: the commit answering the CI review is not on the branch (ADR 0063 §5)")
    if any(p.new not in index for p in pushes):
        raise Refusal("E10: a ledger push is not on the branch, so the pushes after the round cannot be counted "
                      "(ADR 0063 §5)")
    for h in complete_heads:
        if h in index and index[h] >= floor:
            after = [p for p in pushes if index[p.new] > index[h]]
            if len(after) <= 1:
                return
    raise Refusal("E10: no complete in-session review round covers the work since the last CI answer, or more "
                  "than one push follows it (ADR 0063 §5)")


# ---- E13 ---------------------------------------------------------------------------------------

def check_e13(branch_commits: Sequence[str], pushes: Sequence[LedgerPush], events: Sequence[Activity], head: str,
              merge_base: str, agent: str, on_default: Callable[[str], bool], scope_ok: bool) -> None:
    """E13: a branch is resumed only when every commit lies inside a ledger push made with TRIMTAB_PLAN_RUN=1,
    the activity events chain unbroken from the merge-base to the head each by the agent, ledger and events
    agree, and the diff from the merge-base is in scope. `events` and `pushes` run oldest to newest."""
    covered: set[str] = set()
    for p in pushes:
        if p.run == "1":
            covered |= p.commits
    if not set(branch_commits) <= covered:
        raise Refusal("E13: a commit on the branch was not pushed under a plan run in this ledger (ADR 0063 §5)")
    if not events:
        raise Refusal("E13: the branch has no activity events to chain (ADR 0063 §5)")
    if events[0].before != ZERO and events[0].before != merge_base and not on_default(events[0].before):
        raise Refusal("E13: the activity chain does not start at the merge-base (ADR 0063 §5)")
    for prev, nxt in itertools.pairwise(events):
        if prev.after != nxt.before:
            raise Refusal("E13: the activity chain is broken (ADR 0063 §5)")
    if events[-1].after != head:
        raise Refusal("E13: the activity chain does not end at the branch head (ADR 0063 §5)")
    if any(e.actor.casefold() != agent.casefold() for e in events):
        raise Refusal("E13: a push on the branch was not made by the agent account (ADR 0063 §5)")
    if [(e.before, e.after) for e in events] != [(p.old, p.new) for p in pushes]:
        raise Refusal("E13: the ledger's pushes and the server's events disagree (ADR 0063 §5)")
    if not scope_ok:
        raise Refusal("E13: the branch changes a path outside the plan's scope (ADR 0063 §5)")


# ---- E18 ---------------------------------------------------------------------------------------

def _number(text: str) -> tuple[float | int, ...]:
    """A number as a tuple that compares as it reads: a decimal (one dot) as one float, a dotted version
    (`3.9.1`) as its integer parts, so `3.10` is above `3.9` only where it is written with two dots.

    A version's parts stay integers: `float()` on a part of 309 digits or more raises `OverflowError`,
    which is not a refusal this row could report."""
    if text.count(".") >= 2:
        return tuple(int(p) for p in text.lstrip("-").split("."))
    try:
        return (float(text),)
    except (ValueError, OverflowError) as err:
        raise FactsError("a threshold line holds a number this reader cannot compare") from err


def _numbers(line: str) -> list[tuple[float, ...]]:
    return [_number(n) for n in NUMBER.findall(line)]


def _skeleton(line: str) -> str:
    """A threshold line with its numbers masked: two lines with one skeleton set the same limit."""
    return NUMBER.sub("#", line.strip())


def _squash(text: str) -> str:
    """Case and all whitespace dropped, so `#noqa`, `# NOQA` and `# type:ignore` match their markers."""
    return "".join(text.split()).lower()


def _lowered(old: Sequence[str], new: Sequence[str], named_lines: frozenset[str]) -> bool:
    """True when a removed threshold line has no replacement with the same skeleton and numbers no lower.
    A replacement the plan names exactly is accepted whatever its numbers, and its key text must still match.
    Each added line replaces one. Strictest removals are matched first, each to the lowest replacement that
    still holds it, with named replacements kept for last, so the answer does not depend on the order of the diff."""
    pool = sorted(new, key=lambda x: (x.strip() in named_lines, _numbers(x)))
    for before in sorted(old, key=_numbers, reverse=True):
        nb = _numbers(before)
        for after in pool:
            if _skeleton(after) != _skeleton(before):
                continue
            na = _numbers(after)
            if after.strip() in named_lines or (len(nb) == len(na) and all(a >= b for a, b in zip(na, nb))):
                pool.remove(after)
                break
        else:
            return True
    return False


def check_e18(changes: Sequence[Change], markers: Sequence[str], thresholds: Sequence[str],
              named_lines: frozenset[str]) -> None:
    """E18: a push's own change may not add a marker line, delete a test file or remove more test definitions
    than it adds, or lower a number on a threshold line, unless the plan's item section names that exact line.

    Markers match without regard to case or spacing. A removed threshold line needs a replacement with the same
    text apart from its numbers, and none of them lower; a line that only goes away refuses too."""
    patterns = [re.compile(p) for p in thresholds]
    squashed = [_squash(m) for m in markers]
    for c in changes:
        if c.binary and (TEST_FILE.search(c.path) or any(p.search(c.path) for p in patterns)):
            # git shows no lines for it (a `.gitattributes` entry can make a test file binary), so it cannot be judged
            raise Refusal("E18: the push changes a test or threshold file that git shows as binary, which cannot "
                          "be judged (ADR 0063 §5)")
        for line in c.added:
            if any(m in _squash(line) for m in squashed) and line.strip() not in named_lines:
                raise Refusal("E18: the push adds a skip or suppression marker the plan does not name "
                              "(ADR 0063 §5)")
        if TEST_FILE.search(c.path):
            if c.status == "D":
                raise Refusal("E18: the push deletes a test file (ADR 0063 §5)")
            gone = sum(1 for line in c.removed_lines if TEST_DEFINITION.match(line))
            made = sum(1 for line in c.added if TEST_DEFINITION.match(line))
            if gone > made:
                raise Refusal("E18: the push removes more test definitions than it adds (ADR 0063 §5)")
        for pat in patterns:
            old = [x for x in c.removed_lines if pat.search(x) and x.strip() not in named_lines]
            new = [x for x in c.added if pat.search(x)]
            if _lowered(old, new, named_lines):
                raise Refusal("E18: the push removes or lowers a threshold line the plan does not name "
                              "(ADR 0063 §5)")


# ---- E23 ---------------------------------------------------------------------------------------

def check_e23(head: str, complete_heads: Sequence[str], pre_draft_heads: Sequence[str],
              reviewed: str | None = None) -> None:
    """E23: opening a PR from `plan/*` needs a complete round on the exact head, or on `reviewed`, and at most ten
    pre-draft rounds (heads that carry a pass recorded before the draft: `Ledger.pre_draft_heads`).

    `reviewed` is the head's parent where the head is a commit that only adds that round's record lines and
    register entries (`planrows.round_commit`), else None."""
    if head not in complete_heads and (reviewed is None or reviewed not in complete_heads):
        raise Refusal("E23: no complete in-session review round on this exact head, or on the head before a commit "
                      "that only adds that round's outcome and register entries (ADR 0063 Amendment 9)")
    if len(set(pre_draft_heads)) > MAX_PRE_DRAFT_ROUNDS:
        raise Refusal(f"E23: more than {MAX_PRE_DRAFT_ROUNDS} pre-draft review rounds (ADR 0063 §5)")


def check_round_start(head: str, pre_draft_heads: Sequence[str]) -> None:
    """E23: an eleventh pre-draft round refuses at its first pass: a new head when ten heads already have rounds."""
    if head not in pre_draft_heads and len(set(pre_draft_heads)) >= MAX_PRE_DRAFT_ROUNDS:
        raise Refusal(f"E23: no more than {MAX_PRE_DRAFT_ROUNDS} pre-draft review rounds are allowed, and this would start "
                      "another (ADR 0063 Amendment 9)")


# ---- K+1 ---------------------------------------------------------------------------------------

_ITEM_HEADING = re.compile(r"^(?P<hashes>#{1,6})\s*(?:item\s*)?0*(?P<item>[0-9]+)\b", re.I)
_ITEM_ENTRY = re.compile(r"^(?P<indent>\s*)(?:[-*+]\s+)?(?:\[[ xX]\]\s+)?0*(?P<item>[0-9]+)[.)]\s")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")


def _item_section(text: str, item: int) -> list[str]:
    """The lines of the authorised plan that belong to item `item`: its numbered entry and the lines
    indented under it, or its heading and the lines under it. An item the plan does not hold is no lines,
    which names nothing, so E18 refuses more rather than less."""
    lines = text.split("\n")
    for n, line in enumerate(lines):
        heading = _ITEM_HEADING.match(line)
        entry = None if heading else _ITEM_ENTRY.match(line)
        if heading is not None and int(heading["item"]) == item:
            level = len(heading["hashes"])
            rest = []
            for later in lines[n + 1:]:
                found = _ITEM_HEADING.match(later)
                if found is not None and len(found["hashes"]) <= level:
                    break
                rest.append(later)
            return [line, *rest]
        if entry is not None and int(entry["item"]) == item:
            indent = len(entry["indent"])
            rest = []
            for later in lines[n + 1:]:
                if _ITEM_HEADING.match(later):
                    break
                found = _ITEM_ENTRY.match(later)
                if found is not None and len(found["indent"]) <= indent:
                    break
                rest.append(later)
            return [line, *rest]
    return []


def named_lines(text: str, item: int) -> frozenset[str]:
    """E18's exception: the exact marker and threshold lines the plan's item section names.

    Every non-empty line of the section counts (a fenced code block's lines among them), and so does the
    content of each inline code span, which is how a line is named inside a sentence."""
    out: set[str] = set()
    for line in _item_section(text, item):
        stripped = line.strip()
        if stripped:
            out.add(stripped)
        out.update(span.strip() for span in _CODE_SPAN.findall(line) if span.strip())
    return frozenset(out)


def parts_in(names: Sequence[str], plan: str, item: int) -> set[int]:
    """The part numbers K in `item-NN-partK` names (a progress record, or a head ref `plan/<plan>/item-NN-partK`)."""
    found = re.compile(rf"(?:^|/){re.escape(plan)}/item-{item:02d}-part([0-9]+)(?:\.md|\.jsonl)?$"
                       rf"|^item-{item:02d}-part([0-9]+)(?:\.md|\.jsonl)?$")
    out: set[int] = set()
    for name in names:
        m = found.search(name)
        if m:
            out.add(int(m.group(1) or m.group(2)))
    return out


def next_part(record_parts: set[int] | None, ref_parts: set[int] | None, ledger_parts: set[int] | None) -> int:
    """§6: the next part is one past the highest over the progress records on the default branch, the head refs
    of every PR (`state=all`) and the ledger. A source that could not be read (None) refuses a new part."""
    sources = (record_parts, ref_parts, ledger_parts)
    if any(s is None for s in sources):
        raise FactsError("a source of the highest part number could not be read")
    return max((n for s in sources for n in s), default=0) + 1
