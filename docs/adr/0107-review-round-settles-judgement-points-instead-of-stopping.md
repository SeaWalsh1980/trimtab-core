# 0107. `trimtab review-round` settles judgement points instead of stopping

## Status

Proposed. Decided with the operator in an interactive session on 2026-12-22. It amends ADR 0104 decision 7
(the stops) and adds a field and a flag under decision 10. It rewrites no record. The rule text it serves
(RVL-1, AGW-2, AGW-4) changes in the instance repository's own PR and record.

## Context

- A review loop in a consuming project paused after round 2 and asked the operator two questions. The first was
  whether to keep ADR wording the agent had added unasked. The second was whether to keep refusing digest-pinned
  Python images, which the plan had said to accept. The operator says a loop should not pause for that.
- Cause: RVL-1 lists the loop's stops and has no "needs sign-off" stop. AGW-4 says "stop on a blocker" and "a
  revised list waits for the user's confirmation", and neither rule says which one wins inside a running loop.
  The session treated its own deviations as blockers.
- `decide` (ADR 0104 decision 7) also stopped on points no person needs to settle before a PR opens: failed or
  empty triage, a CRITICAL or HIGH off the lines the change adds, a filed finding back as CRITICAL or HIGH, a
  stuck finding, and a CRITICAL or HIGH in round 10. The operator says stops like these hinder automation.
- Some stops do hold a safety line: a secret-scan failure, a commit this session or the user did not write
  (report only), a fix that breaks the fix limits, a round past ten, and ledger integrity (rounds out of order,
  a round left incomplete, the head moving mid-round).
- No measurement drove this. The trigger is one observed loop.

## Decision

1. **Judgement points never stop the loop.** Each is settled and named under "Decisions for the reviewer", and
   the loop goes on:
   - triage fails or selects no pass: the round needs the fixed three passes (`FALLBACK_PASSES`, equal to the
     plan run's `planledger.PASSES`, which a test checks);
   - a CRITICAL or HIGH off the lines the change adds is filed, never fixed (RVL-1 scope);
   - a filed finding that comes back CRITICAL or HIGH is left open: RVL-1 forbids fixing it or filing it again;
   - a stuck finding (one listed to fix that comes back) is filed once and not fixed again;
   - a CRITICAL or HIGH in round 10 is a `fix` with code `fix_final`. Once the head moves after it, the verdict
     is `done` (the secret scan is still read), and each such fix is listed as fixed but unreviewed.
2. **The stops that stay:** `secret_scan`, `report_only` / `author_mismatch` / `no_commits`, `fix_limits`,
   `too_many_rounds`, `round_ten_moved` (the head moved after a round 10 that had nothing to fix),
   `ledger_order`, `incomplete_round`, `head_moved_incomplete`. The codes `triage_failed`, `no_pass`,
   `off_scope_blocker`, `filed_blocker`, `stuck` and `round_ten_finding` are no longer emitted. A consumer that
   branched on them reads them as absent, never as renamed.
3. **Output, additive within version 1.** `Verdict.decisions` and the verdict JSON's `decisions` list the
   loop's own points. `comment --decision TEXT` (repeatable, only on `comment`, at most 200, each 1 to 500
   printable ASCII characters, or exit 2) adds the session's own points: a spec or plan deviation, or a choice
   it thinks needs sign-off. The comment lists the loop's decisions first, then the session's, escaped like a
   finding, under the same security withholding as the verdict's reason and within the size budget.
4. **Precedence.** Inside a running loop, RVL-1 wins over AGW-4's "stop on a blocker" and "a revised list waits
   for confirmation" for these points (instance record).

## Options considered

- **Remove every stop (rejected).** The operator first asked for this. It would let a loop push a leaked
  secret, run or fix code nobody here wrote, edit tests, the harness or SEC-7 controls through a fix, and run
  without a bound. Those stops are safety controls, not judgement, and ENG-6.4 and SEC-2.4 require them. The
  operator then chose judgement stops only.
- **Keep the original brief only (rejected).** Add a "never pause for sign-off" rule and keep all six RVL-1
  stops. The loop would still halt on failed triage, off-scope blockers, stuck findings and round 10. None of
  these needs a person before the PR, which the reviewer reads anyway, so the operator rejected it.
- **A new `needs_signoff` stop code (rejected).** It names the pause instead of removing it.
- **Store the session's decisions in the ledger (rejected for now).** It would need a new event type, a
  recorder and a ledger version bump. The comment flag carries the text the session already writes into the PR
  body. That text is agent-written, like finding text, which ADR 0104 already accepts.

## Consequences

- A PR can open with a known CRITICAL or HIGH filed, left open or fixed unreviewed. It is listed under
  "Decisions for the reviewer" in the comment and the PR body. The reviewer and the admin's merge approval are
  the gate.
- A loop whose triage keeps failing runs the three fixed passes every round instead of stopping. The cause
  (for example an unreadable review-triage config) shows in each round's decision, not as a stop.
- The session's own decisions in the comment are only as complete as the session makes them. Nothing checks
  that every deviation is listed.
- Plan runs keep their own stops (AuthorisedPlanRuns, `planreview`). This record does not change them.
