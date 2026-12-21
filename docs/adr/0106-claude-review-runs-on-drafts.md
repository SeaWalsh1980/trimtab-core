# 0106. claude-review runs on drafts

## Status

Proposed (2026-12-21); accepted on merge. A security control (SEC-7): the operator authorised the change to
`.github/workflows/claude-code-review.yml` in chat, naming the control ("I want claude-review run on drafts,
that way they are reviewed on draft and CI is ran on ready"), and chose "every push to a draft" when asked what
reviews a draft again after a push. Supersedes ADR 0053 in part: its `claude-review` half. `ci.yml` and the rule
that neither required check is ever skipped under its own name stand.

## Context

ADR 0053 made `claude-review` skip drafts, so a PR got its first review only when it was marked ready. PRs here
open as drafts and stay drafts until final (ADR 0007, the instance's CLAUDE.md), so the review came after the
work it could have shaped. On the review-round stack (#245–#251) each part's review arrived only as it was marked
ready, one at a time, and its findings had to land in a later part.

The operator wants review feedback while a PR is a draft, and CI (`lint-test`) only once it is ready.

The constraints:

- The ruleset requires a `claude-review` check on the head being merged. A review only when the draft opens
  leaves any later head without one, and the PR cannot merge.
- A trigger cannot filter on draft; only the job's condition can, reading the event's payload.
- A skipped job named `claude-review` passes the required check (ADR 0053). A skip must take another name.
- The workflow's concurrency group cancels the PR's run in progress when a new run starts in it. A run started
  by `ready_for_review`, even one that skips, would cancel the review of the final draft head still running and
  leave that head's required check `cancelled`.
- The trigger stays `pull_request`, never `pull_request_target` (a fork never sees the review secret).

## Decision

- `claude-code-review.yml` runs on `opened`, `reopened`, `synchronize` and `converted_to_draft`. It no longer
  runs on `ready_for_review`.
- The job reviews a PR opened or reopened, draft or ready (a dependency bump opens ready), and a push to a
  draft. It skips a push to a ready PR and a return to draft; the return to draft starts a run only so that the
  concurrency group cancels a review in progress, as in ADR 0053.
- The job is named `claude-review` exactly when it reviews. A skip is named `claude-review (not reviewed on
  this event)`, so the required check stays Expected on that head. To have a ready PR's new head reviewed,
  close and reopen the PR (Amendment 1).
- The concurrency group and `cancel-in-progress: true` stay. A newer push cancels the older head's review.
- `ci.yml` does not change: `lint-test` still runs only once a PR is ready (ADR 0053).

## Options considered

| Option | Why it lost |
|---|---|
| **Review on every push to a draft** (chosen) | — |
| Review when the draft opens and again at ready | Two reviews per PR, and none of the pushes in between. A `ready_for_review` run also had to be kept from cancelling a draft review in progress |
| Review only when the draft opens; re-run by hand | The final head lacks its required check until someone remembers to re-run; easy to forget, and merge stays blocked |
| Keep ADR 0053 (no review until ready) | The operator wants feedback on drafts |
| Review on `ready_for_review` too, as a safety net | Its run cancels the final draft review in progress; when that review had finished, it reviews the same head again |
| Re-review on a return to draft (the first version of this record) | The review action refuses that event: `track_progress for pull_request events is only supported for actions: opened, synchronize, ready_for_review, reopened, labeled` (trial below) |
| Re-review on a label | Quick and keeps the PR ready, but a second route alongside close and reopen; the operator chose close and reopen |
| Re-review by draft, push, ready | Needs a new commit, possibly empty, for every re-review |

## Consequences

- One agent review per push to a draft, less those a newer push cancels. That is the cost the old header comment
  excluded `synchronize` to avoid; the operator accepted it.
- A push to a ready PR leaves `claude-review` Expected until the PR is closed and reopened. The instance's
  CLAUDE.md names `gh pr ready <n> --undo`, then `gh pr ready <n>` as the re-review route; for trimtab-core that
  no longer reviews, and the instance's text needs to say close and reopen.
- A close and reopen also restarts `lint-test` and `plan-scope` on the head.
- Marking ready runs CI only; the head keeps the check from its last draft review.
- The instance's CLAUDE.md says "In trimtab-core a draft runs no `lint-test` or `claude-review`". After this
  change that holds for `lint-test` only. That text is the instance's and is not edited here; the change is
  proposed to the operator.
- This PR's own review is a self-review: `pull_request` runs the PR's copy of the workflow, so its result is
  not independent evidence about the change. A person reviews the diff.

## Tests

`tests/trimtab/test_draft_ci_workflow.py` pins the trigger types, the absence of `ready_for_review`, the
concurrency cancel, and, for each event and draft state, whether the job runs and whether its name is the
required check's. It evaluates the workflow's own `if:` and `name:` expressions with a small evaluator that
raises on any construct it does not know. Negative controls: the previous workflow fails 14 tests; adding
`ready_for_review` back fails 2; a condition that also runs on a push to a ready PR fails 1; a skip under the
required name fails 1.

## Trial

On trimtab-core#253, 2026-12-21, read through the API. That PR runs its own copy of this workflow.

| Head | Event | Result |
|---|---|---|
| `f1cb976` | draft opened | check `claude-review` `success`, and a review posted on the PR; `lint-test` skipped under its draft name (ADR 0053, unchanged) |

| `5663169` | push to the draft | check `claude-review` `success` |
| `c7d9997` (main merged in) | push while ready, then back to draft within seconds, then ready | one Claude Code Review run, `skipped`; GitHub started no run for that return to draft, so the head had no `claude-review` |
| `c7d9997` | back to draft, alone | a run started and the job failed: the review action refuses `converted_to_draft` under `track_progress` |

ADR 0053's trial saw the action skip itself on a PR that edited its own workflow. Here it ran and posted a
review, so that note no longer holds.

## Amendment 1 (2026-12-21)

The first version re-reviewed a ready PR on its return to draft. The trial showed the review action refuses that
event, and that GitHub may start no run at all for a return to draft seconds after a push. The operator chose
close and reopen as the re-review route instead. A return to draft is cancel-only again, as under ADR 0053. The
decision above is written as amended; the rows of the options table that the trial ruled out say so.
