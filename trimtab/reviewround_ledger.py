"""The review loop's round ledger (ADR 0104).

`<config dir>/guard-state/review-rounds/<sha256 of owner/name>/<sha256 of branch>/`, append-only, written only
by hooks, keyed by repository and branch (ADR 0088 l.91), never by session. Machine-local.

Two kinds of file, so no one file nears `guardstate.MAX_BYTES` (ENG-6.2):

- `session.jsonl`: `commit` (a commit a session's hook saw it make), `call` (a session ran `trimtab review-round`
  on a head) and `unreviewed` (the operator's escape on a head, PR B).
- `round-NN.jsonl`, one per round: `triage` (the round's head), `pass` (a review skill called on it, by full
  name) and `findings` (one pass's findings on it).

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
from collections.abc import Callable
from pathlib import Path

from trimtab import guardstate

VERSION = 1
SUBDIR = "review-rounds"
MAX_ROUNDS = 10
SESSION_FILE = "session.jsonl"
ROUND_FILE = re.compile(r"round-(?P<n>[0-9]{2})\.jsonl")
SHA = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
SKILL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,63})?")
SEVERITIES = ("critical", "high", "medium", "low")
CATEGORY = re.compile(r"[a-z0-9-]{1,64}")
RULE = re.compile(r"-|[A-Z]{2,6}-[0-9]+(?:\.[0-9]+)?")
PATH = re.compile(r"[A-Za-z0-9._/@+-]{1,512}")
MAX_ITEMS = 200  # rows in one findings submission, as `reviewfindings.MAX_ROWS`
MAX_TEXT = 500  # characters in a finding's text or its recommended fix
PRINTABLE = re.compile(r"[\x20-\x7e]*")

SESSION_TYPES = {
    "commit": {"sha": str, "session": str},
    "call": {"session": str, "head": str},
    "unreviewed": {"session": str, "head": str},
}
ROUND_TYPES = {
    "triage": {"head": str},
    "pass": {"head": str, "skill": str},
    "findings": {"head": str, "skill": str, "digest": str, "items": list},
}
ITEM_FIELDS = {"severity": str, "path": str, "line": int, "category": str, "rule": str, "key": str,
               "text": str, "fix": str}


class LedgerError(Exception):
    """A ledger is planted, malformed, over a bound, or an event would break its shape."""


def session_hash(session_id: str) -> str:
    """How a session is named in the ledger: never the id itself (SEC-2.4)."""
    if not isinstance(session_id, str) or not session_id:
        raise LedgerError("a session id is needed")
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def check_item(item: object) -> dict:
    """One finding as the ledger holds it; any field out of shape raises."""
    if not isinstance(item, dict) or set(item) != set(ITEM_FIELDS):
        raise LedgerError("a finding has missing or extra fields")
    if not all(type(item[f]) is kind for f, kind in ITEM_FIELDS.items()):
        raise LedgerError("a finding field has the wrong type")
    if item["severity"] not in SEVERITIES or not PATH.fullmatch(item["path"]) \
            or any(seg in ("", ".", "..") for seg in item["path"].split("/")) \
            or not 1 <= item["line"] <= 9_999_999 or not CATEGORY.fullmatch(item["category"]) \
            or not RULE.fullmatch(item["rule"]) or not HEX64.fullmatch(item["key"]):
        raise LedgerError("a finding field holds a value it cannot")
    for f in ("text", "fix"):
        if not item[f] or len(item[f]) > MAX_TEXT or not PRINTABLE.fullmatch(item[f]):
            raise LedgerError(f"a finding's {f} is empty, too long or not printable ASCII")
    return item


def _check(ev: object, types: dict) -> dict:
    if not isinstance(ev, dict) or ev.get("v") != VERSION or ev.get("type") not in types \
            or not isinstance(ev.get("time"), str):
        raise LedgerError("a ledger line has an unknown shape or version")
    fields = types[ev["type"]]
    if set(ev) != {"v", "type", "time", *fields} or not all(type(ev[f]) is k for f, k in fields.items()):
        raise LedgerError("a ledger line is missing a field its type needs, or holds one it cannot")
    if "head" in ev and not SHA.fullmatch(ev["head"]) or "sha" in ev and not SHA.fullmatch(ev["sha"]):
        raise LedgerError("a ledger line holds a commit that is not a full SHA")
    if "session" in ev and not HEX64.fullmatch(ev["session"]) or "digest" in ev and not HEX64.fullmatch(ev["digest"]):
        raise LedgerError("a ledger line holds a hash out of shape")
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
        """The branch's directory, or None when nothing is there at all. A bad level raises."""
        try:
            return guardstate.directory(self._config, *self._parts, create=create)
        except guardstate.GuardStateError as err:
            if not create:
                try:
                    os.lstat(self.root)
                except FileNotFoundError:
                    return None  # absent is not unreadable; a level that is there but bad still raises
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

    def _round_numbers(self) -> list[int]:
        if self._dir(create=False) is None:
            return []
        try:
            names = os.listdir(self.root)
        except OSError as err:
            raise LedgerError(f"the ledger cannot be listed ({type(err).__name__})") from err
        numbers = []
        for name in names:
            m = ROUND_FILE.fullmatch(name)
            if m:
                numbers.append(int(m["n"]))
            elif name != SESSION_FILE and not name.startswith(guardstate.TEMP_PREFIX):
                raise LedgerError(f"the ledger holds a file it never writes: {name!r}")
        numbers.sort()
        if numbers != list(range(1, len(numbers) + 1)):
            raise LedgerError("the ledger's rounds are not numbered 1 to n without a gap")
        return numbers

    # ---- reads -----------------------------------------------------------------------------------------

    def session_events(self) -> list[dict]:
        if self._dir(create=False) is None:
            return []
        return self._read(SESSION_FILE, SESSION_TYPES)

    def rounds(self) -> list[list[dict]]:
        """Each round's events, in round order. Every round opens with its one `triage` event, and every other
        event in it names that round's head."""
        out = []
        for n in self._round_numbers():
            events = self._read(f"round-{n:02d}.jsonl", ROUND_TYPES)
            if not events or events[0]["type"] != "triage" or sum(e["type"] == "triage" for e in events) != 1:
                raise LedgerError(f"round {n} does not open with exactly one triage")
            if any(e["head"] != events[0]["head"] for e in events):
                raise LedgerError(f"round {n} holds an event on another head")
            out.append(events)
        return out

    # ---- appends (hooks only) --------------------------------------------------------------------------

    def _append(self, name: str, types: dict, event: dict, *, once: tuple[str, ...] = (), create: bool = False) -> None:
        """Add one event; with `once`, skip it when an earlier event agrees on every named field (REL-1)."""
        line_event = _check({"v": VERSION, "time": self._clock(), **event}, types)
        self._dir(create=True)
        path = self.root / name
        existing = self._read(name, types)
        if once and any(all(e.get(k) == event.get(k) for k in ("type", *once)) for e in existing):
            return
        line = json.dumps(line_event, sort_keys=True) + "\n"
        try:
            exists = path.is_symlink() or path.exists()
            guardstate.append(path, line, create=create and not exists)
        except guardstate.GuardStateError as err:
            raise LedgerError(str(err)) from err

    def _session(self, event: dict, once: tuple[str, ...]) -> None:
        self._append(SESSION_FILE, SESSION_TYPES, event, once=once, create=True)

    def commit(self, sha: str, session_id: str) -> None:
        self._session({"type": "commit", "sha": sha, "session": session_hash(session_id)}, ("sha", "session"))

    def call(self, session_id: str, head: str) -> None:
        self._session({"type": "call", "session": session_hash(session_id), "head": head}, ("session", "head"))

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
        self._append(f"round-{n:02d}.jsonl", ROUND_TYPES, {"type": "triage", "head": head}, create=True)
        return n

    def _current(self, head: str) -> str:
        rounds = self.rounds()
        if not rounds or rounds[-1][0]["head"] != head:
            raise LedgerError("no round is open on this head: run /review-triage first")
        return f"round-{len(rounds):02d}.jsonl"

    def review_pass(self, head: str, skill: str) -> None:
        self._append(self._current(head), ROUND_TYPES, {"type": "pass", "head": head, "skill": skill},
                     once=("head", "skill"))

    def findings(self, head: str, skill: str, digest: str, items: list[dict]) -> None:
        """One pass's findings on the open round's head. A second submission for the same pass and head
        raises unless it is the same file: the first is what the pass found."""
        name = self._current(head)
        prior = [e for e in self._read(name, ROUND_TYPES) if e["type"] == "findings" and e["skill"] == skill]
        if prior and prior[0]["digest"] != digest:
            raise LedgerError(f"{skill} already submitted other findings on this head")
        self._append(name, ROUND_TYPES, {"type": "findings", "head": head, "skill": skill, "digest": digest,
                                         "items": items}, once=("head", "skill", "digest"))
