# 0107. `trimtab review-round` settles judgement points instead of stopping

## Status

Proposed: decided with the operator in an interactive session on 2026-12-22, and accepted when the PR that
carries it merges. It amends ADR 0104 decision 7 (the stops) and decision 10 (the output contract), and ADR 0104
carries a pointer here as its Amendment 2. It rewrites no record. The rule text it serves (RVL-1, AGW-2, AGW-4)
changes in the instance's ADR 0059, which must not merge before this record's PR merges and the instance's pin
moves to it (see Consequences).

## Context

- A review loop in a consuming project paused after round 2 and asked the operator two questions. The first was
  whether to keep ADR wording the agent had added unasked. The second was whether to keep refusing digest-pinned
  Python images, which the plan had said to accept. The operator says a loop should not pause for that.
- Cause: RVL-1 lists the loop's stops and has no "needs sign-off" stop. AGW-4 says "stop on a blocker" and "a
  revised list waits for the user's confirmation", and neither rule says which one wins inside a running loop.
  The session treated its own deviations as blockers.
- `decide` (ADR 0104 decision 7) also stopped on points no person needs to settle before a PR opens, since the
  reviewer reads the PR anyway: a failed or empty triage, a CRITICAL or HIGH off the lines the change adds, a
  filed finding back as CRITICAL or HIGH, a stuck finding, and a CRITICAL or HIGH in round 10.
- The operator first asked for every stop to go. Asked which, they chose the judgement stops only. Asked how to
  treat a security finding that must be filed on a tracker not known to be private, they chose a stop.
- No measurement drove this. The trigger is one observed loop. A review of this change (eight passes) found the
  first draft's fallback replaced what triage resolved, claimed round-ten fixes it never checked, and dropped
  decisions from stop verdicts. All three are corrected in the decisions below.

## Decision

1. **A judgement point never stops the loop.** Each is settled and named under "Decisions for the reviewer", and
   the loop goes on:
   - **Triage fails or selects no pass:** the round requires every row triage did resolve, plus the fixed three
     passes. `FALLBACK_PASSES` equals the plan run's `planledger.PASSES`, which a test checks. The set is only
     ever widened, so a failed triage never asks for less review than a clean one (SEC-2.5). The reader keeps the
     resolved rows on `fail_closed` and on a row with no skill configured.
   - **A CRITICAL or HIGH off the lines the change adds:** filed, never fixed (RVL-1 scope).
   - **A filed finding that comes back CRITICAL or HIGH, having been filed lower:** left open, since RVL-1 forbids
     fixing it or filing it again. It is named once, never again each round. A finding counts as filed by its key
     or by what it is apart from its line's text (path, line, category, rule), so an edit to the line cannot
     unfile it. A CRITICAL or HIGH on a line the change adds is matched by key alone, so a new blocker that only
     shares a filed finding's place is still listed to fix.
   - **A stuck finding** (one listed to fix that comes back): filed once and not fixed again. A finding gets one
     decision a round.
   - **A CRITICAL or HIGH in round 10:** a `fix` verdict with code `fix_final`. Exactly one commit may follow
     round 10's head; more is the kept `round_ten_moved` stop. On that commit the verdict is `done`, with the
     secret scan still read. A finding counts as fixed (unreviewed) only where the commit changes its line on
     the old side (`touched_lines`, read only then). Any other finding is listed as left open, never claimed as
     fixed.
2. **The stops that stay:**
   - `secret_scan`;
   - `report_only`, `author_mismatch` and `no_commits`;
   - `fix_limits`;
   - `too_many_rounds`;
   - `round_ten_moved` (the head moved after a round 10 that had nothing to fix, or more than one commit followed
     a round 10 that did);
   - `ledger_order`, `incomplete_round` and `head_moved_incomplete`;
   - new, `security_unfileable`: a security finding is, or in any replayed round was, due to be filed, on a
     repository not known to be private. Filing it would disclose it and asking first would pause the loop, so
     the loop stops and names no finding (`hold_unfileable`). The stop holds for every later verdict on the
     branch. A finding counts as security when any pass's copy of it does, not only the copy kept, and the
     verdict JSON's `security` flag reads the same way. The reader asks GitHub for visibility only when such a finding is due, so the
     review gate's usual read gains no call.

   Every verdict reached after the rounds are replayed carries the decisions settled so far, a stop included.
   RVL-1 also stops on a pass that fails or returns nothing usable twice on one head. The command cannot see a
   pass fail, since it only sees a submission or none, and keeps answering `passes_missing`, so that stop is the
   session's.
3. **Output: a change to version 1, stated rather than versioned.** It amends ADR 0104 decision 10, which allowed
   additions only.
   - Six codes are no longer emitted: `triage_failed`, `no_pass`, `off_scope_blocker`, `filed_blocker`, `stuck`
     and `round_ten_finding`.
   - A round-10 CRITICAL or HIGH changes kind, from `stop` to `fix` (`fix_final`).
   - Added: the code `security_unfileable`, `Verdict.decisions`, the verdict JSON's `decisions`, and
     `comment --decision TEXT`. The flag is repeatable and accepted only on `comment`: at most 200 values, each
     1 to 500 printable ASCII characters, or exit 2.
   - `OUTPUT_VERSION` stays 1. Its consumers are this repository's review gate, which reads only `done` and the
     head, and the instance's rules, which change with this record. No consumer branches on a removed code, so a
     v2 and a reader of both would cost a pin cycle for nothing.
   - Migration: a consumer that branched on a removed code reads its absence as "not stopped" and reads
     `decisions` for the point instead.
4. **The comment.**
   - "Decisions for the reviewer" comes first, in a budget of its own (`MAX_DECISION_CHARS`, 20,000 characters).
     The findings rows, which `verdict` lists in full, are what a long comment cuts.
   - It lists the loop's decisions (the replayed rounds' and the verdict's, without repeats), then the
     session's own: a spec or plan deviation, or a choice it thinks needs sign-off.
   - On a repository not known to be private, the loop's decisions are withheld as the verdict's reason is. The
     session's prose is withheld whole when it reads as security, whatever the ledger holds. It reads as security
     on the security stems, a short security word as a whole word (`token`, `auth`, `keys`), `SEC-` in any case,
     or a withheld category. Its locations and bare file paths are masked.
   - Cells also escape `*`, `_` and line breaks, so no text can fake the comment's structure.
5. **Precedence.** Inside a running loop, RVL-1 wins over AGW-4's "stop on a blocker" and "a revised list waits
   for confirmation" for the points in decisions 1 and 4 (instance ADR 0059).

## Options considered

- **Remove every stop (rejected).** The operator first asked for this. It would let a loop push a leaked secret,
  run or fix code nobody here wrote, edit tests, the harness or SEC-7 controls through a fix, file a security
  finding in public, and run without a bound. Those stops hold RVL-1's authorship and fix-limit rules, AGW-3,
  ENG-6.4, SEC-2.4 and SEC-2.5; they are not judgement. The operator then chose judgement stops only.
- **Keep the original brief only (rejected).** Add a "never pause for sign-off" rule and keep the existing stops:
  failed or empty triage, a CRITICAL or HIGH off the lines, one in round 10, a stuck finding, a secret-scan
  failure, a fix-limit breach. The loop would still halt on four of them for points the PR reviewer decides
  anyway.
- **Fall back to the fixed three passes alone (rejected after review).** The first draft did this. It made a
  failed triage, which an unmapped file can cause, ask for less review than a clean run.
- **Accept any head after round 10 as its fix (rejected after review).** The first draft did this. It let
  unbounded commits reach `done` described as fixes.
- **A new `needs_signoff` stop code (rejected).** It names the pause instead of removing it.
- **Store the session's decisions in the ledger (rejected for now).** It would need a new event type, a recorder
  and a ledger version bump. The comment flag carries the text the session already writes into the PR body. That
  text is agent-written, like finding text, which ADR 0104 already accepts.
- **Bump `OUTPUT_VERSION` to 2 (rejected).** See decision 3.

## Consequences

- A PR can open with a known CRITICAL or HIGH that was filed, left open or fixed unreviewed in round 10. Each is
  listed under "Decisions for the reviewer". The reviewer and the admin's merge approval are the gate.
- A session may also decline a fix, letting an in-scope CRITICAL come back stuck so that it is filed. That route
  is visible only through the decision line.
- A loop whose triage keeps failing runs the resolved rows and the fixed three every round, instead of stopping.
  The cause shows in each round's decision.
- A security finding due to be filed on a public repository now stops the loop. Before, the session could ask
  the user.
- The session's own decisions are only as complete as the session makes them. Nothing checks that every
  deviation is listed.
- **Landing order.** Until the instance's RVL-1 changes (ADR 0059), the installed rule still says to stop where
  this code settles. The instance PR must bump its pin to this PR's merge commit in the same change, and must
  not merge before this PR does.
- Plan runs keep their own stops (AuthorisedPlanRuns, `planreview`), and so do issue runs. This record changes
  neither.
