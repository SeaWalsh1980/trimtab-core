"""The review loop's round ledger (ADR 0104).

`<config dir>/guard-state/review-rounds/<sha256 of owner/name>/<sha256 of branch>/`, append-only, written only
by hooks, keyed by repository and branch (ADR 0088 l.91), never by session. Machine-local.

Three kinds of file, so no one file nears `guardstate.MAX_BYTES` (ENG-6.2):

- `session.jsonl`: `commit` (a commit a session's hook saw it make), `call` (a session ran `trimtab review-round`
  on a head), `resume` (a session took the loop over from the one it `follows`, when it held `rounds` rounds, ADR
  0115) and `unreviewed` (the operator's escape on a head, PR B).
- `round-NN.jsonl`, one per round: `triage` (the round's head) and `pass` (a review skill called on it, by full
  name, and the session that called it, which a line written before ADR 0115 leaves out).
- `round-NN.findings-<first 16 hex of sha256 of the skill>.jsonl`: one pass's one `findings` event on the round's
  head. It is created whole and exclusively (`guardstate.create`), so a second, different submission is refused
  even when two hooks race, and no round file is ever left part-written.

guard-paths refuses agent writes to `guard-state/` by physical path (ADR 0029); a Bash write is the residual
instance ADR 0055 accepts. Every unreadable, planted or malformed state raises `LedgerError`; nothing is
skipped (SEC-2.5). Session ids are stored as SHA-256 only (SEC-2.4). Standard library only: the hooks run
Python with `-I -S` (ENG-3).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from trimtab import guardstate
from trimtab.reviewround_shape import CATEGORY, MAX_ITEMS, MAX_ROUNDS, MAX_TEXT, ORIGINS, PRINTABLE, RULE, SEVERITIES

VERSION = 1
SUBDIR = "review-rounds"
SESSION_FILE = "session.jsonl"
ROUND_FILE = re.compile(r"round-(?P<n>[0-9]{2})\.jsonl")
FINDINGS_FILE = re.compile(r"round-(?P<n>[0-9]{2})\.findings-(?P<skill>[0-9a-f]{16})\.jsonl")
SHA = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
SKILL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,63})?")
PATH = re.compile(r"[A-Za-z0-9._/@+-]{1,512}")

SESSION_TYPES = {
    "commit": {"sha": str, "session": str},
    "call": {"session": str, "head": str},
    "resume": {"session": str, "head": str, "follows": str, "rounds": int},
    "unreviewed": {"session": str, "head": str},
}
ROUND_TYPES = {
    "triage": {"head": str},
    "pass": {"head": str, "skill": str},
}
OPTIONAL = {"pass": {"session": str}}  # fields an event may leave out
FINDINGS_TYPES = {
    "findings": {"head": str, "skill": str, "digest": str, "items": list},
}
ITEM_FIELDS = {"severity": str, "path": str, "line": int, "category": str, "rule": str, "key": str,
               "text": str, "fix": str}
# Fields an item may leave out: `origin`, absent from a finding whose pass did not state one (ADR 0112).
OPTIONAL_FIELDS = {"origin": str}


class LedgerError(Exception):
    """A ledger is planted, malformed, over a bound, or an event would break its shape."""


def utc_now() -> str:
    """The time a hook stamps on an event: now, in UTC, ISO 8601."""
    return datetime.now(timezone.utc).isoformat()


def session_hash(session_id: str) -> str:
    """How a session is named in the ledger: never the id itself (SEC-2.4)."""
    if not isinstance(session_id, str) or not session_id:
        raise LedgerError("a session id is needed")
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def skill_file(n: int, skill: str) -> str:
    """The file that holds `skill`'s findings in round `n`."""
    return f"round-{n:02d}.findings-{hashlib.sha256(skill.encode('utf-8')).hexdigest()[:16]}.jsonl"


def check_item(item: object) -> dict:
    """One finding as the ledger holds it; any field out of shape raises."""
    if not isinstance(item, dict) or set(item) - set(OPTIONAL_FIELDS) != set(ITEM_FIELDS):
        raise LedgerError("a finding has missing or extra fields")
    if not all(type(item[f]) is kind for f, kind in {**ITEM_FIELDS, **OPTIONAL_FIELDS}.items() if f in item):
        raise LedgerError("a finding field has the wrong type")
    if item["severity"] not in SEVERITIES or item.get("origin", ORIGINS[-1]) not in ORIGINS \
            or not PATH.fullmatch(item["path"]) \
            or any(seg in ("", ".", "..") for seg in item["path"].split("/")) \
            or not 1 <= item["line"] <= 9_999_999 or not CATEGORY.fullmatch(item["category"]) \
            or not RULE.fullmatch(item["rule"]) or not HEX64.fullmatch(item["key"]):
        raise LedgerError("a finding field holds a value it cannot")
    for f in ("text", "fix"):
        if not item[f] or len(item[f]) > MAX_TEXT or not PRINTABLE.fullmatch(item[f]):
            raise LedgerError(f"a finding's {f} is empty, too long or not printable ASCII")
    return item


def _check(ev: object, types: dict) -> dict:
    if not isinstance(ev, dict) or type(ev.get("v")) is not int or ev["v"] != VERSION or ev.get("type") not in types \
            or not isinstance(ev.get("time"), str):
        raise LedgerError("a ledger line has an unknown shape or version")
    fields = {**types[ev["type"]], **{f: k for f, k in OPTIONAL.get(ev["type"], {}).items() if f in ev}}
    if set(ev) != {"v", "type", "time", *fields} or not all(type(ev[f]) is k for f, k in fields.items()):
        raise LedgerError("a ledger line is missing a field its type needs, or holds one it cannot")
    if "head" in ev and not SHA.fullmatch(ev["head"]) or "sha" in ev and not SHA.fullmatch(ev["sha"]):
        raise LedgerError("a ledger line holds a commit that is not a full SHA")
    if "session" in ev and not HEX64.fullmatch(ev["session"]) or "digest" in ev and not HEX64.fullmatch(ev["digest"]):
        raise LedgerError("a ledger line holds a hash out of shape")
    if "follows" in ev and not HEX64.fullmatch(ev["follows"]) or not 0 <= ev.get("rounds", 0) <= MAX_ROUNDS:
        raise LedgerError("a takeover names no session it follows, or a number of rounds no loop has")
    if "skill" in ev and not SKILL.fullmatch(ev["skill"]):
        raise LedgerError("a ledger line names a skill out of shape")
    if "items" in ev:
        if len(ev["items"]) > MAX_ITEMS:
            raise LedgerError(f"a findings submission holds more than {MAX_ITEMS} findings")
        for item in ev["items"]:
            check_item(item)
    return ev


class Ledger:
    """One branch's ledger. `clock` returns an RFC 3339 time with offset (TST-4)."""

    def __init__(self, config: Path, repo: str, branch: str, *, clock: Callable[[], str]):
        if not repo or not branch:
            raise LedgerError("a repository and a branch are needed")
        self._config, self._clock = Path(config), clock
        self._parts = (SUBDIR, hashlib.sha256(repo.encode("utf-8")).hexdigest(),
                       hashlib.sha256(branch.encode("utf-8")).hexdigest())
        self.root = self._config.joinpath(guardstate.ROOT, *self._parts)

    def _dir(self, create: bool) -> Path | None:
        """The branch's directory, or None when a level of it is absent below levels that are all private
        directories. Any level that is there but is a link, not a directory or open to others raises: a
        tampered ledger never reads as no ledger."""
        if not create:
            level = self._config
            for part in (guardstate.ROOT, *self._parts):
                level = level / part
                try:
                    st = os.lstat(level)
                except FileNotFoundError:
                    return None
                except OSError as err:
                    raise LedgerError(f"the ledger cannot be read ({type(err).__name__})") from err
                if not stat.S_ISDIR(st.st_mode) or not guardstate.private(st):
                    raise LedgerError("a level of the ledger is not a private directory")
        try:
            return guardstate.directory(self._config, *self._parts, create=create)
        except (guardstate.GuardStateError, OSError) as err:
            raise LedgerError(str(err)) from err

    def _read(self, name: str, types: dict) -> list[dict]:
        try:
            text = guardstate.read(self.root / name)
        except guardstate.GuardStateError as err:
            raise LedgerError(str(err)) from err
        out = []
        for raw in (text or "").split("\n"):
            if not raw:
                continue
            try:
                ev = json.loads(raw)
            except ValueError as err:
                raise LedgerError("a ledger line is not JSON") from err
            out.append(_check(ev, types))
        return out

    def _round_numbers(self) -> tuple[list[int], list[str]]:
        """The round numbers, and every name in the directory."""
        if self._dir(create=False) is None:
            return [], []
        try:
            names = os.listdir(self.root)
        except OSError as err:
            raise LedgerError(f"the ledger cannot be listed ({type(err).__name__})") from err
        numbers, findings = [], []
        for name in names:
            m, f = ROUND_FILE.fullmatch(name), FINDINGS_FILE.fullmatch(name)
            if m:
                numbers.append(int(m["n"]))
            elif f:
                findings.append(int(f["n"]))
            elif name != SESSION_FILE and not name.startswith(guardstate.TEMP_PREFIX):
                raise LedgerError(f"the ledger holds a file it never writes: {name!r}")
        numbers.sort()
        if numbers != list(range(1, len(numbers) + 1)):
            raise LedgerError("the ledger's rounds are not numbered 1 to n without a gap")
        if any(n not in numbers for n in findings):
            raise LedgerError("the ledger holds findings for a round it does not hold")
        return numbers, names

    # ---- reads -----------------------------------------------------------------------------------------

    def session_events(self) -> list[dict]:
        if self._dir(create=False) is None:
            return []
        return self._read(SESSION_FILE, SESSION_TYPES)

    def rounds(self) -> list[list[dict]]:
        """Each round's events, in round order. Every round opens with its one `triage` event, and every other
        event in it names that round's head."""
        out = []
        numbers, names = self._round_numbers()
        for n in numbers:
            events = self._read(f"round-{n:02d}.jsonl", ROUND_TYPES)
            if not events or events[0]["type"] != "triage" or sum(e["type"] == "triage" for e in events) != 1:
                raise LedgerError(f"round {n} does not open with exactly one triage")
            for name in sorted(x for x in names if (m := FINDINGS_FILE.fullmatch(x)) and int(m["n"]) == n):
                found = self._read(name, FINDINGS_TYPES)
                if len(found) != 1 or skill_file(n, found[0]["skill"]) != name:
                    raise LedgerError(f"round {n} holds a findings file that is not one pass's one submission")
                events.append(found[0])
            if any(e["head"] != events[0]["head"] for e in events):
                raise LedgerError(f"round {n} holds an event on another head")
            out.append(events)
        return out

    # ---- appends (hooks only) --------------------------------------------------------------------------

    def _line(self, types: dict, event: dict) -> str:
        return json.dumps(_check({"v": VERSION, "time": self._clock(), **event}, types), sort_keys=True) + "\n"

    def _create(self, name: str, line: str) -> bool:
        """Create `name` holding `line` whole, or report that it is already there."""
        self._dir(create=True)
        try:
            return guardstate.create(self.root / name, line)
        except guardstate.GuardStateError as err:
            raise LedgerError(str(err)) from err

    def _append(self, name: str, types: dict, event: dict, *, once: tuple[str, ...] = (), create: bool = False) -> None:
        """Add one event; with `once`, skip it when an earlier event agrees on every named field (REL-1), looking back
        no further than the last takeover for a `call`: one by an earlier owner after it must show (ADR 0115). Two
        racing hooks may both add one: a duplicate `pass`, `commit` or `call` line changes no reading."""
        line = self._line(types, event)
        self._dir(create=True)
        path = self.root / name
        existing = self._read(name, types)
        if event["type"] == "call":
            existing = existing[max((k for k, e in enumerate(existing) if e["type"] == "resume"), default=0):]
        if once and any(all(e.get(k) == event.get(k) for k in ("type", *once)) for e in existing):
            return
        if create and not (path.is_symlink() or path.exists()) and self._create(name, line):
            return
        try:
            guardstate.append(path, line)
        except guardstate.GuardStateError as err:
            raise LedgerError(str(err)) from err

    def _session(self, event: dict, once: tuple[str, ...]) -> None:
        self._append(SESSION_FILE, SESSION_TYPES, event, once=once, create=True)

    def commit(self, sha: str, session_id: str) -> None:
        self._session({"type": "commit", "sha": sha, "session": session_hash(session_id)}, ("sha", "session"))

    def call(self, session_id: str, head: str) -> None:
        self._session({"type": "call", "session": session_hash(session_id), "head": head}, ("session", "head"))

    def resume(self, session_id: str, head: str, follows: str, rounds: int) -> None:
        """This session takes the loop over from the one named by the hash `follows`. Its caller has checked that it
        may (`adapters.review_takeover`, ADR 0115)."""
        self._session({"type": "resume", "session": session_hash(session_id), "head": head, "follows": follows,
                       "rounds": rounds}, ())

    def unreviewed(self, session_id: str, head: str) -> None:
        self._session({"type": "unreviewed", "session": session_hash(session_id), "head": head},
                      ("session", "head"))

    def triage(self, head: str) -> int:
        """Open a round on `head`, or return the open one when it is already on `head`. An eleventh round
        raises: RVL-1 allows at most ten."""
        rounds = self.rounds()
        if rounds and rounds[-1][0]["head"] == head:
            return len(rounds)
        if len(rounds) >= MAX_ROUNDS:
            raise LedgerError(f"an eleventh round: the loop allows at most {MAX_ROUNDS}")
        n = len(rounds) + 1
        if not self._create(f"round-{n:02d}.jsonl", self._line(ROUND_TYPES, {"type": "triage", "head": head})):
            if self.rounds()[n - 1][0]["head"] != head:  # another hook opened it first, on another head
                raise LedgerError(f"round {n} was opened on another head")
        return n

    def _current(self, head: str) -> int:
        rounds = self.rounds()
        if not rounds or rounds[-1][0]["head"] != head:
            raise LedgerError("no round is open on this head: run /review-triage first")
        return len(rounds)

    def review_pass(self, head: str, skill: str, session_id: object = None) -> None:
        by = {"session": session_hash(session_id)} if session_id else {}
        self._append(f"round-{self._current(head):02d}.jsonl", ROUND_TYPES,
                     {"type": "pass", "head": head, "skill": skill, **by}, once=("head", "skill", "session"))

    def findings(self, head: str, skill: str, digest: str, items: list[dict]) -> None:
        """One pass's findings on the open round's head. A second submission for the same pass and head
        raises unless it is the same file: the first is what the pass found."""
        if not isinstance(skill, str) or not SKILL.fullmatch(skill):
            raise LedgerError("a ledger line names a skill out of shape")
        name = skill_file(self._current(head), skill)
        line = self._line(FINDINGS_TYPES, {"type": "findings", "head": head, "skill": skill, "digest": digest,
                                           "items": items})
        if not self._create(name, line):
            prior = self._read(name, FINDINGS_TYPES)
            if len(prior) != 1 or prior[0]["digest"] != digest:
                raise LedgerError(f"{skill} already submitted other findings on this head")
