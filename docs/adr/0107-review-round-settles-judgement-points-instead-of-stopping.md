# 0107. `trimtab review-round` settles judgement points instead of stopping

## Status

Proposed: decided with the operator in an interactive session on 2026-12-22, and accepted when the PR that
carries it merges. It amends ADR 0104 decision 7 (the stops) and decision 10 (the output contract), and ADR 0104
carries a pointer here as its Amendment 2. It rewrites no record. The rule text it serves (RVL-1, AGW-2, AGW-4)
changes in the instance's ADR 0059. That PR stays a draft until this one merges, then moves the instance's pin
to this PR's merge commit itself (see Consequences).

## Context

- A review loop in a consuming project paused after round 2 and asked the operator two questions. The first was
  whether to keep ADR wording the agent had added unasked. The second was whether to keep refusing digest-pinned
  Python images, which the plan had said to accept. The operator says a loop should not pause for that.
- Cause: RVL-1 lists the loop's stops and has no "needs sign-off" stop. AGW-4 says "stop on a blocker" and "a
  revised list waits for the user's confirmation", and neither rule says which one wins inside a running loop.
  The session treated its own deviations as blockers.
- `decide` (ADR 0104 decision 7) also stopped on five points no person needs to settle before a PR opens, since
  the reviewer reads the PR anyway:
  - a failed or empty triage;
  - a CRITICAL or HIGH off the lines the change adds;
  - a filed finding back as CRITICAL or HIGH;
  - a stuck finding;
  - a CRITICAL or HIGH in round 10.
- The operator's choices, in order:
  - They first asked for every stop to go. Asked which, they chose the judgement stops only.
  - Asked how to treat a security finding that must be filed on a tracker not known to be private, they chose a
    stop.
  - After a second review, they chose that autonomous plan and issue runs keep the judgement stops, and that a
    failed pass stays a plain stop.
- No measurement drove the decision. The trigger is one observed loop.
- Two reviews shaped it, eight passes each:
  - The first found that the draft's fallback replaced what triage resolved, that it claimed round-ten fixes it
    never checked, and that it dropped decisions from stop verdicts.
  - The second found more:
    - a rewritten history passing as round ten's one fix;
    - a comment claiming fixes `decide` had not judged made;
    - a filed finding's text or place hiding a new blocker;
    - the security hold hiding an earlier stop;
    - plan runs losing their stops;
    - a failed visibility read deciding a false stop.

  The decisions below answer each one.
- The one measurement taken: the review gate gives the reader 3.0 s and measured it at about 1.7 s (ADR 0105).
  The visibility read this record adds, which runs only when a security finding is or was due to be filed, took
  0.37 to 0.51 s over five calls on 2026-12-22. That comes to about 2.2 s, inside the bound.

## Decision

1. **Outside a run, a judgement point never stops the loop.** Each is settled and named under "Decisions for the
   reviewer", and the loop goes on:
   - **Triage fails or selects no pass:** the round requires every row triage did resolve, plus the fixed three
     passes. `FALLBACK_PASSES` equals the plan run's `planledger.PASSES`, which a test checks. Review is only
     widened over what triage resolved. When triage resolved nothing, only the fixed three run, which can be
     less than a clean triage would have chosen; the decision says so ("it resolved none").
   - The reader keeps the resolved rows on `fail_closed` and on a row with no skill configured, and takes home
     paths out of the error text.
   - **A CRITICAL or HIGH off the lines the change adds:** filed, never fixed (RVL-1 scope).
   - **A filed finding that comes back CRITICAL or HIGH, having been filed lower:** left open, since RVL-1 forbids
     fixing it or filing it again. It is named once, never again each round.
   - **How a finding counts as filed:**
     - Off the lines the change adds, by its key, or by its path, line, category and rule, so an edit to the line
       cannot unfile it.
     - On a line the change adds, by key alone. For a CRITICAL or HIGH, also only on the line it was filed at,
       since the key holds no line. A new finding that shares only a filed finding's text or place is judged
       afresh.
   - **A stuck finding** (one listed to fix that comes back): filed once and not fixed again. A finding gets one
     decision a round.
   - **A CRITICAL or HIGH in round 10:** a `fix` verdict with code `fix_final`.
     - Round ten's head must still be on the branch, and exactly one commit, the head, may follow it. Otherwise
       the verdict is the kept `round_ten_moved` stop.
     - On that commit the verdict is `done`, with the secret scan still read.
     - A finding counts as fixed (unreviewed) only where the commit changes its line on the old side
       (`touched_lines`, read only then). Any other is filed, never claimed as fixed, so the security hold
       applies to it.
     - `Verdict.round_ten` carries each one's outcome, and the comment renders from it.
2. **A run keeps the judgement stops.** In an autonomous plan or issue run, the first point settled is a stop
   with the code it had before this record: `triage_failed`, `no_pass`, `off_scope_blocker`, `filed_blocker`,
   `stuck`, or `round_ten_finding` for a CRITICAL or HIGH in round 10. The decisions still ride on the stop.
   - The reader turns run mode on for `--run`, for `TRIMTAB_PLAN_RUN=1` in its environment, or for a `plan/*`
     branch. No signal turns it off.
   - Each signal only adds stops, so one an agent writes cannot loosen anything.
   - APR-2 already names these stops, and AIR runs RVL-1, which tells an issue run to pass `--run`. No code fact
     identifies an issue run, and none can run yet, since AGW-1 approves no issue until its command exists.
3. **The stops that stay, in any loop:**
   - `secret_scan`;
   - `report_only`, `author_mismatch` and `no_commits`;
   - `fix_limits`;
   - `too_many_rounds`;
   - `round_ten_moved`: the head moved after a round 10 that had nothing to fix, round ten's head left the
     branch, or anything but one fix commit followed it;
   - `ledger_order`, `incomplete_round` and `head_moved_incomplete`;
   - new, `security_unfileable`:
     - It applies when a security finding is due to be filed, or was in any replayed round, on a repository not
       known to be private. Filing it would disclose it and asking first would pause the loop, so the loop stops
       and names no finding in its reason (`hold_unfileable`).
     - It holds for every later verdict on the branch.
     - A stop already reached keeps its own code and reason; the hold is added to it as a decision ("filing
       held"), so it never hides a failed secret scan or a foreign commit.
     - A finding counts as security when any pass's copy of it does, not only the copy kept, and the verdict
       JSON's `security` flag reads the same way.
     - The reader asks GitHub for visibility only when such a finding is or was due. On `verdict` a failed read
       decides nothing (exit 2) and never yields a false stop. On `comment` a failed read counts as not private.

   Every verdict reached after the rounds are replayed carries the decisions settled so far, a stop included.
   RVL-1 also stops on a pass that fails or returns nothing usable. The command cannot see a pass fail, since it
   sees only a submission or none, and keeps answering `passes_missing`, so that stop is the session's.
4. **Output: a change to version 1, stated rather than versioned.** It amends ADR 0104 decision 10, which allowed
   additions only.
   - Outside a run, six codes are no longer emitted: `triage_failed`, `no_pass`, `off_scope_blocker`,
     `filed_blocker`, `stuck` and `round_ten_finding`. A run still emits each.
   - Outside a run, a round-10 CRITICAL or HIGH changes kind, from `stop` to `fix` (`fix_final`).
   - Added:
     - the code `security_unfileable`;
     - `Verdict.decisions` and `Verdict.round_ten`;
     - the verdict JSON's `decisions`, each `{text, security}`, `security` meaning the text is security detail
       as the comment withholds it, so a session copying one into a PR body knows to withhold it;
     - `--run`;
     - `comment --decision TEXT`, repeatable and accepted only on `comment`: at most 200 values, each 1 to 500
       printable ASCII characters and not blank, or exit 2.
   - `OUTPUT_VERSION` stays 1. Its consumers are this repository's review gate, which reads only `done` and the
     head, and the instance's rules, which change with this record. A plan run gets its codes back. No other
     consumer branches on a removed code, so a v2 and a reader of both would cost a pin cycle for nothing.
   - Migration: a consumer that branched on a removed code passes `--run` to keep it, or reads its absence as
     "not stopped" and reads `decisions` for the point instead.
5. **The comment.**
   - "Decisions for the reviewer" comes first, in a budget of its own (`MAX_DECISION_CHARS`, 20,000 characters).
     The findings rows, which `verdict` lists in full, are what a long comment cuts.
   - It lists the loop's decisions (the replayed rounds' and the verdict's, without repeats), then the
     session's own.
   - The session's own points are a spec or plan deviation, or a choice it thinks needs sign-off. RVL-1 says how
     each is settled: the user's request, then the spec or plan, then the session's own option. The session lists
     each in the PR body and passes it to the comment with `--decision`.
   - On a repository not known to be private, the loop's decisions are withheld as the verdict's reason is. A
     held security finding reads "held, not filed", never "filed".
   - The session's prose is withheld whole when it reads as security, whatever the ledger holds: on the security
     stems, on a short security word as a whole word (`token`, `auth`, `keys`), on a SEC rule ID (`SEC-` and a
     digit) in any case, or on a withheld category. Its locations and bare file paths are masked. This is
     keyword matching on the agent's own text: defence in depth, and not the only control (SEC-4).
   - Cells also escape `*`, `_` and line breaks, so no text can fake the comment's structure.
6. **Precedence.** Inside a running loop, RVL-1 wins over AGW-4's "stop on a blocker" and "a revised list waits
   for confirmation" for the points in decisions 1 and 5 (instance ADR 0059). A run keeps decision 2's stops.

## Options considered

- **Remove every stop (rejected).** The operator first asked for this. It would let a loop push a leaked secret,
  run or fix code nobody here wrote, edit tests, the harness or SEC-7 controls through a fix, file a security
  finding in public, and run without a bound. Those stops hold RVL-1's authorship and fix-limit rules, AGW-3,
  ENG-6.4, SEC-2.4 and SEC-2.5; they are not judgement. The operator then chose judgement stops only.
- **Keep the original brief only (rejected).** Add a "never pause for sign-off" rule and keep all five existing
  judgement stops: failed or empty triage, a CRITICAL or HIGH off the lines, a filed finding back as one, a stuck
  finding, and one in round 10. The loop would still halt on each for points the PR reviewer decides anyway.
- **Settle the points in runs too (rejected by the operator).** Unattended runs would open draft PRs past a
  stuck or off-lines CRITICAL with nobody watching. It would also change APR-2 and AIR, which this change was
  not authorised to touch.
- **Run a failed pass once more and stop on the second failure (rejected by the operator).** It was not part of
  the operator's choice, and the command cannot count attempts, so the bound would rest on the session's memory.
- **Fall back to the fixed three passes alone (rejected after review).** The first draft did this. It made a
  failed triage, which an unmapped file can cause, ask for less review than a clean run.
- **Accept any head after round 10 as its fix (rejected after review).** The first draft did this. It let
  unbounded commits, or a rewritten history, reach `done` described as fixes.
- **Leave an unfixed round-10 finding open (rejected after review).** It ended `done` unfiled, so a security
  finding escaped the hold.
- **A new `needs_signoff` stop code (rejected).** It names the pause instead of removing it.
- **Store the session's decisions in the ledger (rejected for now).** It would need a new event type, a recorder
  and a ledger version bump. The comment flag carries the text the session already writes into the PR body. That
  text is agent-written, like finding text, which ADR 0104 already accepts.
- **Bump `OUTPUT_VERSION` to 2 (rejected).** See decision 4.

## Consequences

- Outside a run, a PR can open with a known CRITICAL or HIGH that was filed, left open or fixed unreviewed in
  round 10. Each is listed under "Decisions for the reviewer", and the reviewer and the admin's merge approval
  are the gate.
- A session may also decline a fix, letting an in-scope CRITICAL come back stuck so that it is filed. That route
  is visible only through the decision line.
- A loop whose triage keeps failing runs the resolved rows and the fixed three every round, instead of stopping.
  The cause shows in each round's decision.
- A security finding due to be filed on a repository not known to be private now stops the loop, and keeps
  stopping it for the rest of the branch. Before, the session could ask the user. Two ways out:
  - the operator's launch override (ADR 0105), which marks the PR unreviewed;
  - a new branch without the finding.
- An in-scope finding is matched to a filed one more strictly, so one whose line moved is judged afresh and may
  be listed to fix or filed a second time. That costs a round or an issue, never a silent drop.
- The session's own decisions are only as complete as the session makes them. Nothing checks that every
  deviation is listed, or that the PR body withholds what the verdict JSON marks `security`.
- Issue-run stops rest on the session passing `--run`, since no code fact identifies an issue run. Today no
  issue run can start (AGW-1). The review gate's own verdict call passes no `--run`, so for a run that only the
  flag marks, the gate can see `done` where the session saw a stop.
- The reader sees two of the three plan-run signals guard-github uses: `TRIMTAB_PLAN_RUN=1` and a `plan/*`
  branch. It cannot see the third, a session recorded as autonomous earlier, because the ledger keeps only a hash
  of the session id. Every autonomous run is launched with `TRIMTAB_PLAN_RUN=1`, so the gap is a run that has
  lost its environment flag and left its `plan/*` branch. Closing it means recording `--run` in the ledger, which
  needs a ledger version bump, so it is left for later.
- **Landing order.** Until the instance's RVL-1 changes (ADR 0059), the installed rule still says to stop where
  this code settles. The instance PR stays a draft until this PR merges, then moves its pin to this PR's merge
  commit in the same PR before it is marked ready.
- Plan runs keep their own stops (AuthorisedPlanRuns, `planreview`), and with decision 2 the command makes them.

## Amendment 1: a HIGH about documentation alone does not stop a plan run (ADR 0115, 2027-01-01)

Under decision 2 a run stops on a CRITICAL or HIGH off the change's lines (`off_scope_blocker`). ADR 0112 took out a
finding older than the change, for a plan run. ADR 0115 decision 3 takes out one more there: a HIGH about documentation
alone, on a line that holds no code. Both are filed and listed.
