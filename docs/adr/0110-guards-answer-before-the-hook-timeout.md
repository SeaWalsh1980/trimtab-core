# 0110. Guards answer before the hook timeout

Status: accepted. Date: 2026-12-23.

## Context

`settings.base.json` gives each PreToolUse guard a 10 s timeout. Checked on
Claude Code 2.1.357 with a synthetic hook that sleeps past its timeout:

- with no `onFailure`, the tool call runs: the guard's verdict is never seen;
- with `"onFailure": "block"`, the call is refused.

Claude Code's hooks reference says the field needs version 2.1.295 or later.

A guard's run time grows with its input, so a guard must not rely on finishing.
`guard-paths` spent most of its time on a large command in two places, both
quadratic: splitting the parsed fields with bash pattern expansions, and jq's
`gsub` over the command's newlines. A 13,000-line command took over 20 s.

## Decision

1. Every PreToolUse guard is registered with `"onFailure": "block"`.
2. `guard-paths` and `guard-security` run their work in a child under
   `/usr/bin/timeout -s KILL 9`. Any child status other than 0 or 2 refuses, and
   so does a missing `/usr/bin/timeout` (ADR 0001). The guard then kills the child's process group itself:
   GNU `timeout` does, but uutils `timeout` 0.10.0 (Ubuntu 26.04) leaves the
   grandchildren, which held the hook's output open for as long as they ran.
3. `guard-paths` splits the fields with `mapfile`, joins command lines with
   `split | join`, and judges each distinct word of a command once.

`guard-bash` and `guard-github` take under 1.5 s on the inputs measured and
get item 1 only. `guard-mcp` was not measured and gets item 1 only. On a Claude Code
older than 2.1.295 those three have no protection from this decision: one that
overruns its timeout does not block. Nothing checks the installed version.

The inner `timeout` calls in `guard-paths` start their own process groups, which
the deadline does not kill, so their shared budget ends a second before it.

## Alternatives

- **A size limit in `guard-paths`**, as `guard-security` has. Run time depends
  on the command's shape as much as its size, so a limit alone does not bound
  it.
- **Only `onFailure`.** An older Claude Code ignores it.
- **A longer timeout.** It moves the threshold and leaves it.

## Consequences

Behaviour, measured in a cloud container:

| Case | Before | After |
|---|---|---|
| `guard-paths`, 13,000-line command | over 20 s, past the timeout | about 1 s, judged |
| `guard-paths` or `guard-security`, check not finished at 9 s | cut off at 10 s | refused at 9 s |
| Any PreToolUse guard fails or times out (2.1.295 or later) | call runs | call refused |

- A command a guard cannot judge in 9 s is refused, including a harmless one on
  a slow or loaded machine.
- With `onFailure`, a guard that cannot start refuses the calls it matches.
  Where `~/.claude/hooks` is missing or dangling, the operator re-runs
  `bootstrap.sh` from a terminal. ADR 0004's warning still fires.
- Claude Code older than 2.1.295 keeps the old timeout behaviour for every
  guard without item 2.
