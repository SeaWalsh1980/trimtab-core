# 0085. review-triage is a base command, and the instance supplies only data

## Status

Proposed (2026-12-01). Not accepted until the operator merges it. Pairs with
the instance's ADR 0052 (`review-triage moves to trimtab-core`), which
supersedes in part the instance's ADRs 0045 and 0051 (where the script lives,
and the root-owned install). Decisions 2 to 8 of the instance's 0051 stand and
are carried here as constants. Changes no SEC-7 control.

## Context

- Review triage chooses which review passes run on a branch or PR. A script
  maps harness item IDs and diff signals to review types, and the model
  reports the result without choosing. It was written in the instance
  repository, with 938 pytest cases that no CI ran.
- The instance ran it from a root-owned copy so the agent could not edit what
  it runs. Nothing installed that copy, bootstrap never uses `sudo`, and on a
  host where the agent's user is in the `sudo` and `docker` groups ownership
  protects little. Every run therefore failed closed to the floor.
- Base bootstrap already links each base `skills/<name>`, verifies the base
  snapshot against the instance's pin, and puts `trimtab` on PATH. A skill
  that runs `trimtab <command>` names no guarded path.
- The mapping from harness items to review types, and the skills that answer
  each type, name one instance's plugins. Other consumers must not inherit
  them.
- AGW-2 still requires `/code-review`, `/trimtab-review` and `/security-review`
  on every review. Triage may add to them and may never drop one.

## Decision

1. **The code is a base command.** `trimtab review-triage` is
   `trimtab/review_triage.py`, dispatched by `trimtab/cli.py` with the
   arguments it had as a script (`--base --head --items --items-file --spec
   --available --add --all --format`). It parses its own arguments, so a bad
   one still fails closed with the floor (exit 0 and a report), as it did.
   It refuses to run when the package lies inside the tree under review.
2. **The floor is a constant in code.** `AGW2_FLOOR`, the fail-closed rows and
   the skills of the floor rows (code-review, trimtab-review, security-review,
   substitution never) are in the module. No flag, environment variable or
   file lowers them.
3. **The instance supplies data in `review-triage.json`**, read from the
   instance root (`TRIMTAB_INSTANCE`) by `trimtab/review_triage_config.py`:
   `schema_version` 1, `rows` (the skills of rows 1b, 5 and 7 to 16) and `items` (HARNESS prefix or ID to rows; an ID falls
   back to its major, then to its prefix). It is invalid, and a run fails
   closed on it, when it has an unknown or duplicate key, a skill name outside
   `^[a-z0-9][a-z0-9:_-]{0,63}$`, a key that is no HARNESS.md prefix or ID,
   another `schema_version`, a size over 64 KiB, or a floor row (1a, 2, 3, 4 and 6
   cannot be named: they have no substitute, so an alternative for 1a would be
   accepted and never used). It is read from the
   instance's working tree. When that working tree is the checkout under review
   (a review of the instance's own PR), the report says so, because the PR's
   version of the file and of HARNESS.md then shapes the optional rows of its
   own review; the floor is unaffected. The alternative, reading both at the
   base revision, is rejected below.
4. **The item ID set is the instance's HARNESS.md** (`registry.harness`),
   replacing the constant list of base items. An ID that HARNESS.md no longer
   lists, or that no key of the file covers, is unmapped and fails closed.
5. **Behaviour by case.** A run with a missing or invalid file, or no
   findable instance, selects the floor and names why. An instance with no
   `review-triage.json` at all (another consumer) runs the floor only, with
   `config: absent` and no error. A row with no skill configured is listed
   under `unresolved_skills`, never silently passed.
   `trimtab instance --check` accepts an instance with no file (it prints that
   review-triage runs the floor only), so the pin bump breaks no other
   consumer's CI. When the file is there it must be valid and cover every
   HARNESS.md ID, which replaces the old contract test and puts the check in
   the instance's CI. A report for a run with no file says `config: absent` in
   the comment header, and reads its unselected rows as "not evaluated", never
   "no signal", because nothing but the floor was considered. The items input is
   still read: a forgotten flag, an unreadable or mangled file fails the run
   closed, and items that parse are shown with a count that none was mapped. They are
   parsed, not checked against HARNESS.md: floor-only selection cannot be
   narrowed by them. With no file the diff is not scanned, so `/code-review`
   effort comes from the line count only and `--spec` is ignored; the comment
   header says so.
6. **The skill is `skills/review-triage/SKILL.md`, text only.** It runs
   `trimtab review-triage`, names no script path, and says to run the floor
   when the config is missing or invalid. Posting the PR comment record is
   unchanged: only when the operator asks, previewed, and confirmed.
7. **Tests are unittest (ENG-3).** The 938 cases are ported one method per
   case (`tests/trimtab/parametrized.py` builds a named method for each
   parametrised case, so core CI's run count sees every one). The wall-clock
   bound on the parser became a structural one: the pattern that once stalled
   is asserted to have only bounded quantifiers, and a line is cut off at a
   fixed length before any pattern reads it. CI runs four modules at once, so
   a timing assertion would flake. Config tests cover each refusal.

## Options considered

| Option | Why it lost |
|---|---|
| Keep the root-owned copy | Manual `sudo` per machine and change, source unchecked at install, defeated by the docker/sudo route, and never installed |
| Keep the skill in the instance, add instance-skill linking to the base installer | An installer change plus a pin bump, and the code stays outside the CI that tests the base. The script would be a file in the skill directory, which the path guard makes unrunnable |
| Keep it in the instance and exempt its path in guard-paths | A hook change and a SEC-7-adjacent exemption, for a worse tamper model |
| Vendor a copy per project | Copies drift and nothing else uses it |
| Set the script's path by environment variable, or add a `bin/` launcher | The agent writes the command's environment, and a second launcher must keep `-I -B` in step |
| Put the mapping in core | It names one instance's plugins; other consumers would inherit them |
| Put the skill names in core and let the file only map items | The same: the plugin names are the instance's |
| Run pytest in core CI | A new dependency and a workflow change (ENG-3, SEC-7); the tests were ported instead |
| Keep a wall-clock bound in the ported test | It depends on the machine and on the three modules CI runs beside it |
| Require `review-triage.json` in `instance --check` | Breaks every consumer without one on the next pin bump, with no migration step (ENG-4) |
| Read `review-triage.json` and HARNESS.md at the base revision | A second git-show path and a second source of truth for HARNESS.md, to narrow only the optional rows of an instance's own PR; the report note covers it |
| Let `rows.1a` carry an alternative (AGW-2's `superpowers` ALLOW) | Accepted and never used: a floor row's substitution is never. The ALLOW stays the operator's choice outside triage |
| Verify the snapshot on every run | A cost on every run for a risk the pin check and the bootstrap already cover; recorded below as accepted residual risk with a follow-up |

## Consequences

- One `./bootstrap.sh` installs the skill; a pin bump updates the code. The
  tests now run in core CI.
- **Accepted residual risk.** The installed snapshot is owned by the agent's
  user. This holds because the code is reviewed on core's main, the instance
  checks its pin is on it, bootstrap stops when the snapshot differs from its
  commit, and guard-paths refuses Edit, Write and Bash that name the store. A
  write through a route the guard cannot see persists until the next bootstrap,
  and a flipped `AGW2_FLOOR` would persist with it. The docker/sudo route is as
  open as before.
- The agent writes the environment of every command, so it can point
  `TRIMTAB_INSTANCE` at a tree of its own. That tree can only add rows or
  choose skills for the non-floor rows; the floor does not move. A file that
  maps items to no rows narrows the optional reviews. That is accepted: the
  required passes are the floor, and neither follow-up below closes it.
- `review-triage.json` is not on guard-paths' protected list, so it is
  agent-writable wherever the instance's write allowlist allows. The instance's
  allowlist does not, and CODEOWNERS reviews each change.
- Lifting the floor takes a core PR and a pin bump.
- `trimtab instance --check` requires nothing new of an instance with no
  `review-triage.json`. An instance that has one needs HARNESS.md too, and the
  file must cover every item. An instance that deletes or misnames its file
  gets no error from the check: it gets floor-only runs that say so. That is
  the price of leaving the file optional (an earlier draft required it and was
  rejected: it would turn every other consumer's CI red on a pin bump).
- The tests no longer prove the instance's table against HARNESS.md; the
  instance's own CI does, through `instance --check`.
- The ported suite is 938 cases (the same count as before) plus those for the
  config; the three contract tests are replaced by `instance --check`.

## Follow-ups (each its own change, not part of this one)

- A guard-paths entry for `review-triage.json`.
- A session-start check that the snapshot matches the pin.

## Measurements

The ported suite runs in about one second on the author's machine (938 cases,
`python3 -m unittest discover -s tests/trimtab -p test_review_triage.py`), so it
adds one fast module to the four-way parallel run. No trial was reverted.

## Amendment

`docs/adr/0109-review-triage-floor-is-off.md` turns the floor off (decision 2).
