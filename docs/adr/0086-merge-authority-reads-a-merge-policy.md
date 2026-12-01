# 0086. merge-authority reads a merge policy, for a policy merger that is not armed

## Status

Proposed; accepted when the PR that adds it merges. Builds on ADR 0043
(`docs/adr/0043-merge-authority-check-decides-whose-approval-a-pr-needs.md`), ADR 0057 and ADR
0065; edits none of them. It is the trimtab-core part of the Trimtab instance's merge-policy record
(step 3 there, "a policy input and a diff-against-policy step"), called "the instance record" below.
It is the instance's own ADR 0048; this repository's 0048 is an unrelated record. This one departs
from the instance record in five places, listed under Decision. It changes no workflow, ruleset or rule: it adds checker code that nothing
calls until a later change wires it, so nothing is armed.

## Context

The instance record lets a separate GitHub App, the policy merger, merge some PRs that are not an authorised
plan's, under a path list, a limit and a kill switch, decided by `merge-authority` and never by the
model. `check-merge-authority` had no policy input and judged a non-plan PR on the admin's approval
alone. The instance record left to this record the form of the check, and named the open points: how the
approvals file's schema is read, how CODEOWNERS is read as an exclusion list, how the merge limit is
counted, and what "fails without its guard" means for a new route.

Two things the checker cannot know are marked UNVERIFIED and sit in one place each: the approvals
file's schema (relayed second-hand from the vendor's public beta, the instance record's Decision 1), and the
spellings `bot:<name>` and `!<account>` (`mergepolicy.bot_token`, `mergepolicy.excluded`).

SEC-2.3's standing confirmation covers only approving, resolving review threads and merging on an
authorised plan's item PRs. This change merges nothing and writes nothing, so it needs none of that;
the instance record's step 5 changes the rule before anything is armed.

## Decision

`trimtab check-merge-authority` takes an optional `--policy-merger LOGIN`. Without it nothing
changes: the policy is never read, and every existing test passes unchanged. With it, on a head
outside `plan/`, the policy merger's approval counts as the admin's does, and only when:

- the merge policy at the base lets it (below), and
- the approver route's server facts hold under the policy route's name (ADR 0057, 0065): the agent
  opened the PR and alone pushed its branch, every required check has passed as a real job, the
  ruleset's containment is on, and the head is fresh. The admin's approval reads none of it.

The policy is read lazily, only when the merger's approval is the deciding one, so a broken policy
can only stop the merger, never the admin.

A new `trimtab check-policy-merge` is what the merger runs right before it merges (`policymerge.py`).
It reads the PR from the server, refuses a draft, a closed or plan PR, a fork, a blocking label,
GitHub's auto-merge, or a head other than the one given, judges the same policy and facts with this
check's own slot read, counts the merger's merges, reads the PR once more, and prints `verdict=act`,
`noop` or `refuse` and one JSON log line. Exit 0 for act and noop, 1 for refuse, 2 for a read that
failed.

**The policy**, read from the base commit and never the head (`mergepolicy.py`):

- Only `.claude/approvals.yaml`. Any other `.claude/approvals.*` at the base closes the route. Strict
  YAML: one document, no duplicate or merge key, no anchor or alias, closed key sets, at most 64 KiB.
- The file arms only with an explicit `mode: enforce`. `observe`, or no `mode`, never passes; an
  `observe` run reports `would_pass` in the log, so the rollout can be compared with the admin.
- The allowlist is the seats. An allow rule has no `if`, one seat of one, `from` naming `bot:<merger>`
  and nothing else positive, and plain narrow globs that are not the whole tree. Every other rule's
  every seat must exclude `!bot:<merger>` and `!<agent>`, and a rule over `**` alone must exist. No
  allow rule is the soft stop: the admin disarms by merging a PR that removes them.
- A changed path passes only when an allow rule covers it (anchored, case-sensitive, `*` within a
  segment, no dotfile wildcard), no other rule but the catch-all names it (any case, any depth, `*`
  across `/`), it is not admin-only, not under `docs/adr` or `docs/plans`, not owned by CODEOWNERS at
  the base, and is a plain file edit. The verdict does not depend on how the file orders its rules.
- CODEOWNERS at the base is the union of `.github/CODEOWNERS`, `CODEOWNERS` and `docs/CODEOWNERS`,
  read as an exclusion list. None, one that is not a regular file, a line with no owner, a section,
  negation, escape or class, or a list that does not own the probes (the workflows folder, the
  approvals file, `docs/adr`, CODEOWNERS itself) closes the route. A repository whose CODEOWNERS is
  `*` owns everything, so the route is inert there by construction.

**The limit**: 20 merges by the merger in a rolling 24 hours, counted from the server's issue events
by the merger's login, checked at merge time and not in the job, with GitHub auto-merge refused so
every merge is recorded under that identity. The read is bounded at ten pages of 100 events; a window
with more events, an unordered list or a bad row is an error, never a smaller count.

**Constants.** The limit, the window and the other bounds are code constants. Only a PR the admin
merges, with a decision record, changes them; no input and no agent can.

**Departures from the instance record**, each the operator's decision on 2026-12-01:

1. The limit is 20, not 10.
2. The file is `.claude/approvals.yaml` alone; the instance record's `.claude/approvals.yml` is not read, and a
   `.yml` beside it closes the route.
3. The file arms only with an explicit `mode: enforce`; an absent mode is not armed.
4. Only PRs the agent opened are eligible, with ADR 0057's push-chain test. The instance record did not say.
5. There is no size cap (the instance record's Decision 4 had about 50 changed lines). The bounds left are the
   path class, CODEOWNERS and the admin-only paths, the agent-only chain, 20 merges a day, and the
   admin's `enforce`. One merge can carry any amount of text under an allowed path.

## Options considered

| Option | Why it lost |
|---|---|
| Tighten the instance's enforcement-table rows instead of a new record | Its rows are plan-run rows; the "fails without its guard" duty is SEC-2.3's "Shown by tests". This is a new route and the departures need a record |
| Read the policy from the PR head | A PR could widen its own permission and merge itself (the instance record) |
| Rely on how the vendor orders rules (first or last match) | Not known, and a wrong guess fails open. Judging every path against every rule makes the verdict independent of order |
| Read both `.yaml` and `.yml` | The operator wants one name; two files are two policies to disagree |
| Absent `mode` means armed (the vendor's default, if it is one) | Not explicit; least permission means nothing passes unless the file says `enforce` |
| Count merges with a search query | Search lags, so it undercounts |
| Count merges per PR (`merged_by`) | One request per PR is the N+1 pattern ENG-6.2 prohibits, and needs the list first |
| Count merges with GraphQL | Banned in this repository by `test_no_graphql` |
| A repository variable or a file as the counter | An agent can write both; the count must come from the server's record |
| Count in the job as well as at merge time | A red check would linger until the window rolls, and the job cannot see merges that happen after it |
| Let any author's PR be eligible | A person's PR would be merged by a bot without the admin; the instance record intended Claude's own PRs |
| Keep the 50-line cap | The operator saw no reason for it: CODEOWNERS already puts the paths that matter in the admin's hands |
| Merge with GitHub auto-merge | The merge would not be recorded under the merger's identity, so the count would miss it |
| Skip `containment_problems` on the policy route | The ruleset's guards (code-owner review, last-push approval, the workflow lock) are what keep a bad merge from landing around the check |

## Consequences

- Nothing changes until the SEC-7 follow-ups land, each its own PR: `plan-scope.yml` passing
  `--policy-merger` and `--agent`, the merger App's merge workflow calling `check-policy-merge`,
  the SEC-7 table row, the SEC-2.3 change, and arming. The approvals file does not exist yet, so a
  merger approval today fails with "no .claude/approvals.yaml at the base commit".
- **Negative, accepted:** no size cap, so a merge in an eligible class can carry any amount of text.
  Docs are read by agents, so this is a channel into them. The path class, CODEOWNERS and the daily
  limit bound it; the admin can re-add a cap in a later record if observe-mode shows a need.
- **Negative, accepted:** a pass of the `merge-authority` job on the merger's approval is not leave to
  merge. The limit, the auto-merge refusal, the labels and the draft test are read only by
  `check-policy-merge`, as the instance record put the limit at merge time. GitHub cannot restrict who clicks
  merge (ADR 0043), so a merge by another account around that step is limited by neither; the
  wrap-merged skill's `merged_by` check still stops a chain after it, and the merger's identity is
  what the count keys on. The job does refuse a fork's head and a base other than the default branch.
- `check-policy-merge` does not read review threads or conversation comments for the agent's replies,
  as `check-approver-route` does before a merge (ADR 0057). The approver's merge needs those replies
  because it resolves threads itself; here a reply is a fact the agent writes, and an agent-written
  fact may only refuse a write. Unresolved inline threads stop the merge on the server, because
  `required_review_thread_resolution` is one of the containment settings the route demands. A
  conversation comment that is not in a thread is not read.
- **Negative, accepted:** the limit is a read then an act, with nothing that reserves a merge. Merger
  runs that start together can each read 19 and each merge, so the day's count can pass 20 by the
  number of runs at once. The merger's workflow must run one at a time (a single `concurrency`
  group); until the wiring PR does, the limit is approximate under parallel runs.
- With `--policy-merger` set, the merger's reviews count only on a head outside `plan/`: its request
  for changes voids every approval there, the admin's included, until it approves again; on a plan
  run's PR its reviews are not read. The merger login must be an App's, ending in `[bot]`.
- **Negative, accepted:** to find approvals files below the root, the route lists every path at the
  base (`git ls-tree -r`), bounded at `TREE_LIMIT` (200,000). A repository with more paths closes
  the route, and the listing is held in memory before the bound is applied.
- **Negative, accepted:** the count is read from at most 1,000 repository events a day. A repository
  with more refuses every merge until the window quiets. It fails safe.
- **Negative, accepted:** the policy is judged by this module and not by the vendor's check. A schema
  change, or a key this module does not know, closes the route until the code is updated.
- A merge can set off a deploy. The classes here set off none; a consumer adopting the policy names
  what its merges set off in its own authorisation.
- The seven-day lapse of the instance record is not read here; it waits for step 5's rule change and the
  record's header, and arming must not precede it.
- ADR 0043 says the admin merges its own PRs by bypassing the ruleset; the instance record read the live ruleset
  with no bypass actors. That is unresolved and not this record's.
- Today's core job passes neither `--agent` nor `--job-workflow`, so on the policy route the approver
  facts would be refused until the wiring PR supplies them. That is the safe direction.

## Trials

A mutation trial broke 86 guards one at a time (a condition made false, a check dropped, a bound
removed), and ran `test_mergepolicy.py` and `test_mergeauthority_policy.py` after each: a test failed
for all 86. They are the armed test, the soft stop, the catch-all and its shape, each exclusion, each
part of an allow rule's shape and pattern, the syntax other rules may use, each path refusal, the
ordering and case rules of the globs, each CODEOWNERS refusal, the strict-YAML refusals and the
loader's own errors, approvals files at any depth, the limit and window, the merger's own checks, the
required `auto_merge` field and each of `check-policy-merge`'s PR, review and fact guards. The script
is not kept: a guard added later is added with its test.

Findings from review of the commits changed the code, each with tests:

- `wide("a/**/b", "a/b")` was false, because `**/` was read as needing a segment; an exclusion could
  miss a path. `**/` now reads as matching none.
- The job's policy route did not refuse a fork head or a non-default base, which
  `check-policy-merge` does. It now does.
- A scalar PyYAML cannot construct (an impossible date, `!!bool maybe`) raised a bare `ValueError`
  out of the loader. Any loader error is now a refusal, never a traceback.
- `auto_merge` was read with `.get`, so a missing field read as off. `check-policy-merge` now needs
  it present, null or an object.
- A non-allow rule's pattern in a syntax `wide` does not read (braces, negation, extended globs,
  spaces, escapes) was read literally and could miss a path. Such a pattern now closes the route.
- A rule over `**` alone counted as the catch-all with an `if`, no seat, or the model filling a
  seat. Each now fails the catch-all.
- `nested` is accepted but this module reads only the root file. Any other approvals file under a
  `.claude` folder at any depth, or a folder or file named `approvals`, now closes the route.
- An allow pattern such as `*/**` or `?/**` passed as "not the whole tree", because only a leading `**`
  or a bare `*` was refused. An allow pattern whose first segment names nothing is now refused.
- The diff was read twice on the policy route; it is read once.
- The instance record is no longer cited by its bare number from code.
- A second, redundant "armed" gate in `check-policy-merge` was removed with the test that reached it
  by patching an internal function: the judgement's own problem already refuses an unarmed file.

Not trialled: the live read of the merger's events and the live ruleset. The route is read-only here
and nothing calls it, so a live read-only trial before arming is a condition of its step 6.
