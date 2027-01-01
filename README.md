# trimtab-core

The base of Trimtab: a harness for Claude Code and the loop that improves
it.

Trimtab does two jobs. It **guards** a Claude Code session: PreToolUse hooks
that block destructive commands, reads and writes of credential files, edits
to the controls that review change (CI workflows,
CODEOWNERS, Claude Code settings and hooks), and the GitHub writes the
operator owns (a PR opened as anything but a draft, an approving review,
resolving a review thread, an API write to the default branch; ADR 0037; and
deleting a workflow run or its logs, or dispatching a workflow; ADR 0055),
and that ask the operator to
approve, call by call, an MCP tool call not named as a read (ADR 0013; the
name is the only evidence, so a write named like a read is not asked). A
few writes pass by exact full name instead: the desktop app's UI tools
(ADR 0027) and a session's PR-activity subscription and sibling messages
(ADR 0034).
Two tools are judged by their arguments instead. The desktop app's Auto-fix
switch (`set_monitor`) passes only for a PR the session itself created, as a
PostToolUse recorder (`hooks/pr-monitor-record.sh`) saw it, and is otherwise
denied rather than asked, so an unattended session carries on (ADR 0028).
GitHub's `update_pull_request` passes only when it edits nothing but a PR's
title, body, reviewers or draft flag, and asks otherwise (ADR 0034, ADR 0052).
`create_pull_request` passes for a draft, and `add_issue_comment` and
`add_reply_to_pull_request_comment` pass for a comment, and `issue_write` passes
for its create and update methods, each only with the arguments on its list
(ADR 0052).
The same pull-request writes guard-github refuses in a shell are denied as
MCP calls, on any server, before any pass can answer: a merge, a PR opened
without `draft` set to true, an approving review, and resolving a review
thread, by name or by a review tool's method (ADR 0038).
A Bash write detector (`hooks/bash-writes.sh`) snapshots the repository before
each Bash call and, after it, judges every path the call changed against the
write allowlist and an autonomous run's plan scope, as the guard judges an
Edit or a Write; it reports, since the command has already run (ADR 0066).
And it runs a **loop** over a body of engineering rules: every rule is a
*harness item* with a stable ID, pull requests cite the items they applied
and report friction against them, and a retrospective tallies that evidence
per ID and proposes changes to the items that keep causing trouble.

## The base and an instance

Trimtab is split in two, and this repository is only one half.

- **The base** (this repository) holds the mechanism: the `trimtab` Python
  package and its CLI, the guards and hooks, the `/trimtab-*` commands, the
  `trimtab-*` agents, the skills (`plan-run`, `plan-item` and `plan-pr`: in a
  project that runs an instance's authorised plans, `plan-run` verifies the
  plan when a plan PR merges, then continues, hands over or stops on the
  merged progress record's `## Next`, `plan-item` works one item on its
  branch through the in-session reviews to a draft PR, and `plan-pr` takes
  that draft through CI review to merge; they do nothing for other merges),
  the `session-command` skill (any session: it writes the command an operator
  runs to start or resume a session with the hook overrides the work needs,
  and never runs it or sets an override itself),
  `bootstrap.sh`, the routine templates and the tests.
  It holds no rules and no deployment values: no repository names, no
  paths, no identities. A skill may carry the procedure an instance's rule
  requires (as the `plan-*` skills do for authorised-plan runs); the rule itself
  stays in the instance, and the skill changes when it does.
- **An instance** holds what is particular to one operator: the doctrine
  (`rules/`, from which `HARNESS.md` is generated), the list of consuming
  projects, settings choices and deployment values. An instance pins the
  base snapshot it runs.

The package never guesses which instance it serves. It takes the instance
root from `--instance`, then from `TRIMTAB_INSTANCE`, and otherwise stops
with an error naming both. It reads doctrine only from the instance and code
(agents, commands) only from its own checkout.

Sessions call the CLI by its name, `trimtab`. The path guard refuses any
command that names the config directory's `bin/`, so a SessionStart hook
(`hooks/session-path.sh`) puts that directory first on PATH, and the file that
runs stays one the guards protect (ADR 0018).

The routine templates, how to render them, and the operator's step after every
pin move are in [`routines/README.md`](routines/README.md).

`trimtab instance --check` checks that an instance's `instance.json`,
`consumers.json` load, and that its `review-triage.json`, when it has one, loads
and covers every `HARNESS.md` item. It exits 2 naming what does not; an
instance's CI runs it. An instance with no `review-triage.json` passes, and
`trimtab review-triage` runs the default rows only for it.

`trimtab review-triage` and its skill, `skills/review-triage/`, choose which
review passes run on a branch or PR, from diff signals and harness items; the
instance supplies only the skills per review type and the item map, in its
`review-triage.json` (docs/adr/0085-review-triage-is-a-base-command.md,
docs/adr/0109-review-triage-floor-is-off.md).

`trimtab review-round` decides the review loop (RVL-1): its rounds, scope, stuck
findings, fix limits, verdict, the decisions it settles for the reviewer and the
PR comment, from a ledger under `guard-state/review-rounds/` that only hooks
write. It is read-only, and its
guard-github's review gate lets a PR be marked ready only when its verdict is
`done` on the pushed head, or through the operator's launch override, marked
unreviewed (docs/adr/0104-review-round-owns-the-pre-pr-loop.md,
docs/adr/0105-review-round-pr-gate-escape-and-exemption.md,
docs/adr/0107-review-round-settles-judgement-points-instead-of-stopping.md).
A plan run's new session takes over the loop of a stopped one with `trimtab
review-round resume`, which guard-github decides and records
(docs/adr/0115-a-resumed-plan-run-takes-over-the-review-loop.md).

The decisions behind this layout, and behind the guards, are recorded in
[docs/adr/](docs/adr/).

## Status

Work in progress. This repository currently holds the extracted mechanism
and its tests. **The base installs an instance, never itself.** An instance
carries a copy of `shim/bootstrap.sh`, which fetches and verifies the base
snapshot the instance pins and runs its `bootstrap.sh`; that installer
requires `--instance <dir>`, and a run without it stops with a usage error.
A way to create a new instance is planned but not yet available. Until
then, the base is published for reading and review rather than for use.

## Platforms

Linux is the only tested platform. Known gaps, not yet handled:

- **macOS ships bash 3.2.** One guard uses a bash 4 expansion; on bash 3.2
  that line errors, and Claude Code treats any hook exit code other than 2
  as "allow". **On a Mac a guard can fail open, silently.** The hooks
  name `/bin/bash` (ADR 0064), so a newer bash on PATH does not help.
- A host with no `/bin/bash` cannot start any hook, and the exit code it
  gets back (127) also means "allow": every guard is off (ADR 0064).
- The hooks set `PATH=/usr/bin:/bin` before any command (ADR 0067), so
  `python3` (3.11 or newer, with PyYAML), `jq` and `git` must be there;
  bootstrap checks that `python3`. On a Mac `/usr/bin` has
  no `jq` and only Apple's Python 3.9 stub, and Homebrew's tools are not
  seen.
- macOS: `readlink -f` (bootstrap and two hooks) needs macOS 12.3 or later,
  and the weekly usage report's timer uses systemd, which macOS lacks.
- macOS ships no `timeout`. `guard-paths` and `guard-security` need
  `/usr/bin/timeout` and refuse every call they match without it (ADR 0110).
  This fails closed.
- macOS: an autonomous plan run never gets an E20 pass. The session-mode
  hook's recorder needs GNU `mv -T`, `setsid` and `timeout` under
  `/usr/bin:/bin`, which macOS does not ship. This fails closed: once the
  E21 guards land they refuse every write in such a run
  (docs/adr/0063-the-plan-run-enforcement-gate.md, Consequences).
  Interactive sessions are unaffected.
- Native Windows: creating symlinks needs Developer Mode or administrator
  rights; Git for Windows defaults to `core.symlinks=false`, and Git Bash's
  `ln -s` copies by default, so the linked hooks directory would become a
  frozen copy; the hooks are bash; there is no systemd. WSL behaves as
  Linux and is expected to work, but is untested.

## Secrets in written content

No hook scans what a session writes for secret-shaped content. guard-secrets
did, and was dropped (docs/adr/0095-drop-guard-secrets.md): the machines hold
no keys to leak, and GitGuardian scans every PR commit on the server.
guard-paths still refuses the file tools every credential file, and Bash the
login stores in the home directory (`~/.ssh`, `~/.config/gh`, Claude's login
and the like). **Bash commands can read and write a project's `.env`, key
files, `secrets/` and `.git/`**
(docs/adr/0111-bash-is-refused-only-the-login-stores.md).

The instance's private pattern file (`guards.secrets_patterns` in
`instance.json`, written to `TRIMTAB_SECRET_PATTERNS` by bootstrap, one
`<ERE><TAB><label>` per line) is still read by `trimtab scrub`, and
guard-paths protects it from edits. `guards.secrets_packs` is accepted and
ignored.

## Running the tests

From the root of this checkout:

```bash
env -u TRIMTAB_INSTANCE python3 tests/trimtab/parallel_suite.py
```

This runs each `tests/trimtab/test_*.py` module in its own process, one per
core (`--jobs N` to change that), checks that the tests that ran add up to
unittest's own count, and prints every failed module's output with the reason
(ADR 0087, `docs/adr/0087-unit-suite-runs-one-process-per-module.md`).
The serial command below runs the same tests in one process. It is slower, and
is the one to use when you need a single traceback stream or a debugger. Its
verdict is the same except that the runner also fails a module in which no test
was seen to pass (every test it ran was skipped), which the serial command
passes:

```bash
env -u TRIMTAB_INSTANCE python3 -m unittest discover -s tests/trimtab -q
```

Expected from either: `OK (skipped=4)`. The four skips are the *instance checks*: they
check an instance's own doctrine against its generated registry, and the
base has no `rules/`, so they skip here whether the variable is unset or
set. Any other skip, error or failure is a real problem. The variable is
unset so that the result does not depend on the shell or session it runs
in.

The guard matrix and the usage-report tests:

```bash
./tests/guard-tests.sh hooks
./tests/rule-usage-tests.sh
```

`guard-tests.sh` prints one `PASS` or `FAIL` line per case; none may fail.
Its guard-github cases run one per core. Set `GUARD_TESTS_JOBS=1` to run them
one by one, for example to tell a race from a real failure (ADR 0087,
amendment 2026-12-02).
One known gap: its `rules frontmatter` section checks an instance's
`rules/*.md`, and in the base, which has none, it errors and the script
reports one failure. Every guard case passes.
`tests/bootstrap-env-tests.sh` runs bootstrap into a temporary config
directory and checks the environment it writes.

Every suite in one command:

```bash
./tests/all-tests.sh
```

It runs the unit, bootstrap and rule-usage suites together, then
`guard-tests.sh` alone, because the guard matrix's timed cases must not share
the machine. It prints one line per suite and the full output of any that
failed, and exits 1 if any did (ADR 0087, amendment 2026-12-02, "all suites").

The package needs Python 3.11 or later (the installer refuses older) and PyYAML installed system-wide (for
example `apt install python3-yaml`): the CLI and the hooks run `python3 -I`, which ignores user site-packages and
`PYTHONPATH`, and the installer refuses a PyYAML it can reach only there. The guards need bash 4 or later,
`grep`, and `jq` or `python3`; `guard-github` needs `python3` 3.11 or later and blocks any command naming GitHub
without it.

## Contributing

There is no project instruction file in this repository yet; these notes
stand in for one.

- Open pull requests as drafts, and mark them ready when the branch is
  final.
- Nothing in this repository may name a deployment: no repository names
  other than this one, no home paths, no email addresses, no routine or
  environment IDs. Test fixtures use placeholders (`owner/repo`).
- Cite decisions by this repository's ADRs in `docs/adr/`, never by an
  instance's ADRs, plans or specs; where no ADR here records a decision,
  state the reason in place. Text read inside another repository
  (`agents/`, `commands/`, `skills/`, `templates/`, `routines/templates/`,
  CLI output)
  writes `trimtab-core ADR NNNN`, because that repository numbers its own
  ADRs; elsewhere, write `ADR NNNN` or the ADR's full file name.
  `tests/trimtab/test_doc_references.py` checks the numbers and paths.
- New code uses the Python standard library; PyYAML stays the only runtime
  dependency.
- Unit tests are hermetic and deterministic: fixture instances in a
  temporary directory, no network.
- Errors are typed. Guards fail closed: the blocking guards block, and
  `guard-mcp` asks the operator; for the pull-request writes of ADR 0038
  an argument it cannot read denies; and for `set_monitor` it denies: a
  missing
  recorder, `python3` or session list, or one it cannot trust, records
  nothing and denies. The recorder itself never blocks. The two policy hooks
  (`doctrine-drift`, `pr-body-check`) fail open with a message.
- A change to a guard comes with cases in `tests/guard-tests.sh`, including
  the case that must still be blocked, or for `guard-mcp`, asked (denied,
  for `set_monitor` and the ADR 0038 writes).

## Licence

MIT. See [LICENSE](LICENSE).
