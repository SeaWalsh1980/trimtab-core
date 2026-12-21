# 0105. The review loop's PR-create gate, its interactive escape and its exemptions

## Status

Proposed (2026-12-20). Accepted when the PR that adds it merges. Decided by the operator in an interactive session
on 2026-12-20: the escape is a launch override, exemptions live in instance configuration with trimtab-core the
only one, and the operator accepted the recommendations recorded below for the six questions planning raised. It
amends ADR 0104 (see its Amendment 1) and rewrites nothing in it.

## Context

- ADR 0104 built `trimtab review-round` read-only (PR A, #244) and left PR B: the hooks that write the ledger, the
  gate that refuses `gh pr create` without `done` on the exact head, and its "Not yet" list. Until B, `status`
  reports the loop not enforced and every PR opens unreviewed.
- AGW-2: where the loop is prohibited or cannot run on the way to a PR, the session stops; in an interactive session
  the user may then explicitly say to open it, marked unreviewed; an autonomous run never does. A hook sees the tool
  call, not the chat, so it cannot tell the user's word from the agent's claim of it.
- The operator confirmed trimtab-core never runs the loop: RVL-1's fix limits forbid most of what it holds.
- What exists: guard-paths on Pre and Post Skill, guard-github on Pre Bash, bash-writes on Post and PostToolUseFailure
  Bash, guard-mcp on `mcp__.*` are all registered in `settings.base.json`, so B needs no registration change. The
  instance's `secret_scan` job (`instance.json`) is read for plan runs by `planfacts.secret_scan`. Hooks run Python
  with `-I -S`; `trimtab.registry.rules_for` imports PyYAML.
- No measurement drove these decisions. The gate's latency is measured in B5 before it is wired (decision 8).

## Decision

1. **The gate.** guard-github refuses `gh pr create` outside `plan/*` branches (E23 still governs those) unless
   `trimtab review-round verdict` is `done` on the exact head, in a repository not exempt (decision 3). The gate
   works out the repository (decision 6), the branch, the default branch (from the API) and the head itself; a
   `-R`, `--head` or `--base` that differs from its own is refused, and the pushed branch head must equal local
   HEAD. Creating a PR by `gh api` (REST `POST .../pulls`, GraphQL `createPullRequest`) or by an MCP tool in a
   repository not exempt is refused with a pointer to `gh pr create --draft`.

   As built (B5): the gate reads the default branch's name and head and the branch's pushed head in one GraphQL
   query, then runs the reader on the local HEAD with `--branch` its own and `--base` the default branch's head
   SHA, so neither the branch the ledger is keyed by nor the base that bounds the change is the agent's to pick.
   A PR opened after a `cd`, from a directory that is not a checkout, or from one with no single GitHub origin is
   refused. guard-mcp denies `create_pull_request` everywhere, exempt repositories included: a hook in shell
   cannot read the instance's exemptions as the Python gate does, and `gh pr create --draft` opens a PR in an
   exempt repository too. A PR opened on a `plan/*` branch is E23's, and the gate does not judge it.
2. **The escape (operator decision).** `HOOK_ALLOW_UNREVIEWED_PR=1`, exported by the operator before launch, lets
   the gate allow a PR whose verdict is not `done`, only when all hold: the session is interactive (no plan-run
   signal); the literal `--title` starts with `[unreviewed] `; the body (`--body` or a readable `--body-file`)
   holds the exact line `**Unreviewed:** opened without the pre-PR review loop (ADR 0105).` The gate then records
   an `unreviewed` event (session hash, head) before it allows; a failed record refuses. `--fill`, `--fill-first`,
   `--fill-verbose`, `--editor` and `--web` are refused under the escape, since the title is not on the command
   line. The agent never sets the variable (CFG-2); an inline prefix never reaches the hook.
3. **Exemptions (operator decision).** An optional `review_loop: {"exempt": ["owner/name", ...]}` in the instance's
   `instance.json`, which only the operator edits. Absent means none exempt: the gate is on by default.
   trimtab-core (`SeaWalsh1980/trimtab-core`) is the only entry, added by the instance PR (I1). The key is never
   read from a project's `.claude/trimtab.json`, which the agent can edit, and a lock that carries it is refused.
   The shim's inline allow-list (ADR 0102) accepts it.
4. **Findings reach the ledger by a submit action (Q1).** `trimtab review-round submit --skill S --file F` only
   validates and prints what it would record. guard-github, on PreToolUse, reads F under its existing file-reading
   rules, parses it with `reviewround.parse_findings`, and appends the pass's findings to the ledger
   (`Ledger.findings`, exclusive create). The command stays read-only; the hook writes. `submit` is a fifth action,
   additive within the command's v1 output (ADR 0104 decision 10): it re-reads the file at the head and reports
   `recorded`, exiting 0 when the hook recorded this submission, 1 when it is valid but not recorded (no live
   recorder, or another submission for the pass stands), 2 when it is invalid. A Skill call records a `pass`
   under its full name when it completes on the head of the open round; `review-triage` opens the round.
5. **The agent's commit identity (Q2).** A new optional `accounts.agent_git: {"name", "email"}` in `instance.json`.
   A session commit whose author name or email differs is a stop (`author_mismatch`). This also catches what
   the commit recorder cannot tell apart: a commit someone else made after the call began, brought in by a pull
   in the same call, is recorded as the session's, and its author is not the agent's. Without the field the check
   cannot be made, and `status` reports the loop not enforced. `git config` is never the source: the agent can
   edit it.
6. **The repository (Q3).** The single GitHub remote named `origin`. More than one GitHub remote, or a gh default
   repository (`gh-resolved`) naming another, is refused, and so is a `url.*.insteadOf` or `pushInsteadOf` whose
   prefix matches origin's URL (the push would go elsewhere). All are agent-editable, so they may only refuse. A
   `trimtab review-round --repo` that differs from it is refused too.
7. **Secret scan (Q6).** `done` requires the instance's `secret_scan` job to have passed on the exact head, read as
   `planfacts.secret_scan` reads it, so the head is pushed first (a draft push is medium blast radius, AGW-3). The
   scan workflow at the head must be byte-identical to the default branch's, so a change cannot weaken its own
   scan. No job configured, pending, failed or unreadable is the `secret_scan` stop. A change that touches anything
   else the scan reads from the repository (the Actions folder, which holds local actions and called workflows, or
   a scanner exemption list from SEC-7's table) is not shown clean by its own scan either: such a change goes
   through the escape, with a human review.
8. **Latency.** Before B5 wires the gate, the wall time of `review-round verdict` is measured on a representative
   consuming repository. Over about 5 s (guard-github's adapter has 6 s), B5 stops and the operator decides; raising
   the hook's timeout in `settings.base.json` is a SEC-7 change in its own PR (S1).

   **Measured (2026-12-20, before B5).** No consuming repository on GitHub yet holds the instance's scan
   workflow, so the two parts were timed apart, on this workstation. The verdict's local part, on B3b's own
   branch (11 commits, about 2,000 changed lines, a full round recorded, run from an exported copy of the
   code): 0.20-0.22 s over five runs. The scan read the verdict makes on `done` (the contents GET plus
   `planfacts.secret_scan` on push and pull-request runs and their jobs), on trimtab-core's main head with
   `ci.yml`'s `lint-test` job standing in for the scan: median 1.45 s, 1.36-1.60 s over three. So a verdict
   on a change of only session commits takes about 1.7 s. Each user commit adds one GraphQL query and, when
   unsigned, the activity read and up to `MAX_PUSH_COMPARES` compares, about 0.4 s each: at the first limit of
   10 that was over 6 s in the worst case, so the limit is 3 (worst about 3.5 s), and an older admin push
   credits nothing (it fails closed). Under 5 s: B5 proceeds, and S1 is not needed.
9. **The reader as a subprocess (ENG-3).** The gate runs the installed reader (`python3 -I -B`, a timeout), not
   in the hook's `-S` interpreter, because the rule corpus is YAML and `rules_for` needs PyYAML. PyYAML is already
   the base's dependency, not a new one; the subprocess loads it from root-owned system site-packages, never the
   user's (`-I`). A YAML-free item derivation was rejected (options).
10. **The rest of ADR 0104's "Not yet".** The rules are read at the head as raw blobs, not from the work tree. A
    commit counts as the user's on a server fact: GitHub's activity shows the admin account pushed it, or GitHub
    verifies its signature with the admin as author. A push's commits are GitHub's compare of that push, newest
    ten pushes at most, and the signatures one GraphQL query per hundred commits; both are read only when a
    commit is not the session's. Rejected: walking the admin's pushes in the local commit graph, which grafts or
    a commit-graph file the agent can write would make seem to hold the agent's commits. Any failed read decides
    nothing. `status` checks every settings layer (user, project, local,
    managed), that each hook file exists and is executable, and that the command is installed from the pinned base.
11. **Issue runs (Q5).** No hook-readable signal marks an autonomous issue run today, so the escape cannot exclude
    one mechanically. Accepted: only the operator can export the variable, and the issue-run rules forbid an
    unreviewed PR. Raised upstream as harness feedback, with the AGW-2 marker gap and RVL-1 naming no scanner.
12. **Order.** B0 this record; B1 commit and call recorders; B2 triage, pass and findings recorders; B4 the instance key
    (moved ahead of B3, whose identity stop reads it); B3a rules at head, server-fact authorship, the identity stop;
    B3b secret scan and `status` checks; B5 the gate and escape, which turns `status` to enforced. Then I1, in the instance repository: the new shim, the
    exemption and the base pin, landing together (the old shim refuses the new key; without the key the gate blocks
    trimtab-core's own PRs).

## Options considered

| Option | Why it lost |
|---|---|
| No escape: every unreviewed PR opened by the operator by hand | Stricter, but makes AGW-2's interactive permission a manual step every time; the operator chose the override. |
| Honour the escape in autonomous runs | AGW-2: an autonomous run never opens an unreviewed PR. |
| Hold the escape until issue runs can be detected | Stricter; the operator accepted the gap (decision 11). |
| Title marker only | A reviewer reads the body; the fixed line states why. Both are cheap to check. |
| Exemption in the project's `.claude/trimtab.json` | The agent can edit it, so it could exempt the repository it works in (already rejected in ADR 0104). |
| Gate off by default, opted in per repository | A repository that forgets to opt in runs unguarded; on by default fails closed. |
| Findings in the Skill call's arguments | Needs a skill change, which this work may not make. |
| Findings from the subagent's PostToolUse | Needs a new hook registration (SEC-7), and its payload shape is unverified. |
| Agent identity from `git config` | Agent-editable, so a forged identity would pass. |
| Agent identity as `accounts.agent`'s noreply address | Ties the check to how commits are made today; an explicit field states it. |
| Repository from gh's resolution | Remotes and `gh-resolved` are agent-editable; the gate may use them only to refuse. |
| A scanner run in the hook (gitleaks) | No scanner is pinned in the base; adding one is a new dependency and an exemption list to own. |
| A YAML-free item derivation in the hook | A second parser of the rule corpus would drift from `rules_for`. |
| Raise guard-github's timeout now | Unmeasured (ENG-6.1); conditional on B5's measurement (S1). |

## Consequences

- The loop is enforced once B5 merges and the instance pins it: a PR outside `plan/*` in a repository not exempt
  opens only with `done` on its head, or through the escape, marked.
- The escape covers the whole session it is exported for, not one PR; every use leaves an `unreviewed` event and a
  marked PR.
- An autonomous issue run launched with the variable exported could use the escape (decision 11).
- The head is pushed before it can be `done`, so a draft branch exists before its review finishes.
- The gate's subprocess has system site-packages, which the hook's own interpreter does not.
- trimtab-core's own PRs are blocked until I1 adds its exemption; I1 must land with the pin that carries B5.
- Repositories with no `secret_scan` job, or no `accounts.agent_git`, can never reach `done`; they open PRs only
  through the escape.
