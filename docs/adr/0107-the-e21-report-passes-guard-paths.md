# 0107. The E21 report passes guard-paths

## Status

Proposed (2026-12-21); accepted on merge. Amends ADR 0063 §3 (E21) and narrows ADR 0097's strict scan by one
word. Not a security control (SEC-7): `hooks/guard-paths.sh` is harness, changed under HOOK_ALLOW_HARNESS=1.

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

- `plan_gate.decide` answers `REPORT` (exit 3) for the report command, whether or not the gate holds. Every other
  answer is unchanged: 0 allowed, 2 refused, anything else a fault that refuses.
- On `REPORT`, guard-paths spares the command's **first word only** from the strict control-plane scan: the
  whole-string scan reads the command without it, and the token loop skips the first token when it is that word.
  The deny lists (secrets, credential stores) and the guard-disabling scan still read the whole command, and the
  options' values still meet the control-plane scan.
- The judgement of what the report is stays in one place, `plan_gate.reports_only`: the first word must resolve
  to the installed `bin/trimtab`, the second be `check-enforcement`, and only that subcommand's own options and
  values follow, with no shell metacharacters. guard-paths does not re-derive it.
- A command whose first word is not plain text at its start (a leading space, a quoted path) is spared nothing,
  so it is refused as before (fail closed).

## Options considered

| Option | Why it lost |
|---|---|
| **`plan_gate` names the report; guard-paths spares its first word** (chosen) | — |
| Match the report's path in guard-paths itself | Two definitions of the one allowed command, in Python and in bash, free to drift; the bash one would have to re-resolve links that `reports_only` already resolves |
| Drop `bin/` from the strict scan | Widens the scan for every command, not the one E21 names |
| Change the E21 message to name a path outside the control plane | There is none: the installed binary is the control plane's, and a copy elsewhere is what `reports_only` exists to refuse |
| Let the report through guard-paths whole on `REPORT` (exit early) | Its option values would skip the deny lists and the control-plane scan; only the first word needs sparing |

## Consequences

- A blocked run can run the E21 report and read which row is not shown, before and after the gate passes.
- One more exit code crosses the adapter boundary. An older guard-paths reads 3 as a fault and refuses, which is
  the behaviour before this change; a lock bump ships both halves together.
- The guard-started recorder still has no time bound of its own (the SessionStart one has 300 s). A hung fetch
  holds the cache lock and stops later recorders. Left for a follow-up.
