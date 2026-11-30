# 0084. guard-mcp passes mcp__ccd_session__start_session by exact full name

## Status

Proposed (2026-11-30). Amends ADR 0027
(`docs/adr/0027-guard-mcp-passes-desktop-app-tools-by-exact-name.md`) by
adding a list beside its own; the rest of 0027 and of ADR 0013 stands. Not
accepted until the operator merges it.

## Context

The instance's settings already allow `mcp__ccd_session__start_session`
(`settings.instance.json`), yet the desktop app still prompts every time
Claude starts a session. guard-mcp returns `ask` for the tool: it is not on
`CCD_ALLOW`, it has no read verb, and it falls to the final catch-all. A hook
`ask` overrides a settings allow (ADR 0027, amendment), so the allow rule
never takes effect.

The tool opens a new session with a brief the caller writes. That differs
from the tools on `CCD_ALLOW`, which only drive the app's UI or read its
state, and ADR 0034 (amendment 2026-10-18) kept `send_message` off its list
for a related reason: text can carry instructions into a session the operator
does not watch.

## Decision

guard-mcp passes `mcp__ccd_session__start_session` by exact full name, on a
new array `SESSION_START_ALLOW`, checked right after the `CCD_ALLOW` loop with
the same literal string comparison. Nothing else in the hook changes. The
header comment's check order names the new check.

The tests pin the list (`pin_list SESSION_START_ALLOW`), test the pass, and
test that a suffix, a run-on suffix, a server prefix and a case change still
ask. `send_message` into an existing session still asks.

## Options considered

- **Add it to `CCD_ALLOW`.** Rejected. That list means "drives the app's UI or
  reads its state", the same reason ADR 0034 kept `send_message` off it. A
  separate list keeps that meaning true and makes this decision easy to find
  and to revert alone.
- **Rely on the settings allow rule alone.** Rejected. It is already in place
  and does not work: a hook `ask` overrides a settings allow, so only the hook
  can lift the prompt.
- **Export `HOOK_ALLOW_MCP=1`.** Rejected. It turns off the whole MCP guard,
  including the denies for merges, approvals and thread resolution (ADR 0038),
  to remove one prompt.
- **Keep the prompt.** Rejected, though it is the safe option. The operator
  sees a prompt on every session start, which trains approval without reading
  (the outcome ADR 0013 rejected "ask on every MCP call" for), and an
  operator-approved plan cannot start its next session unattended.

## Consequences

- No prompt from guard-mcp when Claude starts a session.
- **Accepted risk.** Untrusted text that steers a session (a document, an
  issue, a tool result) can make it start another session with a brief the
  text chose. The new session runs at or below the caller's permission mode,
  and its own hooks and guards apply. `send_message` into an existing session
  still asks, so an already-running session is not steered silently. The
  operator accepts that a freshly started session with a chosen brief is not
  gated by a prompt.
- The desktop app may still prompt on its own, as it does for `set_monitor`.
  Unverified: this record changes what guard-mcp answers, and has not been
  observed in the app.
- One more exact-name list to keep in step with the app's tool names: a rename
  asks again until the list is updated, which fails safe.

## Measurements

None. The behaviour is by name and is covered by `tests/guard-tests.sh`.
