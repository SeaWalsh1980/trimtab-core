"""The GitHub repository a checkout belongs to, as the review loop names it (ADR 0105 decision 6).

The single GitHub remote named `origin`. Remotes and gh's `gh-resolved` choice are config the agent can edit, so
they may only refuse: more than one GitHub remote, or a gh default naming another repository, is refused rather
than chosen between. Pure parsing here; the callers read the config (stdlib only, so a hook can import it with
`python3 -I -S`).
"""

from __future__ import annotations

import re

# owner/name as GitHub allows them; `.git` is dropped before matching.
_PART = r"[A-Za-z0-9_.-]+"
_URL = re.compile(
    rf"^(?:https://(?:[^@/]+@)?github\.com/|ssh://git@github\.com(?::22)?/|git@github\.com:)"
    rf"(?P<owner>{_PART})/(?P<name>{_PART}?)(?:\.git)?/?$", re.I)
# `git config -z --get-regexp` lines: key, newline, value.
REMOTE_KEY = re.compile(r"^remote\.(?P<remote>.+)\.(?P<field>url|pushurl|gh-resolved)$", re.I)
CONFIG_PATTERN = r"^remote\..*\.(url|pushurl|gh-resolved)$"


class RepoError(Exception):
    """The checkout's GitHub repository cannot be named without choosing between what the agent could set."""


def github_repo(url: str) -> str | None:
    """`owner/name` for a GitHub URL, else None."""
    m = _URL.fullmatch(url.strip())
    if not m or not m["name"] or {".", ".."} & {m["owner"], m["name"]}:
        return None
    return f"{m['owner']}/{m['name']}"


def parse_config(raw: str) -> dict[str, dict[str, list[str]]]:
    """remote -> field -> values, from `git config -z --get-regexp CONFIG_PATTERN`."""
    out: dict[str, dict[str, list[str]]] = {}
    for entry in filter(None, raw.split("\0")):
        key, _, value = entry.partition("\n")
        m = REMOTE_KEY.fullmatch(key)
        if m:
            out.setdefault(m["remote"], {}).setdefault(m["field"].lower(), []).append(value)
    return out


def choose(remotes: dict[str, dict[str, list[str]]]) -> str | None:
    """The repository, or None when the checkout has no GitHub remote at all. Raises RepoError when the
    answer would be a choice."""
    named: dict[str, set[str]] = {}
    for remote, fields in remotes.items():
        urls = fields.get("url", []) + fields.get("pushurl", [])
        found = {github_repo(u) for u in urls}
        repos = {r for r in found if r}
        if repos:
            if None in found or len({r.casefold() for r in repos}) > 1:
                raise RepoError(f"remote {remote!r} names more than one repository")
            named[remote] = repos
    if not named:
        return None
    if set(named) != {"origin"}:
        raise RepoError("the checkout's one GitHub remote must be named origin, and it must be the only one")
    repo = next(iter(named["origin"]))
    for remote, fields in remotes.items():
        for value in fields.get("gh-resolved", []):
            if value.strip() == "base" and remote != "origin":
                raise RepoError(f"gh's default repository is remote {remote!r}, not origin")
            other = github_repo(f"https://github.com/{value.strip()}") if "/" in value else None
            if other and other.casefold() != repo.casefold():
                raise RepoError("gh's default repository names another repository than origin")
    return repo
