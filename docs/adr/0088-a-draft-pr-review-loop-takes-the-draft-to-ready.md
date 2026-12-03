# 0088. A draft-PR review loop takes the draft to ready

## Status

Accepted: PR 206 merged it on 2026-12-01, and PR 207 added Amendment 1. Amendment 2 corrects the
parts of this record that the build showed to be out of date; where they differ, the amendments win.

Proposed. Designed with the operator in an interactive session on 2026-12-01; accepted when the
operator approves it and the PR that adds it merges. It changes no code, workflow, ruleset or rule.
The changes it describes land later, each in its own PR. Two of them are security controls (SEC-7)
and need the operator's own authorisation, given in chat for that file, at build time. Approving this
record is not that authorisation.

When those changes land, they supersede ADR 0053 for `claude-review` only (`lint-test` is unchanged)
and amend ADR 0063's E8 and E12. Those records are marked and linked forward then; this record
edits neither.

Depends on the pre-PR review loop (a sibling design: `/review-triage` and selected passes each round,
`trimtab review-round` owning the verdicts, guard-github keeping the round ledger and refusing
`gh pr create` without a `done` verdict on the head). That design had not merged when this was
written, so this record is written against its summary.

## Context

The operator is building a software factory: agents, not the operator, decide which review findings
get fixed. The pre-PR loop takes a branch to an opened draft. Nothing yet takes an interactive
session's draft to ready. Plan runs have plan-pr: CI review, then up to three CI-fix rounds with one
in-session round each (E12, `MAX_ROUNDS` in `trimtab/planrows.py`), then ready, then the watch to
merge.

The CI `claude-review` is the independent check, since the pre-PR loop is self-review. The operator
keeps it on drafts.

Constraints in force:

- ADR 0053: in trimtab-core, `lint-test` and `claude-review` run only on ready PRs, and neither is
  ever skipped under its own name.
- ADR 0063: verdicts and threads come from the facts job's `TRIMTAB-REVIEW v1` and
  `TRIMTAB-THREAD v1` lines, never from the model. E5–E12 are the refusals.
- The CI review currently posts threads at every severity. plan-pr's tag table and E8's deferral
  branch exist to handle MEDIUM and LOW threads.
- `claude-code-review.yml` (prompt, facts job, triggers) is a security control (SEC-7).

## Decision

The operator decided:

1. **Comment policy.** The CI review posts inline threads for CRITICAL and HIGH only. MEDIUM and
   LOW go in a machine-readable table in its summary comment. CRITICAL and HIGH must be addressed;
   MEDIUM and LOW are documented.
2. **MEDIUM and LOW become GitHub issues**, one per finding, so each is an action to take.
3. **trimtab-core reviews drafts.** `claude-review` runs on drafts here too, so the whole loop runs
   on the draft. `lint-test` stays ready-only and runs once, after the reviews pass.
4. **One shared loop.** A deterministic `trimtab ci-round` command and a new `pr-review` skill for
   interactive sessions. plan-pr's steps 1–4 call the same command and keep their plan-only rules on
   top: scope, the register, the approver, the watch and the merge.
5. **Opt-in per repo.** The ready gate and the issue filing apply only where the instance's `review`
   key turns on the new comment policy (a new key; its name is the builder's). Other repos keep
   today's behaviour, including plan-pr's tag table and E8. trimtab-core opts in in its control PR.
   Each consumer's workflow change is its own later control PR.
6. **Closed issues.** A finding whose issue (matched by key) was closed as completed reopens it, with
   a comment naming the PR and head. One closed as not planned is linked from the PR, and nothing is
   filed.

### The parts

1. **Control PR** (operator-authorised; its own PR; the body notes that its `claude-review` is a
   self-review and a human must review the diff). It changes `claude-code-review.yml`:
   - the prompt follows decision 1;
   - the facts job adds one `TRIMTAB-FINDING v1` line per summary finding: run, severity, path,
     line, category, and E8's key (SHA-256 of path, category and the anchored line's text with
     whitespace collapsed);
   - in trimtab-core, the job runs on drafts (`opened`, `synchronize`, `reopened`), and its
     concurrency group still cancels the previous head's run.

   The PR also adds the record that supersedes ADR 0053 for `claude-review`.
2. **`trimtab ci-round`.** A pure decision over facts, plus fact readers, standard library only. For
   a PR and head it reads:
   - the facts lines;
   - the CI-fix round count;
   - the ledger.

   It returns one verdict:
   - `wait`: no facts yet, within `review.review_minutes`;
   - `fix`: open CRITICAL/HIGH threads, rounds remain;
   - `rerequest`: a first `fail-closed` with no thread;
   - `ready`: `pass` on the exact head, no open CRITICAL/HIGH thread, every thread replied with a
     tag, and every finding key has an issue;
   - `stop`, with a reason.

   Each verdict goes into the pre-PR loop's ledger. The key is repo plus PR branch for interactive
   work, and plan/item/part for plan runs.
3. **guard-github** refuses the ready mark, in all of E7's spellings, unless the latest `ci-round`
   verdict on the exact head is `ready` and its issues exist. Plan runs keep `plan-ready-check` on
   top.
4. **Skills.** A new `pr-review` skill drives the loop. plan-pr, `ci-review.md` and `rounds.md` are
   rewritten to call `ci-round`, and their MEDIUM/LOW thread rows are retired.

### The loop

1. The push that opens the draft starts the CI review.
2. Call `ci-round` until the verdict is not `wait`.
3. On `fix`:
   - fix each listed thread;
   - run one in-session `trimtab review-round` on the new head before the push (triage-selected
     passes interactively; plan runs keep the fixed three);
   - push;
   - reply `[fixed] <full SHA>` to each thread.

   The push re-runs the review. Back to 2.
4. On `rerequest`, use the instance's re-request mechanism (the label, in plan runs). A second
   `fail-closed` on one head is a stop.
5. On `ready`:
   - file the listed issues and link them in the PR body under "Deferred review findings";
   - run the local checks;
   - run `gh pr ready`.

   In trimtab-core a failing `lint-test` then returns the PR to draft, and its fix is a CI-fix round.
6. On `stop`, notify: a PR comment with the reason, a label (`review:blocked`, or `plan:blocked` and
   removing `plan:continue` in plan runs), and a push notification. The PR stays a draft.

**Cap.** At most three CI-fix rounds, in both kinds of session. A round is a head that a later push
answered *after* a review on it completed, or after a check on it concluded `failure` or
`timed_out`. A review cancelled or still running when the push came does not count. Drafts are now
reviewed on every push, and counting cancels would spend the cap on pushes made while a review was
in flight. The unit is the PR's branch interactively, and the item part in plan runs. E12's function
is narrowed to this reading.

**Stops:**

- a fourth round would be needed;
- a CRITICAL/HIGH thread the agent cannot fix, or believes is wrong;
- a second `fail-closed` on one head;
- no readable verdict within the bound;
- a thread by the review's login that is not in the facts (E5);
- the in-session round after a fix finds a CRITICAL/HIGH it cannot fix.

**Replies.** A CRITICAL/HIGH thread takes only `fixed`. A MEDIUM/LOW inline thread posted despite the
prompt is filed as an issue and replied `[deferred] <issue URL>`, without E8's merge-base condition.

**Issues.** One per finding key:

- title `[<severity>] <category>: <path>`;
- body: the finding, `path:line`, the PR and head, and a `trimtab-finding-key: <key>` line;
- before filing, search open and closed issues by that key line, then apply decision 6.

## Options considered

### Running a CI review on a trimtab-core draft

| Option | Why it lost |
|---|---|
| **Run `claude-review` on drafts (chosen)** | — |
| Switch ready to draft and back each round, ADR 0053 as is | Each ready costs a `lint-test` run, and the operator ruled that `lint-test` must not run until the reviews pass. The PR also reads as ready while it is not. |
| Switch each round, with `lint-test` started by `workflow_run` after a passing review | `workflow_run` checks don't attach to the PR head without a step that writes them through the API, which needs `checks: write`. That changes two controls and adds code, to keep a switch the chosen option removes. |

### How the loop relates to plan-pr

| Option | Why it lost |
|---|---|
| **One shared loop with `trimtab ci-round` (chosen)** | — |
| A separate light skill for interactive sessions; plan-pr untouched | Two readings of one review drift apart, and plan-pr has to change for decision 1 anyway. |
| Interactive sessions run plan-pr as it is | plan-pr needs an authorised plan, a scope, a register and an approver, none of which an interactive PR has. |

### Replies on CRITICAL/HIGH threads

| Option | Why it lost |
|---|---|
| **Only `fixed`; anything else stops (chosen)** | — |
| Allow `wrong`, `intentional` or `moot` with a citation | The agent could close the independent check by its own claim, which no guard verifies. |

### Recording MEDIUM and LOW

| Option | Why it lost |
|---|---|
| **A GitHub issue per finding (chosen)** | — |
| The summary table alone | Not an action anyone takes, and it is lost from view once the PR merges. |
| Threads at every severity, as today | Puts MEDIUM/LOW on the path to ready. The operator wants only CRITICAL/HIGH to block. |

### Rollout

| Option | Why it lost |
|---|---|
| **Opt-in per repo (chosen)** | — |
| Enforced everywhere | Blocks ready in every repo whose review job has not adopted the policy. |
| trimtab-core only | Plan runs elsewhere keep MEDIUM/LOW threads with no path to the new behaviour. |

### A finding whose issue is closed

| Option | Why it lost |
|---|---|
| **Reopen if completed, link if not planned (chosen)** | — |
| Always file a fresh issue | Duplicates, and it ignores a not-planned decision. |
| Treat any closed issue as filed | A fixed-then-regressed finding is silently absorbed. |

## Consequences

- No operator decision is needed between draft and ready, except on a stop.
- The agent can never dismiss a CRITICAL/HIGH CI finding. Disagreement costs the operator a stop.
- Accepted: the billed review runs on every push to a trimtab-core draft. The cost stays small
  because the pre-PR loop does most of the fixing before a PR exists.
- Accepted: MEDIUM/LOW CI findings are never fixed in the loop, even trivial ones. They become
  issues.
- The cap stays at three. Interactive sessions get it too.
- plan-pr's MEDIUM/LOW tag rows and E8's deferral branch go dead where the policy is on.
  `[deferred]` survives only for stray MEDIUM/LOW threads.
- Build order: the pre-PR loop, then the control PR, then `ci-round` with guard-github and the E8/E12
  amendment, then the skills.
- Each consumer opts in through its own control PR, later.

## Left to the builder

- The exact `TRIMTAB-FINDING v1` fields and the summary table format. The facts job must parse them
  without the model.
- The name of the opt-in key.
- How interactive sessions re-request after a lone `fail-closed` where the instance names no label.
- The module split, following `planreview.py` and `planfacts.py`.
- Test fixtures (recorded facts logs).

## Amendment 1: the findings formats and dedupe (after the PR 206 review)

Status: proposed with the PR that adds it. Records two format choices that PR 206 made without
writing down what they rejected, and one change of behaviour.

### The `TRIMTAB-FINDING v1` line

Chosen: one `key=value` line with fixed fields and no free text, the same shape as
`TRIMTAB-THREAD v1`. It is read only at a line's start, under `parse_facts`'s rules.

| Option | Why it lost |
|---|---|
| A JSON object per line | A second facts shape beside E3's `key=value` lines, with quoting rules the readers would have to share. Nothing it carries needs JSON. |
| The finding's text in the line | Model text in the facts log, unbounded, and able to carry a marker of its own. Piece 2 reads the text from the summary comment instead. |
| A `TRIMTAB-THREAD v1` line with a made-up id | Thread ids are review comment ids. E5 and E8 would treat each finding as a thread that needs a reply. |

### The block in the summary

Chosen: a five-column Markdown table between `<!-- trimtab-findings v1 -->` and
`<!-- /trimtab-findings -->`. Exactly one block per summary, its header rows fixed. Any row out of
shape, or a control character anywhere in the block, fails the whole read.

| Option | Why it lost |
|---|---|
| A fenced JSON or YAML block | YAML needs a dependency (ENG-3). JSON written by a model breaks on one stray comma or quote, and it is harder for a person to read in the PR. |
| A free-form list parsed by pattern | No fixed shape to refuse against, so a malformed entry is skipped instead of failing the read (SEC-2.5). |
| One thread per MEDIUM/LOW finding, filtered by a label | Reverses decision 1. MEDIUM/LOW would be back on the path to ready. |

### Changes to `trimtab review-findings`

- **Dedupe on key plus line.** E8's key holds the path, the category and the line's text, but no
  line number. Deduplicating on the key alone merged one finding on two identical lines (two
  `pass` lines, say) into one, and the second was lost. A repeat is now the same key on the same
  line. Putting the line number into the key was rejected: it would change E8's key, which threads
  and the merge-base review are matched on.
- **Lines are read as E8 reads them.** Files are decoded as UTF-8 with replacement, as
  `planfacts.line_text` does, so a file that is not UTF-8 gets the same key as E8 gives it,
  instead of failing the read. A final newline ends the last line rather than starting an empty
  one, so the line after it is past the end. Each file is read once per run.
- **Control characters are checked only inside the block.** The rest of the summary is prose
  nobody parses, so a tab or escape there no longer fails the read. A block line may end in CRLF,
  but a carriage return anywhere else in a block line fails the read, since it could hide a row.

## Amendment 2: what the build showed (after the PR 206 and PR 207 reviews)

Status: proposed with the PR that adds it. It corrects this record without rewriting it (ENG-7.3).
It changes no code, and no decision the operator took.

### What has landed

- **Code.** The Status says this record "changes no code". PR 206 also carried piece 1's Tasks 1
  and 2: `review.comment_policy` in `trimtab/instance.py`, and `trimtab/reviewfindings.py` with the
  `trimtab review-findings` command. PR 207 fixed six findings in them (Amendment 1). Nothing calls
  either yet. No workflow, ruleset or rule has changed.
- **The opt-in key's name.** Decision 5 and "Left to the builder" leave the key's name to the
  builder. It is `review.comment_policy`, with the values `"all"` (the default) and
  `"blocking-only"`.

### trimtab-core has no facts job

Context, decision 4 and part 1 read as if trimtab-core's review already has a facts job that emits
`TRIMTAB-REVIEW v1` and `TRIMTAB-THREAD v1` lines. It does not: the workflow has one job,
`claude-review` (Task 3 below). ADR 0063's E3 facts exist only in consuming projects that configure
them. So for trimtab-core, part 1's "the facts job adds one `TRIMTAB-FINDING v1` line" means
building that job first. That is prerequisite G1 under Task 3.

### More prerequisites before any repo can opt in

- **G3, the bootstrap shim.** `shim/bootstrap.sh` allows only `schema_version`, `repo`, `base`,
  `guards` and `accounts` at the top of an instance file. `trimtab/instance.py` also accepts
  `enforcement`, `secret_scan`, `review` and `fix_limits`. Until the shim allows `review`, and the
  instance's own copy of `bootstrap.sh` does too, no instance can set `review.comment_policy`.
- **E8 reads one line past a final newline.** `planfacts.line_text` splits a file ending in `\n`
  into a last, empty element, so it accepts the line after the end. `trimtab review-findings` now
  refuses that line (Amendment 1), so the two disagree on that one line until E8 is fixed. The bug
  is older than this record and is fixed separately.

### Task 3 needs a new ADR number

Task 3 names `docs/adr/0089-claude-review-runs-on-drafts.md`. Number 0089 has since been taken by
the pre-PR review loop's record, so the record that supersedes ADR 0053 for `claude-review` takes
the next free number when Task 3 is built.

### "Option A"

Task 3 says "Option A reverses that". The options are no longer lettered. It means the chosen row of
"Running a CI review on a trimtab-core draft": run `claude-review` on drafts.

### The build plan's checkboxes

The `- [ ]` boxes under "Build plan, piece 1" are left as they were planned. They are not a record of
progress. Tasks 1 and 2 are done (PR 206, fixed in PR 207). Task 3 is blocked on G1, G2 and G3.

### An empty findings block

An empty block reads as "no MEDIUM or LOW findings", so a block cut down to its header rows passes as
a clean review. `trimtab review-findings` cannot tell the two apart: the summary holds nothing to
compare against. This is deferred to piece 2, where `trimtab ci-round` reads the facts of the whole
run and can refuse a summary whose per-pass finding counts disagree with the block.

| Option | Why it lost |
|---|---|
| **Defer to piece 2 (chosen)** | — |
| A count row in the block, checked against its rows | The model writes both the count and the rows, so a cut-down block can carry a matching count. |
| Refuse an empty block | A clean review would then always fail closed. |

## Amendment 3: the reader as built (after the PR 213 reviews)

Status: proposed with the PR that adds it (PR 213). It adds to this record without rewriting it (ENG-7.3).
PR 213 fixed items 2–6 and 8 of the PR 206 review's MEDIUM/LOW list, issue 212, and the findings of its
own two reviews. Task 2's spec below predates it; where they differ, this amendment wins.

### What changed in the contract

- **`TRIMTAB-FINDING v1` is read as strictly as it is written.** A line fails the read unless `run` is a
  run id with no leading zero, `line` is 1 to 9999999 with no leading zero, and `path` is in GitHub's form:
  no empty, `.` or `..` segment, so no leading, trailing or doubled slash. Every line in one log must name
  the same run. `findings` refuses a run that is not a run id, so every line `finding_line` can write is a
  line the reader accepts; nothing reads these lines yet, and the version stays v1.
- **The block's paths follow the same rule.** A row whose path is not in GitHub's form fails the read
  rather than being rewritten, because a rewritten path would key differently from the same file's thread.
- **A wrong-case `medium` or `low` is refused as a case error,** with its own message. Any other severity,
  in any case, gets the message that only medium and low belong in the block.
- **The block refuses more control characters:** C0, DEL and C1, and the marks, separators and overrides
  that reorder text (U+200E, U+200F, U+2028 to U+202E, U+2066 to U+2069). Piece 2 shows the finding text.
- **The same finding listed at two severities fails the read.** The same finding is the same key on the
  same line: same path, line and category. Two categories on one line stay two findings, each at its own
  severity. The dedupe of Amendment 1 kept the first row, which dropped the other severity without a word.

  | Option | Why it lost |
  |---|---|
  | **Fail the read (chosen)** | — |
  | Keep the first row | A MEDIUM listed after a LOW for the same finding is lost silently (ENG-2). |
  | Keep the higher severity | It picks between two model claims that disagree; the read cannot know which is right, and the block is read strictly everywhere else. |
- **Errors after the arguments are checked name the run:** `error: run <id>: …`. An invalid `--run` or
  `--head`, and argparse's own usage errors, cannot.

### The reader reads the commit, not the checkout

The command takes `--head <sha>` and reads each anchored file as the blob at `<head>:<path>`, through the
same hardened `Git` that E8 uses, as E8 reads it. Only a path the commit holds as a blob reads: an
untracked file, anything under `.git/`, and a directory read as absent, and a symlink reads as its link
text, as E8 and GitHub key it. A blob over 4 MiB fails the read (ENG-6.2).

| Option | Why it lost |
|---|---|
| **Read the commit through git (chosen)** | — |
| Read the checkout's working tree | Its keys differ from E8's for a symlink, and it reads untracked files, `.git/config` included, as present. |
| Read the checkout, refusing `.git/` segments | Closes `.git/config` only; symlinks and untracked build output still differ from E8. |

Consequence accepted: `Git` refuses a shallow clone, so the facts job (G1) must check out the reviewed
commit with its history (`fetch-depth: 0`), not the default depth of one.

### Where the code lives

The command and the commit reading are in `trimtab/reviewfindings_reader.py`, so
`trimtab/reviewfindings.py` does no I/O, as `planfacts` does for `planreview` (Task 2 places both in one
module). The two readers share `planreview.fact_lines`, the log-line scanner, and the character class
`planreview.PATH_CLASS`. Their other rules still differ: see the last known limit.

### E8 now agrees on the last line

Issue 212 is fixed: `planfacts.line_text` treats a final newline as ending the last line, as
`review-findings` does. Amendment 2's note that the two disagree on the line past the end no longer holds.

### Known limits

- **A finding's run is not checked against the review line's run,** and a log with no finding lines reads
  as no findings. `trimtab ci-round` (piece 2) is the only reader; it passes the expected run when built.
- **A path with a space or a non-ASCII letter fails the whole read.** `PATH_CLASS` is
  `[A-Za-z0-9._/@+-]+`, shared with E3's thread line. A repo that holds such paths cannot opt into
  `blocking-only` until the class is widened, which would change E3 as well.
- **E3's thread line is looser than the finding line.** It accepts any run, a line with a leading zero and
  a path with `.` or empty segments. Thread paths come from GitHub's API, which writes them in its own
  form, so the two readers agree on every anchor GitHub can produce; tightening E3 is a change to ADR 0063.

## Amendment 4: limits and one decision (after the PR 214 review)

Status: proposed with the PR that adds it (PR 214). It adds to this record without rewriting it (ENG-7.3).
Amendment 3 was accepted when PR 213 merged on 2026-12-02; its status line predates that merge.

### Two categories on one line stay two findings

Amendment 3 states the rule but records only the options for one finding listed twice. The operator
decided on 2026-12-02, in an interactive session, that a line listed at two severities under two
categories stays two findings.

| Option | Why it lost |
|---|---|
| **Two findings, each at its own severity (chosen)** | — |
| Fail the read when one line is listed at two severities, whatever the categories | It refuses a legitimate review that raises two different problems on one line. Each category has its own key and its own issue, so neither finding is lost; the case Amendment 3 refuses, one finding at two severities, still fails. |

Consequences accepted: one line can be filed as several issues, one per category. One problem that the
model lists under a second category at another severity gets past Amendment 3's refusal, which compares
severities within one category only, and is filed as two issues. Piece 2 cannot tell this apart from two
real problems; whoever triages the issues closes the duplicate.

### The reader's limits

All of these fail the read, and the command exits 2 with an error naming the run (ENG-6.2):

| Limit | Value | Why this size |
|---|---|---|
| Rows in the findings block | 200 (`reviewfindings.MAX_ROWS`) | The block is model output. A review with more MEDIUM/LOW findings than this is not one to file as issues. |
| The summary file | 1 MiB | GitHub holds a comment to 65,536 characters, at most 256 KiB in UTF-8; 1 MiB leaves room for a file saved with other text around the comment, and still bounds the read. |
| One anchored file | 4 MiB | A source file a review anchors to. |
| All anchored files in one run | 16 MiB | 200 rows could otherwise name 200 files of 4 MiB each. Each file counts once, however many rows name it. |

The clone and the reviewed commit are checked before any row is read, so a shallow clone, a `--root`
outside any git repository, or a `--head` that is not a commit in it fails a run whose block has no rows
too (ENG-2). Git searches upward from `--root`, so a directory inside the clone, or another clone that
holds the same commit, passes: it reads the same commit, so the keys are the same.

| Option | Why it lost |
|---|---|
| **Fail the whole read at a limit (chosen)** | — |
| No per-file limit, as E8's `planfacts.line_text` has none | The reader would load any blob whole; the bound is required (ENG-6.2). |
| Treat a file over the limit as absent | An absent anchor fails the read anyway, with a message that hides the cause. |

Consequences accepted: one MEDIUM or LOW row anchored on a file over 4 MiB, such as a large lockfile, fails
the run, and the draft cannot go ready until the review stops anchoring there. E8 would have keyed it.
Rows anchored on more than four files near 4 MiB fail the same way.

### The block holds printable ASCII only

Amendment 3's list of control characters is replaced: every line of the block must be printable ASCII,
U+0020 to U+007E, or the read fails and the error names the first other character by its code point. The
severity, path, line and category cells were ASCII already, so only the finding's text is narrowed. Piece
2 shows that text and files it as an issue, so nothing in it may differ from what a reader sees.

The operator left this choice to the agent on 2026-12-03, after three reviews in a row found invisible
characters the rule before it let through.

| Option | Why it lost |
|---|---|
| **Printable ASCII only (chosen)** | — |
| A hand-kept list of control and invisible ranges | Two reviews in a row found invisible characters it missed. |
| Refuse by Unicode category (Cc, Cf, Zl, Zp) | Built in PR 214 and reverted in it. Variation selectors (Mn) can carry hidden bytes after an emoji, and other characters render as nothing outside those categories (U+034F, U+3164, U+2800). The categories come from the running Python's Unicode tables, so CI on 3.11 and a machine on 3.13 read some blocks differently (U+13439 is unassigned in one and a format character in the other). |
| Those categories, plus the variation selectors and a fixed list of other invisible characters | More code, and it is a list that the next review can again find incomplete. |

Consequences accepted: a finding's text cannot hold an accent, a non-English word, an emoji or a typographic
quote or dash; any of them fails the run, and the draft cannot go ready until the review is rerun. When Task
3 writes the review prompt, it must ask for finding text in plain ASCII.

### A correction to Amendment 3

Amendment 3 says the reader reads "as E8 reads it" and that a directory reads as absent "as E8 and GitHub
key it". E8 reads with `git show <commit>:<path>`, which prints a tree listing for a directory, so E8 reads
a directory as present; the reader reads it as absent. GitHub cannot anchor a review comment on a
directory, so the two never meet in practice. The reader also fails a file over 4 MiB, which E8 keys. A
test shows they agree on a plain file, a file without a final newline, a file holding only a newline, a
file that is not UTF-8, and the line past the end.

## Build plan, piece 1: the review job's new output

> For agentic workers: use superpowers:subagent-driven-development or superpowers:executing-plans,
> task by task. Piece 2 (`trimtab ci-round` and guard-github) and piece 3 (skills) are planned once
> the pre-PR loop's ledger has merged. They consume what this piece produces.

**Goal.** The CI review posts threads for CRITICAL and HIGH only. It lists MEDIUM and LOW in a
parseable block, and its facts job emits one `TRIMTAB-FINDING v1` line per listed finding.
trimtab-core reviews drafts, and an instance can opt in.

**Shape.** Two PRs:

- **PR A** (code, no control) holds Tasks 1 and 2, deterministic and tested here.
- **PR B** (a security control, in its own PR per SEC-7) holds Task 3. It wires PR A's command into
  `claude-code-review.yml`.

Before PR B's session starts, the operator exports `HOOK_ALLOW_HARNESS=1`, and also
`HOOK_ALLOW_SECURITY=1` if guard-security refuses. The operator authorised editing
`.github/workflows/claude-code-review.yml` in chat on 2026-12-01. The building session confirms that
with the operator again before the edit.

**Global constraints:**

- Standard library only (ENG-3).
- Pure decision code imports no adapters (ARC-3).
- Facts are read only at a line's start, and a malformed marker line fails the read (SEC-2.1, as in
  `planreview.parse_facts`).
- Keys use `planreview.thread_key`.
- Tests are deterministic, use recorded fixtures and touch no network (TST-1).

**Review focus.** Each case is pinned by a test in the task that owns it:

1. The model puts a CRITICAL or HIGH row in the MEDIUM/LOW block. That fails the read, so a hidden
   blocker never becomes an issue.
2. A row names a path absent at the head, or a line past the file's end. That fails the read.
3. The summary has no block, or two blocks. Either fails the read. Only a present, empty block means
   zero findings.
4. A cell holds `|`, a newline or a control character. That fails the read, so it cannot forge a
   second row or a facts line.
5. The same finding is listed twice. It yields one line, deduplicated by key.

### Task 1: the opt-in key

**Files:**

- Modify: `trimtab/instance.py` (`REVIEW`, `ReviewConfig`, `_review`).
- Test: `tests/trimtab/test_instance_review_keys.py`.

**Produces:** `ReviewConfig.comment_policy: str`, which is `"all"` (the default, today's
behaviour) or `"blocking-only"`.

- [ ] Write the tests in class `Review`:
  - `test_comment_policy_defaults_to_all`: an absent key reads as `"all"`;
  - `test_comment_policy_blocking_only_is_read`;
  - in `test_refuses_each_bad_shape`, add `"unknown comment policy"` with `comment_policy="x"` and
    `"comment policy not a string"` with `comment_policy=1`.
- [ ] Run `python -m pytest tests/trimtab/test_instance_review_keys.py -q`. The new tests fail.
- [ ] Add `"comment_policy"` to `REVIEW`. In `_review`, read it and refuse any other value with
  `InstanceFileError('review.comment_policy must be "all" or "blocking-only"')`.
- [ ] Run that file's tests (they pass), then the full suite (`python -m pytest -q`).
- [ ] Commit:
  `feat(instance): review.comment_policy opts a repo into blocking-only review threads (ADR 0088)`.

### Task 2: the findings block and `TRIMTAB-FINDING v1`

**Files:**

- Create: `trimtab/reviewfindings.py`.
- Modify: `trimtab/cli.py` (the subcommand).
- Test: `tests/trimtab/test_reviewfindings.py`.

**The block.** It goes in the review's summary comment, exactly as below; the prompt in Task 3
quotes it:

    <!-- trimtab-findings v1 -->
    | severity | path | line | category | finding |
    |---|---|---|---|---|
    | medium | trimtab/x.py | 12 | error-handling | One-line finding. |
    <!-- /trimtab-findings -->

A block with only its header rows means no MEDIUM or LOW findings.

**The line:**

    TRIMTAB-FINDING v1 run=<run> severity=<medium|low> path=<path> line=<n> category=<slug> key=<64 hex>

`path` and `category` use `planreview._THREAD_LINE`'s character classes. The finding's text never
goes in the line; piece 2 reads it from the summary comment.

**Produces:**

- `Finding`, a frozen dataclass with fields `run: str`, `severity: str`, `path: str`, `line: int`,
  `category: str` and `key: str`.
- `parse_block(body: str) -> list[tuple[str, str, int, str]]` returns the rows as (severity, path,
  line, category). It raises `planrows.FactsError` for review-focus cases 1, 3 and 4.
- `findings(run: str, body: str, read_line: Callable[[str, int], str | None]) -> list[Finding]`
  computes each key as `planreview.thread_key(path, category, read_line(path, line))`. A `None` from
  `read_line` is review-focus case 2. It deduplicates by key and keeps the first.
- `finding_line(f: Finding) -> str` writes a line. `parse_finding_lines(log: str) -> list[Finding]`
  reads them back for piece 2, under `parse_facts`'s rules: line start only, split on `\n` only.
- The CLI `trimtab review-findings --run <id> --body <file> --root <dir>` prints one line per
  finding. A failed read exits 2 with the error on stderr. It reads only the checkout under
  `--root`, by relative path, and refuses `..` and absolute paths.

Steps:

- [ ] Write the tests, one behaviour each:
  - `test_a_block_yields_one_line_per_row`
  - `test_an_empty_block_yields_none`
  - `test_a_missing_block_fails`
  - `test_two_blocks_fail`
  - `test_a_critical_or_high_row_fails`
  - `test_a_path_absent_at_the_head_fails`
  - `test_a_line_past_the_end_fails`
  - `test_a_pipe_or_control_character_in_a_cell_fails`
  - `test_a_repeated_finding_is_listed_once`
  - `test_the_key_matches_thread_key`
  - `test_lines_round_trip_through_the_reader`
  - `test_a_malformed_finding_line_fails_the_read`
  - `test_a_marker_inside_a_longer_line_is_not_read`
  - `test_the_cli_refuses_a_path_outside_the_root`
- [ ] Run `python -m pytest tests/trimtab/test_reviewfindings.py -q`. They fail.
- [ ] Implement. Run these tests (they pass), then the full suite.
- [ ] Commit:
  `feat(review-findings): parse the MEDIUM/LOW block and emit TRIMTAB-FINDING v1 lines (ADR 0088)`.
- [ ] Open PR A as a draft holding ADR 0088 and Tasks 1 and 2.

### Task 3 (PR B, a security control): wire the workflow

**Blocked until the groundwork exists (found 2026-12-01, building PR A).** Reading
`claude-code-review.yml` showed that trimtab-core has neither of the things this task assumed:

- **No facts job.** The workflow has one job, `claude-review`. Nothing emits `TRIMTAB-REVIEW v1` or
  `TRIMTAB-THREAD v1` lines, so there is no facts step for `trimtab review-findings` to join. ADR
  0063's E3 facts exist only in consuming projects that configure them.
- **No `review` instance config.** trimtab-core's `.claude/` holds only `write-allowlist`, so there
  is no `review` key in which to set `comment_policy`.

The workflow also leaves out `synchronize` on purpose, to save Actions minutes, and re-reviews by
toggling draft and ready. Option A reverses that, and the operator accepted that cost.

The operator chose to wait. Two prerequisites, each needing its own design and plan, come before
this task:

1. **G1, a facts job** for trimtab-core's review: a separate job with no model step (E3). It
   reads the run's review comments and summary through the API and emits one `TRIMTAB-REVIEW v1`
   line, the `TRIMTAB-THREAD v1` lines and, through `trimtab review-findings`, the
   `TRIMTAB-FINDING v1` lines. It is a security control, so it goes in its own PR.
2. **G2, a home for trimtab-core's `review` config**: where the instance file lives, its `run`,
   `facts`, `login`, `rerequest_label` and `tags`, and `comment_policy: "blocking-only"`.

Once G1 and G2 have merged, re-read the workflow and re-plan the steps below against it. The steps
below are the original plan, kept for reference and not yet valid. Its last step, turning on
`comment_policy`, becomes part of G2.

**Files:**

- Modify: `.github/workflows/claude-code-review.yml`.
- Modify: `tests/trimtab/test_draft_ci_workflow.py`.
- Create: `docs/adr/0089-claude-review-runs-on-drafts.md`.
- Modify: `docs/adr/0053-ci-runs-only-when-a-pr-is-ready.md`, its Status only. Add "Superseded for
  `claude-review` by ADR 0089". The lifecycle rule is to mark and link forward, never rewrite.

Read the workflow first. The guard blocked it while this plan was written, so the steps name the
outcome, not the line.

- [ ] Change the tests first, in `test_draft_ci_workflow.py`'s review class:
  - `test_a_draft_is_reviewed`: the job has no draft condition;
  - `test_the_job_always_reports_as_claude_review`: its name is plain `claude-review`;
  - `test_marking_ready_does_not_re_review`: the review workflow's types include `opened`,
    `synchronize` and `reopened`, and exclude `ready_for_review` and `converted_to_draft`;
  - `test_a_push_cancels_the_previous_heads_review`: the per-PR group with
    `cancel-in-progress: true` stays;
  - `test_the_facts_job_emits_finding_lines`: a step runs `trimtab review-findings`.

  Remove the two tests these replace: `test_the_run_that_cancels_does_not_review`, and the review
  class's `test_the_skipped_job_never_reports_as_the_required_check`. Leave `ci.yml`'s tests
  unchanged.
- [ ] Run them. They fail.
- [ ] Edit the workflow:
  - set the triggers and the job name as the tests say;
  - the prompt tells the review to post inline threads only for CRITICAL and HIGH, and to list every
    MEDIUM and LOW finding in the summary comment in exactly Task 2's block, which it quotes. When
    there are none, it writes an empty block;
  - the facts job fetches the review's summary comment and runs `trimtab review-findings` on the
    checked-out head. A failed read makes the run's verdict `fail-closed`.
- [ ] Run these tests (they pass), then the full suite.
- [ ] Write ADR 0089:
  - context: ADR 0053, and ADR 0088's decision 3;
  - decision: review drafts, and do not review again on ready or on return to draft; `lint-test`
    is unchanged;
  - options: ADR 0088's first options table;
  - consequences: a billed review on every draft push, and a ready mark that reuses the draft-era
    `claude-review` result on the same head.
- [ ] Turn trimtab-core on: set `review.comment_policy` to `"blocking-only"` in its instance file.
  That is a harness path; do it in the same session.
- [ ] Commit, then open PR B as a draft. Its body names the control and gives its before and after.
  It also says that PR B's own `claude-review` is a self-review, because PR B edits that workflow,
  so a human must review the diff.
