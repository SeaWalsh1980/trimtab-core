# 0088. A draft-PR review loop takes the draft to ready

## Status

Proposed. Designed with the operator in an interactive session on 2026-12-01; accepted when the
operator approves it and the PR that adds it merges. It changes no code, workflow, ruleset or rule.
The changes it describes land later, each in its own PR. Two of them are security controls (SEC-7)
and need the operator's own authorisation, given in chat for that file, at build time. Approving this
record is not that authorisation.

When those changes land, they supersede ADR 0053 for `claude-review` only (`lint-test` is unchanged)
and amend ADR 0063's E8 and E12. Those records are marked and linked forward then; this record
edits neither.

Depends on the pre-PR review loop (a sibling design: `/review-triage` and selected passes each round,
`trimtab review-round` owning the verdicts, guard-github keeping the round ledger and refusing
`gh pr create` without a `done` verdict on the head). That design had not merged when this was
written, so this record is written against its summary.

## Context

The operator is building a software factory: agents, not the operator, decide which review findings
get fixed. The pre-PR loop takes a branch to an opened draft. Nothing yet takes an interactive
session's draft to ready. Plan runs have plan-pr: CI review, then up to three CI-fix rounds with one
in-session round each (E12, `MAX_ROUNDS` in `trimtab/planrows.py`), then ready, then the watch to
merge.

The CI `claude-review` is the independent check, since the pre-PR loop is self-review. The operator
keeps it on drafts.

Constraints in force:

- ADR 0053: in trimtab-core, `lint-test` and `claude-review` run only on ready PRs, and neither is
  ever skipped under its own name.
- ADR 0063: verdicts and threads come from the facts job's `TRIMTAB-REVIEW v1` and
  `TRIMTAB-THREAD v1` lines, never from the model. E5–E12 are the refusals.
- The CI review currently posts threads at every severity. plan-pr's tag table and E8's deferral
  branch exist to handle MEDIUM and LOW threads.
- `claude-code-review.yml` (prompt, facts job, triggers) is a security control (SEC-7).

## Decision

The operator decided:

1. **Comment policy.** The CI review posts inline threads for CRITICAL and HIGH only. MEDIUM and
   LOW go in a machine-readable table in its summary comment. CRITICAL and HIGH must be addressed;
   MEDIUM and LOW are documented.
2. **MEDIUM and LOW become GitHub issues**, one per finding, so each is an action to take.
3. **trimtab-core reviews drafts.** `claude-review` runs on drafts here too, so the whole loop runs
   on the draft. `lint-test` stays ready-only and runs once, after the reviews pass.
4. **One shared loop.** A deterministic `trimtab ci-round` command and a new `pr-review` skill for
   interactive sessions. plan-pr's steps 1–4 call the same command and keep their plan-only rules on
   top: scope, the register, the approver, the watch and the merge.
5. **Opt-in per repo.** The ready gate and the issue filing apply only where the instance's `review`
   key turns on the new comment policy (a new key; its name is the builder's). Other repos keep
   today's behaviour, including plan-pr's tag table and E8. trimtab-core opts in in its control PR.
   Each consumer's workflow change is its own later control PR.
6. **Closed issues.** A finding whose issue (matched by key) was closed as completed reopens it, with
   a comment naming the PR and head. One closed as not planned is linked from the PR, and nothing is
   filed.

### The parts

1. **Control PR** (operator-authorised; its own PR; the body notes that its `claude-review` is a
   self-review and a human must review the diff). It changes `claude-code-review.yml`:
   - the prompt follows decision 1;
   - the facts job adds one `TRIMTAB-FINDING v1` line per summary finding: run, severity, path,
     line, category, and E8's key (SHA-256 of path, category and the anchored line's text with
     whitespace collapsed);
   - in trimtab-core, the job runs on drafts (`opened`, `synchronize`, `reopened`), and its
     concurrency group still cancels the previous head's run.

   The PR also adds the record that supersedes ADR 0053 for `claude-review`.
2. **`trimtab ci-round`.** A pure decision over facts, plus fact readers, standard library only. For
   a PR and head it reads:
   - the facts lines;
   - the CI-fix round count;
   - the ledger.

   It returns one verdict:
   - `wait`: no facts yet, within `review.review_minutes`;
   - `fix`: open CRITICAL/HIGH threads, rounds remain;
   - `rerequest`: a first `fail-closed` with no thread;
   - `ready`: `pass` on the exact head, no open CRITICAL/HIGH thread, every thread replied with a
     tag, and every finding key has an issue;
   - `stop`, with a reason.

   Each verdict goes into the pre-PR loop's ledger. The key is repo plus PR branch for interactive
   work, and plan/item/part for plan runs.
3. **guard-github** refuses the ready mark, in all of E7's spellings, unless the latest `ci-round`
   verdict on the exact head is `ready` and its issues exist. Plan runs keep `plan-ready-check` on
   top.
4. **Skills.** A new `pr-review` skill drives the loop. plan-pr, `ci-review.md` and `rounds.md` are
   rewritten to call `ci-round`, and their MEDIUM/LOW thread rows are retired.

### The loop

1. The push that opens the draft starts the CI review.
2. Call `ci-round` until the verdict is not `wait`.
3. On `fix`:
   - fix each listed thread;
   - run one in-session `trimtab review-round` on the new head before the push (triage-selected
     passes interactively; plan runs keep the fixed three);
   - push;
   - reply `[fixed] <full SHA>` to each thread.

   The push re-runs the review. Back to 2.
4. On `rerequest`, use the instance's re-request mechanism (the label, in plan runs). A second
   `fail-closed` on one head is a stop.
5. On `ready`:
   - file the listed issues and link them in the PR body under "Deferred review findings";
   - run the local checks;
   - run `gh pr ready`.

   In trimtab-core a failing `lint-test` then returns the PR to draft, and its fix is a CI-fix round.
6. On `stop`, notify: a PR comment with the reason, a label (`review:blocked`, or `plan:blocked` and
   removing `plan:continue` in plan runs), and a push notification. The PR stays a draft.

**Cap.** At most three CI-fix rounds, in both kinds of session. A round is a head that a later push
answered *after* a review on it completed, or after a check on it concluded `failure` or
`timed_out`. A review cancelled or still running when the push came does not count. Drafts are now
reviewed on every push, and counting cancels would spend the cap on pushes made while a review was
in flight. The unit is the PR's branch interactively, and the item part in plan runs. E12's function
is narrowed to this reading.

**Stops:**

- a fourth round would be needed;
- a CRITICAL/HIGH thread the agent cannot fix, or believes is wrong;
- a second `fail-closed` on one head;
- no readable verdict within the bound;
- a thread by the review's login that is not in the facts (E5);
- the in-session round after a fix finds a CRITICAL/HIGH it cannot fix.

**Replies.** A CRITICAL/HIGH thread takes only `fixed`. A MEDIUM/LOW inline thread posted despite the
prompt is filed as an issue and replied `[deferred] <issue URL>`, without E8's merge-base condition.

**Issues.** One per finding key:

- title `[<severity>] <category>: <path>`;
- body: the finding, `path:line`, the PR and head, and a `trimtab-finding-key: <key>` line;
- before filing, search open and closed issues by that key line, then apply decision 6.

## Options considered

### Running a CI review on a trimtab-core draft

| Option | Why it lost |
|---|---|
| **Run `claude-review` on drafts (chosen)** | — |
| Switch ready to draft and back each round, ADR 0053 as is | Each ready costs a `lint-test` run, and the operator ruled that `lint-test` must not run until the reviews pass. The PR also reads as ready while it is not. |
| Switch each round, with `lint-test` started by `workflow_run` after a passing review | `workflow_run` checks don't attach to the PR head without a step that writes them through the API, which needs `checks: write`. That changes two controls and adds code, to keep a switch the chosen option removes. |

### How the loop relates to plan-pr

| Option | Why it lost |
|---|---|
| **One shared loop with `trimtab ci-round` (chosen)** | — |
| A separate light skill for interactive sessions; plan-pr untouched | Two readings of one review drift apart, and plan-pr has to change for decision 1 anyway. |
| Interactive sessions run plan-pr as it is | plan-pr needs an authorised plan, a scope, a register and an approver, none of which an interactive PR has. |

### Replies on CRITICAL/HIGH threads

| Option | Why it lost |
|---|---|
| **Only `fixed`; anything else stops (chosen)** | — |
| Allow `wrong`, `intentional` or `moot` with a citation | The agent could close the independent check by its own claim, which no guard verifies. |

### Recording MEDIUM and LOW

| Option | Why it lost |
|---|---|
| **A GitHub issue per finding (chosen)** | — |
| The summary table alone | Not an action anyone takes, and it is lost from view once the PR merges. |
| Threads at every severity, as today | Puts MEDIUM/LOW on the path to ready. The operator wants only CRITICAL/HIGH to block. |

### Rollout

| Option | Why it lost |
|---|---|
| **Opt-in per repo (chosen)** | — |
| Enforced everywhere | Blocks ready in every repo whose review job has not adopted the policy. |
| trimtab-core only | Plan runs elsewhere keep MEDIUM/LOW threads with no path to the new behaviour. |

### A finding whose issue is closed

| Option | Why it lost |
|---|---|
| **Reopen if completed, link if not planned (chosen)** | — |
| Always file a fresh issue | Duplicates, and it ignores a not-planned decision. |
| Treat any closed issue as filed | A fixed-then-regressed finding is silently absorbed. |

## Consequences

- No operator decision is needed between draft and ready, except on a stop.
- The agent can never dismiss a CRITICAL/HIGH CI finding. Disagreement costs the operator a stop.
- Accepted: the billed review runs on every push to a trimtab-core draft. The cost stays small
  because the pre-PR loop does most of the fixing before a PR exists.
- Accepted: MEDIUM/LOW CI findings are never fixed in the loop, even trivial ones. They become
  issues.
- The cap stays at three. Interactive sessions get it too.
- plan-pr's MEDIUM/LOW tag rows and E8's deferral branch go dead where the policy is on.
  `[deferred]` survives only for stray MEDIUM/LOW threads.
- Build order: the pre-PR loop, then the control PR, then `ci-round` with guard-github and the E8/E12
  amendment, then the skills.
- Each consumer opts in through its own control PR, later.

## Left to the builder

- The exact `TRIMTAB-FINDING v1` fields and the summary table format. The facts job must parse them
  without the model.
- The name of the opt-in key.
- How interactive sessions re-request after a lone `fail-closed` where the instance names no label.
- The module split, following `planreview.py` and `planfacts.py`.
- Test fixtures (recorded facts logs).
