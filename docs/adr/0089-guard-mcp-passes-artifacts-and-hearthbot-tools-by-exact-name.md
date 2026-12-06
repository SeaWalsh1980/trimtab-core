# 0089. guard-mcp passes two artifacts reads and two hearthbot tools by exact full name

## Status

Accepted (2026-12-06). The operator authorised it in an interactive session:
these four tools, by exact name, on two lists. It adds two lists after the
lists of ADR 0087, using the same literal comparison. ADR 0013, 0027, 0084 and
0087 are unchanged.

## Context

These four MCP tools ask before every call:

- `mcp__claude-artifacts__db_get` reads a record from an artifact's database.
- `mcp__claude-artifacts__guide` returns the artifacts server's fixed
  guidance text.
- `mcp__hearthbot__no_reply_needed` marks a hearthbot message as needing no
  reply.
- `mcp__hearthbot__post_message` posts a message through hearthbot.

No name starts with a read verb (`db_get` puts the verb second), and none is
on a list. guard-mcp's final catch-all therefore returns `ask` for all four. A
hook `ask` overrides a settings allow (ADR 0084), so only the hook can remove
the prompt.

The operator uses these tools often. ADR 0013 rejected asking on every call
because the prompts train approval without reading.

## Decision

guard-mcp passes the four names by exact full name. They sit on two arrays,
checked right after `SESSION_MESSAGE_ALLOW` with the same quoted literal
comparison:

- `ARTIFACTS_READ_ALLOW`: `mcp__claude-artifacts__db_get`,
  `mcp__claude-artifacts__guide`
- `HEARTHBOT_ALLOW`: `mcp__hearthbot__no_reply_needed`,
  `mcp__hearthbot__post_message`

The header comment's check order names both lists. Every other tool on either
server falls through to the existing classification: it passes if its name
starts with a read verb and asks otherwise. That covers `db_write`,
`publish_version`, `delete_artifact` and any other hearthbot write.

`tests/guard-tests.sh` pins both lists and tests that each name passes. It
also tests that a suffix, a run-on suffix, a server prefix, a case change and
the same tool on another server still ask, and that writes left off the lists
ask.

## Options considered

- **Pass the whole server (`mcp__hearthbot__*`).** Rejected. That was the
  first request. A glob would pass every hearthbot tool, including any added
  later, with no review. Every pass guard-mcp makes is by exact name (ADR
  0027: "never a prefix or a glob"), so a new tool asks until someone lists
  it.
- **One list holding all four.** Rejected. The artifacts tools only read, and
  `post_message` sends. Separate lists let the hearthbot pass be reverted
  alone, as ADR 0084 and 0087 did.
- **Add the artifacts reads to `TOOL_READ_ALLOW`.** Rejected. That list
  matches the `<tool>` part on any server. `guide` and `db_get` are generic
  names, and on another server either could write.
- **Rely on settings allow rules.** Rejected. A hook `ask` overrides them (ADR
  0084).
- **Export `HOOK_ALLOW_MCP=1`.** Rejected. It turns off the whole MCP guard,
  including the merge and approval denies (ADR 0038).
- **Keep the prompts.** Rejected, because of the approval-fatigue cost above.

## Consequences

- guard-mcp no longer prompts for these four tools.
- **Accepted risk: `post_message`.** A session that untrusted content has
  steered can post a message through hearthbot, and no hook prompt appears
  first. The agent's own rules still require a confirmation in chat before it
  sends a message for the user, but nothing enforces that rule. Who a message
  can reach depends on how hearthbot is configured, and this record has not
  checked that.
- **Accepted risk: `no_reply_needed`.** A session can mark a message as
  needing no reply, which can hide a message from the operator's queue.
  Unverified: whether hearthbot can undo it.
- `db_get` returns whatever an artifact's database holds, possibly data that
  other people wrote. Its output is still untrusted content.
- The tests bind the server names `claude-artifacts` and `hearthbot`. A
  deployment that names either server differently asks again until the list is
  updated. That fails safe.
- Once this merges, run `bootstrap.sh` again to install the hook.

## Measurements

None. The behaviour depends on the name alone, and `tests/guard-tests.sh`
covers it. `main`'s guard tests, run against this change's hooks (CI's
base-matrix step), pass unchanged.
