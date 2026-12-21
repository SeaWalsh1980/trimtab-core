"""`trimtab review-round`: the I/O around `trimtab.reviewround` (ADR 0104).

Reads the round ledger, git (through the hardened `Git`), the recomputed triage and, for `comment`, whether
the repository is private (`gh api` GET only). Read-only: it never writes the ledger, posts or pushes; the
session posts the comment RVL-1 allows (SEC-2.3). Run it from inside the checkout. Standard library only
(ENG-3).

Output: JSON carrying `"v": 1` (`status`, `verdict`, `check-fixes`), or the comment's Markdown (`comment`, under
its `trimtab-review-round v1` marker). A field may be added within v1; one is renamed or removed only in v2, which
ADR 0104 says how to adopt.

Exit codes: 0 the read succeeded, whatever the verdict (read its `verdict`: `stop` is not an error here; for
`status`, 0 means the loop is enforced); 1 `status` found the loop not enforced, or `check-fixes` found a
breach; 2 a read failed, or the
arguments were refused, and nothing is decided (SEC-2.5).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from trimtab import config as project_config
from trimtab import guardstate, instance, review_triage, reviewround, reviewround_repo, roots
from trimtab import review_triage_config as triage_config
from trimtab.enforcement.tools import Git, Objects, ToolError, trusted
from trimtab.planrows import Change, FactsError
from trimtab.registry import rules_for
from trimtab.reviewround_ledger import Ledger, LedgerError

MAX_COMMITS = 500  # ENG-6.2: a change longer than this is refused, not judged in part
GH_TIMEOUT = 20
# Whether the recorders and the PR-create gate this command relies on are in this base. ADR 0104 PR B sets it.
RECORDERS_BUILT = False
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
        self.root = root  # only to ask git for the top of the work tree, next
        # Every path below is read from the top of the work tree, wherever the command was run (a subdirectory
        # would otherwise read a test file at the merge-base as absent, and pass it).
        self.root = Path(self._git("rev-parse", "--show-toplevel").strip())
        self.ledger = Ledger(config, repo, branch, clock=_now)
        # ENG-6.2: one unit of work reads each fact once; none of these changes while the command runs.
        self._diffs: dict[tuple[str, str], review_triage.DiffInfo] = {}
        self._changes: dict[tuple[str, str], tuple[Change, ...]] = {}
        self._triage_config: tuple[object, str] | None = None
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
        patch = self._git(*review_triage.GIT_DIFF_CONFIG, "diff", "-U0", "--no-color", "--no-ext-diff",
                          "--no-textconv", "--no-renames",
                          "--src-prefix=a/", "--dst-prefix=b/", "--end-of-options", base, head)
        return reviewround.added_lines(patch)

    def changes(self, base: str, head: str) -> tuple[Change, ...]:
        if (base, head) not in self._changes:
            self._changes[(base, head)] = self._read_changes(base, head)
        return self._changes[(base, head)]

    def diff(self, base: str, head: str) -> review_triage.DiffInfo:
        """base..head as triage reads it, read once: triage's recompute and the fix limits share it."""
        if (base, head) not in self._diffs:
            def git(args: list[str]) -> str:
                return self._git(*args)
            try:
                self._diffs[(base, head)] = review_triage.collect_diff(base, head, git=git)
            except review_triage.TriageError as err:
                raise ReadError(str(err)) from err
        return self._diffs[(base, head)]

    def _read_changes(self, base: str, head: str) -> tuple[Change, ...]:
        diff = self.diff(base, head)
        out: list[Change] = []
        for fc in diff.files:
            status = fc.status if fc.status in ("A", "D") else "M"
            out.append(Change(fc.path, status, fc.added, len(fc.removed), fc.path in diff.binary, fc.removed))
            if fc.old_path and fc.status == "R":
                out.append(Change(fc.old_path, "D"))
        return tuple(out)

    def lines_at(self, commit: str, paths: list[str]) -> dict[str, frozenset[str]]:
        """Each file's non-blank lines at `commit`: one `ls-tree` for the blob ids, then each blob by id through
        one `cat-file --batch` that re-hashes it (ENG-6.2). Blobs are read raw, so no attribute, textconv or grep
        setting can hide a file's lines. None for a file the commit does not have; any other failed read
        raises, so a test line is never judged absent because git could not be asked."""
        if not paths:
            return {}
        out: dict[str, set[str]] = {p: set() for p in paths}
        tree = self._tree(commit, paths)
        bodies = self._blobs({n: sha for n, (_, kind, sha) in tree.items() if n in out and kind == "blob"})
        for name, body in bodies.items():
            # Split on "\n" only, as the diff parser does: `splitlines` would also break at \r, \v or U+2028,
            # so a base line could never equal the removed line it is compared with.
            text = body.decode("utf-8", errors="replace")
            out[name] = {line for line in text.split("\n") if line.strip()}
        return {p: frozenset(lines) for p, lines in out.items()}

    def _tree(self, commit: str, paths: list[str]) -> dict[str, tuple[str, str, str]]:
        """Every entry under `paths` at `commit`, recursively: name -> (mode, type, object id)."""
        listing = self._git("-c", "core.quotePath=false", "ls-tree", "-r", "-z", "--full-tree", "--end-of-options",
                            commit, "--", *paths)
        tree: dict[str, tuple[str, str, str]] = {}
        for entry in filter(None, listing.split("\0")):
            meta, sep, name = entry.partition("\t")
            fields = meta.split(" ")
            if not sep or len(fields) != 3:
                raise ReadError(f"git ls-tree at {commit[:12]} gave an entry it cannot read")
            tree[name] = (fields[0], fields[1], fields[2])
        return tree

    def _blobs(self, ids: dict[str, str]) -> dict[str, bytes]:
        """Each named blob's raw bytes, through one `cat-file --batch` that re-hashes every object."""
        if not ids:
            return {}
        try:
            objects = Objects(self.git, self.root)
        except ToolError as err:
            raise ReadError(str(err)) from err
        try:
            return {name: objects.get(sha, "blob") for name, sha in ids.items()}
        except ToolError as err:
            raise ReadError(str(err)) from err
        finally:
            objects.close()

    def differs_from_head(self, paths: tuple[str, ...]) -> bool:
        """Whether the work tree under `paths` holds anything but HEAD's files there, byte for byte. Compared
        directly, not asked of `git status`, so no index flag, exclude, cache or repository setting can hide a
        change: a file HEAD lacks, one it has that is gone, a changed byte, or a link where a file was."""
        tree = self._tree("HEAD", list(paths))
        if any(kind != "blob" for _, kind, _ in tree.values()):
            return True  # a submodule here cannot be compared byte for byte
        on_disk: dict[str, Path] = {}
        for top in paths:
            start = self.root / top
            try:
                st = os.lstat(start)
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(st.st_mode):
                on_disk[top] = start
                continue
            for folder, dirs, files in os.walk(start, followlinks=False):
                links = [d for d in dirs if os.path.islink(os.path.join(folder, d))]  # an entry, never entered
                for name in (*files, *links):
                    full = Path(folder) / name
                    on_disk[full.relative_to(self.root).as_posix()] = full
        if set(on_disk) != set(tree):
            return True
        bodies = self._blobs({n: sha for n, (_, _, sha) in tree.items()})
        for name, full in on_disk.items():
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                if tree[name][0] != "120000" or os.fsencode(os.readlink(full)) != bodies[name]:
                    return True
            elif not stat.S_ISREG(st.st_mode) or tree[name][0] == "120000" or full.read_bytes() != bodies[name]:
                return True
        return False

    def line_reader(self, commit: str):
        """A `read_line(path, n)` over the files at `commit`, each file read once, as raw blobs."""
        texts: dict[str, list[str] | None] = {}

        def read_line(path: str, line: int) -> str | None:
            if path not in texts:
                tree = self._tree(commit, [path])
                entry = tree.get(path)
                if entry is None or entry[1] != "blob" or entry[0] not in ("100644", "100755"):
                    texts[path] = None
                else:
                    body = self._blobs({path: entry[2]})[path]
                    texts[path] = body.decode("utf-8", errors="replace").split("\n")
            lines = texts[path]
            return lines[line - 1] if lines is not None and 0 < line <= len(lines) else None

        return read_line

    def is_instance(self) -> bool:
        """Whether this checkout is the instance repository itself. It only adds protected paths; an unset or
        unreadable instance is a failed read here, as for the fix limits."""
        try:
            return self.root.resolve() == roots.instance_root(None, self.environ).resolve()
        except (roots.InstanceNotSet, roots.InstanceInvalid, OSError) as err:
            raise ReadError(f"the instance: {err}") from err

    def rules(self) -> tuple[list, str]:
        """The rule corpus and the project's rules directory, read once. The project's rule files are read from
        the work tree, not the round's head (ADR 0104: PR B reads them at the head)."""
        if self._rules is None:
            try:
                lock, problems = project_config.load(self.root)
                if problems:
                    raise ReadError(f"the project's .claude/trimtab.json: {problems[0]}")
                rules_dir = lock.rules_dir if lock else project_config.ProjectConfig.rules_dir
                # Read from the work tree, so it must hold what HEAD holds there: an uncommitted edit to the
                # rules or the project lock would otherwise choose the review it is judged by.
                if self.differs_from_head((project_config.PATH, rules_dir)):
                    raise ReadError(f"the work tree's project configuration or {rules_dir} differs from HEAD; "
                                    "commit or discard that change first")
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

    def triage_config(self) -> tuple[object, str]:
        """The instance's review-triage config, read once from the instance this command's environment names,
        or why it could not be read."""
        if self._triage_config is None:
            try:
                config = triage_config.load(roots.instance_root(None, self.environ))
                self._triage_config = (config, "")
            except (triage_config.TriageConfigError, roots.InstanceNotSet, roots.InstanceInvalid, OSError) as err:
                self._triage_config = (None, str(err))
        return self._triage_config

    def _recompute(self, base: str, head: str) -> tuple[frozenset, str]:
        args = review_triage.parse_args(["--base", base, "--head", head, "--items", self.items(base, head)])
        config, failed = self.triage_config()
        if failed:
            return frozenset(), failed
        edges = review_triage.Edges(diff_source=self.diff, load_config=lambda: config)
        try:
            report = review_triage.triage(args, edges)
        except (review_triage.TriageError, OSError, ValueError) as err:
            return frozenset(), str(err)
        if report.get("fail_closed"):
            return frozenset(), f"fail_closed: {report.get('error') or 'no reason given'}"
        out: set[reviewround.Requirement] = set()
        for entry in report.get("selected", []):
            if not entry.get("skills"):
                return frozenset(), f"row {entry.get('row')} has no skill configured"
            rt = review_triage.effective_type(entry["row"], config)
            out.add(reviewround.Requirement(tuple(rt.recommended), review_triage.substitutes(rt)))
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
    typed = [reviewround.SessionEvent(type=e["type"], session=e["session"], head=e.get("head", ""),
                                      sha=e.get("sha", "")) for e in events]
    return reviewround.bind(typed, facts.commits(base, head), head, frozenset(r.head for r in rounds))


def _breaches(facts: Facts, base: str, rounds: tuple[reviewround.Round, ...], head: str,
              limits: tuple[tuple[str, ...], tuple[str, ...]]) -> tuple[str, ...]:
    """`check_fixes` over every fix so far: round 1's head to `head`."""
    if not rounds or rounds[0].head == head:
        return ()
    start = rounds[0].head
    change_files = frozenset(c.path for c in facts.changes(base, start))
    fixes = facts.changes(start, head)
    base_lines = facts.lines_at(base, sorted({c.path for c in fixes if reviewround.TEST_FILE.search(c.path)}))
    markers, thresholds = limits
    return reviewround.check_fixes(fixes, change_files, base_lines, markers=markers, thresholds=thresholds,
                                   manifests=frozenset(review_triage.MANIFESTS), rules_dir=facts.rules()[1],
                                   instance_repo=facts.is_instance())


def _limits(environ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The fix limits' (markers, thresholds): the instance's `fix_limits` when it sets them, else E18's default
    markers and no threshold. No instance named, or one that cannot be read, is a failed read (ENG-2): the
    thresholds would be unknown, and a lowered one would pass."""
    try:
        found = instance.load(roots.instance_root(None, environ))
    except (instance.InstanceFileError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
        raise ReadError(f"the instance: {err}") from err
    if found.fix_limits is None:
        return instance.DEFAULT_FIX_MARKERS, ()
    return found.fix_limits.markers, found.fix_limits.thresholds


def _gh(args: list[str]) -> subprocess.CompletedProcess:
    """One `gh` call: the one network read this command makes (a GET), by a root-owned `gh` only, so nothing on
    PATH decides what is withheld."""
    try:
        gh = trusted("gh")
    except ToolError as err:
        raise OSError(str(err)) from err
    return subprocess.run([gh, *args], capture_output=True, text=True, timeout=GH_TIMEOUT, check=False)


def _private(repo: str) -> bool:
    """Whether GitHub says the repository is private. Any failed read counts as not known to be private, and
    says why on stderr."""
    try:
        done = _gh(["api", f"repos/{repo}", "--jq", ".visibility"])  # `internal` is not private
    except (OSError, subprocess.TimeoutExpired) as err:
        print(f"review-round: the repository's visibility could not be read ({type(err).__name__}); it is "
              "treated as not known to be private", file=sys.stderr)
        return False
    if done.returncode != 0:
        print(f"review-round: gh exited {done.returncode} reading the repository's visibility; it is treated as "
              "not known to be private", file=sys.stderr)
        return False
    return done.stdout.strip() == "private"


def _settings(path: Path) -> tuple[dict | None, str]:
    """The settings file, or why it could not be read (the caller reports it)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as err:
        return None, type(err).__name__
    except ValueError:
        return None, "not JSON"
    return (data, "") if isinstance(data, dict) else (None, "not a JSON object")


def status(facts: Facts, config: Path, environ) -> dict:
    """RVL-1's self-report: whether this command, its ledger and the guards enforcing it are live. Reads the
    facts; `reviewround.enforcement_problems` judges them."""
    try:
        facts.ledger.rounds()
        facts.ledger.session_events()
        ledger_error = ""
    except LedgerError as err:
        ledger_error = str(err)
    settings = config / "settings.json"
    data, unreadable = _settings(settings)
    problems = reviewround.enforcement_problems(
        recorders_built=RECORDERS_BUILT, ledger_error=ledger_error, settings=data, settings_error=unreadable,
        settings_name=str(settings), lifted=[n for n in reviewround.LIFTS if environ.get(n)])
    return {"enforced": not problems, "problems": problems}


def _emit(action: str, body: dict) -> None:
    """One envelope for every JSON output (ADR 0104 decision 10)."""
    print(json.dumps({"v": reviewround.OUTPUT_VERSION, "command": "review-round", "action": action, **body},
                     indent=2, sort_keys=True))


def _finding(f: reviewround.Finding) -> dict:
    return {"skill": f.skill, "severity": f.severity, "path": f.path, "line": f.line, "category": f.category,
            "rule": f.rule, "key": f.key, "text": f.text, "fix": f.fix, "security": reviewround.is_security(f)}


def _submit(facts: Facts, head: str, skill: str | None, file: str | None) -> int:
    """Check a pass's findings file and say whether the hook recorded it (ADR 0105 decision 4). The command
    writes nothing: guard-github recorded the submission before this ran. Exit 0 recorded, 1 valid but not
    recorded (the recorder is not live, or another submission stands), 2 invalid."""
    if not skill or not file:
        raise ReadError("submit needs --skill and --file")
    try:
        body = Path(file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ReadError(f"the findings file cannot be read ({type(err).__name__})") from err
    found = reviewround.parse_findings(skill, body, facts.line_reader(head))
    items = reviewround.ledger_items(found)
    digest = reviewround.submission_digest(items)
    try:
        rounds = facts.ledger.rounds()
    except LedgerError as err:
        raise ReadError(f"the ledger: {err}") from err
    open_round = rounds[-1] if rounds and rounds[-1][0]["head"] == head else []
    recorded = any(e["type"] == "findings" and e["skill"] == skill and e["digest"] == digest for e in open_round)
    _emit("submit", {"skill": skill, "head": head, "findings": len(items), "recorded": recorded})
    return 0 if recorded else 1


def _checkout_repo(root: Path, given: str | None) -> str:
    """The repository the loop is judged for: the checkout's GitHub `origin` (ADR 0105 decision 6). A
    `--repo` may only agree with it, since it decides whether `comment` withholds security detail."""
    try:
        raw = Git()(root, "config", "-z", "--list")
        found = reviewround_repo.choose(reviewround_repo.parse_config(raw))
    except reviewround_repo.RepoError as err:
        raise ReadError(f"the checkout's repository: {err}") from err
    if found is None:
        raise ReadError("the checkout has no GitHub remote named origin, so it has no review loop")
    if given is not None and given.casefold() != found.casefold():
        raise ReadError(f"--repo {given} is not the checkout's origin, {found}")
    return found


def main(argv: list[str], environ=os.environ) -> int:
    parser = argparse.ArgumentParser(prog="trimtab review-round", allow_abbrev=False,
                                     description="the review loop's rounds, fix limits and verdict (ADR 0104)")
    parser.add_argument("action", choices=("status", "verdict", "check-fixes", "comment", "submit"))
    parser.add_argument("--skill", help="submit: the pass whose findings these are, by its full name")
    parser.add_argument("--file", help="submit: the file holding the pass's one round findings block")
    parser.add_argument("--repo", help="owner/name; must be the checkout's origin, which is the default "
                                       "(ADR 0105 decision 6)")
    parser.add_argument("--branch", help="the branch (default: the checkout's)")
    parser.add_argument("--head", default="HEAD", help="the head to judge (default: HEAD)")
    parser.add_argument("--base", default="origin/main", help="the ref the change is measured from")
    args = parser.parse_args(argv)
    if args.repo is not None and (not REPO.fullmatch(args.repo) or args.repo.split("/")[1] in (".", "..")):
        print("review-round: --repo must be owner/name; nothing is decided", file=sys.stderr)
        return 2
    root, config = Path.cwd(), guardstate.config_dir()
    try:
        args.repo = _checkout_repo(root, args.repo)
        branch = args.branch or Git()(root, "symbolic-ref", "--short", "HEAD").strip()
        facts = Facts(root, args.repo, branch, args.base, config, environ=environ)
        if args.action == "status":
            report = status(facts, config, environ)
            _emit("status", report)
            return 0 if report["enforced"] else 1
        head = facts.sha(args.head)
        if args.action == "submit":
            return _submit(facts, head, args.skill, args.file)
        base = facts.merge_base(head)
        rounds = _rounds(facts, base)
        breaches = _breaches(facts, base, rounds, head, _limits(environ))
        if args.action == "check-fixes":
            _emit("check-fixes", {"head": head, "breaches": list(breaches)})
            return 1 if breaches else 0  # a caller gating on the exit code alone still refuses a breach
        v = reviewround.decide(head, rounds, _authorship(facts, base, head, rounds), breaches, scan=NO_SCAN)
        if args.action == "comment":
            print(reviewround.render_comment(head, rounds, private=_private(args.repo), verdict=v), end="")
            return 0
    except (ReadError, ToolError, FactsError, LedgerError) as err:
        print(f"review-round: {err}; nothing is decided", file=sys.stderr)
        return 2
    except OSError as err:  # a read no layer above typed: still a failed read, never a pass (SEC-2.5)
        print(f"review-round: a read failed ({type(err).__name__}); nothing is decided", file=sys.stderr)
        return 2
    _emit("verdict", {"verdict": v.kind, "code": v.code, "round": v.round, "head": v.head, "reason": v.reason,
                      "missing": list(v.missing), "fix": [_finding(f) for f in v.to_fix],
                      "file": [_finding(f) for f in v.to_file]})
    return 0
