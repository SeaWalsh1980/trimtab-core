# 0103. guard-paths is registered for Skill calls, and a test ties the manifest to the base settings

## Status

Proposed (2026-12-20). Accepted when the PR that adds it merges. Completes ADR 0063 Amendment 3 (commit `8ce3dbd`);
it rewrites nothing.

## Context

`trimtab/enforcement/manifest.json` lists `guard-paths.sh` on `PreToolUse Skill` (E23) and `PostToolUse Skill` (E11,
the review-round recorder). `hooks/guard-paths.sh` handles both events. `settings.base.json` registered neither: its
only `Skill` entries were `rule-usage.sh` (PreToolUse). The gate's liveness check (`gate._registers`) wants an entry
whose matcher equals the manifest's exactly and whose command is `"$HOME/.claude/hooks/guard-paths.sh"`, so on the dev
machine E11, E13, E21 and E23 failed with `guard-paths.sh is not live: settings.json does not register it for ...`,
and `trimtab check-enforcement` for ControlTower exited 1. Nothing tied the manifest to the base settings, so the gap
passed CI.

Registering a hook is a SEC-7 control change. The operator authorised both registrations by name: PostToolUse `Skill`
in the task, PreToolUse `Skill` in chat when the second gap was found.

## Decision

1. Add two `Skill` entries for `"$HOME/.claude/hooks/guard-paths.sh"`, timeout 10 (as the existing guard-paths
   entry): PreToolUse, placed beside `rule-usage.sh`; and PostToolUse. File order gives no sequencing: matching hooks
   run in parallel (ADR 0066), so neither entry runs before the other.
2. Add `tests/trimtab/test_enforcement_registration.py`. It derives every (file, event, matcher) from the manifest and
   requires `settings.base.json` to register each, using the gate's own `_registers`, so the test and the gate cannot
   disagree about what counts. A negative control removes each registration in turn and requires the check to name it.

## Options considered

- **Drop the manifest entries.** Rejected: E11's round recorder and E23's refusal would be unwired. The manifest is
  right and the settings are wrong.
- **Register PostToolUse only** (the first authorisation). Rejected: E23 stays red and the gate cannot exit 0.
- **Edit the installed `settings.json`.** Rejected: the base overwrites it at the next update, and the defect is
  upstream.
- **Reuse the existing PreToolUse guard-paths entry by widening its matcher to include `Skill`.** Rejected: the gate
  compares the matcher string exactly, and it does not cover PostToolUse.
- **Check only the two hooks by name.** Rejected: the next manifest entry with no registration would pass again.

## Consequences

- `guard-paths.sh` now runs on every Skill call, twice (a 10 s timeout each); the cost is one more process per call.
- Every Skill call, in every session, now starts python3 through the E11 branch. A missing python 3.11+ or an
  unreadable `hooks/run_module.py` makes the hook exit 2, which blocks all Skill use, not only review passes.
  Accepted: it fails closed.
- The autonomous gate stage and the E11 recorder stage run in sequence inside one 10 s hook timeout, and a hook killed
  by its timeout is non-blocking. They now share one budget: each stage's `timeout` is 9 s less the shell's age
  (`$SECONDS`), never under 1 s, so a slow gate leaves the recorder a shorter bound and the recorder's kill exits
  non-zero, which blocks. Measured only as the bound passed to `timeout` (9 s at the start of the hook); no test
  stages a slow gate. `$SECONDS` counts whole seconds, so the total can overrun 9 s by under a second, still inside 10 s.
- Because the two PreToolUse Skill hooks run in parallel, `rule-usage.sh` may log a Skill call that `guard-paths.sh`
  refuses. Accepted: the log is advisory and the refusal still blocks the call.
- Adding a manifest hook without a base registration fails CI.
- `tests/guard-tests.sh` now judges the broad guard-paths entry apart from `Skill` and requires exactly one `Skill`
  entry, timeout 10, per event, because the gate needs that separate entry. The base branch's copy still asserts one
  entry in all, so `lint-test`'s base-expectation steps go red on this PR by design (ADR 0054); a human merges over it.
- The test imports a private gate helper; a rename in `gate.py` breaks it loudly, which is intended.
- After merge the install must be refreshed (`update.sh`) for the registrations to become live.
