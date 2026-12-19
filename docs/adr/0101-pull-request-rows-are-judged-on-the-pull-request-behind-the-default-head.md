# 0101. Pull-request rows are judged on the pull request behind the default head

## Status

Proposed (2026-12-19). Accepted when the PR that adds it merges. Amends ADR 0063 §2 (E20) and its Amendment 4
(the lock's derived field, `--server`); neither is rewritten. **It changes what four rows require**, and says how
below (§Relaxation).

## Context

`trimtab check-enforcement` judges every project row (E1 to E4, E22) by one fact: the row's job has a passing
`push` run on the default branch's latest commit (`gate._gather`, `actions.Reader.job_problem`, whose `event`
defaults to `push`). That is right for E1, whose doctrine row pins the `push` event. It can never be met by the
others:

- **E2 and E4**: the review job runs on `pull_request_target` (a project's review workflow).
- **E3**: the facts job runs beside it, on a pull-request event.
- **E22**: the project's `plan-gate` job runs only on `pull_request`.

None has a push run on the default branch. So outside `--server` E2, E3, E4 and E22 are never shown, and no
authorised plan can run for a project that has them. `--server` has the same defect for E2 to E4; ADR 0063
Amendment 4 exempted only E22's project half there, because that job is the check itself. The instance's
`enforcement.projects` entry is `{workflow, job}` with no event, while `review.run` already carries one.

Constraints in force: every fact must be one no agent can write (ADR 0063 §2); every read that fails or has the
wrong shape raises `GateError`; the lock's derived field is compared whole with what the instance gives (so any
new shape must derive, and `--server` must read it from the lock alone, ADR 0015); a project's agent token reads
Actions job records and pull requests, not check runs.

## Decision

**1. A project row's job may name the event whose run shows it.** In `instance.json`, an entry of
`enforcement.projects.<owner/name>.<row>` is `{workflow, job}` and may add `event`: `push` (the default),
`pull_request` or `pull_request_target`. Only E2, E3, E4 and E22 may name a pull-request event; E1 stays `push`
(the reader refuses anything else). The lock's derived field carries `event` for a row only when it is not `push`,
so a lock written before this record is still equal to what the instance gives and needs no bump.

**2. A `push` row is judged as before.** A passing push run of the job on the default branch's head, for the
default branch, every attempt.

**3. A pull-request row is judged on the pull request whose merge is the head.** All of:

1. `GET repos/<repo>/commits/<head>/pulls` holds exactly one pull request that is merged (`merged_at` set), whose
   `merge_commit_sha` is the head and whose base branch is the default branch. Its head commit `P` and head branch
   `B` come from it. None, or two, shows no pull-request row.
2. The workflow file is an object at the head (read as every git object here is, verified). A missing file shows
   no row.
3. `job_problem(repo, P, workflow, job, event, branch=B)`: every attempt of every run of that workflow on `P` for
   that event, from branch `B`, finished, and the job a pass with a runner and steps.

The fact that no agent can write is the merge: a pull request is merged with `merge_commit_sha` equal to the
default head only by the admin's merge, the same trust the lock already rests on (ADR 0063 §2). No run of a
pull request the admin has not merged is ever read.

**4. `--server` uses the same function** for E2, E3 and E4 (the lock's field carries each row's event; the
objects come from the clean fetch it already makes). E22's project half stays exempt there (Amendment 4): its run
on this very pull request is in progress.

**5. The shape a consuming project gives.** `instance.json`:

```
"enforcement": {
  "record": "docs/adr/NNNN-name.md",
  "projects": {
    "<owner/name>": {
      "E1":  {"workflow": "<check-4 workflow>", "job": "<job>"},
      "E2":  {"workflow": "<review workflow>", "job": "<review job>", "event": "pull_request_target"},
      "E3":  {"workflow": "<facts workflow>",  "job": "<facts job>",  "event": "<the event it triggers on>"},
      "E4":  {"workflow": "<review workflow>", "job": "<review job>", "event": "pull_request_target"},
      "E22": {"workflow": "<plan-gate workflow>", "job": "plan-gate", "event": "pull_request"}
    }
  }
},
"review": {
  "run":   {"workflow": "<review workflow>", "job": "<review job>", "event": "pull_request_target"},
  "facts": {"workflow": "<facts workflow>",  "job": "<facts job>"},
  "login": "<review login>", "rerequest_label": "<label>",
  "tags": {"fixed": "[fixed]", "wrong": "[wrong]", "intentional": "[intentional]", "moot": "[moot]",
           "deferred": "[deferred]"}
}
```

with `secret_scan`, `fix_limits` and `accounts` as before. Every workflow path is `.github/workflows/<file>.yml`.
The rules a project keeps, which the gate does not compare: E2's `event` is `review.run.event`; E3's job is
`review.facts` and differs from `review.run`'s job (E3: no model step); E3's `event` is the one its workflow
triggers on; the facts job prints the fixed `TRIMTAB-REVIEW v1` and `TRIMTAB-THREAD v1` lines. After the instance
changes, `/trimtab-bump` rewrites the lock's field.

## Options considered

- **(b) Skip the pull-request rows locally, as `--server` skips E22's project half.** Rejected. E2 to E4 are
  project-only rows, so skipping them shows them with nothing judged: `check-enforcement` would vouch for a review
  that may not exist. The E22 exemption is sound only where the job is the check running.
- **(c) Judge E2 to E4 from the instance's `review` key.** Rejected. `review` is optional and plan-run only, has
  no E1, E4 or E22, and gives the facts job no event. It also does not say which fact shows a pull-request job.
  Kept as the consistency rule in §5.
- **A passing run of the event on any recent pull request.** Rejected. A `pull_request` run uses the workflow of
  the pull request's own head, so an agent's pull request could carry a trivial workflow of the same name and
  pass. The merge is what an agent cannot make.
- **The workflow file at the head alone (no run).** Rejected. It shows the job is present, not that it works.
- **A run on a branch other than the default, or an `event` of `workflow_run`.** Rejected: not the head, and no
  row needs it.
- **Always writing `event` into the lock, `push` included.** Rejected. Every existing lock would stop matching
  what the instance gives and fail until bumped, for no gain.

## Relaxation

E2, E3, E4 and E22's project half no longer need a push run on the default head. They need the merged pull
request's run instead. For E2 to E4 and local E22 this is not weaker, since the old fact could never hold; it
is a different, narrower fact (the last merge's run, not the head's). E1 and every base half are unchanged, and
no row's owner or text changes.

## Consequences

- E2, E3, E4 and E22 can now be shown locally, and E2 to E4 on the server.
- One more read per gather (the head's pull requests, once for all rows) and one object read per pull-request
  row; unmeasured (ENG-6.1), and a gather already makes about a dozen reads.
- **Fails closed where it used to be unreachable.** A head that is not a pull request's merge (a direct push by
  the admin), or a merged pull request whose review was skipped, shows the rows as not shown until the next merged
  pull request carries the runs.
- **Residual: what the run exercised.** A `pull_request_target` run uses the base's copy of the workflow, so a
  merge that edits that file is first exercised by the next pull request. The gate shows that the last merge's run
  passed and the file is still there, not that the new text has run.
- **Residual: E2's per-pull-request clause.** "Never counted on a PR that changes `.github/`" stays a check at
  merge time (merge authority), not an E20 fact.
- The lock's job object gains an optional `event`; a lock reader before this record refuses it, so a project
  bumps its pinned Trimtab before naming one.

## Amendment 1: skipped attempts, and E22 on a head that is not under `plan/`

Status: Proposed (2026-12-19). Accepted when the PR that adds it merges. It narrows §3.3, "every attempt ... a
pass", for pull-request rows only; §2 (the rows named `push`) is untouched.

### Context

Two ordinary shapes made §3 unmeetable for a real project (ControlTower):

1. **E2 to E4.** The review workflow runs on `pull_request_target` for `opened`, `reopened` and `labeled`. Every
   label starts a run whose `review` and `facts` jobs a job-level `if` skips unless the label is `review:run`;
   GitHub cannot filter `labeled` by label name at the trigger. A skipped job is `completed`, concluded `skipped`,
   with no runner and no steps (read on run 50493288932, a label run on merged PR #1511's head). Under §3.3 any
   such run counts as "not a pass", so a merged PR that ever received a label could never show E2 to E4.
2. **E22.** `plan-gate` is skipped by `if: startsWith(head.ref, 'plan/')` on every other head, and the PR behind
   the default head is usually not a plan PR. Its run is skipped by design, so E22 would never show.

Constraints: facts no agent can write (ADR 0063 §2), and an agent can add labels, so a run it provokes must
neither stand in for a pass nor hide a failure. No change to a project's workflows or to the template.

### Decision

**A1. Skipped is neutral for a pull-request row, provided one attempt passed.** For E2, E3, E4 and E22, every
attempt of every run of the job must be a pass or a skip, and at least one must be a pass. A skip is exactly:
completed, concluded `skipped`, no runner id, no runner name, no steps; a job that ran anything is not one.
Failed, cancelled, timed-out, unfinished and missing attempts still fail the row. A row named `push` (E1, the
base's CI) keeps §2: a skipped attempt there is not a pass.

Why this holds against an agent: a label adds a skipped run, which adds no pass and removes none, and a failed
attempt on the same head still fails the row; a run it provokes that has not finished fails the row until it does
(a delay, not a forgery). The passing attempt is one of the pull request the admin merged (§3).

**A2. E22 on a head not under `plan/`.** If the merged PR's head branch starts with `plan/`, the job must pass
(A1; a skip alone is no pass). Otherwise a pass is judged by A1, and a job whose every attempt was skipped is
accepted only when the project's workflow at the default head is byte for byte the base's
`templates/workflows/plan-gate.yml` at the lock's pinned base (a verified object read, as every object here).
A base with no such template, or a workflow that differs, shows no row (a row problem, not an error). Then the
skip is the template's own condition, whose behaviour the base's tests pin. The row then means "the gate is
installed intact", not "this pull request was gated": the head's branch name only picks which of the two
judgements applies, and a name that merely resembles `plan/` (`planning/x`, `Plan/x`) is not under it.

A1 and A2 reach no other row: the instance reader refuses a pull-request event on any row but E2, E3, E4 and
E22 (§1), and the lock's field is compared whole with what the instance gives.

**A3. `--server`** applies A1 to E2 to E4 through the same function. E22's project half stays exempt there
(ADR 0063 Amendment 4).

### Options considered

- **Skipped always neutral, with no pass needed.** Rejected: a PR that only ever got labels would show E2 to E4
  with no review ever run.
- **Skipped neutral on every row, the `push` ones included.** Rejected: widens a fact that needed no change.
- **Filter label events at the trigger.** Rejected: not expressible, and it needs a project workflow change.
- **E22: judge the latest merged `plan/*` PR.** Rejected: needs a paged search of pull requests and an ancestry
  read the shallow `--server` fetch cannot give; it judges an old merge under an old workflow; and a project that
  has just adopted `plan-gate` has no such PR, so E22 could not show and the first plan run would never start.
- **E22: a skip on a non-plan head is vacuous, with no template check.** Rejected: a workflow edited to
  `if: false` would show E22. Template identity is the stricter fact, and the admin-merged file is pinned.
- **E22: read the `if` out of the workflow's YAML.** Rejected: parses a project's file in the gate for a weaker
  fact than byte equality.

### Consequences

- E2 to E4 and E22 can be shown on the PR behind the head as projects really run. No project or template change.
- **Accepted:** a bump that changes `plan-gate.yml` in the base leaves E22 unshown on a non-plan head until the
  project copies the new template; an adapted gate shows E22 only on a merged `plan/*` PR whose run passed.
- **Accepted:** a cancelled attempt fails the row, so a project's review workflow must not cancel its `review` or
  `facts` run when a label arrives (a `concurrency` group that cancels in progress would).
- **Residual:** a job skipped because an earlier job failed is also a skip; it is neutral only beside a passing
  attempt of the same job, which is itself a real run.
- **Residual:** the skip was produced by the workflow as it stood at the pull request's head, and the template
  comparison reads the file at the default head, which is that pull request's merge. They differ only when the
  base changed the file after the pull request branched, or a conflict was resolved by hand, both of which the
  admin sees at merge. Reading the file at the pull request's head too is not done: the gate's fetch holds the
  default branch only, so a missing object would stop the whole gate.
- **Accepted:** the comparison is byte for byte, so a copy with different line endings is refused with a message
  naming the template, not a diff.
- Two more object reads (the template, only for E22's skipped case); unmeasured (ENG-6.1).
