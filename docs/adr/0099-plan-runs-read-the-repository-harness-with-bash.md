# 0099. Plan runs read the repository harness with Bash

## Status

Accepted on merge. The operator authorised it in chat as item T10
(guard-paths). It changes a security control: guard-paths stops refusing Bash
commands in an autonomous plan run because they name the repository harness.
It stacks on ADR 0097 (PR #233) and merges after it.

Narrows ADR 0039 layer 1 and ADR 0097 decision 2. Within an autonomous plan
run, layer 1 now binds only the Edit-family tools, not Bash. The scan of the
live control plane in a run (ADR 0002, kept by ADR 0097), the guard-disabling
checks, the deny lists (ADR 0094), the write allowlist and plan scope
(ADR 0040, 0041) are unchanged.

Changes base expectations of the guard matrix. The case
`t5 run: grep -rn over a repository's .claude` used to be refused and now
passes.

## Context

ADR 0097 let an interactive session read the repository harness with Bash.
An autonomous plan run kept the ADR 0039 rule: any Bash command that names
`.claude/**`, `CLAUDE.md`, `.github/` or the other harness paths is refused,
reads included. The reason given was that a verb set cannot be enumerated.

In practice that rule stopped plan runs from reading the rules they are
required to follow:

- `trimtab-planner` resolved six `.claude/rules/*.md` files with
  `trimtab rules-for`, then could not read them. It stopped without a plan.
- `trimtab rules-for` itself was refused when its arguments named
  `CLAUDE.md`.
- The refusal message did not say that the Read tool was open. It ended
  "Do not set it yourself, and do not look for another route". Read with
  CFG-2, an agent takes that as final for every route.
- The main session then proposed relaunching with `HOOK_ALLOW_HARNESS=1`.
  That lifts write protection only to allow a read.

The operator's position: blocking reads of the rules is bad practice. A
refused read protects nothing, while a planner that cannot read its rules
either stalls or plans without them.

## Decision

1. **Bash no longer meets layer 1.** In an autonomous plan run, guard-paths
   no longer refuses a Bash command because it names a repository harness
   path. This covers both the whole-string scan and the token loop.
2. **Layer 1 still covers the Edit-family tools in a run.** Edit, Write,
   MultiEdit and NotebookEdit on the harness stay refused.
3. **A shell write to the harness in a run is not refused.** It is handled
   where shell writes are already handled for every other path (ADR 0041
   says this guard does not confine Bash):
   - `bash-writes.sh` reports it after it runs (ADR 0066);
   - the plan-scope check, CODEOWNERS and the merge-authority approval gate
     it before main.
4. **The refusal message is fixed.** `hl_deny` now fires only for a write
   tool. It says the call refused is a write and that reading is open with
   Read, Grep and Bash. It tells the agent not to write the file another
   way, instead of "do not look for another route".
5. **`trimtab rules-for` is unchanged.** The guard was refusing its
   `CLAUDE.md` argument, and decision 1 removes that refusal.

## Consequences

- A planner in a run can list, read and grep the project's rules and
  `.claude/trimtab.json` with Bash.
- In a run, the harness is now protected against a write only by the
  Edit-family refusal, the post-run report and the merge gates. An injected
  plan step could change a rule on its branch with `sed -i`. It reaches main
  only through a PR whose plan-scope check fails on an undeclared write, and
  only with the operator's approval.
- Bash reads of the **live control plane** (`~/.claude/rules/…`) in a run
  are still refused. On the locked dev machines (ADR 0097) the kernel already
  refuses writes there, so that scan could be relaxed the same way; that is
  left for a separate item.

## Rejected alternatives

- **Keep run reads refused and fix only the wording.** The message would
  send the agent to the Read tool, so the planner case would work. But
  `ls .claude/rules/` and a grep over the rules have no tool equivalent in
  sessions without Glob, and `trimtab rules-for … CLAUDE.md` would still be
  refused. The refusal protects nothing a read could reach.
- **Classify Bash commands as read-only and allow those.** That is semantic
  detection, which SEC-4 rejects. PR #221 (F1) tried it and was closed.
- **`HOOK_ALLOW_HARNESS=1` for planner runs.** It lifts the write layer and
  the E21 gate to allow a read. That is the wrong trade.
