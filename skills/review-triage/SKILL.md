---
name: review-triage
description: Runs first in Review mode. Chooses which review passes run on a branch or PR by mapping harness item IDs and diff signals to review types with a deterministic command, then reports what was selected, what was skipped and why. Use before any interactive review of a branch or PR (AGW-2). Not for plan-run rounds, which keep the fixed three passes.
---

# review-triage (trimtab-core ADR 0085)

A command chooses the reviews. You run it and report its output. **You do not
add, drop or reorder review types yourself.** The operator can.

Read-only: this skill and every pass it selects report findings and edit
nothing (`--fix` and `--comment` stay prohibited in Review mode, AGW-2).

**The three AGW-2 passes are a floor.** AGW-2 still requires `/code-review`,
`/trimtab-review` (its test, harness and silent-failure agents) and
`/security-review` on every review. Triage only adds to them. The floor is a
constant in the command's code (`AGW2_FLOOR`): there is no flag, environment
variable or file that turns it off, and no stand-in for a missing required
pass. Lifting it takes a merged change to trimtab-core and a pin bump.

## How it runs

Run it as `trimtab review-triage ...`, by that name. It is part of the base
package that bootstrap installs, so no path names a file to run, and none of the
agent's own files can stand in for it. **Never run a copy from the checkout
being reviewed, or one you copied or wrote yourself**: AGW-2 prohibits
executing reviewed code, and the command refuses (fails closed) when the
package it runs from lies inside the checkout it triages. When you review
trimtab-core itself from its own checkout, that refusal is the right answer:
run the floor and say why.

**If a guard refuses the command, or it cannot be run at all, treat it as a
failed run:** run the floor rows (1a, 2, 3, 4 and 6) and say the triage could
not run, and why. Do not retry through another route.

## When the instance's config is missing or invalid

The skills that answer each review type, and which harness items select which
type, come from the instance's `review-triage.json`. The command reads it;
you never do, and you never write it.

- **Invalid or unreadable** (or the instance cannot be found): the report has
  `fail_closed` true and an `error` naming the fault. Run the floor rows (1a,
  2, 3, 4 and 6), say the config failed and why, and tell the operator.
- **No file** (a project whose instance has none): not an error. The report
  has `config` set to `absent`, `fail_closed` false, and the floor only. Say
  that no other review type was considered, and that the items you passed were
  not mapped (`items_not_mapped`), that effort comes from the line count only and
  that `--spec` was ignored. A bad items input still fails closed.
- **`config_in_reviewed_tree`** true: the config was read from the checkout
  under review. Say so: that change shapes the optional rows of its own review.
- A review type with no skill configured is listed under `unresolved_skills`
  as a gap. Do not substitute one.

## 1. Gather the inputs

Use the pinned scope from the review (`/trimtab-review` §1), not the live
checkout.

1. **Pinned range:** `--base <BASE_SHA> --head <HEAD_SHA>`. For a PR number,
   take both from `gh api 'repos/{owner}/{repo}/pulls/<n>'`, and fetch the head.
   The command resolves each ref to a commit SHA itself and refuses one that
   starts with `-` or holds a space or control character.
2. **Changed paths:** `git diff --name-status -M <BASE_SHA>...<HEAD_SHA>` (three
   dots, the same range the command diffs). For a rename give
   `trimtab rules-for` both the old and the new path.
3. **Items file** (`--items-file`): `id:` lines only, one `- id: X` per item,
   written with the Write tool:
   - the plan's `## Harness items applied` block, unchanged; and
   - any item `trimtab rules-for` lists for a *path-scoped* rule that reaches a
     changed file.
   Always pass `--items-file`: a run with neither it nor `--items` fails closed
   ("no items input given"). When no item applies, write `- id: none` (or pass
   `--items none`, which means the same).
   **Never the always-loaded item list**: it holds every base item and would
   select every review. Only `id:` lines make items. The file may hold only
   those and these kinds of line: blank lines, code fences, a `why:`-style key
   line (`why`, `reason`, `evidence`, `note`, `kind`, `scope`, `severity`, `files`...) and its indented wrapped lines
   that does not also hold an `id:` key, and a heading or comment that names no
   ID. The plan's `## Harness items applied` block is exactly that. **Any other
   line fails closed**, including prose (`the ADR says`), `- SEC-2.5`,
   `- **ARC-1**`, `identifier: x` and a wrapper line such as `items:`, so keep
   prose out of the file. An `id:` that does not parse (`id: SEC-2 (path-scoped)`,
   `ids: [SEC-2]`), one the harness does not define (`SEC-2.99`, `SKL-x`: the
   command knows exactly the items in the instance's `HARNESS.md`), and a non-blank file with no
   `id:` line at all each fail closed and are named in `unmapped`.
   A fence line holds the fence and a language tag only. An `id:` line's `#`
   comment may name no ID or number. A problem names the line number and the
   reason, never the line, so a file of the wrong kind cannot print its text.
4. **Project prefix:** you pass none. The command reads `id_prefix` from
   `.claude/trimtab.json` **at the base revision**, never from the head or the
   command line; a prefix that collides with a base prefix is an error. A
   project's own items are accepted on the prefix alone, because no source lists
   their numbers, and the report names them in `unvalidated_items`: say so.
5. **Available skills** (`--available`): the names from this session's skill and
   agent listings, one per line. Without it every skill is `unverified`; say so.
6. **Spec:** `--spec` when the branch has a plan item, a linked issue, an ADR or
   a spec file.

Scratch files go in the scratchpad.

## 2. Run the command

```
trimtab review-triage --base <BASE_SHA> --head <HEAD_SHA> \
  --items-file <items file> --available <skills file> [--spec]
```

Operator overrides, only when the operator asked in this conversation:
`--add 7,10` adds review rows and `--all` runs every type. Both only widen the
selection. Nothing loosens AGW-2: the command has no setting for it, so you have no
override to offer. A run that fails still
carries the floor.

Git runs inside the command with a fixed environment (no `PATH`, `HOME`,
`XDG_CONFIG_HOME` or `GIT_*` from yours), no textconv, no attributes file and
unquoted paths, so what you export cannot change what the signals see.

The command prints JSON and exits 0 even on error: any failure selects rows 1a,
2, 3, 4 and 6 and sets `fail_closed`, with `error` saying why. If it prints a
traceback or nothing, treat that as fail-closed yourself: run those rows and
say the command failed.

## 3. Report the plan first

Before any review runs, show the operator (this preview is the first part of
the one report AGW-2 requires, and the folded findings complete it, not a second
response):

- **Selected:** each review type, its skill(s), its scope, and the reasons.
  For row 1a, the `effort` the command set (never `max` or `ultra`; those are
  the operator's to ask for).
- **Skipped:** every review type not selected, with its rule, including what the
  command cannot detect for that row. This list is never abbreviated.
- **Offered:** row 16 (simplification) when listed; run it only if asked, and
  only its report-only form.
- **Unresolved skills:** every name in `unresolved_skills`. A row with no
  resolved skill is a gap: say so, and do not substitute another skill yourself.
  A missing AGW-2 pass (`/code-review`, `/trimtab-review`, `/security-review`)
  is never replaced; the command lists `trimtab-review` itself as unresolved if
  the session lacks it, whatever agents it has.
- **Fail closed / unmapped:** the paths or item IDs the command could not map.
- Whether skills were verified.

## 4. Run the selected passes

Run the selected skills in parallel, report-only, on the same pinned target.
A skill that is a checklist rather than a reviewer gets a prompt to review the
diff against that checklist. Fold all output into one report, de-duplicated,
each finding attributed to its pass, graded the higher of the pass's own
severity and NRM-1's. A pass that fails or returns nothing usable is named as
such; the review is then incomplete, never silently narrower.

**The AGW-2 floor runs through the required skills themselves.** Rows 2, 3 and 4
run as **`/trimtab-review`** (not its three agents called by hand), so its
citations check of the plan against the diff, the harness feedback and the
process cost for the PR body are produced with it. Row 6 runs as
`/security-review` and row 1a as `/code-review`, at the effort the command set.
The three `trimtab-*` agents are never called by hand for rows 2, 3 and 4: the
floor always selects them, and they run as `/trimtab-review`. Every other
selected row runs the skills or agents the report resolved for it, with the
scope the report gives (for example `ARC items`), and nothing else: the
instance's `review-triage.json` names them, not this skill. When a row's entry
names an agent, call that agent with that scope.

## 5. The evaluation record: a comment on the PR, never a file

The triage trial needs a record. The record is **one comment on the PR under
review**. The command and this skill write no log and no file of any kind.

Only when the operator asks, **in this conversation and for this review**, for the
record to be posted. A statement earlier in the session that logging is on is
not enough, and does not carry over to the next review. After the combined
report:

1. Run the command again with the same arguments plus `--format comment`. It
   prints the comment text: the exact range, the status, the floor, whether
   skills were verified, what was selected and skipped and why, anything
   unmapped, unvalidated or unresolved, and the report JSON. A failed run
   prints a comment too (and so does a run given a bad argument), with its
   error (a home directory in it, `/home/<user>`, `/Users/<user>`, `/var/home/<user>`,
   `/mnt/home/<user>`, the macOS data volume's `Users/<user>` or `/root`, is
   replaced by `~`; other absolute paths are not redacted, and an unreadable
   items or skills file is named by its file name only), and its unexamined
   rows read "not evaluated"; it states the changed lines as unknown and runs
   `/code-review` at `high`, because it never measured the diff. Anything that came from
   the diff or your input (paths, item IDs, error text) sits inside an inline
   code span, and inside the JSON `<`, `>` and `&` are written as backslash-u
   escapes. A comment over 60,000 characters is cut down: reasons are counted
   rather than listed, then the JSON is abbreviated or left out, and the header
   says so.
2. Append the folded findings under a `**Findings**` heading: one line each with
   the pass that raised it, its grade (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`) and a
   short title. The command does not render these, so you make each title safe
   the way it does: one line, `<`, `>` and `&` written as `&lt;`, `&gt;` and
   `&amp;`, then inside an inline code span whose backtick fence is longer than
   any backtick run in the title (with a space inside the fence when the title
   starts or ends with a backtick). Never write the marker text in a title. If
   the whole text is over 60,000 characters, shorten the findings, not the
   command's part. Write the whole text to a scratch file with the Write tool.
3. **Show the operator the exact text and the PR number, and wait.** Post only
   after they confirm that text for that PR. If the text changes afterwards
   (even a finding's title), show it again and wait again. If there is no
   confirmation, or it names a different PR or text, stop and say why.
4. Post it as a new comment on the PR with
   `gh api repos/{owner}/{repo}/issues/<n>/comments -F body=@<scratch file>`.
   The marker `<!-- review-triage-log -->` on its first line lets the operator
   find every record.

Posting is a write to GitHub: never do it unasked, never edit or delete an
earlier comment, and never put a secret, a credential or an environment value in
it. If a guard refuses the post, report that and stop; do not look for another
route. With no PR (a local branch), say so and show the text to the operator
instead.

## Known limits

The command does not detect, and the skipped list says so for the row:

- a SQL migration has no review skill; rows 3 and 12 are selected and the report
  names the gap;
- file I/O other than `open(`; cross-module imports (a new module marker file is
  detected); a new cross-boundary operation that has no logging call; queries
  inside loops; docstring changes on public APIs.
- Signals are regexes over added and removed lines. Anything they miss is a
  skipped review: widen the pattern, with a test.
- Git is looked up only in the standard system binary directories. Anywhere
  else it is not found and the run fails closed; so does a checkout git refuses
  as owned by another user ("dubious ownership"), because the command cannot add
  a `safe.directory` for you. Both show in `error`.
- A changed line that holds a NUL byte fails closed (git judges a file binary
  from its start only, so a large file can show one as text), and so does any
  path git reports as binary.
- A row the command never looked at because the run failed reads "not
  evaluated"; one skipped beside unmapped input reads "no signal in the scanned
  input". An unmapped text file is still scanned for signals (the run fails
  closed on it all the same); a binary or malformed entry is not. Neither label
  means the review is clean.
