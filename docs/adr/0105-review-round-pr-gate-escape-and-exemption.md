# 0105. The review loop's ready gate, its interactive escape and its exemptions

## Status

Proposed (2026-12-20). Decided by the operator in an interactive session
on 2026-12-20: the escape is a launch override, exemptions live in instance configuration with trimtab-core the
only one, and the operator accepted the recommendations recorded below for the six questions planning raised. It
amends ADR 0104 (see its Amendment 1) and rewrites nothing in it. On 2026-12-21, after the pre-PR review of the B
stack, the operator moved the gate from opening a PR to marking it ready (decision 13); decisions 1 and 2 are
written as amended. It amends ADR 0052's pass for `update_pull_request` with `draft` false (decision 13). Accepted
when the PR that carries B5 merges.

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

1. **The gate (as amended by decision 13).** A draft PR opens freely; the draft rule still refuses any other.
   guard-github refuses marking a PR ready for review (`gh pr ready`, not `--undo`; a REST `PATCH .../pulls/<n>`
   whose `draft` is false or unreadable) unless the PR's repository is exempt (decision 3), its head is a `plan/*`
   branch in a plan run (the plan acts judge it; outside a run the gate judges it as any other), or `trimtab review-round verdict` is `done` on its exact head. The
   PR's repository is read from `-R` before or after the subcommand, in each spelling, from a PR URL, and from
   `GH_REPO`/`GH_HOST` in the hook's environment; a command that marks a PR ready and names `GH_REPO`/`GH_HOST`, or
   runs a builtin that can set a variable the guard cannot see (`export`, `declare`, `read`, `printf -v`, `source`
   and the like), is refused. The GraphQL `markPullRequestReadyForReview` names the PR by an ID the guard cannot
   read and is refused; guard-mcp denies `update_pull_request` with `draft` set to anything but true. A ready mark
   inside text guard-github reads only naively (`script -c`, `watch`, `flock`, `su`), or defined as a gh alias,
   is refused, because the gate judges a PR at the moment it is marked.

   As built (B5): the gate reads the PR (head branch, head commit, head repository, base, title, body) and the
   default branch's name and head in one GraphQL query. The PR's head must be this checkout's branch in origin,
   its base the default branch (a stacked PR is the operator's), and its head commit the local HEAD. The gate then
   runs the reader on that head with `--branch` its own and `--base` the default branch's head SHA, so neither the
   branch the ledger is keyed by nor the base that bounds the change is the agent's to pick. A ready mark after a
   `cd`, from a directory that is not a checkout, from one with no single GitHub origin, or in a command that does
   anything else (which could move the head between the check and the mark), is refused.
2. **The escape (operator decision, as amended by decision 13).** `HOOK_ALLOW_UNREVIEWED_PR=1`, exported by the
   operator before launch, lets the gate allow a ready mark whose verdict is not `done`, only when all hold: the
   session is interactive (no plan-run signal); the PR's title on GitHub starts with `[unreviewed] `; its body
   holds the exact line `**Unreviewed:** marked ready without the review loop (ADR 0105).`; and the hook payload
   carries a session id. The marker is read from the server, so it is what the reviewer sees. The gate then
   records an `unreviewed` event (session hash, head) before it allows; a failed record refuses. A reader that
   fails is a fault in the gate, reported, never escaped. The agent never sets the variable (CFG-2); an inline
   prefix never reaches the hook.
3. **Exemptions (operator decision).** An optional `review_loop: {"exempt": ["owner/name", ...]}` in the instance's
   `instance.json`, which only the operator edits. Absent means none exempt: the gate is on by default.
   trimtab-core (`SeaWalsh1980/trimtab-core`) is the only entry, added by the instance PR (I1). The key is never
   read from a project's `.claude/trimtab.json`, which the agent can edit, and a lock that carries it is refused.
   The shim's inline allow-list (ADR 0102) accepts it. The exemption is matched on the repository the ready mark
   acts on, worked out as gh works it out: `-R`, a PR URL, `GH_REPO`, else origin. Everything that could make gh
   act elsewhere than that name refuses first (another GitHub remote, a `gh-resolved` naming another, an insteadOf
   to another repository, `GH_REPO`/`GH_HOST` or a variable setter in the command). So pointing origin at an exempt
   repository only lets the session mark ready a PR in that exempt repository, which the exemption allows anyway;
   it cannot lift the gate for a PR elsewhere.
4. **Findings reach the ledger by a submit action (Q1).** `trimtab review-round submit --skill S --file F` only
   validates and prints what it would record. guard-github, on PreToolUse, reads F under its existing file-reading
   rules, parses it with `reviewround.parse_findings`, and appends the pass's findings to the ledger
   (`Ledger.findings`, exclusive create). The command stays read-only; the hook writes. `submit` is a fifth action,
   additive within the command's v1 output (ADR 0104 decision 10): it re-reads the file at the head and reports
   `recorded`, exiting 0 when the hook recorded this submission, 1 when it is valid but not recorded (no live
   recorder, as after a `cd`), 2 when it is invalid. In practice the hook refuses, before the command runs, a
   submission it cannot record (an invalid file, or one other than the submission that stands for the pass), so
   the command sees those only without a live recorder. A submit must be the command's only part, because the
   hook reads the file before anything else in the command could rewrite it, and it takes no `--head` or
   `--branch`: it is recorded at the checkout's HEAD. A Skill call records a `pass`
   under its full name when it completes on the head of the open round; `review-triage` opens the round.
   A submission under a name no required pass matches still has its findings counted, so it can only add work;
   it never satisfies a required pass, which needs both a `pass` event and a submission under that pass's name.
5. **The agent's commit identity (Q2).** A new optional `accounts.agent_git: {"name", "email"}` in `instance.json`.
   A session commit whose author name or email differs is a stop (`author_mismatch`). This also catches what
   the commit recorder cannot tell apart: a commit someone else made after the call began, brought in by a pull
   in the same call, is recorded as the session's, and its author is not the agent's. Without the field the check
   cannot be made, and `status` reports the loop not enforced. `git config` is never the source: the agent can
   edit it.
6. **The repository (Q3).** The single GitHub remote named `origin`. More than one GitHub remote, or a gh default
   repository (`gh-resolved`) naming another, is refused, and so is a `url.*.insteadOf` or `pushInsteadOf` whose
   prefix matches origin's URL (the push would go elsewhere). A remote named `upstream` or `github`, which gh
   prefers over origin, refuses whatever its URL (an ssh_config alias can hide github.com), and a remote on
   github.com (or a subdomain) in a form the guard cannot read refuses rather than being ignored. All are agent-editable, so they may only refuse. A
   `trimtab review-round --repo` that differs from it is refused too.
7. **Secret scan (Q6).** `done` requires the instance's `secret_scan` job to have passed on the exact head, read as
   `planfacts.secret_scan` reads it, so the head is pushed first (a draft push is medium blast radius, AGW-3). The
   scan workflow at the head must be byte-identical to the default branch's, so a change cannot weaken its own
   scan. No job configured, pending or failed is the `secret_scan` stop; a scan that cannot be read is a read
   error (exit 2), which the gate refuses as a fault. A change that touches anything
   else the scan reads from the repository (anything under `.github/`, which holds local actions and called
   workflows, or a scanner exemption list from SEC-7's table) is not shown clean by its own scan either: such a change goes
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

   The gate's budget inside the adapter's 6 s: git 1.0 s, the GitHub read 1.5 s, the reader 3.0 s. A verdict
   slower than 3 s (a change with several unsigned user commits near the worst case) is refused, fail closed, as a
   gate fault; such a PR is marked ready through the escape or by the operator. Accepted: the gate now runs only on
   a ready mark, not on every PR creation, so it is rare.
9. **The reader as a subprocess (ENG-3).** The gate runs the installed reader (`python3 -I -B`, a timeout), not
   in the hook's `-S` interpreter, because the rule corpus is YAML and `rules_for` needs PyYAML. PyYAML is already
   the base's dependency, not a new one; `-I` keeps the user's site-packages and the working directory off the
   path, so the subprocess loads it from the interpreter's own site-packages. The interpreter is the one the hook
   runs under; nothing checks that it or its packages are root-owned. A YAML-free item derivation was rejected (options).
   A reader that times out, exits non-zero (PyYAML missing included) or prints anything but a JSON object refuses
   the ready mark as a fault in the gate: a missing verdict is never `done`, never exempt and never escaped.
10. **The rest of ADR 0104's "Not yet".** The rules are read at the head as raw blobs, not from the work tree, and at the base as well: the items
    are the union, so a change can add a rule that judges it but cannot delete, move or swap one away. A
    commit counts as the user's on a server fact: GitHub's activity shows the admin account pushed it, or GitHub
    verifies its signature with the admin as author. A push's commits are GitHub's compare of that push, newest
    ten pushes at most, and the signatures one GraphQL query per hundred commits; both are read only when a
    commit is not the session's. (The first draft said the newest ten pushes; the latency measurement set the
    limit to three, `MAX_PUSH_COMPARES`, decision 8.) Rejected: walking the admin's pushes in the local commit graph, which grafts or
    a commit-graph file the agent can write would make seem to hold the agent's commits. Any failed read decides
    nothing. `status` checks every settings layer (user, project, local,
    managed), that each hook file exists and is executable, and that the command is installed from the pinned base.
    The managed layer is read only at Linux's path, the only platform these machines run; on another platform
    `status` reports it unreadable. Project and local layers are checked for disabling flags only: Claude Code
    adds their hooks to the user's, so they cannot remove a guard.
11. **Issue runs (Q5).** No hook-readable signal marks an autonomous issue run today, so the escape cannot exclude
    one mechanically. Accepted: only the operator can export the variable, and the issue-run rules forbid an
    unreviewed PR. Raised upstream as harness feedback, with the AGW-2 marker gap and RVL-1 naming no scanner.
12. **Order.** B0 this record; B1 commit and call recorders; B2 triage, pass and findings recorders; B4 the instance key
    (moved ahead of B3, whose identity stop reads it); B3a rules at head, server-fact authorship, the identity stop;
    B3b secret scan and `status` checks; B5 the gate and escape, which turns `status` to enforced.

13. **The gate is on marking ready, not on opening (operator decision, 2026-12-21).** After the review of the B
    stack found the creation gate missing routes (a `-R` before the subcommand, `GH_REPO`, `gh api` creations from
    an exempt or `plan/*` checkout, aliases, text read only naively), the operator decided PRs may be created and
    the delicate step is the merge. The merge is the admin's, on GitHub, and the ledger is local and written by the
    agent's own hooks, so a merge check cannot trust a status the session posts from it (SEC-2.3: a fact an agent
    can write may only refuse). Marking ready is the last step a local hook sees before the merge: it starts the CI
    review and puts the PR before the admin. So the gate moved there. Drafts open through `gh pr create --draft`,
    `gh api -X POST .../pulls` with `draft` true (the only route a session without GraphQL has, ADR 0021) and the
    MCP `create_pull_request` with `draft` true, as ADR 0052 allows. RVL-1 still says the loop runs before the PR
    opens; a change to that text is proposed to the operator, who owns the rules. Then I1, in the instance repository: the new shim, the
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
| The gate on opening a PR (B5 as first built) | Every route to a PR had to be caught: `-R` in each position, `GH_REPO`, REST and GraphQL creations, aliases, text read only naively; the review found five such holes. It also blocked a draft, which is reviewed before it lands anyway (AGW-3), and closed the only PR route of a session without GraphQL. |
| The gate on the merge | The merge is the admin's, on GitHub. A merge check would need a status the session posts from its own ledger, which an agent-written fact may not enable (SEC-2.3), or CI re-deriving the review, which the loop does not feed. |
| Read the escape's marker from the command line | The marker that counts is the one on the PR the reviewer reads; reading it from GitHub also covers a PR whose title was set earlier. |

## Consequences

- The loop is enforced once B5 merges and the instance pins it: a PR outside `plan/*` in a repository not exempt
  is marked ready only with `done` on its head, or through the escape, marked. A draft can open unreviewed; it
  runs no CI review in trimtab-core (ADR 0053) and the admin does not merge a draft.
- A PR is marked ready from its own checkout, on its branch, with nothing unpushed. A stacked PR, whose base is not
  the default branch, is never marked ready by the gate: the operator marks it, or it waits until its base merges.
- `update_pull_request` with `draft` false, which ADR 0052 let pass, is denied; a session marks ready only with
  `gh pr ready`. The GraphQL ready mutation is refused, so a session limited to REST (ADR 0021) marks ready by
  `PATCH .../pulls/<n>` with `draft` false.
- The escape covers the whole session it is exported for, not one PR; every use leaves an `unreviewed` event and a
  marked PR.
- An autonomous issue run launched with the variable exported could use the escape (decision 11).
- The head is pushed before it can be `done`, so a draft branch, and a draft PR, exist before the review finishes.
- The gate's subprocess has system site-packages, which the hook's own interpreter does not.
- A Skill call whose result is not an object counts as completed, as ADR 0063 accepted for plan rounds: the
  harness promises no shape, and failing closed on one would stop every pass counting.
- trimtab-core's own PRs cannot be marked ready by a session until I1 adds its exemption; I1 must land with the
  pin that carries B5.
- Repositories with no `secret_scan` job, or no `accounts.agent_git`, can never reach `done`; their PRs are marked
  ready only through the escape.

## Amendment 1: a plan run's loop is recorded, and `status` says when none can be (2026-12-29)

Proposed: decided with the operator in an interactive session on 2026-12-29, accepted when the PR that carries it
merges. It adds to decisions 4 and 10. Nothing above is rewritten.

**Context.** On 2026-12-29 a plan run in a consuming project, on its `plan/*` branch, had every findings submission
refused with "this checkout has no review loop to record a submission for", and stopped.

- Cause: the recorders' shared lookup (`review_round_record.checkout`) answered "no loop" for every `plan/*`
  branch. B2 wrote that exclusion because a plan run has a ledger of its own. That ledger holds the round counts
  of E11 and E23 and the part's pushes (ADR 0063), never triage, findings or a verdict.
- No record held the exclusion, and three texts contradict it: ADR 0104's Consequences (plan runs can run the
  loop), ADR 0107 decision 2 (the reader turns run mode on for a `plan/*` branch) and the instance's RVL-1.
- Shown on the stopped checkout: the lookup found nothing, and with only the `plan/*` test off it found the right
  repository, branch and head. The branch's ledger held the session's four commits, made before and after a
  restart and a base change, under one session, since the commit recorder never had the exclusion. So neither the
  restart, the compaction nor the base change was the cause.
- `trimtab review-round status` reported the loop enforced throughout, because it never asked the recorders.
- The guard also refused a command that only wrote notes from a quoted here-document whose text named a submission.

**Decision.**

1. **The recorders record on `plan/*` as on any branch:** triage, passes, calls and submissions. The plan-run
   ledger, its recorder and every row E1 to E23 are unchanged and read nothing from this ledger. A ready mark on a
   `plan/*` PR in a plan run stays with the plan acts (decision 1).
2. **`status` asks the recorders' own lookup.** A checkout they cannot key, or a branch other than the one they
   would record, is a problem, so the loop reads as not enforced.
3. **A `trimtab review-round` call is looked for outside quoted here-document bodies only,** where
   `outside_quoted_bodies` is sure the shell does not run the body (ADR 0037, amendment of 2026-12-25). In any doubt
   the whole command is read, as before. Every GitHub, git and push rule still reads the bodies. A submission
   missed this way (a script in the body that runs one) is not a way through: only the guard writes the ledger, so
   `submit` answers `recorded: false` and exits 1, and the pass counts as not run.

**Rejected.**

- *Let a submission pass unrecorded on `plan/*`.* No round would be held, so the verdict could never be `done`.
- *Take the loop out of plan runs.* It changes the instance's rules, and a run would lose the authorship, fix-limit
  and stuck-finding checks.
- *Record both in one ledger.* It would touch what E11 and E23 count.
- *Name `plan/*` in `status` and leave the recorders alone.* An honest report of a loop that still cannot run.
- *Leave the here-document refusal.* It fails closed, but it stops ordinary notes and protects nothing, by point 3.

**Consequences.**

- A plan run gains one refusal: an eleventh round on its branch.
- E11 and E23 still count the fixed three passes, so a run whose triage leaves one out must run it as well before
  its draft opens. The instance's ADR 0055 restates those rows by triage's selection. That is not built here.
- The loop is bound to one session (ADR 0104 decision 5), so a part stopped before its verdict is resumed in the
  session that made its commits; in another, the verdict stops.
- No measurement drove this. The added work on a Skill call is the few git reads every other branch already pays.

## Amendment 2: a findings file out of shape may be corrected (ADR 0114, 2026-12-31)

ADR 0114 amends decision 4. A findings file refused for its shape may be corrected and submitted again while its pass has no
submission on the head. A refusal of what the pass said is a stop, and a recorded submission still stands. The rest of
this record stands.

## Amendment 3: a stopped part may be resumed in another session (ADR 0115, 2027-01-01)

A part that stopped before its verdict could be resumed only in the session that made its commits. Another session of a
plan run may now take the loop over with `trimtab review-round resume`, and the commits of every owner count. The rest of
this record stands.
