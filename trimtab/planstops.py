"""One PR's `plan:blocked` stop: its label events, the labels it carries now, and whether the admin cleared it.

`planlabels` and `planinflight` judge a whole plan with these. They stand apart because the hook that lets a resumed run
take over its review loop (ADR 0115) reads one PR again, and a hook runs Python with `-I -S`: standard library only
(ENG-3), which `planlabels` is not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from trimtab.capture.ghapi import GhApi, Run, SourceError

BLOCKED_LABEL = "plan:blocked"
EVENTS_LIMIT = 1000  # issue events one PR is read for; past it, an error rather than a partial list
BLOCKED_LIMIT = 500  # PRs carrying the label at once; past it, an error
LABEL_EVENTS = ("labeled", "unlabeled")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")  # what GitHub writes, so text order is time order


class LabelCheckError(Exception):
    """git or gh cannot answer, or answers in a shape this does not expect, so nothing is vouched for."""


@dataclass(frozen=True)
class Event:
    id: int
    at: str
    action: str  # "labeled" or "unlabeled"
    label: str
    actor: str | None  # None: the account is deleted


def stop_problems(repository: str, pr: int, admin: str, run: Run | None = None) -> tuple[str, ...]:
    """Why PR `pr`'s own `plan:blocked` stop stands now, from its events and labels; () when it has none or the admin
    cleared it. Two small reads: for a caller that has the whole answer already and asks whether it still holds."""
    if not admin:
        raise LabelCheckError("no admin login to compare the removal with")
    api = GhApi(run)
    events = [e for e in label_events(api, repository, pr) if e.label.casefold() == BLOCKED_LABEL]
    return blocked_problems(pr, events, labels_now(api, repository, pr), admin)


def blocked_now(repository: str, run: Run | None = None) -> frozenset[int]:
    """Every PR of the repository, open or closed, that carries `plan:blocked` now: one read."""
    what = "gh api labelled issues"
    try:
        rows = GhApi(run).all_pages(f"repos/{repository}/issues", {"labels": BLOCKED_LABEL, "state": "all"},
                                    BLOCKED_LIMIT, what)
    except SourceError as err:
        raise LabelCheckError(str(err)) from err
    numbers = [row.get("number") if isinstance(row, dict) else None for row in rows]
    if not all(type(n) is int and n > 0 for n in numbers):
        raise LabelCheckError(f"{what} returned unexpected JSON")
    return frozenset(numbers)


def blocked_problems(number: int, events: list[Event], present: frozenset[str], admin: str) -> tuple[str, ...]:
    """Why an open PR's `plan:blocked` stop still stands, from its events since the plan merged and the labels it
    carries now; () when it has no stop, or the admin cleared the newest one and the label is gone. A label with no
    event to explain it, or a removal with no stop before it, is a PR whose history cannot be read in full."""
    stop = last_labeled(events)
    if stop is None:
        if events:
            return (f"PR #{number} has {BLOCKED_LABEL} removals but no labeled event since the plan merged; its "
                    "stop cannot be read",)
        if BLOCKED_LABEL in present:
            return (f"{BLOCKED_LABEL} is on PR #{number}, but it has no labeled event since the plan merged: the "
                    "events and the label disagree",)
        return ()
    return removal_problems(number, events[stop], events[stop + 1:], present, admin)[0]


def removal_problems(number: int, stop: Event, after: list[Event], present: frozenset[str], admin: str
                     ) -> tuple[tuple[str, ...], str]:
    """Why the stop `stop` on PR `number` was not validly cleared, and the login that removed the label (""
    when none did). `after` holds only `unlabeled` events: the stop is the newest `labeled` one."""
    problems = []
    if BLOCKED_LABEL in present:
        problems.append(f"{BLOCKED_LABEL} is still on PR #{number}")
    if not after:
        problems.append(f"no removal of {BLOCKED_LABEL} follows its stop on PR #{number} at {stop.at}")
        return tuple(problems), ""
    if len(after) > 1:
        problems.append(f"{len(after)} events follow the stop of PR #{number}; a label is removed once")
        return tuple(problems), ""
    removal = after[0]
    if removal.actor is None:
        problems.append(f"{BLOCKED_LABEL} was removed from PR #{number} by a deleted account, not the admin")
    elif removal.actor.casefold() != admin.casefold():
        problems.append(f"{BLOCKED_LABEL} was removed from PR #{number} by {removal.actor}, not the admin")
    return tuple(problems), removal.actor or ""


def last_labeled(events: list[Event]) -> int | None:
    """The index of the newest `labeled` event, or None when there is none."""
    return next((i for i in range(len(events) - 1, -1, -1) if events[i].action == "labeled"), None)


def labels_now(api: GhApi, repository: str, number: int) -> frozenset[str]:
    """The labels the PR carries now (casefolded). The number must be a PR, and the server's own."""
    row = read_json(api, f"repos/{repository}/issues/{number}", "gh api issue")
    labels = row.get("labels") if isinstance(row, dict) else None
    if not (isinstance(row, dict) and row.get("number") == number and isinstance(row.get("pull_request"), dict)
            and isinstance(labels, list) and all(isinstance(x, dict) and isinstance(x.get("name"), str)
                                                 for x in labels)):
        raise LabelCheckError(f"gh api issue returned unexpected JSON, or #{number} is not a PR")
    return frozenset(x["name"].casefold() for x in labels)


def label_events(api: GhApi, repository: str, number: int) -> list[Event]:
    """The PR's label events, oldest first, from every page of its issue events. Event ids must rise and times
    must not fall across the whole list: a list that is not in order is not read."""
    what = "gh api issue events"
    try:
        rows = api.all_pages(f"repos/{repository}/issues/{number}/events", {}, EVENTS_LIMIT, what)
    except SourceError as err:
        raise LabelCheckError(str(err)) from err
    found: list[Event] = []
    last_id, last_at = 0, ""
    for row in rows:
        ident, at, kind = header(row, what)
        if ident <= last_id or at < last_at:
            raise LabelCheckError(f"{what} are not in the order this reads them in (event {ident})")
        last_id, last_at = ident, at
        if kind in LABEL_EVENTS:
            found.append(label_event(row, ident, at, kind, what))
    return found


def header(row, what: str) -> tuple[int, str, str]:
    """A row's (id, time, kind), which every event of either list must carry, in the shapes this reads them in."""
    ident = row.get("id") if isinstance(row, dict) else None
    at = row.get("created_at") if isinstance(row, dict) else None
    kind = row.get("event") if isinstance(row, dict) else None
    if not (type(ident) is int and ident > 0 and isinstance(kind, str)
            and isinstance(at, str) and TIME.fullmatch(at)):
        raise LabelCheckError(f"{what} returned unexpected JSON")
    return ident, at, kind


def label_event(row: dict, ident: int, at: str, kind: str, what: str) -> Event:
    """A `labeled` or `unlabeled` row as an event. The label's name and the actor key must be there; an actor of
    null is a deleted account, and a missing key is an unexpected shape."""
    label, actor = row.get("label"), row.get("actor", ...)
    name = label.get("name") if isinstance(label, dict) else None
    login = actor.get("login") if isinstance(actor, dict) else None
    if not isinstance(name, str) or not name or not (actor is None or isinstance(login, str) and login):
        raise LabelCheckError(f"{what} returned unexpected JSON")
    return Event(ident, at, kind, name, login)


def read_json(api: GhApi, path: str, what: str, query: dict | None = None):
    try:
        return api.json("GET", path, what, query=query)
    except SourceError as err:
        raise LabelCheckError(str(err)) from err
