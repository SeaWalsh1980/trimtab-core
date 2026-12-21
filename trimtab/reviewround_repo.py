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
# `url.<base>.insteadOf` rewrites a remote's URL before git or gh uses it, so the literal URL is not where the
# push goes. Kept under the remote name REWRITE.
REWRITE_KEY = re.compile(r"^url\.(?P<base>.+)\.(?P<kind>insteadof|pushinsteadof)$", re.I)
REWRITE = "\0rewrites"
CONFIG_PATTERN = r"^(remote\..*\.(url|pushurl|gh-resolved)|url\..*\.(insteadof|pushinsteadof))$"


# gh prefers these remotes over origin, whatever their URL says (an ssh_config alias can hide github.com).
GH_PREFERRED = frozenset({"upstream", "github"})


_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")


def _host(url: str) -> str | None:
    """The URL's host, lowercased, without a trailing dot: a scheme URL's, or an scp-like `[user@]host:path`'s;
    "" for a local path. None when the URL names a host this guard cannot read as a plain hostname (brackets, an
    unparseable authority): such a URL may be GitHub's, and the caller fails closed."""
    url = url.strip()
    if "://" in url:
        authority = url.split("://", 1)[1].split("/", 1)[0]
        host = authority.rpartition("@")[2]
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    elif ":" in url and not url.startswith(("/", ".")):
        host = url.split(":", 1)[0].rpartition("@")[2]
    else:
        return ""  # a local path
    host = host.lower().rstrip(".")
    return host if _HOSTNAME.fullmatch(host) else None


def _on_github(url: str) -> bool:
    host = _host(url)
    return host is None or host == "github.com" or host.endswith(".github.com")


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
        elif (m := REWRITE_KEY.fullmatch(key)):
            out.setdefault(REWRITE, {}).setdefault(m["kind"].lower(), []).append(f"{m['base']}\n{value}")
    return out


def _rewritten(url: str, rules: list[tuple[str, str]]) -> str:
    """The URL as git uses it: the longest matching insteadOf prefix replaced by its base (an empty prefix
    matches every URL)."""
    best = max((r for r in rules if url.startswith(r[1])), key=lambda r: len(r[1]), default=None)
    return url if best is None else best[0] + url[len(best[1]):]


def choose(remotes: dict[str, dict[str, list[str]]]) -> str | None:
    """The repository, or None when the checkout has no GitHub remote at all. Raises RepoError when the
    answer would be a choice."""
    rules = [tuple(r.split("\n", 1)) for r in remotes.get(REWRITE, {}).get("insteadof", [])]
    # A pushInsteadOf takes precedence for a push over any insteadOf, so one that matches refuses outright.
    pushes = [r.split("\n", 1)[1] for r in remotes.get(REWRITE, {}).get("pushinsteadof", [])]
    named: dict[str, set[str]] = {}
    for remote, fields in remotes.items():
        if remote == REWRITE:
            continue
        urls = fields.get("url", []) + fields.get("pushurl", [])
        # A rewrite that keeps the GitHub repository (the common HTTPS-to-SSH one) changes only the transport.
        # One that changes it, or leaves no GitHub repository, means the URL is not where the push goes.
        if any(url.startswith(prefix) for url in urls for prefix in pushes):
            raise RepoError(f"a url.*.pushInsteadOf rewrites remote {remote!r}, so its URL is not where it pushes")
        for url in urls:
            used = _rewritten(url, rules)
            if used != url and (github_repo(used) or "").casefold() != (github_repo(url) or "\0").casefold():
                raise RepoError(f"a url.*.insteadOf rewrites remote {remote!r} to another repository, so its URL "
                                f"is not where it pushes (check `git config --show-origin --get-regexp "
                                f"'^url\\.'`)")
        if remote.casefold() in GH_PREFERRED:
            raise RepoError(f"a remote named {remote!r} is the one gh prefers over origin, so it may act elsewhere")
        unread = [u for u in urls if _on_github(u) and github_repo(u) is None]
        if unread:
            raise RepoError(f"remote {remote!r} points at github.com in a form this guard does not read")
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
