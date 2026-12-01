# 0087. guard-mcp passes archive_session and send_message by exact full name

## Status

Proposed (2026-12-01). Amends ADR 0027
(`docs/adr/0027-guard-mcp-passes-desktop-app-tools-by-exact-name.md`) by
adding two lists beside its own. Supersedes the amendment of 2026-10-18 to
ADR 0034
(`docs/adr/0034-guard-mcp-passes-pr-workflow-writes-by-exact-name.md#amendment-2026-10-18`),
which made `mcp__ccd_session_mgmt__send_message` ask again. The rest of 0027,
0034 and ADR 0013 stands. Not accepted until the operator merges it.

## Context

The operator works across several desktop sessions at once. Two app tools
prompt on every call:

- `mcp__ccd_session_mgmt__archive_session` takes a finished session out of
  the sidebar. A session that has finished its work archives itself or the
  sessions it started. `mcp__ccd_session_mgmt__unarchive_session` brings an
  archived session back.
- `mcp__ccd_session_mgmt__send_message` posts a message into another desktop
  session. A session sends it to hand work to, answer or report to a sibling
  it started.

Neither name starts with a read verb, and neither is on any list, so guard-mcp
returns `ask` for both from its final catch-all. A hook `ask` overrides a
settings allow (ADR 0027, amendment; ADR 0084), so no settings rule can lift
the prompt. Only the hook can.

The prompts come many times a day and train approval without reading. ADR
0013 rejected "ask on every MCP call" for exactly that outcome.

ADR 0034's amendment of 2026-10-18 put `send_message` back to asking. Its
reason: a session that has read hostile content can pass instructions into a
sibling session without the operator seeing them. The worst receiver is one
the operator launched elevated (a `HOOK_ALLOW_*` override exported) or in a
higher permission mode. That reasoning is unchanged; the operator now weighs
it differently (see Consequences).

## Decision

guard-mcp passes two names by exact full name, each on its own array, checked
right after `SESSION_START_ALLOW` with the same literal string comparison:

- `SESSION_ARCHIVE_ALLOW`: `mcp__ccd_session_mgmt__archive_session`
- `SESSION_MESSAGE_ALLOW`: `mcp__ccd_session_mgmt__send_message`

Nothing else in the hook changes. The header comment's check order names both
checks. `unarchive_session`, `delete_session`, `stop_session`,
`clear_session`, `detach_session` and the `set_session_*` tools still ask.
`send_message` on any other server (for example `claude-code-remote`) still
asks, because the lists are by full name.

The tests pin both lists, test each pass, and test that a suffix, a run-on
suffix, a server prefix and a case change still ask. `send_message` leaves the
off-list app tools that are pinned as asking. The other session tools stay
pinned as asking, including `delete_session` and `unarchive_session`.

The instance's settings need a matching `permissions.allow` entry for each
name only if Claude Code still prompts once the hook passes the call. That is
checked after this lands (see Consequences). Neither entry belongs in the
base.

## Options considered

- **Add both to `CCD_ALLOW`.** Rejected. That list means "drives the app's UI
  or reads its state". Archiving changes another session's state, and a
  message starts work in one. ADR 0034 kept `send_message` off it for that
  reason.
- **One list holding both.** Rejected. The two decisions carry different
  risks. `send_message` reverses an accepted amendment, and the operator may
  want to revert it alone. One list per decision keeps that a one-line change,
  as ADR 0084 did for `start_session`.
- **Pass `send_message` only to sessions the sender started.** Rejected, as in
  ADR 0034's amendment: what matters is the receiving session's elevation, and
  guard-mcp cannot see it. A started-sessions record (as ADR 0028 keeps for
  PRs) would not help either: a session the caller started can itself be
  elevated.
- **Gate `send_message` on its argument keys, as `PR_EDIT` does.** Rejected.
  The risk is in the message text, a free-text field every call must carry.
  A key allowlist cannot narrow what the text says, so the gate would add
  code and tests without reducing the exposure. `PR_EDIT` gating works
  because there the dangerous effects (close, retarget) sit in separate keys.
  For the same reason `archive_session` is not argument-gated: its only
  effect is the archive itself.
- **Pass `archive_session` only for sessions the sender started.** Rejected
  for now. guard-mcp would need a record of started sessions, as
  `pr-monitor-record.sh` keeps for PRs (ADR 0028). An archive is reversible,
  which does not justify that machinery.
- **Rely on settings allow rules alone.** Rejected. A hook `ask` overrides
  them (ADR 0084).
- **Export `HOOK_ALLOW_MCP=1`.** Rejected. It turns off the whole MCP guard,
  including the denies for merges, approvals and thread resolution (ADR 0038),
  to remove two prompts.
- **Keep both prompts.** Rejected, though it is the safe option, for the
  approval-without-reading cost above.

## Consequences

- No prompt from guard-mcp when a session archives a session or messages a
  sibling.
- **Accepted risk: archive.** A session can archive any session by id, not
  only those it started, including one the operator is using. It is
  reversible with `unarchive_session`, which still asks. Unverified: whether
  archiving a running session also stops it.
- **Accepted risk: send_message (reverses ADR 0034's amendment).** Untrusted
  text that steers one session (a PR comment, a web page, a vendor payload)
  can make it send instructions into a sibling session, and the operator
  does not see them. The receiving session is told the message is not from
  the operator, and its own hooks and guards apply. The residual risk is a
  receiver launched elevated or in a higher permission mode: a normal session
  could ask it to change a control. The operator accepts that risk, and
  mitigates it by not running other sessions beside an elevated one. That
  mitigation is held by practice, not enforced.
- CI's base-matrix step (`tests/base-guard-tests.sh`) runs `main`'s guard
  tests against this change's hooks. It goes red on this pull request: two of
  `main`'s tests expect `send_message` to ask. That is by design, as in ADR
  0034's amendment, and a human merges over it. Once merged, `main`'s tests
  are this change's, and the step is green again. No workflow change is
  needed.
- The human checkpoint ADR 0034's amendment added for sibling messages is
  removed. This is the decision itself, recorded here for visibility.
- The desktop app or Claude Code may still prompt once the hook passes. This
  is unverified until observed after bootstrap. If they do, the instance adds
  `permissions.allow` entries for the two names in `settings.instance.json`.
- Two more exact-name lists to keep in step with the app's tool names. A
  rename asks again until the list is updated, which fails safe.

## Measurements

None. The behaviour is by name and is covered by `tests/guard-tests.sh`.
