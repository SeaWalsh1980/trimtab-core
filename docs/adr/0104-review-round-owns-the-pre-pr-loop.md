# 0104. `trimtab review-round` owns the pre-PR review loop's verdicts, from a ledger only hooks write

## Status

Proposed (2026-12-20). Accepted when the PR that adds it merges. Designed with the operator in an interactive
session on 2026-12-20; the operator authorised PR A ("Authorise PR A") and chose options (a) for the triage
selection and for session binding. It rewrites no record. It is the "sibling design" ADR 0088 line 19 depends on,
and the trimtab-core record for the command that instance ADR 0055 decisions 6 and 7 require.

## Context

- The instance's `rules/ReviewLoop.md` (RVL-1) requires `trimtab review-round` installed, "with a ledger the agent
  cannot write, and the guards enforcing it and the fix limits, as that command itself reports". It must decide
  authorship, rounds, scope, stuck findings and the verdict. `rules/AuthorisedPlanRuns.md` stops a plan run where it
  is not installed. Until it exists every plan run stops before its first draft and every interactive PR opens
  marked unreviewed.
- Instance ADR 0055 accepts two gaps only: a Bash write may reach the ledger, and outward commands and Bash writes
  cannot all be refused beforehand. Findings content is assembled by the agent (accepted residual).
- ADR 0088: review-round owns the verdicts (l.19); guard-github keeps the round ledger and refuses `gh pr create`
  without `done` on the head; the ledger key is repository plus PR branch for interactive work (l.91).
- What exists: the plan-run ledger (`trimtab/planledger.py`, ADR 0063 §1) under `<config>/guard-state/`, which
  guard-paths refuses to agent writes by physical path (ADR 0029); the E11 recorder on Skill calls
  (`trimtab/adapters/plan_review_record.py`, ADR 0103), limited to `plan/*` branches and the three fixed passes, and
  stripping the plugin prefix (so `mattpocock-skills:code-review` records as `code-review`); `bash_writes.committed()`,
  which works out the commits a Bash call made, on PostToolUse Bash.
- A Skill PostToolUse fires when the skill loads. It carries no pass output and does not show that a pass returned
  (ADR 0063 Amendment 3 residual).
- Pending upstream change (Trimtab, `claude/review-always-triage`): `/review-triage` decides every round, every
  selected pass runs in full, at most ten rounds. This design follows it.
- trimtab-core itself does not run the loop: RVL-1's fix limits forbid the harness and the sources of enforcement,
  which are nearly all of this repository. The operator confirmed the loop is for consuming repositories.
- No measurement drove this design. The time the PR-create check needs is measured in PR B (ENG-6.1).

## Decision

1. **Ledger.** `<config>/guard-state/review-rounds/<sha256 repo>/<sha256 branch>/round-NN.jsonl`, append-only,
   versioned lines, every level private (reusing `guardstate`), one file per round to stay under
   `guardstate.MAX_BYTES`. Written only by hooks. Events: `commit`, `triage`, `pass`, `findings`, `call`,
   `unreviewed`. Session and tool-use ids are stored only as SHA-256. Rows per submission and finding text are bounded.
2. **No stored verdict.** The verdict is a pure function of the ledger and git facts. The command and the PR-create
   check call the same function.
3. **Triage selection (operator: option a).** The hook records the Skill calls as made, by full skill name. The
   command re-runs triage from facts only (merge-base, head, instance configuration, items from `rules-for` over the
   changed paths, as the review-triage skill's step 3 derives them without a plan) and requires the recorded passes
   to include every recalculated one. The agent may add a pass, never drop one. A required bare name (`code-review`)
   is met by that skill or by `code-review:code-review`, never by another plugin's skill of the same name.
4. **A pass has run** when a `findings` submission for that skill on that head is recorded, empty if it found
   nothing. Findings use a block under the marker `trimtab-round-findings v1`, all four severities, keyed by
   `planreview.thread_key` and deduplicated on key plus line (ADR 0088 Amendment 1).
5. **Session binding (operator: option a).** When the agent runs `trimtab review-round`, guard-github's PreToolUse
   records a `call` event with the session hash and head; the command reads the latest `call` for the head. Two
   sessions' calls on one branch during a loop are a stop.
6. **Authorship.** A commit counts as the session's only with a `commit` event recorded by this session's hook
   (bash-writes), and refused when its author identity is not the agent's configured identity (a forgeable field may
   only refuse). A commit counts as the user's only on a server fact: pushed by the user's account, or a signature
   GitHub verifies.
7. **Policy and stops,** as RVL-1 sets them: one to ten rounds; rounds 1–3 fix every finding on a line the change
   adds, 4–10 fix CRITICAL and HIGH there and file MEDIUM and LOW once; a filed finding is never refiled or counted
   as stuck. Stops: failed or empty triage, a missing pass, a CRITICAL or HIGH off the added lines, one in round 10, a
   stuck finding, a secret-scan failure, a fix-limit breach.
8. **Fix limits** (`check-fixes`), over every fix so far: the whole diff from round 1's head to the current head,
   checked before any verdict. "The change's files" are those changed from the merge-base to round 1's head; a test
   is theirs when its name, without test affixes, matches one of them (RVL-1 names no mapping). No suppression or
   skip marker (the instance's `fix_limits.markers`, else E18's defaults); no change to a test line present at the merge-base; no dependency manifest; only the change's files
   and their tests; none of the harness, SEC-7, instruction-file, instance-configuration, plan or enforcement-source
   path classes.
9. **The command is read-only:** `trimtab review-round status|verdict|check-fixes|comment`. `status` reports whether
   the command is installed from the pinned base, the ledger is private, and the hooks it needs are live; it exits
   non-zero otherwise. `comment` prints the one PR comment RVL-1 allows, leaving out security detail unless the
   repository is known to be private; the session posts it.
10. **PR split.** A: ledger, decision, command, this record; `status` reports "not enforced" until B, so the loop
    stays prohibited. B: the recorders and the PR-create gate (guard-github refuses PR creation outside `plan/*`
    without `done` on the exact head; repositories exempt by operator-owned instance configuration, trimtab-core the
    only one proposed). D: `trimtab lint references` refuses a backticked `trimtab <word>` that is no subcommand.
    The interactive escape for an unreviewed PR is decided with B.

## What PR A builds, and what it leaves to PR B

- **Built:** the ledger (`trimtab/reviewround_ledger.py`), the decisions (`trimtab/reviewround.py`: the
  `trimtab-round-findings v1` block, `decide`, `check_fixes`, `added_lines`, `render_comment`) and the read-only
  command (`trimtab/reviewround_reader.py`). guard-tests cases show every write route to
  `guard-state/review-rounds/` refused, with Read and a look-alike path outside `guard-state/` as controls.
- **Not yet:** nothing writes the ledger outside tests, so `verdict` stops with "report only" (no session call)
  and `status` exits 1 naming PR B. The loop stays prohibited, failing closed.
- **Not yet read:** the user's commits as server facts (decision 6). Until PR B reads them, none counts, so a
  commit no recorder saw stops the loop rather than passing it.
- **For PR B:** `trimtab.registry.rules_for` imports `yaml`, which a hook running Python with `-I -S` cannot
  load; the PR-create check must derive the items another way or run the command outside the hook. The
  recompute reads project rule files from the working tree, not from the round's head; PR B reads them at the
  head. Its cost against the 6 s adapter deadline is measured there (ENG-6.1).

## Options considered

| Option | Why it lost |
| :-- | :-- |
| **Local guard-state ledger written only by hooks (chosen)** | — |
| A ledger on GitHub (comments, refs, check runs) | Before a PR exists nothing holds it, and the session's token can write all of these. Making it unwritable needs an App credential the agent cannot reach: new infrastructure (ENG-5). Every hook would call the network inside its 6–9 s budget. |
| An HMAC-signed ledger in the repository | The key would sit on the machine the agent runs on. |
| Store the verdict in the ledger | One more line to forge; a pure recompute cannot disagree with itself. |
| Recompute triage inside the Skill hook | The hook shares a 9 s budget with the gate stage (ADR 0103); triage's git reads alone may take longer. |
| The agent submits triage's output (option b) | The agent would write the input that sets its own review scope; validating it means recomputing anyway. |
| Skill PostToolUse as proof a pass ran | It fires when the skill loads, not when the pass returns. |
| Read findings from the subagent's PostToolUse | Payload shape unverified; needs a new registration (SEC-7). Deferred. |
| Check the session only at PR creation (option b) | Authorship would be found after fixes were made and code run, breaching RVL-1; a loop after a review request alone never reaches a PR. |
| Session identity from an environment variable | The agent can set it. |
| An E-row in the enforcement manifest | RVL-1 has no row; adding one changes instance records. |
| Extend `check-enforcement` to require the command | Blocks plan runs on an unrelated command and widens E20 beyond its text. The lint in D catches the same gap. |
| Amend ADR 0088 | 0088 describes the ready loop; ENG-7.3 prefers a new record for a new decision. |
| A new hook file | The manifest's Guard owner names only guard-paths and guard-github (ADR 0063 §2). |
| Fix limits checked on the whole diff from the merge-base | It would refuse the change itself (a dependency the user asked for, a test the user asked to rewrite), not only the loop's fixes. |
| Exempt repositories by the presence of `.claude/trimtab.json` | The agent can delete it, and an agent-written fact may only refuse, never lift. |

## Consequences

- Plan runs and interactive sessions in consuming repositories can run the loop once A and B are pinned.
- Accepted (0055): a Bash write can reach the ledger; findings content is agent-assembled; the ledger is
  machine-local, so the round count restarts on another machine or a new branch.
- A pass that ran but whose findings were never submitted counts as not run, and the round is incomplete.
- `HOOK_ALLOW_BASH_WRITES` or `HOOK_ALLOW_HARNESS` stops commit recording; authorship then fails closed and the
  loop only reports.
- A `git pull --rebase` or cherry-pick made in the session rewrites others' commits as new ones; the author check
  refuses those whose author is not the agent, and any other remains a residual.
- trimtab-core PRs keep opening marked unreviewed on the operator's say.
- Upstream gaps in RVL-1, for the operator: no list of "local check commands", no local secret scanner, no rule
  mapping a file to its tests. Until listed, `check-fixes` maps tests by path convention and the secret-scan stop
  reads only what the instance configures.
- Instance ADR 0011 says loop state lives on GitHub; this ledger is local, for the reasons above.
