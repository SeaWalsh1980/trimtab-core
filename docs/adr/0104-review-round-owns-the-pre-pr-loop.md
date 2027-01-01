# 0104. `trimtab review-round` owns the pre-PR review loop's verdicts, from a ledger only hooks write

## Status

Accepted: PR 244 merged it on 2026-12-20. Amendment 1 points to ADR 0105, which records PR B's decisions. Amendment 2 points to ADR 0107, which settles the judgement stops. Amendment 3 points to ADR 0114, and Amendment 4 to ADR 0115.
Designed with the operator in an interactive session on 2026-12-20; the operator authorised PR A ("Authorise PR A") and chose options (a) for the triage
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

1. **Ledger.** `<config>/guard-state/review-rounds/<sha256 repo>/<sha256 branch>/`, versioned lines, every level
   private (reusing `guardstate`). Written only by hooks. `session.jsonl` holds `commit`, `call` and `unreviewed`;
   `round-NN.jsonl` holds the round's `triage` and `pass` events, appended; each pass's `findings` is its own file,
   `round-NN.findings-<16 hex of sha256 skill>.jsonl`, created whole and exclusively (`guardstate.create`: a
   temporary file hard-linked to the name). So no file nears `guardstate.MAX_BYTES`, no round is left
   part-written by a killed hook, and of two racing submissions from one pass the first stands and a different
   second is refused. Session ids are stored only as SHA-256. Rows per submission and finding text are bounded. A
   level of the ledger that is there but is a link, not a directory or open to others is refused; only an absent
   level under private ones reads as no ledger. The shape of a finding is one module (`reviewround_shape`) that
   the decisions and the ledger both import, so the decisions never import the ledger's storage.
2. **No stored verdict.** The verdict is a pure function of the ledger and git facts. The command and the PR-create
   check call the same function.
3. **Triage selection (operator: option a).** The hook records the Skill calls as made, by full skill name. The
   command re-runs triage from facts only (merge-base, head, instance configuration, items from `rules-for` over the
   changed paths, as the review-triage skill's step 3 derives them without a plan; the rules are read from the
   work tree, and any difference from HEAD's files there or in the project lock decides nothing, until PR B reads
   them at the head. The work tree is compared with HEAD's blobs byte for byte, files and links, not asked of
   `git status`: an index flag, an exclude, a cache or a stat setting in the repository's config can make status
   blind to a same-size edit) and requires the recorded passes
   to include every recalculated one. The agent may add a pass, never drop one. A required bare name (`code-review`)
   is met by that skill or by `code-review:code-review`, never by another plugin's skill of the same name. Each
   selected row is one requirement, met when every one of its recommended skills ran, or any one alternative the
   row allows did (`review_triage.substitutes`, which `resolve` reads too). This is stricter than `resolve`, which
   runs the recommended skills the session has: the recompute cannot know which it had, so it asks for all.
4. **A pass has run** when a `findings` submission for that skill on that head is recorded, empty if it found
   nothing. Findings use a block under the marker `trimtab-round-findings v1`, all four severities, keyed by
   `planreview.thread_key` and deduplicated on key plus line (ADR 0088 Amendment 1).
5. **Session binding (operator: option a).** When the agent runs `trimtab review-round`, guard-github's PreToolUse
   records a `call` event with the session hash and head; the command reads the latest `call` for the head. Two
   sessions' calls on the loop's heads (its rounds' heads and the head judged) are a stop; a call on any other
   head belongs to no round of this loop and is not counted. A loop is a branch's rounds: they never reset on that
   branch (RVL-1's ten rounds are the PR's), so a new loop needs a new branch, and a session that restarts
   mid-loop stops it (the operator's escape, decided with B, is the way on).
6. **Authorship.** A commit counts as the session's only with a `commit` event recorded by this session's hook
   (bash-writes), and refused when its author identity is not the agent's configured identity (a forgeable field may
   only refuse). A commit counts as the user's only on a server fact: pushed by the user's account, or a signature
   GitHub verifies.
7. **Policy and stops,** as RVL-1 sets them: one to ten rounds; rounds 1–3 fix every finding on a line the change
   adds, 4–10 fix CRITICAL and HIGH there and file MEDIUM and LOW once; a filed MEDIUM or LOW that recurs is
   skipped, never refiled or stuck. A filed finding that comes back CRITICAL or HIGH is a stop: RVL-1 prohibits
   fixing a filed finding and filing it again, so nothing else is left, and skipping it would pass a blocker.
   Stops: failed or empty triage, a missing pass, the head moving while a round is incomplete, a CRITICAL or HIGH
   off the added lines, a filed finding back as one, one in round 10, a stuck finding, a secret-scan failure, a
   fix-limit breach. A finding is stuck when last round listed it to fix and it comes back, at any severity, with
   the same key, or at the same path, line, category and rule (a fix that edits the anchored line changes the
   key). The secret scan is checked where the
   verdict would be `done`, the one verdict that lets a PR open; until a scan result is read, no head is `done`.
8. **Fix limits** (`check-fixes`), over every fix so far: the whole diff from round 1's head to the current head,
   checked before any verdict. "The change's files" are those changed from the merge-base to round 1's head; a test
   is theirs when its name, without test affixes, matches one of them (RVL-1 names no mapping). The plan run's E18
   rules, with no line excepted: no suppression or skip marker (the instance's `fix_limits.markers`, else E18's
   defaults), no deleted test file, no fewer test definitions, no lowered threshold (`fix_limits.thresholds`), no
   binary test or threshold file. Also: no change to a test line present at the merge-base (its lines read as raw
   blobs by id, so no attribute or textconv can hide them); no dependency
   file (triage's manifests and the lock and build files of the common ecosystems, by name); only the change's files and their tests; none of `.github/`, `.claude/`, the project's rules
   directory, authorised plans, CODEOWNERS, an instruction file, a scanner exemption list or instance configuration.
   The classes are anchored as a repository that uses Trimtab lays them out, so an application's `app/hooks/` is
   not caught. In the instance repository itself (its checkout is the instance the environment names) its root
   harness is added: `rules/`, `skills/`, `agents/`, `commands/`, `hooks/`, `guards/`, `routines/`,
   `settings.instance.json`, `machine.json`, `trimtab.json`, `HARNESS.md`, `write-allowlist`, `bootstrap.sh`.
   That fact may only add protection. With no instance named, or one that cannot be read, the limits are a failed
   read: the thresholds would be unknown.
9. **The command is read-only:** `trimtab review-round status|verdict|check-fixes|comment`. `status` reports whether
   the command is installed from the pinned base, the ledger is private, and the hooks it needs are live; it exits
   non-zero otherwise. `comment` prints the one PR comment RVL-1 allows, ending with the verdict and its reason; the
   session posts it. Unless the repository is known to be private, a finding any security pass raised (matched on
   the skill's name without its plugin prefix) or whose category reads as security shows neither its text, fix,
   location nor rule, and the reason names neither its location nor its category. So does one citing a SEC rule,
   whatever pass raised it. Security categories are matched in two halves: unambiguous stems anywhere
   (`remote-code-execution`, `insecure-default`, `sqlinjection`), short words only whole (`auth`, not
   `author-attribution`). A denylist, not an allowlist: withholding every category would empty the comment on a
   public repository for findings that are not security. Finding text is HTML-escaped and stripped of links (marked up or bare: a URL scheme,
   `www.`, a commit id), images, code spans, references, mentions and cell breaks. "Known to be private" is GitHub's
   `visibility` reading `private` (an `internal` repository is not), read with a root-owned `gh` only; any failed
   read is "not known", said on stderr. The comment lists every round's findings, the round the loop stopped on
   included, and stays under 60,000 characters, saying how many rows it left out. Each finding in `verdict` carries
   `security`, so the session knows which it may not file on a tracker not known to be private. `status` requires
   guard-paths on the write tools (Write, Edit, MultiEdit, NotebookEdit, Bash) as well as on Skill, matching each
   tool inside a `A|B` matcher.
10. **Versions and output.** Four contracts, each with its own version, all 1: the ledger's lines
    (`reviewround_ledger.VERSION`), the findings block and the comment (markers built from `BLOCK_VERSION` and
    `COMMENT_VERSION`), and the command's JSON (`OUTPUT_VERSION`). Every JSON output is one envelope,
    `{"v", "command": "review-round", "action", ...}`: `status` adds `enforced` and `problems`; `check-fixes` adds
    `head` and `breaches`; `verdict` adds `verdict` (review, fix, done, stop), `code`, `round`, `head`, `reason`,
    `missing`, `fix` and `file`. `code` names the reason for a consumer that must branch on it (`report_only`,
    `fix_limits`, `stuck`, `secret_scan`, ...); `reason` is prose. Exit codes: 0 the read succeeded and found
    nothing to refuse (`verdict` and `comment`: whatever the verdict, which a consumer reads from `verdict`); 1
    `status` found the loop not enforced, or `check-fixes` found a breach, so a caller gating on the exit code
    alone still refuses; 2 a read failed or the arguments were refused, and
    nothing is decided, with the reason on stderr. Within a version a field or a code may be added, never renamed
    or removed. A v2 comes with a base that reads v1 and v2 for at least one pin; a base that meets a version it
    does not read refuses the ledger (a stop, never a skip), so an older base fails closed, and a loop in flight
    restarts on a new branch.
11. **PR split.** A: ledger, decision, command, this record; `status` reports "not enforced" until B, so the loop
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
  and `status` exits 1 naming PR B. The loop stays prohibited, failing closed. Also not built, each failing closed
  until PR B: reading a secret-scan result (so no head is `done`); refusing a session commit whose author is not
  the agent's configured identity (decision 6; today only recorded commits count); `status` checking that the
  command is installed from the pinned base, every settings layer Claude Code merges (project, local, managed),
  and that each hook file exists and is executable; the gate computing base, head and repository itself rather
  than taking the caller's (`--base` and `--head` only narrow what the command reads; the gate will not take them).
  `--repo` is the caller's too, and it decides whether `comment` withholds security detail: a session naming
  another, private repository would get the detail rendered for a public PR. PR B's gate supplies the repository
  itself; the checkout's remote is no substitute, being config the agent can edit.
- **Not yet read:** the user's commits as server facts (decision 6). Until PR B reads them, none counts, so a
  commit no recorder saw stops the loop rather than passing it.
- **For PR B:** `trimtab.reviewround` imports only stdlib and leaf modules, so a hook running Python with `-I -S`
  can call `decide`; the reader cannot, because `trimtab.registry.rules_for` imports `yaml`, so the PR-create
  check must derive the items another way or run the command outside the hook. The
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
| Hold a lock across read, check and append for findings | Needs a new lock protocol in `guardstate`; an exclusive whole-file create per pass gives the same answer with no lock held, and no part-written file. |
| One findings file per round with fewer rows per pass | A round with many passes still nears `MAX_BYTES`, and cutting rows below `reviewfindings.MAX_ROWS` drops findings. |
| Match a stuck finding on its key alone | A fix that edits the anchored line changes the key, so the finding would never be stuck. Path, category and rule alone catch distinct findings in one file. |
| Check the secret scan on every verdict | Nothing could be reviewed or fixed until a scan is read; `done` is the only verdict that lets a PR open. |
| Fix a filed finding that comes back CRITICAL or HIGH | RVL-1 prohibits fixing a filed finding and filing it again. Skipping it instead (the first draft) let a blocker through as `done`. |
| The command posts the comment itself | A write to GitHub from a read-only command (SEC-2.3); RVL-1 gives the post to the session, once the PR exists. |
| Unversioned JSON output, as the sibling commands have | ENG-4 requires a version on a contract a gate and a plan run consume. |
| One version for all four contracts | They change at different times; one number would force a v2 on all of them for a change to one. |
| The verdict's reason as prose only | A consumer would branch on string matches; `code` is stable where prose is not. |
| Refuse the loop outright in the instance repository | The instance is a repository that uses Trimtab; protecting its harness paths keeps the loop for its other changes. |
| Reset the round count per loop within a branch | Nothing an agent cannot write marks where a loop ends; a branch is the PR's loop. |
| Protect root `rules/`, `skills/`, `hooks/`, `settings.json` anywhere | Those are trimtab-core's own layout, and trimtab-core does not loop; in a consuming repository they catch application files. |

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
- `session.jsonl` is never pruned; at `guardstate.MAX_BYTES` every append refuses and the loop stops. That is
  thousands of commits and calls on one branch.
- A stuck finding whose fix moved its line and changed its text is not caught; it costs a round, within the ten.
- Security withholding reads the agent-written skill name and category (0055's accepted residual).

## Amendment 1: PR B's decisions are in ADR 0105

The operator decided the open questions this record left to PR B on 2026-12-20: the interactive escape is the
launch override `HOOK_ALLOW_UNREVIEWED_PR=1`, and exemptions live in the instance's `instance.json`, with
trimtab-core the only one. ADR 0105 records those, the answers to the questions planning PR B raised (the findings
submit action, the agent's commit identity, the repository the gate uses, the marker, issue runs, the secret scan),
the options rejected, and how PR B closes this record's "Not yet" list. Nothing above is rewritten but the Status line, which points here; where 0105
decides something this record left open, 0105 governs.

## Amendment 2: the judgement stops are settled, not stopped (ADR 0107)

On 2026-12-22 the operator decided that a review loop never pauses for a judgement point, and that an
autonomous plan or issue run keeps the judgement stops. ADR 0107 amends decision 7: outside a run, a failed or
empty triage, a CRITICAL or HIGH off the added lines, a filed finding back as one, a stuck finding and one in round
10 are settled and listed as decisions for the reviewer, and the loop goes on; a run still stops on each. A
security finding due to be filed on a repository not known to be private becomes a stop (`security_unfileable`).
It also amends decision 10: outside a run, six codes are no longer emitted (`triage_failed`, `no_pass`,
`off_scope_blocker`, `filed_blocker`, `stuck`, `round_ten_finding`) and a round-10 blocker is a `fix`
(`fix_final`), no longer a `stop`; `decisions`, `round_ten`, `--run` and `comment --decision` are added, within
`OUTPUT_VERSION` 1 for the reasons 0107 gives. Nothing
above is rewritten but the Status line, which points here; where 0107 decides something this record decided, 0107
governs.

## Amendment 3: refusals that can be corrected, and an early session conflict (ADR 0114, 2026-12-31)

ADR 0114 amends decision 4 (a rule ID may have several parts, and a findings file out of shape may be corrected), decision
5 (on a `plan/*` branch `/review-triage` is refused when another session ran the loop), decision 9 (`status` reports that
conflict, and a project's security rule is withheld as a `SEC` rule is) and decision 10 (the accepted values of a field
in the findings block or the ledger may be widened within a version, since an older base refuses a new one). Nothing
above is rewritten but the Status line, which points here.

## Amendment 4: a resumed plan run takes the loop over (ADR 0115, 2027-01-01)

ADR 0115 amends decision 5 (a plan run's loop may pass from a stopped session to the one that resumes it, through a
`resume` event only the guard writes, and a call by a session that does not own such a loop is not recorded), decision 6
(the commits of every owner count, and so do those made through `git -C` in another worktree), decision 9 (the
`resume` action), decision 10 (the verdict's `documentation` field and `rounds_used` code, and exit 1 for `resume`) and
the fix limits (a plan part's own records are not a fix). A round a takeover closes counts, and its findings are judged in the next. Nothing
above is rewritten but the Status line, which points here.
