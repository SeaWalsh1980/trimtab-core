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
