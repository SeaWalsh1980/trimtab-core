"""`trimtab review-round`: the I/O around `trimtab.reviewround` (ADR 0104).

Reads the round ledger, git (through the hardened `Git`), the recomputed triage and, for `comment`, whether
the repository is private (`gh api` GET only). Read-only: it never writes the ledger, posts or pushes; the
session posts the comment RVL-1 allows (SEC-2.3). Run it from inside the checkout. Standard library only
(ENG-3).

Output: JSON carrying `"v": 1` (`status`, `verdict`, `check-fixes`, `submit`, `resume`), or the comment's
Markdown (`comment`, under its `trimtab-review-round v1` marker). A field may be added within v1; one is renamed or removed only in v2, which
ADR 0104 says how to adopt.

Exit codes: 0 the read succeeded, whatever the verdict (read its `verdict`: `stop` is not an error here; for
`status`, 0 means the loop is enforced); 1 `status` found the loop not enforced, `check-fixes` found a
breach, `submit` was not recorded, or this session does not own the loop it ran `resume` for; 2 a read failed, or the
arguments were refused, and nothing is decided (SEC-2.5).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from trimtab import config as project_config
from trimtab import guardstate, instance, prose, review_triage, reviewround, reviewround_repo, roots
from trimtab import review_triage_config as triage_config
from trimtab.adapters import bash_writes, review_round_record
from trimtab.enforcement.tools import Git, Objects, ToolError, trusted
from trimtab.planrows import Change, FactsError, plan_branch
from trimtab.registry import rules_for
from trimtab.reviewround_ledger import Ledger, LedgerError, session_hash
from trimtab.reviewround_shape import PRE_EXISTING

MAX_COMMITS = 500  # ENG-6.2: a change longer than this is refused, not judged in part
MAX_RULE_FILES = 500  # under the project's rules directory at one commit
GH_TIMEOUT = 20
PLAN_RUN = "TRIMTAB_PLAN_RUN"  # the plan-run signal claude is launched with (planguard.RUN_FLAG)
# Whether the recorders and the ready gate this command relies on are in this base (ADR 0105 B1-B5).
RECORDERS_BUILT = True
REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
# RVL-1 stops on a failed secret scan, and names no local scanner (an upstream gap, ADR 0104). Until PR B reads
# one, the scan is never shown to pass, so no head is `done`.
MANAGED_SETTINGS = Path("/etc/claude-code/managed-settings.json")  # Linux's; the only platform these machines run
# What a scan job reads from the repository besides its workflow: local actions, other workflows it calls, and
# the scanners' exemption lists (SEC-7). A change touching any of them is not judged by its own scan.
SCAN_INPUT_DIRS = (".github/",)
SCAN_INPUT_FILES = frozenset({".gitleaks.toml", ".trivyignore", ".bandit-allowlist.yml"})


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
        self._rules: dict[str, tuple[list, str]] = {}

    def _git(self, *args: str) -> str:
        try:
            return self.git(self.root, *args)
        except ToolError as err:
            raise ReadError(str(err)) from err

    def sha(self, ref: str) -> str:
        return self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()

    def merge_base(self, head: str) -> str:
        return self._git("merge-base", "--end-of-options", self.sha(self.base), head).strip()

    def blob_at(self, commit: str, path: str) -> str:
        """The blob id of the regular file at `path` in `commit`, or "" when there is none."""
        entry = self._tree(commit, [path]).get(path)
        return entry[2] if entry and entry[1] == "blob" and entry[0] in ("100644", "100755") else ""

    def authors(self, commits: frozenset[str]) -> dict[str, tuple[str, str]]:
        """Each commit's author (name, email), as the commit object records it, mailmap not applied."""
        if not commits:
            return {}
        out = self._git("show", "-s", "--no-mailmap", "--format=%H%x00%an%x00%ae", "--end-of-options",
                        *sorted(commits))
        found = {}
        for line in out.splitlines():
            sha, _, rest = line.partition("\0")
            name, _, email = rest.partition("\0")
            found[sha] = (name, email)
        return found

    def commits(self, base: str, head: str) -> tuple[str, ...]:
        out = self._git("rev-list", f"--max-count={MAX_COMMITS + 1}", "--end-of-options", f"{base}..{head}").split()
        if len(out) > MAX_COMMITS:
            raise ReadError(f"the change holds more than {MAX_COMMITS} commits")
        return tuple(reversed(out))

    def _patch(self, base: str, head: str) -> str:
        return self._git(*review_triage.GIT_DIFF_CONFIG, "diff", "-U0", "--no-color", "--no-ext-diff",
                         "--no-textconv", "--no-renames",
                         "--src-prefix=a/", "--dst-prefix=b/", "--end-of-options", base, head)

    def added(self, base: str, head: str) -> dict[str, frozenset[int]]:
        return reviewround.added_lines(self._patch(base, head))

    def added_as_text(self, base: str, head: str, paths: list[str]) -> dict[str, frozenset[int]]:
        """`added` for these files with git told to read each as text, so neither an attribute (`-diff`) nor a
        file it takes for binary hides a line the change adds (ADR 0112)."""
        return reviewround.added_lines(self._git(
            *review_triage.GIT_DIFF_CONFIG, "diff", "-U0", "--text", "--no-color", "--no-ext-diff", "--no-textconv",
            "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", "--end-of-options", base, head, "--", *paths))

    def touched(self, old: str, new: str) -> dict[str, frozenset[int]]:
        """The lines of `old` that `old..new` changes: what a round-ten fix commit touched (ADR 0107)."""
        return reviewround.touched_lines(self._patch(old, new))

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

    def _materialise(self, commit: str, paths: list[str], top: Path) -> None:
        """Write the regular files under `paths` at `commit` into `top`, as raw blobs. Links and submodules
        are left out, so nothing outside `top` is read through them; at most MAX_RULE_FILES files."""
        tree = {n: e for n, e in self._tree(commit, paths).items() if e[1] == "blob" and e[0] in ("100644", "100755")}
        if len(tree) > MAX_RULE_FILES:
            raise ReadError(f"more than {MAX_RULE_FILES} files under {', '.join(paths)} at {commit[:12]}")
        bodies = self._blobs({n: sha for n, (_, _, sha) in tree.items()})
        for name, body in bodies.items():
            rel = PurePosixPath(name)
            if rel.is_absolute() or ".." in rel.parts:
                raise ReadError(f"git named a file outside the repository: {name!r}")
            target = top.joinpath(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)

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

    def rules(self, commit: str) -> tuple[list, str]:
        """The rule corpus and the project's rules directory at `commit`, once per commit. The project lock
        and rule files are read from the commit's tree into a temporary directory, deleted after, never from
        the work tree, so an uncommitted edit chooses nothing (ADR 0105 decision 10)."""
        if commit not in self._rules:
            try:
                with tempfile.TemporaryDirectory(prefix="trimtab-review-rules-") as tmp:
                    top = Path(tmp)
                    self._materialise(commit, [project_config.PATH], top)
                    lock, problems = project_config.load(top)
                    if problems:
                        raise ReadError(f"the project's {project_config.PATH} at {commit[:12]}: {problems[0]}")
                    rules_dir = lock.rules_dir if lock else project_config.ProjectConfig.rules_dir
                    self._materialise(commit, [rules_dir], top)
                    base_root = roots.instance_root(None, self.environ) if self.environ.get(roots.ENV) else None
                    if base_root is not None and base_root.resolve() == self.root.resolve():
                        # The instance repository itself: its own rules/ are read at the commit as well.
                        self._materialise(commit, ["rules"], top)
                        base_root = top
                    self._rules[commit] = (rules_for.corpus(top, rules_dir, base_root), rules_dir)
            except (OSError, ValueError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
                raise ReadError(f"the harness rules at {commit[:12]}: {err}") from err
        return self._rules[commit]

    def items(self, base: str, head: str) -> str:
        """The harness items triage takes for base..head, as the review-triage skill's step 3 derives them
        without a plan: every item of a path-scoped rule that reaches a path the change touches, old or new,
        deleted or renamed away included. Never read from the model, so the recomputed selection is the floor
        the recorded passes must cover. The rules at the base and at the head both count: the head's bring in
        a rule the change adds, and the base's keep one the change deletes, moves or swaps for a link, so the
        change under review can add to the rules that judge it but never remove one."""
        paths = sorted({c.path for c in self.changes(base, head)})
        ids: set[str] = set()
        for commit in dict.fromkeys((base, head)):
            rules, _ = self.rules(commit)
            try:
                reached = {r.source: r for matched in rules_for.governing(paths, rules, self.root).values()
                           for r in matched if not r.always}
            except (OSError, ValueError) as err:
                raise ReadError(f"the harness items for the change: {err}") from err
            ids |= {item.id for r in reached.values() for item in r.items if not item.withdrawn}
        return ",".join(sorted(ids)) or "none"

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
            return frozenset(), review_triage._redact_paths(failed)
        edges = review_triage.Edges(diff_source=self.diff, load_config=lambda: config)
        try:
            report = review_triage.triage(args, edges)
        except (review_triage.TriageError, OSError, ValueError) as err:
            return frozenset(), review_triage._redact_paths(str(err))  # repeated in a public comment
        # A failed triage still requires every row it did resolve (ADR 0107): `decide` adds the fixed passes to
        # them, so a failure never asks for less review than a clean run would.
        failed = (review_triage._redact_paths(f"fail_closed: {report.get('error') or 'no reason given'}")
                  if report.get("fail_closed") else "")
        out: set[reviewround.Requirement] = set()
        for entry in report.get("selected", []):
            if not entry.get("skills"):
                failed = failed or f"row {entry.get('row')} has no skill configured"
                continue
            rt = review_triage.effective_type(entry["row"], config)
            out.add(reviewround.Requirement(tuple(rt.recommended), review_triage.substitutes(rt)))
        return frozenset(out), failed


def _at_base(facts: Facts, base: str, head: str, added: dict[str, frozenset[int]],
             submitted: dict[str, tuple[reviewround.Finding, ...]]) -> frozenset[tuple[str, int]]:
    """Each place a pass raised a `pre-existing` CRITICAL or HIGH off the change's lines, where the line is one the
    file already had at the merge-base (ADR 0112): a diff that reads the file as text does not add it, and the file
    there holds its text. The change's own diff does not say so: it shows no added line for a file git treats as
    binary. A blank line shows nothing."""
    places = sorted({(f.path, f.line) for found in submitted.values() for f in found
                     if f.severity in reviewround.BLOCKING and f.origin == PRE_EXISTING
                     and f.line not in added.get(f.path, frozenset())})
    if not places:
        return frozenset()
    paths = sorted({path for path, _ in places})
    read_line, old, new = facts.line_reader(head), facts.lines_at(base, paths), facts.added_as_text(base, head, paths)
    return frozenset((path, line) for path, line in places
                     if line not in new.get(path, frozenset()) and read_line(path, line) in old[path])


def _text(read_line, path: str) -> list[str]:
    """Every line of the file `read_line` reads, in order; none when it is not a text file there."""
    lines: list[str] = []
    while (text := read_line(path, len(lines) + 1)) is not None:
        lines.append(text)
    return lines


def _prose(facts: Facts, base: str, head: str, added: dict[str, frozenset[int]],
           submitted: dict[str, tuple[reviewround.Finding, ...]]) -> frozenset[tuple[str, int]]:
    """Each place a pass raised a HIGH `documentation` finding off the change's lines, where the file at the head
    shows documentation and no code (ADR 0115). A diff that reads the file as text must not add the line either: one
    git treats as binary shows no added line, as `_at_base` says. Nor may the file be one of the project's rules."""
    places = sorted({(f.path, f.line) for found in submitted.values() for f in found
                     if f.severity == "high" and f.category == reviewround.DOCUMENTATION
                     and f.line not in added.get(f.path, frozenset())})
    if not places:
        return frozenset()
    own_rules = facts.rules(head)[1].rstrip("/") + "/"
    places = [(path, line) for path, line in places if not path.startswith(own_rules)]
    paths = sorted({path for path, _ in places})
    if not paths:
        return frozenset()
    read_line, new = facts.line_reader(head), facts.added_as_text(base, head, paths)
    shown = {path: prose.prose_lines(path, "\n".join(_text(read_line, path))) for path in paths}
    return frozenset((path, line) for path, line in places
                     if line in shown[path] and line not in new.get(path, frozenset()))


def _abandoned(n: int, events: list[dict], takeovers: tuple[reviewround.SessionEvent, ...],
               required: frozenset, failed: str) -> bool:
    """Whether the latest session to take the loop over when it held round `n` did no work in it: ran none of its
    passes, before the takeover or after, and submitted nothing since. A session so never closes a round whose passes it
    saw (ADR 0115). A `pass` that is no review pass of the round, such as a plan skill, is not work in it."""
    last = next((t for t in reversed(takeovers) if t.rounds >= n), None)
    if last is None:
        return False
    needed = reviewround.widened(required, failed)

    def its_own(e: dict) -> bool:
        if "session" in e:
            return e["session"] == last.session
        return datetime.fromisoformat(e["time"]) > datetime.fromisoformat(last.time)

    return not any(its_own(e) for e in events
                   if e["type"] == "findings" or e["type"] == "pass" and reviewround.selects(needed, e["skill"]))


def _carried(facts: Facts, left: reviewround.Round, head: str
             ) -> tuple[tuple[reviewround.Finding, ...], tuple[tuple[str, str], ...]]:
    """The findings recorded in a round that was left incomplete, each at the line of `head` that still holds its
    line's text in the same file, the nearest one; and the (path, category) of each whose text is gone,
    which has nothing left to judge."""
    read_line, out, lost = facts.line_reader(head), [], set()
    texts: dict[str, list[str]] = {}
    for f in (f for found in left.submitted.values() for f in found):
        if f.path not in texts:
            texts[f.path] = _text(read_line, f.path)
        at = [n for n, text in enumerate(texts[f.path], start=1)
              if reviewround.thread_key(f.path, f.category, text) == f.key]
        if at:
            out.append(replace(f, line=min(at, key=lambda n: abs(n - f.line))))
        else:
            lost.add((f.path, f.category))
    return tuple(out), tuple(sorted(lost))


def _rounds(facts: Facts, base: str, loop_head: str) -> tuple[reviewround.Round, ...]:
    try:
        ledger_rounds = facts.ledger.rounds()
        heads = frozenset(r[0]["head"] for r in ledger_rounds) | {loop_head}
        takeovers = reviewround.ownership(_session_events(facts), heads).takeovers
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
        lost: tuple[tuple[str, str], ...] = ()
        if out and reviewround.left_incomplete(out[-1]):
            carried, lost = _carried(facts, out[-1], head)
            if carried:  # under a name no skill can have, so it never counts as a pass that ran
                submitted[f"round {n - 1}, left incomplete"] = carried
        added = facts.added(base, head)
        out.append(reviewround.Round(
            number=n, head=head, required=required, triage_failed=failed,
            recorded=frozenset(e["skill"] for e in events if e["type"] == "pass"),
            submitted=submitted, added=added, at_base=_at_base(facts, base, head, added, submitted),
            prose=_prose(facts, base, head, added, submitted),
            abandoned=_abandoned(n, events, takeovers, required, failed), lost=lost))
    return tuple(out)


def _authorship(facts: Facts, base: str, head: str, rounds: tuple[reviewround.Round, ...],
                found: instance.InstanceFile) -> reviewround.Authorship:
    try:
        typed = _session_events(facts)
    except LedgerError as err:
        raise ReadError(f"the ledger: {err}") from err
    commits, heads = facts.commits(base, head), frozenset(r.head for r in rounds)
    first = reviewround.bind(typed, commits, head, heads)
    if first.unbound:
        return first  # a stop whoever wrote the commits: no server read is needed to say so
    others = tuple(c for c in commits if c not in first.session)
    user = _user_commits(facts.repo, facts.branch, others, found.admin)
    agent = (found.agent_git.name, found.agent_git.email) if found.agent_git else None
    in_range = first.session & frozenset(commits)  # a recorded commit since amended away is not read
    return reviewround.bind(typed, commits, head, heads, user=user, authors=facts.authors(in_range),
                            agent=agent)


ZERO_SHA = "0" * 40
SHA = re.compile(r"[0-9a-f]{40}")
SIGNED_BATCH = 100  # commits asked about in one GraphQL query
MAX_PUSH_COMPARES = 3  # ENG-6.4: the admin's pushes compared on the server, newest first; older ones count
# none. Measured: about 0.4 s each, so 3 keeps the verdict near 3.5 s at worst (ADR 0105 decision 8).
PUSH_TYPES = frozenset({"push", "force_push", "branch_creation"})


def _gh_json(args: list[str], what: str) -> object:
    """One GET through `gh api`, its JSON body; any failure is a failed read (SEC-2.5), never an empty answer."""
    try:
        done = _gh(["api", *args])
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ReadError(f"{what} could not be read ({type(err).__name__})") from err
    if done.returncode != 0:
        raise ReadError(f"{what} could not be read (gh exited {done.returncode})")
    try:
        return json.loads(done.stdout)
    except ValueError as err:
        raise ReadError(f"{what}: GitHub's answer is not JSON") from err


def _user_commits(repo: str, branch: str, candidates: tuple[str, ...],
                  admin: str | None) -> frozenset[str]:
    """The candidates a server fact shows the admin wrote (ADR 0105 decision 10): GitHub verifies the commit's
    signature with the admin as both signer and author, or the admin's own push to this branch brought it, as
    GitHub compares that push. The local commit graph decides none of it: grafts or a commit-graph file the agent
    can write would make a push seem to hold the agent's commit. No admin named credits nothing."""
    if not candidates or admin is None:
        return frozenset()
    signed = _signed_by(repo, candidates, admin)
    rest = frozenset(candidates) - signed
    return signed | (_pushed_by(repo, branch, rest, admin) if rest else frozenset())


def _signed_by(repo: str, candidates: tuple[str, ...], admin: str) -> frozenset[str]:
    owner, name = repo.split("/")
    out: set[str] = set()
    for start in range(0, len(candidates), SIGNED_BATCH):
        batch = candidates[start:start + SIGNED_BATCH]
        if not all(SHA.fullmatch(c) for c in batch):
            raise ReadError("a commit id is not 40 hex digits")
        fields = " ".join(f'c{i}: object(oid: "{c}") {{ ... on Commit {{ oid author {{ user {{ login }} }} '
                          f'signature {{ isValid signer {{ login }} }} }} }}' for i, c in enumerate(batch))
        query = f"query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {fields} }} }}"
        body = _gh_json(["graphql", "-f", f"query={query}", "-F", f"owner={owner}", "-F", f"name={name}"],
                        "the commits' signatures")
        found = (body.get("data") or {}).get("repository") if isinstance(body, dict) else None
        if not isinstance(found, dict) or (isinstance(body, dict) and body.get("errors")):
            raise ReadError("the commits' signatures: GitHub's answer has no repository")
        for value in found.values():
            if isinstance(value, dict) and value.get("oid") in batch and _is_admin(value, admin):
                out.add(value["oid"])
    return frozenset(out)


def _is_admin(commit: dict, admin: str) -> bool:
    sig, author = commit.get("signature") or {}, (commit.get("author") or {}).get("user") or {}
    signer = (sig.get("signer") or {}).get("login")
    return sig.get("isValid") is True and isinstance(signer, str) and isinstance(author.get("login"), str) \
        and signer.casefold() == admin.casefold() == author["login"].casefold()


def _default_branch(repo: str) -> str:
    body = _gh_json([f"repos/{repo}"], "the repository's default branch")
    name = body.get("default_branch") if isinstance(body, dict) else None
    if not isinstance(name, str) or not name:
        raise ReadError("the repository's default branch: GitHub's answer has none")
    return name


def _pushed_by(repo: str, branch: str, candidates: frozenset[str], admin: str) -> frozenset[str]:
    ref = urllib.parse.quote(f"refs/heads/{branch}", safe="")
    who = urllib.parse.quote(admin, safe="")
    events = _gh_json([f"repos/{repo}/activity?ref={ref}&actor={who}&per_page=100&direction=desc"],
                      "the branch's push activity")
    if not isinstance(events, list):
        raise ReadError("the branch's push activity: GitHub's answer is not a list")
    out: set[str] = set()
    compared = 0
    default = ""  # read once, only for a push that created the branch
    for event in events:
        if out >= candidates or compared >= MAX_PUSH_COMPARES:
            break
        if not isinstance(event, dict) or event.get("activity_type") not in PUSH_TYPES:
            continue
        actor = (event.get("actor") or {}).get("login")
        before, after = event.get("before"), event.get("after")
        if not (isinstance(actor, str) and actor.casefold() == admin.casefold()
                and isinstance(before, str) and isinstance(after, str)
                and SHA.fullmatch(before) and SHA.fullmatch(after)):
            continue
        if before == ZERO_SHA:
            # The push created the branch: its commits are those the server's default branch lacks. The local
            # base is the agent's to choose, so it never bounds what the admin is credited with.
            default = default or _default_branch(repo)
            since = urllib.parse.quote(default, safe="")
        else:
            since = before
        compared += 1
        body = _gh_json([f"repos/{repo}/compare/{since}...{after}?per_page=250"], "an admin push's commits")
        listed = body.get("commits") if isinstance(body, dict) else None
        if not isinstance(listed, list):
            raise ReadError("an admin push's commits: GitHub's answer has no commit list")
        out |= {c["sha"] for c in listed if isinstance(c, dict) and c.get("sha") in candidates}
    return frozenset(out)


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
                                   manifests=frozenset(review_triage.MANIFESTS), rules_dir=facts.rules(base)[1],
                                   instance_repo=facts.is_instance(), branch=facts.branch)


def _instance(environ) -> instance.InstanceFile:
    """The instance file. No instance named, or one that cannot be read, is a failed read (ENG-2): the fix
    thresholds, the admin and the agent's identity would be unknown, and a lowered threshold would pass."""
    try:
        return instance.load(roots.instance_root(None, environ))
    except (instance.InstanceFileError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
        raise ReadError(f"the instance: {err}") from err


def _scan(facts: Facts, base: str, head: str, found: instance.InstanceFile) -> str:
    """Why the secret scan does not show `head` clean, or "" (ADR 0105 decision 7). The instance's
    `secret_scan` job must have passed on the exact head, and the workflow that runs it must be the default
    branch's byte for byte (the same blob), so a change cannot weaken the scan that judges it. A change that
    touches anything else the scan reads (SCAN_INPUT_DIRS, SCAN_INPUT_FILES) is not shown clean by it either."""
    scan = found.secret_scan
    if scan is None:
        return "the instance names no secret_scan job"
    touched = sorted(c.path for c in facts.changes(base, head)
                     if c.path.startswith(SCAN_INPUT_DIRS) or c.path.rpartition("/")[2] in SCAN_INPUT_FILES)
    if touched:
        return f"the change edits {touched[0]}, which the scan reads, so its own scan cannot show it clean"
    entry = facts.blob_at(head, scan.workflow)
    default = _gh_json([f"repos/{facts.repo}/contents/{urllib.parse.quote(scan.workflow)}"],
                       "the default branch's secret-scan workflow")
    if not isinstance(default, dict) or not isinstance(default.get("sha"), str) or not default["sha"]:
        raise ReadError("the default branch's secret-scan workflow: GitHub's answer has no blob")
    if entry != default["sha"]:
        return f"{scan.workflow} at the head is not the default branch's"
    try:
        state = _scan_reader(facts, found).secret_scan(head, facts.branch)
    except FactsError as err:
        raise ReadError(f"the secret scan: {err}") from err
    return "" if state == "pass" else f"the {scan.job} job on the head is {state}"


def _scan_reader(facts: Facts, found: instance.InstanceFile):
    """The plan gate's reader of a job's runs on a head (planfacts), over the trusted gh."""
    from trimtab.capture.ghapi import GhApi
    from trimtab.enforcement import tools
    from trimtab.planfacts import GitHubFacts
    try:
        api = GhApi(tools.gh_runner(tools.GhAuth(facts.environ)))
    except (ToolError, OSError) as err:
        raise ReadError(f"gh cannot start ({type(err).__name__})") from err
    return GitHubFacts(facts.repo, api, Git(environ=facts.environ), facts.root, found)


def _limits(found: instance.InstanceFile) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The fix limits' (markers, thresholds): the instance's `fix_limits` when it sets them, else E18's default
    markers and no threshold."""
    if found.fix_limits is None:
        return instance.DEFAULT_FIX_MARKERS, ()
    return found.fix_limits.markers, found.fix_limits.thresholds


def _gh(args: list[str]) -> subprocess.CompletedProcess:
    """One `gh` call, a read (a GET, or a GraphQL query), by a root-owned `gh` only, so nothing on PATH decides
    what is withheld."""
    try:
        gh = trusted("gh")
    except ToolError as err:
        raise OSError(str(err)) from err
    return subprocess.run([gh, *args], capture_output=True, text=True, timeout=GH_TIMEOUT, check=False)


def _private(repo: str, *, strict: bool = False) -> bool:
    """Whether GitHub says the repository is private. Any failed read counts as not known to be private, and
    says why on stderr; with `strict` it raises instead, so a verdict is never decided on a failed read."""
    try:
        done = _gh(["api", f"repos/{repo}", "--jq", ".visibility"])  # `internal` is not private
    except (OSError, subprocess.TimeoutExpired) as err:
        why = f"the repository's visibility could not be read ({type(err).__name__})"
        if strict:
            raise ReadError(why) from err
        print(f"review-round: {why}; it is treated as not known to be private", file=sys.stderr)
        return False
    if done.returncode != 0:
        why = f"gh exited {done.returncode} reading the repository's visibility"
        if strict:
            raise ReadError(why)
        print(f"review-round: {why}; it is treated as not known to be private", file=sys.stderr)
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


def _managed_layer(platform: str) -> tuple[str, dict | None, str]:
    """The managed settings layer as (name, data, error). Only Linux's path is read; on another platform the
    layer is reported unreadable, so `status` fails closed rather than calling the guards enforced unseen."""
    if not platform.startswith("linux"):
        return ("managed settings", None, f"only Linux's {MANAGED_SETTINGS} is read, and this platform is {platform}")
    return (str(MANAGED_SETTINGS), *_settings(MANAGED_SETTINGS)) if MANAGED_SETTINGS.exists() \
        else (str(MANAGED_SETTINGS), None, "")


def _recorder_problems(facts: Facts) -> list[str]:
    """Why the hooks could record no round for this checkout and branch, asked of the function they key the
    ledger with, so `status` never calls a loop enforced that nothing can be recorded for (ADR 0105 Amendment 1)."""
    try:
        found = review_round_record.checkout(facts.root)
    except (bash_writes.BashWritesError, OSError) as err:
        why = type(err).__name__ if isinstance(err, OSError) else str(err)
        return [f"the recorders cannot read this checkout ({why}), so no round can be recorded"]
    if found is None:
        return ["the recorders find no loop in this checkout (they need a branch with a commit), so no round can "
                "be recorded"]
    if (found.repo, found.branch) != (facts.repo, facts.branch):
        return [f"the recorders record {found.branch} of {found.repo}, the checked-out branch, not {facts.branch} "
                f"of {facts.repo}"]
    return []


def _session_events(facts: Facts) -> list[reviewround.SessionEvent]:
    return reviewround.session_events(facts.ledger.session_events())


def _session_problems(facts: Facts, environ) -> list[str]:
    """Why no verdict on this loop can be anything but a stop, or []: said before a pass runs (ADR 0114). Asked only
    of a checkout the recorders read and a ledger that is readable. The session names itself in `environ`, which only
    ever adds a problem: the guards take its name from the hook's payload."""
    heads = frozenset(r[0]["head"] for r in facts.ledger.rounds()) | {facts.sha("HEAD")}
    found = reviewround.ownership(_session_events(facts), heads)
    if found.conflict:
        return [f"{reviewround.MANY_SESSIONS}, so every verdict on this branch is a stop: run no pass for it"]
    me = environ.get("CLAUDE_CODE_SESSION_ID")
    if me and found.owner and plan_branch(facts.branch) and found.owner != session_hash(me):
        return ["another session runs this branch's review loop: a plan run that was resumed here takes it over with "
                "`trimtab review-round resume` before any review step (ADR 0115)"]
    return []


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
    layers = [(str(p), *_settings(p)) if p.exists() else (str(p), None, "")
              for p in (facts.root / ".claude" / "settings.json", facts.root / ".claude" / "settings.local.json")]
    layers.append(_managed_layer(sys.platform))
    try:
        found, instance_problems = instance.load(roots.instance_root(None, environ)), []
    except (instance.InstanceFileError, roots.InstanceNotSet, roots.InstanceInvalid) as err:
        found, instance_problems = None, [f"the instance cannot be read: {err}"]
    if found is not None:
        if found.agent_git is None:
            instance_problems.append("the instance sets no accounts.agent_git, so no session commit can be checked "
                                     "and no verdict reaches done (ADR 0105 decision 5)")
        if found.secret_scan is None:
            instance_problems.append("the instance sets no secret_scan job, so no verdict reaches done (ADR 0105 "
                                     "decision 7)")
    problems = reviewround.enforcement_problems(
        recorders_built=RECORDERS_BUILT, ledger_error=ledger_error, settings=data, settings_error=unreadable,
        settings_name=str(settings), lifted=[n for n in reviewround.LIFTS if environ.get(n)], layers=layers,
        hook_files=_hook_files(data, environ),
        base=(roots.code_root().name, found.base_sha) if found is not None else None)
    recorders = _recorder_problems(facts)
    problems += instance_problems + recorders
    if not recorders and not ledger_error:
        problems += _session_problems(facts, environ)
    return {"enforced": not problems, "problems": problems}


def _hook_files(settings: dict | None, environ) -> dict[str, str]:
    """Each hook file the loop needs, as the user settings register it, and why it cannot run, or ""."""
    out: dict[str, str] = {}
    for file, event, matcher in reviewround.NEEDED_HOOKS:
        for command in reviewround.registered_commands(settings, file, event, matcher):
            path = _command_path(command, environ)
            if path is None:
                why = "its path is not a fixed file"
            elif not path.is_file():
                why = f"{path} is not a file"
            elif not os.access(path, os.X_OK):
                why = f"{path} is not executable"
            else:
                why = ""
            out[file] = out.get(file) or why
    return out


def _command_path(command: str, environ) -> Path | None:
    """The script a hook command runs: its first word, with `$HOME` (as `bootstrap.sh` writes it) expanded and
    nothing else, so a path that needs the shell to say where it points is not trusted."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    first = words[0] if words else ""
    for form in ("$HOME/", "${HOME}/"):
        if first.startswith(form) and environ.get("HOME"):
            first = environ["HOME"].rstrip("/") + "/" + first[len(form):]
    return Path(first) if first.startswith("/") and "$" not in first and "`" not in first else None


def _emit(action: str, body: dict) -> None:
    """One envelope for every JSON output (ADR 0104 decision 10)."""
    print(json.dumps({"v": reviewround.OUTPUT_VERSION, "command": "review-round", "action": action, **body},
                     indent=2, sort_keys=True))


def _finding(f: reviewround.Finding, secret: frozenset[str]) -> dict:
    """A finding as JSON; `security` is true when any pass's copy of it reads as security, not only the kept one."""
    return {"skill": f.skill, "severity": f.severity, "path": f.path, "line": f.line, "category": f.category,
            "rule": f.rule, "key": f.key, "text": f.text, "fix": f.fix, "origin": f.origin,
            "security": f.key in secret or reviewround.is_security(f)}


def _resumed(facts: Facts, base: str, head: str, environ) -> int:
    """`resume`: whose loop it is now, and what its last judged round listed to fix. guard-github decided and recorded a
    takeover before this ran (ADR 0115). Exit 0 when this session owns the loop, or nobody does and there is nobody to
    follow; 1 when another session does, when someone is left to follow (the guard was off), or when this session has no
    name here."""
    rounds = _rounds(facts, base, head)
    events = _session_events(facts)
    own = reviewround.ownership(events, frozenset(r.head for r in rounds) | {head})
    session = environ.get("CLAUDE_CODE_SESSION_ID")
    me = session_hash(session) if session else ""
    last = next((t for t in reversed(own.takeovers) if t.session == me), None)
    owner = "unknown" if not me else "none" if not own.owner else \
        "this session" if own.owner == me else "another session"
    secret = reviewround.secret_keys(rounds)
    _emit("resume", {"head": head, "owner": owner, "taken_over": last is not None, "at": last.head if last else "",
                     "rounds": last.rounds if last else 0,
                     "to_fix": [_finding(f, secret) for f in reviewround.told_to_fix(rounds)]})
    return 0 if owner in ("this session", "none") and not reviewround.predecessor(events, own, me) else 1


def _submit(facts: Facts, head: str, skill: str | None, file: str | None) -> int:
    """Check a pass's findings file and say whether the hook recorded it (ADR 0105 decision 4). The command
    writes nothing: guard-github recorded the submission before this ran. Exit 0 recorded, 1 valid but not
    recorded (the recorder was not live, as after a cd), 2 invalid. guard-github refuses, before this runs, a
    submission it cannot record: an invalid file, or one other than the submission that stands for the pass."""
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
    parser.add_argument("action", choices=("status", "verdict", "check-fixes", "comment", "submit", "resume"))
    parser.add_argument("--skill", help="submit: the pass whose findings these are, by its full name")
    parser.add_argument("--file", help="submit: the file holding the pass's one round findings block")
    parser.add_argument("--repo", help="owner/name; must be the checkout's origin, which is the default "
                                       "(ADR 0105 decision 6)")
    parser.add_argument("--branch", help="the branch (default: the checkout's)")
    parser.add_argument("--head", default="HEAD", help="the head to judge (default: HEAD)")
    parser.add_argument("--base", default="origin/main", help="the ref the change is measured from")
    parser.add_argument("--decision", action="append", default=[],
                        help="comment: a point the session settled without the user (a spec or plan deviation, a "
                             "choice it thinks needs sign-off), listed for the reviewer; repeatable (ADR 0107)")
    parser.add_argument("--run", action="store_true",
                        help="the loop is part of an autonomous plan or issue run, which keeps the judgement stops "
                             "(ADR 0107); also on with TRIMTAB_PLAN_RUN=1 or a plan/* branch. It only adds stops")
    args = parser.parse_args(argv)
    if args.repo is not None and (not REPO.fullmatch(args.repo) or args.repo.split("/")[1] in (".", "..")):
        print("review-round: --repo must be owner/name; nothing is decided", file=sys.stderr)
        return 2
    bad = _decisions_refused(args.action, args.decision)
    if bad:
        print(f"review-round: {bad}; nothing is decided", file=sys.stderr)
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
        if args.action == "resume":
            return _resumed(facts, base, head, environ)
        rounds = _rounds(facts, base, head)
        found = _instance(environ)
        breaches = _breaches(facts, base, rounds, head, _limits(found))
        if args.action == "check-fixes":
            _emit("check-fixes", {"head": head, "breaches": list(breaches)})
            return 1 if breaches else 0  # a caller gating on the exit code alone still refuses a breach
        who = _authorship(facts, base, head, rounds, found)
        # read only after round ten, the one place a fix commit is judged without a round (ADR 0107)
        touched = (facts.touched(rounds[-1].head, head)
                   if len(rounds) == reviewround.MAX_ROUNDS and rounds[-1].head != head else None)
        # A run keeps the judgement stops (ADR 0107). Any signal turns `run` on and none turns it off: each only
        # adds stops, so an agent-written one cannot loosen anything.
        # `plan` loosens one stop (ADR 0112), so only the branch turns it on: the rounds judged are the ledger's for
        # that branch, and a `plan/*` branch brings the plan run's own guards. The flag and `--run` do not.
        plan = plan_branch(branch)
        run = args.run or environ.get(PLAN_RUN) == "1" or plan
        v = reviewround.decide(head, rounds, who, breaches, scan="", touched=touched, run=run, plan=plan)
        if v.kind == "done":  # the scan is read only for the verdict that lets a PR open
            v = reviewround.decide(head, rounds, who, breaches, scan=_scan(facts, base, head, found),
                                   touched=touched, run=run, plan=plan)
        private = None
        if reviewround.unfileable(v, rounds):  # asked only when a security finding is, or was, due to be filed
            # A verdict is a decision: a failed read decides nothing (exit 2), never a false stop. The comment
            # only withholds, so there a failed read counts as not private.
            private = _private(args.repo, strict=args.action == "verdict")
            v = reviewround.hold_unfileable(v, rounds, private=private)
        secret = reviewround.secret_keys(rounds)
        if args.action == "comment":
            print(reviewround.render_comment(head, rounds, private=_private(args.repo) if private is None else private,
                                             verdict=v, decisions=args.decision), end="")
            return 0
    except (ReadError, ToolError, FactsError, LedgerError) as err:
        print(f"review-round: {err}; nothing is decided", file=sys.stderr)
        return 2
    except OSError as err:  # a read no layer above typed: still a failed read, never a pass (SEC-2.5)
        print(f"review-round: a read failed ({type(err).__name__}); nothing is decided", file=sys.stderr)
        return 2
    _emit("verdict", {"verdict": v.kind, "code": v.code, "round": v.round, "head": v.head, "reason": v.reason,
                      "missing": list(v.missing), "fix": [_finding(f, secret) for f in v.to_fix],
                      "file": [_finding(f, secret) for f in v.to_file],
                      "pre_existing": [_finding(f, secret) for f in reviewround.old_findings(rounds)],
                      "documentation": [_finding(f, secret) for f in reviewround.documentation_findings(rounds)],
                      "decisions": [{"text": d, "security": reviewround.decision_is_security(d, rounds)}
                                    for d in v.decisions]})
    return 0


def _decisions_refused(action: str, decisions: list[str]) -> str:
    """Why the session's `--decision` values are refused, or "": only on `comment`, at most as many as a pass's
    rows, each 1 to MAX_TEXT printable ASCII characters (the comment escapes them as it does a finding)."""
    if not decisions:
        return ""
    if action != "comment":
        return "--decision is for comment only"
    if len(decisions) > reviewround.MAX_ROWS:
        return f"at most {reviewround.MAX_ROWS} --decision values"
    for d in decisions:
        if not d.strip() or len(d) > reviewround.MAX_TEXT or not reviewround.PRINTABLE.fullmatch(d):
            return f"a --decision must hold 1 to {reviewround.MAX_TEXT} printable ASCII characters"
    return ""


if __name__ == "__main__":  # the review gate runs the installed reader this way (ADR 0105 decision 9)
    sys.exit(main(sys.argv[1:]))
