"""`trimtab review-round`: the I/O around `trimtab.reviewround` (ADR 0104).

Reads the round ledger, git (through the hardened `Git`), the recomputed triage and, for `comment`, whether
the repository is private (`gh api` GET only). Read-only: it never writes the ledger, posts or pushes; the
session posts the comment RVL-1 allows (SEC-2.3). Run it from inside the checkout. Standard library only
(ENG-3).

Output: JSON carrying `"v": 1` (`status`, `verdict`, `check-fixes`), or the comment's Markdown (`comment`, under
its `trimtab-review-round v1` marker). A field may be added within v1; one is renamed or removed only in v2, which
ADR 0104 says how to adopt.

Exit codes: 0 the read succeeded, whatever the verdict (read its `verdict`: `stop` is not an error here; for
`status`, 0 means the loop is enforced); 1 `status` found the loop not enforced; 2 a read failed, or the
arguments were refused, and nothing is decided (SEC-2.5).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from trimtab import config as project_config
from trimtab import guardstate, instance, review_triage, reviewround, roots
from trimtab.enforcement.tools import Git, ToolError
from trimtab.planrows import Change, FactsError
from trimtab.registry import rules_for
from trimtab.reviewround_ledger import Ledger, LedgerError

MAX_COMMITS = 500  # ENG-6.2: a change longer than this is refused, not judged in part
GH_TIMEOUT = 20
# Whether the recorders and the PR-create gate this command relies on are in this base. ADR 0104 PR B sets it.
RECORDERS_BUILT = False
# The hook registrations the loop's enforcement needs: (file, event, matcher).
NEEDED_HOOKS = (("guard-paths.sh", "PreToolUse", "Skill"), ("guard-paths.sh", "PostToolUse", "Skill"),
                ("guard-github.sh", "PreToolUse", "Bash"), ("bash-writes.sh", "PostToolUse", "Bash"))
LIFTS = ("HOOK_ALLOW_HARNESS", "HOOK_ALLOW_BASH_WRITES", "HOOK_ALLOW_PATHS", "HOOK_ALLOW_GITHUB")
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
# RVL-1 stops on a failed secret scan, and names no local scanner (an upstream gap, ADR 0104). Until PR B reads
# one, the scan is never shown to pass, so no head is `done`.
NO_SCAN = "no local secret scan result is read yet (RVL-1 names no scanner; ADR 0104 PR B)"


class ReadError(Exception):
    """A fact the decision needs could not be read."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Facts:
    """The facts for one branch, read from the checkout at `root` and the ledger under `config`."""

    def __init__(self, root: Path, repo: str, branch: str, base: str, config: Path, git: Git | None = None,
                 environ=os.environ):
        self.repo, self.branch, self.base, self.environ = repo, branch, base, environ
        self.git = git or Git()
        self.root = root
        # Every path below is read from the top of the work tree, wherever the command was run (a subdirectory
        # would otherwise read a test file at the merge-base as absent, and pass it).
        self.root = Path(self._git("rev-parse", "--show-toplevel").strip())
        self.ledger = Ledger(config, repo, branch, clock=_now)
        # ENG-6.2: one unit of work reads each fact once; none of these changes while the command runs.
        self._changes: dict[tuple[str, str], tuple[Change, ...]] = {}
        self._required: dict[tuple[str, str], tuple[frozenset, str]] = {}
        self._rules: tuple[list, str] | None = None

    def _git(self, *args: str) -> str:
        try:
            return self.git(self.root, *args)
        except ToolError as err:
            raise ReadError(str(err)) from err

    def sha(self, ref: str) -> str:
        return self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()

    def merge_base(self, head: str) -> str:
        return self._git("merge-base", "--end-of-options", self.sha(self.base), head).strip()

    def commits(self, base: str, head: str) -> tuple[str, ...]:
        out = self._git("rev-list", f"--max-count={MAX_COMMITS + 1}", "--end-of-options", f"{base}..{head}").split()
        if len(out) > MAX_COMMITS:
            raise ReadError(f"the change holds more than {MAX_COMMITS} commits")
        return tuple(reversed(out))

    def added(self, base: str, head: str) -> dict[str, frozenset[int]]:
        patch = self._git("diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                          "--src-prefix=a/", "--dst-prefix=b/", "--end-of-options", base, head)
        return reviewround.added_lines(patch)

    def changes(self, base: str, head: str) -> tuple[Change, ...]:
        if (base, head) not in self._changes:
            self._changes[(base, head)] = self._read_changes(base, head)
        return self._changes[(base, head)]

    def _read_changes(self, base: str, head: str) -> tuple[Change, ...]:
        def git(args: list[str]) -> str:
            return self._git(*args)
        try:
            diff = review_triage.collect_diff(base, head, git=git)
        except review_triage.TriageError as err:
            raise ReadError(str(err)) from err
        out: list[Change] = []
        for fc in diff.files:
            status = fc.status if fc.status in ("A", "D") else "M"
            out.append(Change(fc.path, status, fc.added, len(fc.removed), fc.path in diff.binary, fc.removed))
            if fc.old_path and fc.status == "R":
                out.append(Change(fc.old_path, "D"))
        return tuple(out)

    def lines_at(self, commit: str, path: str) -> frozenset[str]:
        """The file's non-blank lines at `commit`; none when the commit has no such file. Any other failed
        read raises, so a test line is never judged absent because git could not be asked."""
        if not self._git("ls-tree", "--full-tree", "--name-only", "--end-of-options", commit, "--", path).strip():
            return frozenset()
        text = self._git("show", "--end-of-options", f"{commit}:{path}")
        return frozenset(line for line in text.split("\n") if line.strip())

    def rules(self) -> tuple[list, str]:
        """The rule corpus and the project's rules directory, read once. The project's rule files are read from
        the work tree, not the round's head (ADR 0104: PR B reads them at the head)."""
        if self._rules is None:
            try:
                lock, problems = project_config.load(self.root)
                if problems:
                    raise ReadError(f"the project's .claude/trimtab.json: {problems[0]}")
                rules_dir = lock.rules_dir if lock else project_config.ProjectConfig.rules_dir
                base_root = roots.instance_root(None, self.environ) if self.environ.get(roots.ENV) else None
                self._rules = (rules_for.corpus(self.root, rules_dir, base_root), rules_dir)
            except (OSError, ValueError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
                raise ReadError(f"the harness rules: {err}") from err
        return self._rules

    def items(self, base: str, head: str) -> str:
        """The harness items triage takes for base..head, as the review-triage skill's step 3 derives them
        without a plan: every item of a path-scoped rule that reaches a path the change touches, old or new,
        deleted or renamed away included. Never read from the model, so the recomputed selection is the floor
        the recorded passes must cover."""
        paths = sorted({c.path for c in self.changes(base, head)})
        rules, _ = self.rules()
        try:
            reached = {r.source: r for matched in rules_for.governing(paths, rules, self.root).values()
                       for r in matched if not r.always}
        except (OSError, ValueError) as err:
            raise ReadError(f"the harness items for the change: {err}") from err
        ids = sorted({item.id for r in reached.values() for item in r.items if not item.withdrawn})
        return ",".join(ids) or "none"

    def required(self, base: str, head: str) -> tuple[frozenset, str]:
        """What triage selects for base..head, recomputed from facts alone, or why it failed: one
        `Requirement` per selected row, with the alternatives the row allows (`review_triage.resolve`)."""
        if (base, head) not in self._required:
            self._required[(base, head)] = self._recompute(base, head)
        return self._required[(base, head)]

    def _recompute(self, base: str, head: str) -> tuple[frozenset, str]:
        args = review_triage.parse_args(["--base", base, "--head", head, "--items", self.items(base, head)])
        try:
            config = review_triage.load_instance_config()
            report = review_triage.triage(args, review_triage.Edges(load_config=lambda: config))
        except (review_triage.TriageError, review_triage.TriageConfigError, OSError, ValueError) as err:
            return frozenset(), str(err)
        if report.get("fail_closed"):
            return frozenset(), f"fail_closed: {report.get('error') or 'no reason given'}"
        out: set[reviewround.Requirement] = set()
        for entry in report.get("selected", []):
            if not entry.get("skills"):
                return frozenset(), f"row {entry.get('row')} has no skill configured"
            rt = review_triage.effective_type(entry["row"], config)
            alternatives = rt.alternatives if rt.substitution == "yes" else ()
            out.add(reviewround.Requirement(tuple(rt.recommended) or tuple(entry["skills"]), tuple(alternatives)))
        return frozenset(out), ""


def _rounds(facts: Facts, base: str) -> tuple[reviewround.Round, ...]:
    try:
        ledger_rounds = facts.ledger.rounds()
    except LedgerError as err:
        raise ReadError(f"the ledger: {err}") from err
    out = []
    for n, events in enumerate(ledger_rounds, start=1):
        head = events[0]["head"]
        required, failed = facts.required(base, head)
        submitted: dict[str, tuple[reviewround.Finding, ...]] = {}
        for e in events:
            if e["type"] == "findings":
                submitted[e["skill"]] = tuple(reviewround.Finding(skill=e["skill"], **i) for i in e["items"])
        out.append(reviewround.Round(
            number=n, head=head, required=required, triage_failed=failed,
            recorded=frozenset(e["skill"] for e in events if e["type"] == "pass"),
            submitted=submitted, added=facts.added(base, head)))
    return tuple(out)


def _authorship(facts: Facts, base: str, head: str, rounds: tuple[reviewround.Round, ...]) -> reviewround.Authorship:
    try:
        events = facts.ledger.session_events()
    except LedgerError as err:
        raise ReadError(f"the ledger: {err}") from err
    return reviewround.bind(events, facts.commits(base, head), head, frozenset(r.head for r in rounds))


def _breaches(facts: Facts, base: str, rounds: tuple[reviewround.Round, ...], head: str,
              limits: tuple[tuple[str, ...], tuple[str, ...]]) -> tuple[str, ...]:
    """`check_fixes` over every fix so far: round 1's head to `head`."""
    if not rounds or rounds[0].head == head:
        return ()
    start = rounds[0].head
    change_files = frozenset(c.path for c in facts.changes(base, start))
    fixes = facts.changes(start, head)
    base_lines = {c.path: facts.lines_at(base, c.path) for c in fixes if reviewround.TEST_FILE.search(c.path)}
    markers, thresholds = limits
    return reviewround.check_fixes(fixes, change_files, base_lines, markers=markers, thresholds=thresholds,
                                   manifests=frozenset(review_triage.MANIFESTS), rules_dir=facts.rules()[1])


def _limits(environ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The fix limits' (markers, thresholds): the instance's `fix_limits` when it sets them, else E18's default
    markers and no threshold. No instance set means the defaults; an instance that is set but unreadable is a
    failed read (ENG-2)."""
    if not environ.get(roots.ENV):
        return instance.DEFAULT_FIX_MARKERS, ()
    try:
        found = instance.load(roots.instance_root(None, environ))
    except (instance.InstanceFileError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
        raise ReadError(f"the instance: {err}") from err
    if found.fix_limits is None:
        return instance.DEFAULT_FIX_MARKERS, ()
    return found.fix_limits.markers, found.fix_limits.thresholds


def _private(repo: str) -> bool:
    """Whether GitHub says the repository is private. Any failed read counts as not known to be private."""
    try:
        done = subprocess.run(["gh", "api", f"repos/{repo}", "--jq", ".private"], capture_output=True,
                              text=True, timeout=GH_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and done.stdout.strip() == "true"


def _settings(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # reported by the caller as a hook that is not registered
    return data if isinstance(data, dict) else None


def _registered(data: dict | None, file: str, event: str, matcher: str) -> bool:
    hooks = data.get("hooks") if data else None
    entries = hooks.get(event) if isinstance(hooks, dict) else None
    for entry in entries or []:
        if not isinstance(entry, dict) or entry.get("matcher") != matcher:
            continue
        for hook in entry.get("hooks") or []:
            if isinstance(hook, dict) and _hook_file(hook.get("command")) == file:
                return True
    return False


def _hook_file(command: object) -> str:
    """The file name of the script a hook command runs: its first word, as the shell would split it."""
    try:
        words = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return ""
    return words[0].rpartition("/")[2] if words else ""


def status(facts: Facts, config: Path, environ) -> dict:
    """RVL-1's self-report: whether this command, its ledger and the guards enforcing it are live."""
    problems: list[str] = []
    if not RECORDERS_BUILT:
        problems.append("the round recorders and the PR-create gate are not in this base (ADR 0104 PR B)")
    try:
        facts.ledger.rounds()
        facts.ledger.session_events()
    except LedgerError as err:
        problems.append(f"the ledger is unreadable: {err}")
    settings = config / "settings.json"
    data = _settings(settings)
    if data and data.get("disableAllHooks") is True:
        problems.append(f"{settings} disables all hooks")
    for file, event, matcher in NEEDED_HOOKS:
        if not _registered(data, file, event, matcher):
            problems.append(f"{file} is not registered for {event} {matcher} in {settings}")
    for name in LIFTS:
        if environ.get(name):
            problems.append(f"{name} is set, so a guard the loop relies on is lifted")
    return {"v": reviewround.VERSION, "command": "review-round", "enforced": not problems, "problems": problems}


def _finding(f: reviewround.Finding) -> dict:
    return {"skill": f.skill, "severity": f.severity, "path": f.path, "line": f.line, "category": f.category,
            "rule": f.rule, "key": f.key, "text": f.text, "fix": f.fix}


def main(argv: list[str], environ=os.environ) -> int:
    parser = argparse.ArgumentParser(prog="trimtab review-round", allow_abbrev=False,
                                     description="the review loop's rounds, fix limits and verdict (ADR 0104)")
    parser.add_argument("action", choices=("status", "verdict", "check-fixes", "comment"))
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--branch", help="the branch (default: the checkout's)")
    parser.add_argument("--head", default="HEAD", help="the head to judge (default: HEAD)")
    parser.add_argument("--base", default="origin/main", help="the ref the change is measured from")
    args = parser.parse_args(argv)
    if not REPO.fullmatch(args.repo) or args.repo.split("/")[1] in (".", ".."):
        print("review-round: --repo must be owner/name; nothing is decided", file=sys.stderr)
        return 2
    root, config = Path.cwd(), guardstate.config_dir()
    try:
        branch = args.branch or Git()(root, "symbolic-ref", "--short", "HEAD").strip()
        facts = Facts(root, args.repo, branch, args.base, config, environ=environ)
        if args.action == "status":
            report = status(facts, config, environ)
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0 if report["enforced"] else 1
        head = facts.sha(args.head)
        base = facts.merge_base(head)
        rounds = _rounds(facts, base)
        breaches = _breaches(facts, base, rounds, head, _limits(environ))
        if args.action == "check-fixes":
            print(json.dumps({"v": reviewround.VERSION, "head": head, "breaches": list(breaches)}, indent=2))
            return 0
        v = reviewround.decide(head, rounds, _authorship(facts, base, head, rounds), breaches, scan=NO_SCAN)
        if args.action == "comment":
            print(reviewround.render_comment(head, rounds, private=_private(args.repo), verdict=v), end="")
            return 0
    except (ReadError, ToolError, FactsError, LedgerError) as err:
        print(f"review-round: {err}; nothing is decided", file=sys.stderr)
        return 2
    print(json.dumps({"v": reviewround.VERSION, "verdict": v.kind, "round": v.round, "head": v.head, "reason": v.reason,
                      "missing": list(v.missing), "fix": [_finding(f) for f in v.to_fix],
                      "file": [_finding(f) for f in v.to_file]}, indent=2, sort_keys=True))
    return 0
