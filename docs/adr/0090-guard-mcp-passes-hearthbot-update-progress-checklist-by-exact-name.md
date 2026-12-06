# 0090. guard-mcp passes hearthbot's update_progress_checklist by exact full name

## Status

Accepted (2026-12-06). The operator authorised it in an interactive session:
this one name, by exact full name, on the existing `HEARTHBOT_ALLOW` list. It
extends ADR 0089 and leaves it unchanged. ADR 0013, 0027, 0084, 0087 and 0089
are unchanged.

## Context

`mcp__hearthbot__update_progress_checklist` asks before every call. Its name
does not start with a read verb and it is on no list, so guard-mcp's final
catch-all returns `ask`. A hook `ask` overrides a settings allow (ADR 0084), so
only the hook can remove the prompt.

ADR 0089 put the other two hearthbot tools the operator uses
(`no_reply_needed`, `post_message`) on `HEARTHBOT_ALLOW`. This tool is the
third of the set. The operator's reason is the one in ADR 0013: asking on
every call trains approval without reading.

## Decision

guard-mcp passes `mcp__hearthbot__update_progress_checklist` by exact full
name. It is added to `HEARTHBOT_ALLOW`, checked with the same quoted literal
comparison as the other two. The header comment's check order names it.

Every other hearthbot tool is unchanged: it passes if its name starts with a
read verb and asks otherwise.

`tests/guard-tests.sh` adds the name to `HEARTHBOT_PASS`, so the pass test and
`pin_list HEARTHBOT_ALLOW` cover it. A near-miss test (`...checklists`, a
trailing `s`) still asks.

## Options considered

- **Pass the whole server (`mcp__hearthbot__*`).** Rejected, as in ADR 0089. A
  glob would pass every hearthbot tool, including any added later, with no
  review (ADR 0027: "never a prefix or a glob").
- **A separate list for this tool.** Rejected. It is the same server and the
  same class of use as the other two, and one list reverts all three together
  or one name alone by deleting a line.
- **Add it to `TOOL_READ_ALLOW`.** Rejected. That list matches the `<tool>`
  part on any server, and the name is not a read.
- **Rely on settings allow rules.** Rejected. A hook `ask` overrides them (ADR
  0084).
- **Export `HOOK_ALLOW_MCP=1`.** Rejected. It turns off the whole MCP guard,
  including the merge and approval denies (ADR 0038).
- **Keep the prompt.** Rejected, because of the approval-fatigue cost above.

## Consequences

- guard-mcp no longer prompts for this tool.
- **What the tool can reach was not established.** The operator described the
  three hearthbot tools (`update_progress_checklist`, `post_message`,
  `no_reply_needed`) as MCP permissions for projects and authorised the
  addition. They did not say what `update_progress_checklist` writes, who can
  see the result, whether it can act outside the calling project, or whether
  it can delete or overwrite content. Nothing here was tested, and nothing is
  inferred from the name.
- **Accepted risk.** The name goes on the list with that reach unknown. A
  steered session can call the tool with no hook prompt. ADR 0089's account of
  `post_message` (private, same-project) does not carry over to this tool.
- **Follow-up.** When the reach is known, amend this record by a new ADR that
  supersedes this section, and take the name off the list if it can act
  outside the calling project.
- The tests bind the server name `hearthbot`. A deployment that names it
  differently asks again until the list is updated. That fails safe.
- Once this merges, run `bootstrap.sh` again to install the hook.

## Measurements

None. The behaviour depends on the name alone, and `tests/guard-tests.sh`
covers it. `bash tests/guard-tests.sh hooks` passes with this change.
