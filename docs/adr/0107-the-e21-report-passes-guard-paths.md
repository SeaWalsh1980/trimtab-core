# 0107. The E21 report passes guard-paths

## Status

Proposed (2026-12-21); accepted on merge. Amends ADR 0063 §2-§3 (the pass cache's name and E21) and narrows
ADR 0097's strict scan by one word. Revised after review round 1 (2026-12-22, below). Not a security control (SEC-7): `hooks/guard-paths.sh` is harness, changed under HOOK_ALLOW_HARNESS=1.

## Context

ControlTower's plan 0010 stopped before any work, on two faults in E21 (ADR 0063 §3).

1. **The guard-started recorder wrote nothing.** `guardgate.start_recorder` ran
   `enforcement_record <project>` with no `record` subcommand. The module's entry read the project as a
   subcommand, failed its shape check and exited 0 with no pass and no status line. Only the SessionStart
   recorder (`session-mode.sh`, which names `record`) ever wrote a pass. A plan item's worktree keys a pass of
   its own (its `.claude/settings*.json` differ from the main checkout's git-ignored `settings.local.json`), so
   it waited for a pass that could never come. The existing test faked the process launch and checked only that
   the module name was in its argv. This is a bug, fixed in place; it needs no decision and is recorded here only
   as context.
2. **The one command E21 leaves could not run.** While the gate fails, E21 allows only the installed
   `bin/trimtab check-enforcement`, named by its path, and its message says so. `plan_gate` allowed it, but
   guard-paths then ran the autonomous run's strict control-plane scan (ADR 0097) over the whole command and
   refused its first word: the installed binary is under `~/.claude/bin`, part of the live control plane. A
   blocked run could not ask why it was blocked.

## Decision

### The recorder a guard starts

- It runs `record`, as the SessionStart recorder does, under the same bound (`timeout -k 5 300`), so a hung fetch
  cannot hold the cache lock for good.
- **A pass belongs to a repository and a checkout.** The cache file is named by the SHA-256 of the repository and
  the checkout's real path, and the pass records its checkout (cache schema 5). ADR 0063 §2 named it by the
  repository alone; the install digest reads the checkout's own `.claude/settings*.json`, so a worktree and the
  main checkout need different passes, and each one's recorder removed the other's.
- **A guard starts a recorder only when the pass is stale or missing.** `gate.pass_state` answers `holds`,
  `stale` (no pass for this checkout, or one for another key) or `unknown-key` (the current key could not be built:
  an `ls-remote` that failed or timed out, an install that cannot be read). Only `holds` lets a call through. On
  `unknown-key` the guard says so on stderr and starts nothing: a recorder clears the checkout's pass before it
  reads anything, so one started then would destroy a pass that may still hold, on the same failing network.

### The report

- `plan_gate.decide` answers `REPORT` (exit 3) for the report command, whether or not the gate holds, and its
  entry prints the fixed line `trimtab-e21-report` on stdout with it. guard-paths takes `REPORT` only with both:
  an exit 3 from anything else (the interpreter, the loader, `timeout`) prints no such line and is a fault. Every
  other answer is unchanged: 0 allowed, 2 refused, anything else a fault that refuses.
- On `REPORT`, guard-paths spares the command's **first word only** from the strict control-plane scan: the
  whole-string scan reads the command without it, and the token loop skips the first token when it is that word.
  The deny lists (secrets, credential stores) and the guard-disabling scan still read the whole command, and the
  options' values still meet the control-plane scan.
- The judgement of what the report is stays in one place, `plan_gate.reports_only`: the first word must resolve
  to the installed `bin/trimtab`, the second be `check-enforcement`, and only that subcommand's own options and
  values follow, with no shell metacharacters. guard-paths does not re-derive it.
- The first word ends at any whitespace, as `shlex` ends it in `reports_only` (a tab included). A command whose
  first word is not plain text at its start (leading whitespace, a quote or a backslash in it) is spared nothing,
  so it is refused as before (fail closed).
- Under `HOOK_ALLOW_HARNESS=1` E21 does not run, so nothing names the command the report and an autonomous run's
  strict scan reads it whole: the report named through the live `bin/` is refused there. The override is for
  harness development, not for plan runs; a test pins the refusal.

## Options considered

| Option | Why it lost |
|---|---|
| **`plan_gate` names the report; guard-paths spares its first word** (chosen) | — |
| Match the report's path in guard-paths itself | Two definitions of the one allowed command, in Python and in bash, free to drift; the bash one would have to re-resolve links that `reports_only` already resolves |
| Drop `bin/` from the strict scan | Widens the scan for every command, not the one E21 names |
| Change the E21 message to name a path outside the control plane | There is none: the installed binary is the control plane's, and a copy elsewhere is what `reports_only` exists to refuse |
| Let the report through guard-paths whole on `REPORT` (exit early) | Its option values would skip the deny lists and the control-plane scan; only the first word needs sparing |
| An exit code alone for `REPORT` | Any process on the way (interpreter, loader, `timeout`) can exit 3; the code with a fixed stdout line cannot come from them by accident (review round 1) |
| Make `reports_only` refuse any whitespace but single spaces | Two splitting rules to keep in step; splitting on any whitespace in bash matches `shlex` with one change (review round 1) |
| Keep one pass per repository, and let a recorder replace only a pass whose key matches its own | A run alternating between checkouts would still see one checkout's pass where it needs the other's, and be refused on every switch; the pass is the checkout's, so its name should be too (review round 1) |
| Start no recorder from a guard at all, only at session start | A merge to the default branch mid-run, or a worktree created mid-session, would stop the run until a new session (ADR 0063 §3 rejected this) |
| Let a recorder skip its clear when the cached pass still matches its own key | The recorder would have to read before it clears, and an interrupted recorder could then leave a pass it never judged; not starting it on an unknown key keeps the clear first (review round 1) |

## Consequences

- A blocked run can run the E21 report and read which row is not shown, before and after the gate passes.
- One more exit code crosses the adapter boundary. An older guard-paths reads 3 as a fault and refuses, which is
  the behaviour before this change; a lock bump ships both halves together.
- Each checkout of a project gets its own pass and its own recorder run, so a run that works in a new worktree
  pays one gate run (a fetch and every row) before its first write there. Passes named by repository alone, left
  by an older install, are never read and go at the next session start, which clears every pass.
- A run on a network that keeps failing `ls-remote` is refused until it recovers, and starts no recorder meanwhile;
  the guard's stderr names that case apart from a stale pass.
- Under `HOOK_ALLOW_HARNESS=1` the report is still refused in an autonomous run (above).

## Review round 1 (2026-12-22)

The first version (commits edceb10, df9bf3f) fixed both faults but switched on a recorder that had never run, and
review found what that exposed: the per-repository pass name made a worktree and the main checkout evict each
other's pass (code-review), a recorder started on a failed `ls-remote` cleared a valid pass (code-review), the
guard-started recorder had no time bound (silent-failure pass), and the report's first word was cut at a space only,
so a tab-separated report sent its option values past the whole-string scan (silent-failure pass, test pass and
code-review). The exit-3 ambiguity, the untested fail-closed cases and the untested `HOOK_ALLOW_HARNESS` case came
from the same round. Each is decided above; the rejected alternatives are in the table.
