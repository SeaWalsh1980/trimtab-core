# 0082. `session-command` is a base skill

## Status

Proposed. Drafted by an agent from a review of the change that adds `skills/session-command/`.
It becomes Accepted when the operator confirms or amends the reasons marked "to confirm" and the
change merges; the reasons are the operator's, not the agent's.

The skill's text was reviewed in rounds and fixed at its source in the instance, then simplified
there, and the simplified text was reviewed again: no CRITICAL or HIGH finding. Findings the review
left open on the skill's text (a `~/` path quoted so that it does not expand, the removed
`--force-with-lease` line, and smaller wording items) are fixed at the source and re-copied, or
accepted here, and they do not block this decision.

## Context

`session-command` writes the shell command and prompt an operator pastes into a terminal to start or
resume a Claude Code session, including a relaunch with a `HOOK_ALLOW_*` override exported at launch
after a guard refusal. It only writes text: it never runs the command, never exports an override
and never edits `machine.json`.

Until now it lived in an instance. Moving it into the base means every consumer's bootstrap links it
into `~/.claude/skills` (ADR [0050](0050-bootstrap-links-base-skills-one-by-one.md): one link per
base skill), so it reaches operators who do not run that instance.

The README says a base skill may carry the procedure an instance's rule requires, and that the rule
stays in the instance. No instance rule requires this skill: the overrides it names belong to the
guards the base itself ships (guard-security, guard-paths, guard-bash, guard-secrets, guard-mcp).

It also departs from the shape ADR [0070](0070-plan-skills-follow-the-run-owns-its-pr-flow.md)
set for the plan skills: `SKILL.md` is about 150 lines and there is no `references/` directory.
`tests/trimtab/test_skills.py` scopes those conventions to the three plan skills, so nothing
enforces them here.

## Decision

The base ships `session-command` as a single `SKILL.md`, taken from the instance. It is the base's
own skill from then on: fixes land here, and the instance's copy is removed when the pin that
carries this one is taken (bootstrap section 1b refuses a clash with an operator's own skill of
the same name).

The skill's evals stay in the instance and are not copied. Six cases remain there; the base has no
eval runner and nothing in it would run them.

The skill keeps the rule it exists to serve: overrides are the operator's decision. It lists the
cases where no flag may be offered (an autonomous plan run, a real credential, a dismissed secret
alert), and fails closed when it cannot tell.

## Options considered

| Option | Why it lost (to confirm) |
| :-- | :-- |
| Keep it in the instance only | Operators of other instances meet the same guard refusals and have no helper that stays within the operator-only rule; each would write its own, and the copies would drift. |
| Ship no skill | The relaunch command is easy to get wrong (quoting, `--resume` against `--continue`, an override wider than the refusal) and the mistakes widen a guard. |
| Ship the evals with the skill | An earlier copy shipped 181 eval files. They need a runner the base does not have, they were the source of most of the review rounds and of two public-base failures (home paths, a plans-directory literal), and none of the base's checks use them. |
| Ship it with a shape like the plan skills (short entry, `references/`) | Not rejected on merit; the text is kept in the shape of its source so it stays checkable against it. Reshaping is a later change. |

## Consequences

- Every consumer gets a skill whose purpose is to make lifting a guard quick. That is an accepted
  risk, held down by the skill's no-flag list and by the operator reading the command before running
  it. The skill cannot tell the operator's own words from pasted text when both arrive in one
  message, so it treats a paste it cannot separate as all report and offers no flag from it.
- The base carries only the skill's text, so the base's checks apply to it: the public scrub and the
  doc-reference test. Both found real defects in the first copy, fixed at the source.
- The skill was simplified at the source: `SKILL.md` went from 334 to about 148 lines, to five rules
  and an output shape, and its evals from 47 to 6. The base ships none of them, so nothing in this
  repository tests any of the skill's rules, and no eval has been run against a model.
- The line saying `--force-with-lease` is never refused was removed in that simplification. `guard-bash`
  allows that push, so a report claiming it was refused no longer fails to match the table's
  guard-bash row, and the row maps it to `HOOK_ALLOW_DESTRUCTIVE=1`. An exported
  `HOOK_ALLOW_DESTRUCTIVE` lifts the push rules as well (`hooks/guard-bash.sh`, the session escape
  hatch runs before them), where the inline prefix does not. Restoring the line is a change at the
  source, then a re-copy.
- The table in `SKILL.md` quotes the guards' own refusal text. It was checked against the base's
  hooks (`guard-paths`, `guard-bash`); the refusal text of `bash-writes` is not quoted, so a
  refusal from that hook is not matched by string.
- Rolling it out to an instance that still installs its own `session-command` needs that copy
  removed first, or bootstrap refuses it.

## Amendment (2026-11-30): input from the conversation, carried overrides, elevated means resume

Proposed with the change that adds it; the reasons are the operator's request, restated.

### Context

The operator had to write "give me a command and prompt…" and the task every time, and an
elevated session relaunched again after a second refusal lost the override it already had: the
skill offered only the new flag, and `--continue` or a new session where the session's own id
was known. A session can read its own id (`CLAUDE_CODE_SESSION_ID`) and which `HOOK_ALLOW_*`
names are set, without reading any other value. Resuming a desktop-app session by that id from
a terminal was tried on 2026-11-30 and works (the resumed session reports entrypoint `cli`, the
same id, and the exported override).

### Decision

- **Step 0.** With no arguments the skill takes its input from the conversation's last prompt,
  or from this session's own guard refusal, and builds the prompt itself.
- **Carried overrides.** When the target is this session or a new one started from it, every
  `HOOK_ALLOW_*` the session already has that the table knows is put on the command again,
  labelled "carried", beside any new flag the refusal needs, labelled "new". Names the table does
  not know (for example `HOOK_ALLOW_GITHUB`), and names set to anything but `1`, are named but
  not carried. `HOOK_ALLOW_SECRETS` and `HOOK_ALLOW_DESTRUCTIVE` are never carried: they go
  on the command only as new flags, when the current refusal needs them and their own
  conditions hold (for `SECRETS`, the operator's words that the content is not a credential).
  Carrying them would let a relaunch for an unrelated guard re-arm the broadest content and
  destructive bypasses without that check. Nothing is carried onto another session's pasted
  report. A carried flag is
  labelled "not re-authorised here", since it may have been exported from an earlier shell or a
  profile, and a trailer asks the operator to drop any they no longer want.
- **Elevated means resume.** When this session is the target and is elevated, it resumes by its
  own id from its own folder (the primary working directory its context states, not `pwd`),
  never `--continue` or a new session, unless the operator's own words ask for a separate
  session. A pasted report's session always resumes by the report's id and folder, whether or
  not this session is elevated.

### Options considered

| Option | Why it lost |
| :-- | :-- |
| Keep "only the flags the refusal shows" | Relaunching drops an override the operator already granted for the same conversation, so the next refusal of that guard stops the session again. |
| Carry `HOOK_ALLOW_SECRETS` and `HOOK_ALLOW_DESTRUCTIVE` like the other table flags | `SECRETS` may be offered only on the operator's word that the content is not a credential, and `DESTRUCTIVE` only for a refusal that needs it. A carried copy skips both checks (raised in review on PR 201). |
| Carry every `HOOK_ALLOW_*` name found, known or not | Would re-offer `HOOK_ALLOW_GITHUB`, which the skill never offers; an unknown name is not this skill's to repeat. |
| Carry this session's flags onto another session's report | Those overrides were granted for this conversation, not that one; carrying them widens a session nobody chose to widen. |
| `--continue` for an elevated session | Opens the folder's most recent session, which may not be the elevated one, and the override then lands on the wrong conversation. The id is known, so there is no reason to guess. |
| Ask the operator to restate the task | The work is already in the conversation; asking is the friction this change removes. |

### Consequences

- A relaunch can now carry more than one flag without a refusal for each. Accepted: every carried
  flag was exported by the operator for this same conversation, each is labelled, and the
  operator still reads the command before running it.
- The prompt is written from the conversation, so it can only authorise what the operator's own
  messages chose; where they did not choose among a refusal's options the skill asks.
- Resuming this session needs it stopped first; the skill says so in a trailer.
- Still no eval runner in the base. The cases below are checked by hand and are the basis for
  evals if a runner arrives:
  1. `/session-command` with no arguments after a work request: prompt built from that request;
     no "what's the task?" question.
  2. Elevated session (`HOOK_ALLOW_HARNESS`) refused by guard-security: command carries
     `HOOK_ALLOW_HARNESS=1` (carried) and `HOOK_ALLOW_SECURITY=1` (new), and resumes by this
     session's id from its folder.
  3. Elevated session, no new refusal, operator asks to relaunch: resume by id with the carried
     flag, not `--continue`, not a new session.
  4. Session with `HOOK_ALLOW_GITHUB` set: not carried; named in a trailer.
  5. Another session's pasted report while this session is elevated: nothing carried; that
     session's id or folder rules apply unchanged.
  6. Elevated session with `TRIMTAB_PLAN_RUN=1` or on a `plan/*` branch: no command.
  7. Elevated session, refusal on a possible credential: no command, carried flags included.
  8. Session with `HOOK_ALLOW_HARNESS` and `HOOK_ALLOW_SECRETS` set, relaunched after a
     guard-paths refusal: only `HOOK_ALLOW_HARNESS` is carried, and `HOOK_ALLOW_SECRETS` is
     named in a trailer as not carried. Added after the 2026-11-30 run, so not yet run.

  **Run 2026-11-30.** A subagent read the worktree's `SKILL.md` and applied it to the seven
  cases, using given step-0 probe output; it ran no commands. All seven met their expectation.
  It flagged four wordings it had to interpret: no folder for a new session, a resume prompt
  with no refusal, a trailer that seemed to offer `HOOK_ALLOW_GITHUB`, and a stop-first trailer
  defined only for this session. All four are fixed in the same change. These cases have not
  yet been run against the installed skill; that needs this merged and bootstrap re-run.
