# 0091. guard-mcp passes bind_pr, trelloReadCard and message_coordinator

## Status

Accepted (2026-12-10). The operator authorised it in an interactive session.
The authorisation names three names and three lists:

- `mcp__ccd_pr__bind_pr`, by exact full name, on `CCD_ALLOW`;
- `trelloReadCard`, by `<tool>` part on any server, on `TOOL_READ_ALLOW`;
- `mcp__hearthbot__message_coordinator`, by exact full name, on
  `HEARTHBOT_ALLOW`.

This record reverses one rejection in ADR 0027 (`bind_pr`). ADR 0027 carries
a forward link to it and is otherwise unchanged. ADR 0013, 0028, 0089 and 0090
are unchanged.

## Context

All three tools ask before every call. No name starts with a read verb, and
none is on a list, so guard-mcp's final catch-all returns `ask`. A hook `ask`
overrides a settings allow (ADR 0084), so only the hook can remove the
prompt. The operator uses all three often. ADR 0013 rejected asking on every
call, because the prompts train approval without reading.

- **`bind_pr`** binds the session to a PR by URL, which also restores one
  the operator dismissed. ADR 0027 kept it off `CCD_ALLOW` for one reason:
  `set_monitor` then passed for any bound PR. A session steered by text in a
  PR or issue could therefore bind another PR and switch Auto-fix on for it,
  with no prompt. ADR 0028 has since changed `set_monitor`. It passes
  `auto_fix` or `address_comments` only for a PR the session created, as
  recorded by `pr-monitor-record.sh`, and it denies them for any other PR,
  bound or not. Binding no longer widens what Auto-fix can reach, so the
  reason for the rejection no longer holds.
- **`trelloReadCard`** reads a Trello card. The `<tool>` part is camelCase
  with the product first, so the read-verb check does not match it. The
  connector has been seen under two server names, `claude_ai_Trello` and a
  per-deployment id (`4eaf5c02-…`). Matching on the `<tool>` part covers
  both, as `run-analytics-query` does for Shopify (ADR 0013, amendment
  2026-12-02).
- **`message_coordinator`** is a hearthbot tool. The operator described the
  hearthbot tools as project MCPs and allowed this one.

## Decision

- `mcp__ccd_pr__bind_pr` joins `CCD_ALLOW`, compared as a quoted literal.
- `trelloReadCard` joins `TOOL_READ_ALLOW`. It matches the exact `<tool>`
  part on any server, case-sensitive, and is never a suffix or prefix
  match. It carries no secret word, so the list's secret-word test still
  passes.
- `mcp__hearthbot__message_coordinator` joins `HEARTHBOT_ALLOW`, compared as
  a quoted literal.

The header comment's check order names the hearthbot addition. Everything
else is unchanged. Every other `ccd_pr`, Trello and hearthbot tool falls
through to the existing classification: it passes if its name starts with a
read verb and asks otherwise. That covers `set_auto_merge`,
`trelloWriteCard`, `trelloReadBoard` and any other hearthbot write.

`tests/guard-tests.sh` covers each change:

- `bind_pr` moves from the still-asks loop into `CCD_PASS`.
- `trelloReadCard` joins `TOOL_READ_PASS`, with pass cases on both server
  names. Near-miss asks cover a suffix, a prefix and a case change, plus
  `trelloWriteCard` and `trelloReadBoard`.
- `message_coordinator` joins `HEARTHBOT_PASS`. Near-miss asks cover a
  trailing `s` and the same tool on another server.
- `pin_list` binds each list to its tested names.

## Options considered

- **Keep `bind_pr` asking, as ADR 0027 decided.** Rejected. ADR 0028 removed
  the risk that decision rested on, and the prompt keeps the
  approval-fatigue cost.
- **Pass `bind_pr` with an argument check (only PRs the session created).**
  Rejected. The app binds PRs by itself from links and calls in the session
  (ADR 0027), so a check on `bind_pr` would not confine what is bound. Since
  ADR 0028, Auto-fix is confined where it is acted on, not where it is bound.
- **Pass `trelloReadCard` by exact full name.** Rejected by the operator.
  The server part is a per-deployment id and has already appeared under two
  names. A full-name pass would ask again on each rename.
- **Pass every `trelloRead*` tool.** Rejected. A prefix pass is never used
  (ADR 0027), and only `trelloReadCard` was asked for. The others still ask.
- **Pass the whole hearthbot server (`mcp__hearthbot__*`).** Rejected, as in
  ADR 0089: a glob passes tools added later with no review.
- **Export `HOOK_ALLOW_MCP=1`.** Rejected. It turns off the whole MCP guard,
  including the merge and approval denies (ADR 0038).
- **Rely on settings allow rules.** Rejected. A hook `ask` overrides them
  (ADR 0084).

## Consequences

- guard-mcp no longer prompts for these three tools.
- **`bind_pr`.** A steered session can bind any PR to itself, or restore one
  the operator dismissed, with no prompt. The app then shows that PR and
  may deliver its activity into the session. That activity is untrusted
  text, as it already is for PRs the app binds by itself. Auto-fix on that
  PR is still denied (ADR 0028). If `set_monitor`'s own-PR check is ever
  loosened, take `bind_pr` off the list.
- **`trelloReadCard`.** A card's text, comments and attachments come from
  whoever can edit the board, so its output is untrusted content. Because
  the match is by `<tool>` part, a tool of the same name on any other server
  also passes. That is the accepted cost of the per-deployment server id,
  the same cost as `run-analytics-query`.
- **What `message_coordinator` can reach was not established.** The operator
  stated that the hearthbot tools are project MCPs and allowed this one. The
  record does not say whom the coordinator is, what it does with a message,
  or whether it can act outside the calling project. Nothing was tested,
  and nothing is inferred from the name. **Accepted risk:** a steered session
  can send the coordinator any text with no prompt. If the coordinator can
  act on messages, or reach beyond the operator's own project, take this
  name off the list.
- The tests bind the server names `ccd_pr` and `hearthbot`. A deployment
  that names either differently asks again until the list is updated, which
  fails safe.
- Once this merges, run `bootstrap.sh` again to install the hook.

## Measurements

None. The behaviour depends on the name alone, and `tests/guard-tests.sh`
covers it: 1848 pass, 0 fail, run locally against this change's hooks.
