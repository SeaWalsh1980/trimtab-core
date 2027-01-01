# 0112. A plan run files a finding older than its change, and goes on

## Status

Accepted when the pull request that carries it merges. It loosens one stop of a plan run, by the operator's
decision of 2026-12-29. It amends ADR 0107 decision 2 for the code `off_scope_blocker`, and the findings block of
ADR 0104 decision 4. Neither record is rewritten.

## Context

- In a run, `trimtab review-round verdict` stopped on any CRITICAL or HIGH off the lines the change adds. A plan
  run stopped in its first review round on two such findings that the merge-base already had. The change had
  neither caused them nor made them worse, and the run could not fix them: they were out of its scope.
- A plan that touches old code will often meet old faults, so the stop fires on work that is sound.
- Being off the added lines does not show that a finding is old. A change in one place can cause or worsen a fault
  that shows in another.

## Decision

1. **In a plan run, an old CRITICAL or HIGH is filed and the run goes on.** It is old only when both hold:
   - the file already had the finding's line at the merge-base: a diff that reads the file as text, whatever its
     attributes, does not add the line, and the same file there holds its text;
   - every finding any pass raised at that place carries the origin `pre-existing`.
2. **The findings block becomes version 2**, with an `origin` column after `rule`: `introduced`, `worsened`,
   `pre-existing` or `unknown`. Version 1 is still read, with every origin `unknown`. The ledger's items gain an
   optional `origin`, left out when unknown, so ledgers already on disk are read as they were.
3. **Anything else keeps the stop**: caused, worsened, unknown, no origin, passes that disagree, or a line not shown at
   the merge-base. An old finding a later round calls worsened, or no longer shows to be old, stops there.
4. **Raised again, a filed old finding does not stop the run** and is not filed twice. If a fix has put it on a line the
   change adds, it is judged afresh as in scope. That also holds outside a run.
5. **The verdict JSON gains `pre_existing`**: every such finding over all rounds, which the plan skills put at the top
   of the PR body. Each is also a decision for the reviewer in the loop's comment.
6. **Only a `plan/*` branch turns this on.** `TRIMTAB_PLAN_RUN` and `--run` still only add stops. A command can set its
   own environment, while the rounds judged are the ledger's for the branch.
7. **Unchanged:** a secret scan that does not pass, a security finding due to be filed on a repository not known to be
   private, the CI review's own verdict (E7, E8), and an issue run off a `plan/*` branch.

## Options considered

- **The command decides from the diff alone (rejected).** It cannot see that a change elsewhere worsened the fault.
- **The session decides (rejected).** It wrote the change, and the operator asked that it not judge this.
- **A second review pass on the merge-base (rejected).** It doubles the passes, and two passes that word a finding
  differently cannot be matched.
- **Lower the severity of old findings (rejected).** Severity comes from the rule breached and the harm, never age.
- **Do the same for the CI review (left for later).** Its rows are the instance's to restate, and the consuming
  project's own check fails on any CRITICAL or HIGH.

## Consequences

- "Not made worse" rests on the review passes' word, as severity already does. The session copies their answers into
  the block, so it could write a false one; that is the residual ADR 0104 accepts for finding text. The PR body and
  the reviewer are the check.
- A PR can reach review with a known old CRITICAL or HIGH, listed at its top.
- An issue run on a `plan/*` branch would be treated as a plan run, since no code fact identifies one (ADR 0107). No
  issue run can start today, and the plan-run guards hold that branch.
- An old finding that the CI review raises still stops the run.
- A findings file without the new column stops a run as before, so passes must be told to state an origin.
- An older base refuses a ledger line that holds an origin. A branch reviewed under this version cannot go back to an
  earlier one part way.

## Amendment 1: the list has a second kind (ADR 0115, 2027-01-01)

Decision 3's list of what still stops a plan run is narrowed by ADR 0115 decision 3: a HIGH about documentation alone is
filed as an old finding is, and listed under the verdict's `documentation` key. A finding that is both is listed once, as
old; one filed as old that a later round calls worsened, and that is documentation alone, is listed under both. An old
finding filed as HIGH that comes back CRITICAL is listed again, as CRITICAL.
