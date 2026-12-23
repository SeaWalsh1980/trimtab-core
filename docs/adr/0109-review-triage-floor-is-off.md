# 0109. Review triage's floor is off

## Status

Proposed: decided with the operator in an interactive session on 2026-12-23, and accepted when the PR that
carries it merges. It supersedes ADR 0085 decision 2's always-on floor. It rewrites no record.

## Context

- ADR 0085 kept rows 1a, 2, 3, 4 and 6 on every review, as AGW-2 then required, and said lifting that takes a
  merged change here and a pin bump.
- The instance's ADR 0054 let triage alone choose the passes. The floor stayed on, so every review still paid
  for code-review, trimtab-review and security-review.

## Decision

1. `AGW2_FLOOR` is `False`. Diff signals, harness items and the instance's config choose the rows.
2. The floor rows still run where triage cannot choose: a failed run, a fail-closed selection, and an instance
   with no `review-triage.json`. Those runs select what they did before.
3. The floor rows' skills stay constants, with no substitute. It remains a constant in code: no flag,
   environment variable or file turns it on or off.
4. The skill follows AGW-2: a failed run fails the review outside a loop.

## Consequences

- A clean review runs only what something selected. A change with no code, config or security signal gets no
  `/security-review` and no `/code-review` unless an item maps to it.
- The instance's `review-triage.json` now decides which rows items add, with no floor behind it. When it is read
  from the checkout under review, a PR can narrow its own review through it; the report says so. An
  instance's CODEOWNERS may not cover that file (Trimtab's does not), so the check is whoever approves the
  merge, until the instance adds it.
- `trimtab review-round` recomputes the same selection, so the loop requires the same, smaller set.
- What a missed classification costs is now a skipped pass. Unmapped paths and items still fail closed.
