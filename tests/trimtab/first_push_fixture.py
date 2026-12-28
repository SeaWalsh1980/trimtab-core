"""A part's first push as guard-github judges it: a real checkout, the real facts reader, and gh, a true external
system, faked (TST-2). `test_first_push.py` tests it and `bench_first_push.py` times it with a delay per call."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from gh_fake import path_of, query_of
from test_enforcement_tools import commit, git
from trimtab import instance, planfacts, planguard
from trimtab.adapters import guard_github
from trimtab.capture.ghapi import GhApi
from trimtab.enforcement import tools
from trimtab.roots import instance_root

REPO = "owner/proj"
BRANCH = "plan/0008-slug/item-02-part1"
PULLS = f"repos/{REPO}/pulls"


class Server:
    """GitHub's answers for a branch that is not there yet, in a repository of `prs` pull requests, oldest first.

    `answer(page, rows)` may replace a page's rows, or raise; `small` and `page` are each call's delay."""

    def __init__(self, main: str, prs: int, refs: dict[int, str] | None = None, answer=None, small=0.0, page=0.0):
        self.refs = [(refs or {}).get(n, f"feature/{n}") for n in range(prs)]
        self.main, self.answer, self.small, self.page = main, answer, small, page
        self._lock = threading.Lock()
        self.paths: list[str] = []
        self.listed: list[dict] = []

    def __call__(self, argv, stdin):
        path, query = path_of(argv), query_of(argv)
        listing = path == PULLS and query.get("state") == "all"
        with self._lock:
            self.listed.append(query) if listing else self.paths.append(path)
        time.sleep(self.page if listing else self.small)
        if listing:
            number, size = int(query["page"]), int(query["per_page"])
            body = [{"head": {"ref": r}} for r in self.refs[(number - 1) * size:number * size]]
            body = self.answer(number, body) if self.answer else body
        else:
            body = {PULLS: [], f"repos/{REPO}": {"default_branch": "main"},
                    f"repos/{REPO}/branches/main": {"commit": {"sha": self.main}}}.get(path)
        if body is None:
            return subprocess.CompletedProcess(argv, 1, "", "gh: Not Found (HTTP 404)")
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")


def checkout(tmp: Path) -> tuple[Path, str]:
    """A checkout on the part's branch, one commit past `origin/main`, and that main's commit."""
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    base = commit(repo, "a.txt", "a\n")
    git(repo, "remote", "add", "origin", f"https://github.com/{REPO}.git")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    git(repo, "checkout", "-q", "-b", BRANCH)
    commit(repo, "a.txt", "b\n")
    return repo, base


def first_push(repo: Path, server: Server) -> tuple[int, str]:
    """guard-github's whole decision on the push that creates the part's branch."""
    clean = tools.Git(environ={"HOME": str(repo.parent)})
    facts = planfacts.GitHubFacts(REPO, GhApi(server), clean, repo, instance.load(instance_root()))
    support = planguard.PlanSupport(repo, environ={"TRIMTAB_PLAN_RUN": "1", "HOME": str(repo.parent)},
                                    facts=facts, git=clean)
    return guard_github.decide({"tool_name": "Bash", "cwd": str(repo),
                                "tool_input": {"command": f"git push -u origin {BRANCH}"}}, support)
