# 0063. The plan-run enforcement gate

## Status

Proposed (2026-11-11). Accepted when the PR that adds it merges. Designs this base's side of the
doctrine record `0027-plan-runs-own-their-pr-to-merge.md` in Trimtab (called "the doctrine
record" below, so that it is not read as this base's ADR of the same number): its §Enforcement
rows E5–E21 and E23, this base's job for E22, and the E20 command. It settles the doctrine
record's "Requirements the later PRs must settle". Every row here keeps or tightens its row's
text; none loosens one, and none changes a row's owner.

Lands in four PRs, each citing this record: (1) this record, E20 and its recorder; (2)
guard-github's E12, E14–E17 and E19; (3) the plan-run layer's E5–E11, E13, E18 and E23, and the
E22 workflow template; (4) `wrap-merged`. Two changes are security controls (ADR 0011) and go in
PRs of their own, made by the operator: registering the review recorder (E11) in
`settings.base.json`, and a consuming project adopting the E22 workflow. Until each lands, E20
reads its row as not shown, so no run starts.

## Context

The doctrine record moves every plan-run mechanism out of rule text into rows that a hook,
permission rule or test enforces (NRM-3), and makes AGW-1's authorisation check fail until the
E20 command shows each row. This base owns most rows. The record left six questions to this base:

- E19: the secret scanner may be a check-run App the agent's token cannot read.
- E13: what record, which no agent can write, shows that a push was made under E14.
- E8: the key that matches a finding to a review of the merge-base.
- E12: a deterministic test for "answers a failing check".
- K+1: a durable source for the highest part number, since branch-update events expire.
- E22: the consuming project's approver must read the job.

Constraints in force:

- A consuming project's agent token reads Actions job records and logs, review comments and PR
  state. It does not read check runs, and it cannot re-run a job.
- GitHub is reached through repository-scoped REST only (ADR 0021). Review-thread resolution is
  GraphQL-only, so this base never reads it directly.
- A hook that outlives its timeout fails open. Every guard stops itself inside 6 s and blocks
  (ADR 0055).
- Guards keep their state under `<config dir>/guard-state/` (ADR 0028), which guard-paths refuses
  to agent writes by its physical path (ADR 0029).
- guard-paths' plan-run layer does not confine Bash file writes (ADR 0041). A push is the only
  way such a write leaves the machine, and guard-github reads the push.

## Decision

### 1. The ledger

`<config dir>/guard-state/plan-runs/<sha256 of owner/name>/<plan>/item-NN-partK.jsonl` is
append-only, and only hooks write it. Each line is one event: `push` (branch, old and new SHA,
`TRIMTAB_PLAN_RUN` value, time), `round` (head, the passes recorded on it, whether it was
before the draft), `draft` (PR number, head), `rerequest` (head, reason), `stop` (reason). It
is keyed by repository, plan and part, never by session, so a later session on the same machine
and config dir reads the same ledger. It is machine-local, and a cloud session's ledger ends
with its container.

Only the rows that no server fact can show read it: E10, E11 and E23 (rounds) and E13 (that
each push was made under E14). E12's count is taken from server facts (§5), so it survives any
hand-over. A hook never starts a ledger for a part whose branch already exists on the remote:
a fresh ledger would vouch for pushes it never saw.

A run with no ledger for its part acts under §1a or stops. This is tighter than the rows, which
is allowed. The forgery residual is the one ADR 0028 accepts for its list: a Bash command that
hides the config dir's path from guard-paths. E22 below rechecks every row that rests on server
facts, so a forged ledger buys at most the ledger-only rows (E10, E11, E23), which are named
under Consequences.

### 1a. Watch-only: a session without the ledger, after ready

A run session whose part's PR is open and **not a draft**, and which holds no ledger for that
part, is watch-only. The plan-run layer and guard-github then allow:

- reads;
- PR comments;
- replies to review comments, opening with the `wrong`, `intentional` or `moot` tag (E8 still
  applies at E22);
- adding `plan:blocked` and removing `plan:continue`.

They refuse:

- every file write, push and ref write;
- returning the PR to draft;
- a re-request;
- a reply opening with the fixed or deferral tag. Both need a push: a commit for fixed (E9), a
  register entry for deferral (E7).

So a check that fails after ready, or a thread that needs a fix or a deferral, is a stop in
watch-only. The operator restarts the part, or a session with the ledger takes it back. E19 and
E21 apply unchanged. With a ledger, the full rules apply instead.

### 1b. Hand-over at part boundaries

Context rot is bounded by part size, never by moving a part's state between sessions. A session
hands over only at these points:

- **A part boundary.** The part's PR merges with `## Status` `item NN part K complete; item
  continues`, and a fresh session starts part K+1 from `## Next`, with a new ledger.
- **After ready**, into watch-only (§1a).
- **Mid-part before ready**, only to a later session on the same machine and config dir.

A session that expects not to finish its part before ready ends the part early at a clean
point (in-scope work done so far, register entries for the rest of the part's scope within the
item), rather than handing over mid-part. Where that cannot be done, it stops. `wrap-merged`
sizes parts to fit one session and names when to end one early. That is guidance, not
enforcement: a part too big for its session costs a stop, never a weaker gate.

### 2. E20 — `trimtab check-enforcement`

`trimtab check-enforcement [--repo DIR] [--server]` exits 0 only when every row is shown.
Without `--server` it first waits, for at most 60 s, while a recorder is at work (Amendment 5).

- **Rows come from the doctrine record, never the manifest**, and every input is a git object
  named by a SHA that only an admin's merge sets:
  1. **The lock.** It is read from the project's default-branch head, as fetched, after checking
     that head against the server, never from the working tree. The lock moves only by an
     admin-merged PR.
  2. **The record's path.** It comes from the instance file at the lock's `trimtab_sha`, as an
     object in the instance checkout.
  3. **The record's text.** It is the record at the latest first-parent commit of `trimtab_sha`
     that added it: the merge that put the current file on Trimtab's default branch, so the text
     "as merged". A later edit to the record is not read.
  4. **The table.** The §Enforcement table is parsed into exactly E1–E23, each with its
     condition, fact and owner text. A missing, extra or duplicate row, or any failed read,
     fails.

  No Trimtab API read is made. A project's agent token cannot read a private instance, and a SHA
  cannot be forged, so the git objects are a stronger fact than the API would give. The admin's
  identity rests on the project's lock PR, not on Trimtab's merge.

  A SHA names one object only while nothing redirects git, and git does not re-hash an object
  file it reads. So:
  - **Verified reads.** Every commit, tree and blob a decision rests on is read through
    `git cat-file --batch`, and its SHA-1 is recomputed here. History is walked here, from
    verified commits, never by `git log`. So a substituted object file, a replace ref or a graft
    changes nothing a SHA reads as. One long-lived `git cat-file --batch` per repository serves
    every read (ENG-6.2). Commits are parsed as git parses them: the first header line names the
    tree, then only consecutive `parent` lines count.
  - **Refused repositories.** A repository is refused when it has alternates or grafts, when it
    is configured as a partial clone (`extensions.partialClone` or any `remote.*.promisor`), or,
    except for the clean fetch, when its history is shallow. A partial clone matters because it
    fetches any missing object by running the transport its config names. A linked worktree is
    read through its common dir, which `--git-path` resolves.
  - **git itself** is the system's (where it resolves: root-owned, in a root-only directory).
    - It runs with an environment built from an allowlist: no steering or config variables, no
      global or system config.
    - Replace objects are off, and lazy fetch is off (`GIT_NO_LAZY_FETCH`).
    - planscope's pinned settings apply, plus `protocol.allow=never`, an empty
      `core.sshCommand` and no hooks. These pins are a further layer only:
      `GIT_NO_LAZY_FETCH` and the partial-clone refusal are what stop a lazy fetch, because a
      repository's `protocol.<name>.allow` outranks `protocol.allow`. Tests show each of the
      env setting and the pins stopping the planted fetch alone, and the fetch running with
      both removed.
    - Proxy variables are kept, so a proxied host still reaches GitHub. Alone, a proxy can only
      make a read fail, since TLS is verified.
    - A CA variable is kept only when the file or directory it names, and every directory above
      it, is root-only. It is kept as the resolved path, the one judged, so a session-owned link
      to it cannot be re-pointed afterwards. A CA the session could write would let a proxy
      forge the API.
    - Each object read has a 10 s deadline and a 64 MiB cap, so a FIFO or a forged size fails
      the read rather than hanging it.
    - A root-only repository, such as the locked `/opt/trimtab/instance`, is marked safe on the
      command line for its resolved path alone: see
      [ADR 0100](0100-the-gate-trusts-a-root-only-repository-for-gits-ownership-check.md).
  - **gh never reads its own config.** The token is taken once, from `GH_TOKEN` or
    `GITHUB_TOKEN`, else `gh auth token -h github.com` (with the session's D-Bus and runtime dir,
    so a keyring-held token is found). That one read uses the user's gh config and can only pick
    the token; a forged token only fails the reads. Every gh call after it runs with a fresh,
    empty `GH_CONFIG_DIR`, `GH_HOST=github.com` and that token. A session-written gh config (a
    unix socket, another host, in any YAML form) takes no part in those calls.
- **Owners decide the source.** "Guard", "Guard (plan-run layer)", "guard-github" and
  "trimtab-core" rows are this base's. "Consuming project" rows are the project's. E22 is both.
- **The pinned base** is the instance file's `base.sha` at `trimtab_sha`. The lock's derived
  `base_sha` must equal it, when the lock has one.
- **A base row is shown** when `trimtab/enforcement/manifest.json`, read as the object at the
  pinned base (never the working tree), maps it,
  and all of these hold:
  - the entry's `row_sha256` equals the SHA-256 of the row's text as merged, so a changed row
    is a stale entry until this base records the change;
  - its hook is one the owner names (guard-paths for "Guard (plan-run layer)", guard-github for
    "guard-github", either for "Guard");
  - its tests exist and are among those `lint-test` runs, which a contract test here pins;
  - every attempt of `lint-test` in `.github/workflows/ci.yml`, on the `push` event to `main`,
    for the pinned base commit, passed with a runner and steps, read from trimtab-core's job
    records;
  - the pinned base descends from the commit that added the entry. This holds by construction,
    because the manifest is read at the pinned base;
  - outside `--server`, **this checkout is the pinned base**, for every base row, hooked or not,
    since this checkout's code is what shows the row:
    - `HEAD` is the pinned base;
    - every file under `hooks/` and `trimtab/` hashes to the base tree's blob, with its mode;
    - no other file is there, ignored ones (a `__pycache__`) included;
    - no symlink is there.

    Hashing every file against a verified tree means no index flag (skip-worktree,
    assume-unchanged), stat trick, ignore rule or substituted object can hide an edit. A
    directory that cannot be listed is refused, since it could hold a `.pyc` Python still
    loads;
  - outside `--server`, the hook is live:
    - the config dir's `hooks/<file>` resolves to this checkout's file and is executable;
    - the config dir's `settings.json` registers it for the manifest's event and matcher. The
      command must name the config dir's own path. The `$HOME/.claude/hooks/…` form counts only
      when the config dir is `~/.claude`, since otherwise it runs a file no check looked at;
    - no settings file, the config dir's or the project's, sets `disableAllHooks`, and none is
      unreadable.
- **A project row is shown** when the instance file at `trimtab_sha` names, under
  `enforcement.projects.<owner/name>` (compared without case), a workflow path and job for it,
  and every attempt of that job, on the `push` event to the default branch for its latest
  commit, passed with a runner and steps, read from the project's job records. A row the file
  does not name is not shown. One memoised reader serves every row and this base's CI, so all
  are judged from one snapshot.
- **`--server`** runs in a project's CI, which has no instance checkout (ADR 0015). It reads
  the rows from a derived lock field that `trimtab bump` writes, as it writes `base_sha`. That
  field is designed and added with E22's PR, and until then `--server` fails.
- **Output** is one line per row (`E7 shown` or `E7 not shown: <reason>`), never a value read
  from a file. The command only reports; it never writes the pass the guards read.
- **The pass cache** is `guard-state/enforcement/<sha256 of owner/name>.json` (Amendment 6 names it by the
  repository and the checkout). Its key is the lock SHA, the pinned base SHA, the default-branch head and an
  **install digest**. The digest
  covers:
  - the settings files;
  - where each hook link points;
  - the code and instance roots;
  - this checkout's HEAD;
  - the path, mode and bytes of every file under `hooks/` and `trimtab/`.

  **One snapshot.** These are read once, after every network read, into one snapshot. The
  checkout and liveness checks judge that snapshot, and the digest seals the same bytes, so
  nothing changed between a check and the digest can slip into a pass. Every part of the digest
  is length-prefixed. A guard re-reads the snapshot locally (some 70 small files), so an edit, a
  checkout of another commit, or a hook unlinked or unregistered after a pass voids it at the
  next guarded call. Any file it cannot read as a regular file (a FIFO, a link), and any
  repository layout it does not know (a reftable HEAD), makes no snapshot, so there is no pass.
- **Only the recorder writes the pass**: `trimtab.adapters.enforcement_record`.
  - **Startup.** In a run session, hooks/session-mode.sh does three things, in order:
    1. It starts a new **epoch**: a random value written to a private temporary file and moved
       over `.epoch` with `mv -fT`. That replaces a planted link, even one to a directory, rather
       than following it, and fails on a planted directory. If no new epoch can be written (or
       the trusted binaries are missing), it removes `.epoch` instead, so no recorder holding the
       old one can match it.
    2. It runs `clear` synchronously, bounded at 4 s inside the hook's own 10 s.
       - The clear removes **every** pass and status line, never choosing by the project's
         `origin`, which the session could aim elsewhere to spare its own project's pass.
       - It reads no git, and takes the cache lock (waiting at most 1 s for it).
       - If it fails or times out, a bash fallback removes every pass and status line.
    3. It starts `record` in the background with the operator's launch environment and that
       epoch on its argv. If no epoch could be written, it starts no recorder.
  - **No session-written program runs:**
    - the hook's shebang is `#!/bin/bash`, not `env bash`, which would take bash from the
      session-writable PATH before any line runs;
    - every function of the hook that the recorder depends on runs with `PATH=/usr/bin:/bin`,
      and the hook itself sets it when run as a hook;
    - `python3`, `setsid` and `timeout` must also resolve to root-owned files in root-only
      directories;
    - every interpreter the hook starts gets `-X pycache_prefix=/dev/null/…`, a path no `.pyc`
      can be under, so a planted `__pycache__` is never loaded (`-B` only stops writes).
  - **The record run.**
    - **The epoch first.** With no epoch, or a malformed one, it reads nothing and writes no
      pass. A recorder started without one on argv (E21's guards) takes the current epoch before
      it waits on the lock.
    - **The lock.** It holds one lock for its whole run.
    - **The order.** It removes the project's pass (Amendment 6: its checkout's) before any read, so a SIGKILL leaves none,
      then fetches and runs the gate.
    - **The write.** It writes a pass only when every row is shown **and** its epoch is the
      current one, checked before the write and again after it (a pass written while the epoch
      moved is removed).
    - **The pass carries its epoch.** A guard accepts a pass only when that epoch is the current
      one, so a pass from an earlier epoch is refused at once, with no window.
    - **So** a recorder an earlier session left running, or one still waiting on the lock,
      cannot write a pass a later session would accept.
  - **Every other way out** leaves no pass: an error, SIGTERM (raised as an exit, so the cleanup
    runs), or a repository it cannot name (then every pass is removed). Each way out tries to
    write a one-line status naming why. A status that cannot be written is lost; the pass is
    settled either way.
  - **A session that becomes a run mid-session** (it moves onto `plan/*`) gets no
    SessionStart clear. Its guards then find no pass for the current key, or one an earlier
    recorder made for exactly this key, and start a recorder (E21; Amendment 5 narrows when). Accepted: the earlier pass
    was made by the recorder for the same lock, base, head and install.
  - **The repository** comes from the project's `origin` as configured (not as `insteadOf`
    rewrites it), read without the object checks since it names nothing the gate then trusts,
    and the instance file must name it. It is session-writable: see Consequences.
  - **The fetch.** It goes to an explicit `https://github.com/<owner>/<name>.git`, built from
    that name, into a fresh bare repository in a private temporary directory, depth 1. Only
    pinned config applies: no global, system or repository config; only the https protocol; no
    `core.sshCommand`; gh (with the empty config and the token above) as the only credential
    helper; `fetch.fsckObjects`. The lock is read from there, as verified objects. Nothing a session wrote to any git config takes part, and
    the fetched tip must still be the server's head.

The manifest maps each row to its refusal tests. A mutation test replaces each row's decision
function with one that allows, runs that row's refusal tests, and fails unless they fail. So
"each test fails with its guard removed" is itself a test in `lint-test`.

### 3. E21 — guards obey the gate

In a run session (hooks/session-mode.sh), unless the cache holds a pass for the current key:

- guard-paths refuses every Edit, Write, MultiEdit and NotebookEdit;
- guard-paths refuses **every Bash command** except `trimtab check-enforcement` as the whole
  command, which writes nothing. A shell can write any file, and E21 says "every file write",
  so the only Bash left while the gate fails is what reports on it. Even `git fetch` writes;
  the recorder fetches the default branch itself;
- guard-github refuses every GitHub write and every `git push`.

The current key takes three reads, on every guarded call:

- the default-branch head, by `git ls-remote https://github.com/<owner>/<name>.git` with the
  clean fetch's pinned config (so no `insteadOf` can answer with a stale head), under a 3 s
  timeout;
- the lock and the instance's base, as objects;
- the install digest, from local reads.

There is no time-to-live, so a pass is never stale. A timeout, a missing cache or a mismatch
refuses. A guard that finds no pass for the current key starts the recorder (at most one at a
time) and refuses, so a merge to the default branch mid-run costs a short wait, not a stop.
(Amendment 5: it starts one only where a recorder could help.)

guard-github's prefilter grows to read `git push` and remote ref writes, which it now ignores.
These guards land with E21's PR; this one ships E20 and the recorder.

### 4. The consuming project's facts (E2, E3, E4)

The base reads what the project's rows provide. Their format is fixed here, so the project's
workflow and this base's readers agree. The instance file's new `review` key names:

- the E2 review job (workflow path, job name, event);
- the E3 facts job, which must be a **separate job** with no model step: tighter than E3's
  "a step after the model step", because the base cannot tell a step's log lines from the model
  step's output in the same job;
- the review's login;
- the re-request label;
- the outcome tags (fixed, wrong, intentional, moot, deferred);
- the review bound (default 60 minutes) and the watch bound (default 24 hours).

The facts job prints, and the base reads from its log only these lines:

```
TRIMTAB-REVIEW v1 run=<run id> head=<sha> tree=<sha> verdict=<pass|fail|fail-closed>
TRIMTAB-THREAD v1 run=<run id> id=<root comment id> severity=<critical|high|medium|low> state=<open|resolved> resolved_by=<login|-> path=<path> line=<n> category=<slug> key=<sha256>
```

A line in any other shape, a version other than `v1`, or two `TRIMTAB-REVIEW` lines fails the
read. `key` is defined in E8.

### 5. Rows E5–E19 and E23

Each refusal is a `trimtab` subcommand, called by the hook named in its row and testable on its
own. The ready mark (`gh pr ready`, its REST spelling, and GraphQL `markPullRequestReadyForReview`)
goes through `trimtab plan-ready-check`. The re-request (adding the named label in any spelling)
goes through `trimtab plan-rerequest-check`. A `plan/*` push or ref write goes through
`trimtab plan-push-check`. Every failed read refuses.

- **E5.** Every review comment by the review's login on the PR whose root id is not in an E3
  line for the PR refuses ready and writes a `stop`.
- **E6.** A re-request refuses unless the head is not one an E2 run has reviewed. The one
  exception is the latest verdict on this head being `fail-closed` with no earlier `rerequest`
  for this head in the ledger.
- **E7.** Ready refuses unless an E2 run on the exact head has an E3 `pass`. The alternative is
  a head whose diff from a head so reviewed adds only new files in the plan's register folder,
  each named in an E3-listed thread's deferral reply, plus added lines in that PR's progress
  record. Each such line holds nothing but a Markdown link to one of those files: tighter than
  "link lines".
- **E8.** Ready refuses unless every E3 thread has a reply (`in_reply_to_id` its root) by the
  agent login whose first word is one of the instance's tags. A CRITICAL or HIGH thread accepts
  only the fixed tag. A deferral tag is accepted only below HIGH, only when the thread's line is
  outside the head side of `git diff <merge-base>..<head>`, and only when an E3 thread with the
  same key appears in the facts of an E2 run whose `tree` equals the merge-base's tree.
  **The key** is the SHA-256 of the path, the category, and the anchored line's text with
  whitespace collapsed, read at the reviewed commit. The facts job computes it, and this base
  recomputes it at the merge-base and compares. Requiring the merge-base's exact tree, rather
  than any earlier review, is the strict reading of "a review of the merge-base".
- **E9.** A fixed reply cites a commit by full SHA. The commit descends from the thread's
  commit, is on the branch, and changes at least one line in the thread's diff hunk. A thread
  counts as closed only when a later E3 line for its id says `state=resolved`. A resolution by
  the agent login does not count. guard-github already refuses that resolve (ADR 0037).
- **E10.** A re-request refuses unless the ledger holds a complete round (all three passes) on
  a head H at or after the last commit answering a CI review or failing check, and the branch
  holds at most one `push` after H. That one push is the round's own fix. Allowing exactly one
  push is the deterministic form of "commits fixing that round's own findings".
- **E11.** A PostToolUse hook on the Skill tool appends a `round` entry when `trimtab-review`,
  `security-review` or `code-review` completes. The entry names the checkout's `HEAD` at the
  call. A round is complete when all three are recorded on one head. A slash command the
  operator types, or a pass run any other way, records nothing, so it counts for nothing. The
  hook's registration is the operator's control PR.
- **E12.** Counted from server facts only, so any session reaches the same count.
  - **What counts.** The part's CI-fix rounds are the heads H, pushed to any of its branches
    since its first PR opened as a draft, that meet both of these:
    - H was answered: some later push's `before` is H, in the branch-activity events (E13's
      read);
    - H has either a job record that concluded `failure`, `timed_out` or `cancelled`, or an E3
      facts run, or H **conflicted with the default branch** (§5a): the PR's `mergeable` was
      `false` for H when the answering push was made, read and recorded by `plan-push-check`.
  - **Counting.** Each such H counts once, however many jobs or attempts it has and whichever
    it answers.
  - **Excluded.**
    - The draft-opening run is not a push. Pushes that answer its review do count.
    - The E6 re-request adds no push.
    - A push whose diff from H has the E7 register-commit shape is excluded.
  - **Tighter than the row.** The round's own fix push (E10) is counted when the head it
    answers itself had a failing job. A server fact cannot tell that push from a CI fix.
  - **The limit.** `plan-push-check` refuses a push that would make the fourth, and writes a
    `stop`.
  - **The test.** "Answers a failing check" is a pure function of the activity events and job
    records, tested on recorded fixtures. E22 recomputes it on the server.
- **E13.** `trimtab plan-resume-check` passes only when four things hold. Every commit in
  `origin/<default>..origin/<branch>` lies inside a ledger `push` with `TRIMTAB_PLAN_RUN=1`.
  The repository's branch-activity events (`GET /repos/{owner}/{repo}/activity`, filtered to the
  ref) form an unbroken chain from the merge-base to the head, each by the agent login. The
  ledger's pushes and the events agree. The diff from the merge-base is in scope by
  `planscope`. A page limit reached, an event older than the earliest one returned, or a failed
  read is a stop. **The record no agent can write** is the pair: the ledger shows E14 allowed
  the push, and the server's event shows who made it. Neither alone suffices. The plan-run
  layer refuses every write on a branch whose resume check has not passed for its head.
- **E14.** A `plan/*` ref write refuses unless `TRIMTAB_PLAN_RUN=1` is in the hook's
  environment. That covers `git push` to it (an explicit refspec, or a bare push resolved by
  `git rev-parse --symbolic-full-name @{push}`, where failing to resolve refuses), a REST ref
  create or update, and a contents write on it. Allowed pushes are recorded in the ledger.
- **E15.** A non-fast-forward write to `plan/*` refuses: `--force`, `--force-with-lease`,
  `--force-if-includes`, a `+` refspec, `--mirror`, or a REST ref update with `force`. This
  is tighter than guard-bash's ADR 0036, which allows `--force-with-lease` on a PR branch.
- **E16.** `gh pr close` and a REST state change to `closed` refuse when the PR's head is
  `plan/*`, which a lookup decides. A failed lookup refuses. A ref delete of `plan/*` refuses
  in any spelling, including `gh pr merge --delete-branch`.
- **E17.** A `plan/*` push refuses when the branch's open PR is not a draft. The exception is a
  push whose diff has the E7 register-commit shape.
- **E18.** A `plan/*` push refuses when its own change does any of the things below. Its own
  change is its diff from the remote head, except for a merge of the default branch (§5a): there
  it is the merge commit's diff from the default-branch parent, so main's own changes are never
  judged as the run's.
  - adds a line holding a marker from the project's list (the instance's `fix_limits.markers`,
    a file of literal strings, with defaults for the common Python and Actions skip and
    suppression markers);
  - deletes a test file, or removes more test definitions from one than it adds;
  - lowers a number on a line matching the project's `fix_limits.thresholds` patterns.

  The exception is the authorised plan's item section (from `planauth`'s plan text) naming that
  exact marker or threshold line.
- **E19.** The instance's `secret_scan` key names an Actions job: workflow path and job name.
  A check-run App such as GitGuardian cannot be named, because the agent's token cannot read
  it. That App remains the operator's own merge gate. At each guarded write, the job's records
  are read for the latest pushed head:
  - a failing conclusion or an unreadable result writes a `stop`;
  - while the stop stands, the only writes allowed are a push touching only that part's
    progress record, adding `plan:blocked`, and removing `plan:continue`;
  - pending allows writes but refuses ready.

  With no `secret_scan` key the row is not shown, so no run starts.
- **E23.** Opening a PR from `plan/*` refuses unless the ledger holds at least one complete
  round on the exact head and at most five pre-draft rounds. A sixth pre-draft round refuses at
  its first pass's PreToolUse.

### 5a. Conflicts with the default branch (owner's decision, 2026-11-12)

The project's `main` no longer requires branches to be up to date. The approver refuses only a
head that conflicts with `main`. Resolving that conflict is the run's job during the watch to
merge. The owner chose, in their words: "it counts as a CI fix round (at most 3), with one
in-session review round". So:

- **What the run does.** When the PR's `mergeable` is `false`, the run returns the PR to draft,
  merges the default branch into the `plan/*` branch, resolves the conflict and pushes.
- **It counts as a round.** That push is a CI-fix round under E12, counted against the same cap
  of three. Before the next re-request it needs one complete in-session round on the merged
  head (E10).
- **Rows that already apply:**
  - the push is a fast-forward of the branch (a merge commit on top), so E15 allows it;
  - E14, E17 and E19 apply as to any push;
  - E18 judges only the run's resolution, not main's changes;
  - E13 counts main's commits as on the default branch, not as run work.
- **Scope after the merge.** Scope (E8, `planscope`) is judged from the new merge-base, so
  main's changes are not the item's.
- **When it stops.** A conflict the run cannot resolve within the item's scope is a stop. So is a
  conflict after the third round.
- **Trimtab rule text.** This only tightens AGW-4: it counts more pushes as rounds, under the
  same cap. AGW-4 needs no edit. AGW-4's definition of a CI fix round ("answers a CI review or a
  failing check") could name a conflict explicitly; that would be a Trimtab rule edit for the
  owner.

`wrap-merged`'s watch step names this flow (its own PR).

### 6. K+1 — the part number

The highest part K for an item is the maximum over three sources: the progress-record file
names on the default branch; the head refs of every PR in the repository (`state=all`, which
closed PRs keep and events do not); and the ledger. A failed read of any source refuses a new
part.

### 7. E22 — the server-side job

This base ships `templates/workflows/plan-gate.yml`. The project adopts it at
`.github/workflows/plan-gate.yml`, job `plan-gate`, on `pull_request` from `plan/*`. That is the
operator's control change. It runs two commands on the PR head:

- `trimtab check-enforcement --server`;
- `trimtab plan-ready-check --server`, which re-checks every row resting on server facts: E5,
  E7, E8, E9, E12, E14 and E15 through the activity events, E16, E18 on the whole diff, and
  E19.

The approver reads the job like `plan-scope` (ADR 0058): every attempt on the head passed, from
the pinned path and the `pull_request` event. Until the approver reads it, only the admin merges
a run's PR, as the doctrine record says.

## Options considered

| Option | Why it lost |
|---|---|
| Keep counts and push records on GitHub (labels, comments, commit statuses) | The agent's token can write every one of them |
| Hold the whole ledger on the server (an Actions artifact, a store the project owns) | Round entries come from the session's hooks, so the session would upload what the agent could forge; and it is new infrastructure (ENG-5) |
| Require the ledger for every act in a part (this record's first draft) | Any session lost mid-part stops the run, the watch to merge (up to 24 hours) outlives a cloud session, and every loss costs the operator a branch deletion |
| Let a ledgerless session after ready reply with the fixed or deferral tag | Each needs a push that only a session with the ledger may make |
| Count E12 in the ledger | A fresh session would restart at zero, so a hand-over would reset the cap |
| Hand a part's state between sessions in the progress record | The agent writes the progress record, so counts there are facts the agent can write |
| A ledger with an HMAC | The key would sit where the agent's shell can read it; the protection is still guard-paths, so it adds code and no fact |
| Cache the E20 pass with a time-to-live instead of keying it to the default-branch head | A merge to the default branch inside the window would run under a stale gate |
| Run the full E20 command in every hook | Dozens of API reads per write; it outlives the 6 s deadline, and a timeout fails open |
| Let `trimtab check-enforcement` write the pass (this record's first draft) | Any invocation, from a shimmed PATH or a modified copy, would write a real-looking pass; the recorder, started by the hook with the operator's environment, is the one writer |
| Accept the forged-pass risk with the command as writer | Leaves the ordinary routes open; the recorder costs one module |
| Leave Bash unconfined while the gate fails, and narrow E21 upstream | E21 says "every file write"; narrowing a row needs a Trimtab record, and until then the row would not be shown |
| Key the pass on the lock, base and head only | A hook unlinked or unregistered after a pass would leave the pass standing until the next merge |
| Detect a changed checkout with `git status` | Index flags, stat tricks and ignore rules hide edits from it; hashing every file does not |
| Read git and gh from PATH with the inherited environment | A session's PATH, `GIT_*`, `GH_HOST` and repo config would decide what the gate reads |
| Fetch into the project with the user's git config, as round 1 of this record's review had it | Verified: a session-written `insteadOf` with `ext::`, a `core.sshCommand` or a `credential.helper` runs code inside the recorder |
| Trust git's object files once replace refs and grafts are off | Verified: git does not re-hash a loose object it reads, so a substituted tree passes for modified code |
| Clear every project's pass whenever any recorder starts | Two concurrent runs on one machine would clear each other's pass forever; each recorder clears its own, and all only when it cannot name its repository |
| Count a conflict-resolving merge outside the CI-fix cap | The owner chose to count it (at most three), with one in-session round |
| Read the doctrine record and its merge through Trimtab's API | A project's agent token gets 403 on a private instance, and every run would stop; the git objects behind the admin-merged lock are a stronger fact |
| Read the lock and manifest from the working tree | The agent's shell can edit both; objects named by an admin-set SHA it cannot |
| Read E3 facts from the review job's own log | The model step writes to the same log and could print a facts line |
| Read thread resolution by GraphQL | ADR 0021: REST only. The facts job, which runs with the project's token, reports state instead |
| Defer on any earlier review that saw the same line | Looser than "a review of the merge-base"; rows may only tighten |
| Scope deferral by touched path | Rejected by the doctrine record; pulls old findings into the item |
| Allow any commits after the round under E10 | Cannot tell a fix commit from new work; "one push" is the deterministic bound |
| Count a CI-fix round by commit message | The agent writes commit messages |
| Name the GitGuardian check run as the E19 scanner | Unreadable by the agent's token, so every run would stop forever |
| Read the part number from branch-update events alone | They expire, and a deleted branch would reset counts |
| Put E14–E17 in guard-bash, which already reads pushes | The rows name guard-github as owner, and E20 checks the owner; guard-github reuses guard-bash's push reader |
| Ship E22 as a workflow in this repository | This base runs no plans; the job must run where the PR is, so it is a template the project adopts |
| One PR for every row | Too large to converge in three-pass review |

## Consequences

- No plan run starts until every PR here, the operator's recorder registration, and the
  project's rows (E1–E4, the E19 job, the E22 workflow, the `enforcement` and `review` keys)
  all land. This is by design.
- Before ready, a part is tied to the machine and config dir that started it. A session lost
  mid-part before ready stops the part, which is every such loss in the cloud. Only the
  operator's branch deletion then starts part K+1. Between parts, and after ready, any session
  anywhere continues.
- More, smaller parts: each is its own PR, CI review and approver merge, so more billed reviews
  and more merges. A slow merge stalls the next part.
- Watch-only cannot fix: a check failing after ready, or a thread that needs a fix or deferral,
  stops unless a session with the ledger is still alive.
- E12 rests on the branch-activity events, so their paging and expiry are new ways to fail
  closed. Each one is a stop.
- Deferral needs a CI review whose tree equals the merge-base's. A project that wants deferrals
  to be possible needs a review of each default-branch head. Without one, every out-of-scope CI
  thread stops the run. Accepted as the strict reading.
- E10, E11 and E23 rest on the ledger only. E22 cannot recheck them server-side. A session
  that forges its ledger past guard-paths could skip in-session rounds, but it could not change
  what CI review, the E22 job or the approver see.
- **The local gate is not a fact against a session determined to forge it. Accepted, and why:**
  - The gate runs in the same account as the session. A session can run its own copy of the
    recorder, or any code, with a forged environment, or write the cache through a path that
    guard-paths cannot read from the command text.
  - Hardening closes the ordinary routes:
    - a shimmed PATH or bash, at the gate and in the hook that launches the recorder;
    - git config, global or the repository's, a partial clone's lazy fetch included;
    - gh config, which no gh call after the token read reads;
    - a CA file the session can write;
    - a `git replace`, a graft or a substituted object file, a FIFO object or a forged size;
    - an index flag or an unlistable directory;
    - a planted `__pycache__` `.pyc`, which no interpreter the hook starts reads;
    - an edit or a checkout between a check and the digest, which one snapshot rules out;
    - an edit or a checkout after a pass, which the digest catches at the next guarded call;
    - a command that happens to write the cache;
    - a recorder that dies, or one an earlier session left running.

    It cannot close the routes above: code the session runs itself, and a write through a
    hidden path.
  - **Named routes left by design:**
    - **The project's identity** is taken from its `origin` as configured, which a session can
      point at another project the instance file names. A pass is then written under that
      project's name, from that project's real server facts, and a guard looking the
      repository up the same way accepts it in this checkout. Binding a checkout to its
      repository needs operator-set state, such as an instance mapping from project paths,
      which is new configuration. E22 runs in the PR's own repository, so the borrowed pass never
      reaches a merge.
    - **Between a guarded call's snapshot and the hook running the code it read,** a session
      could swap a file: a time-of-check race of milliseconds, the same class as the residual
      above.
    - **A `.pyc` for code a guard imports** is closed only for interpreters the hook starts with
      the pycache prefix. Guards started by Claude Code's own hook runner get the same flag in
      their launch line (E21's PR).
    - **A planted extension module or sourceless `.pyc`** beside the code is loaded by Python
      before the checkout check can refuse the extra file: a `trimtab/<m>.so` wins over `m.py`.
      No interpreter flag stops this. Such a file needs a write under the code root, the same
      class as editing a file there, and the checkout check still refuses the pass.
    - **Other hooks' shebangs.** Every other hook still opens `#!/usr/bin/env bash`. That route
      exists apart from this record's work, so it gets a PR of its own off `main`.
    - **A keyring-held gh token** is read through the session's D-Bus. Where that cannot be
      reached, the operator exports `GH_TOKEN` for runs, or no pass is written (closed, not
      open).
  - What makes forgery gain nothing is E22. The server-side job and the approver re-check every
    row that rests on a server fact, and only they let a run's PR merge. A forged local pass
    buys local writes and pushes to a `plan/*` branch, never a merge.
  - A job re-run that fails after a pass is seen only at the next recorder run (the next
    session, or the next default-branch move); E22 sees it at merge.
- **Linux only, for runs.** The recorder's launch needs GNU `mv -T`, `setsid` and `timeout`
  under `/usr/bin:/bin`. macOS ships none of them there, so a plan run on macOS never gets a
  pass. That fails closed: E21's guards (their own PR) refuse every write in such a run.
  Interactive sessions are
  unaffected, and the README's platform list says so. A macOS path is not designed here.
- Every guarded call in a run costs one `git ls-remote` and a few local reads.
- While the gate fails, a run can use no Bash except `trimtab check-enforcement`.
- The instance schema grows by `enforcement`, `review`, `secret_scan` and `fix_limits`. An
  instance without them shows no project rows.

## Measurements

None. The 3 s `ls-remote` bound and the defaults are unmeasured starting values. The 60-minute
and 24-hour bounds come from the doctrine record.

## Amendment 1: guard-github's rows (E12, E14-E17, E19), second PR of four

The record above is unchanged; this amendment records what the second PR built and the choices
the rows left open. Status of the record: still proposed.

**What ships.** `hooks/guard-github.sh` now sends any command naming `push`, `send-pack`,
`http-push`, a git subcommand the shell builds, `gh pr close|merge|update-branch` or
`gh issue close` to `trimtab/adapters/guard_github.py`, which reads the spellings of a `plan/*`
write and hands them to `trimtab/planrows.py`. Each row is its own decision function
(`check_e12`, `check_e14` to `check_e17`, `check_e19`), so the mutation test removes one row at a
time. `trimtab/planfacts.py` reads GitHub and the checkout; `trimtab/planguard.py` joins the two
for the hook.

**Spellings read.**
- `git push`: options with git's abbreviation rule, refspecs (`src:dst`, `+`, `:dst`, `HEAD`,
  `refs/heads/`, `heads/`), `--delete`, `--mirror`, `--prune`, `--all`, and a bare push resolved
  through `@{push}`. A branch it cannot resolve, a refspec built by the shell or holding a
  pattern, an option it does not know, `-C` through a shell expansion, `--git-dir` and
  `--work-tree` all refuse.
- `--mirror` refuses as E15 and `--prune` as E16, whatever the refs. `--all` is judged ref by ref
  for the local `plan/*` branches.
- REST: a ref create, update (with `force`) and delete, a contents write with a `branch`, a
  merge with a `base`, a branch rename, `update-branch`, and a PATCH to `pulls/N` or `issues/N`
  with `state=closed` (the head is looked up). A GraphQL `createRef`, `createCommitOnBranch` or
  `mergeBranch` naming `plan/` refuses, as does every `closePullRequest`, because it names the PR
  by an ID this guard cannot read.
- `gh pr close`, `gh pr merge --delete-branch`, `gh pr update-branch` and `gh issue close`, by
  number, URL, branch or the current branch.
- Branch names are compared case-folded and looked up as spelled.

**Choices.**
- **E12 counts the run, not each job.** A head fails when a run for the branch concluded
  `failure`, `timed_out` or `cancelled` on its latest attempt. One list read replaces a job read
  per head (ENG-6.2); a failure re-run to success reads as passed, which is AGW-4's "an
  infrastructure failure is re-run once and does not count". An E3 facts run is a run of the
  instance's `review.facts` workflow. With no `review` key E12 cannot be counted and refuses.
- **The conflict count has a gap until the ledger.** A head that conflicted with the default
  branch counts when `mergeable` is `false` for the head the push answers, read at that push. The
  record of past conflicts is the ledger's (the plan-run layer's PR); until it lands, an earlier
  conflict-only round is not counted, and E22 has no server fact for it either. The cap is
  therefore weaker by conflict-only rounds until then.
- **E19 is stateless.** Each guarded write re-reads the scan job's records for the branch's
  latest head, so a failing head keeps the stop standing without a stored stop. Writing a `stop`
  to the ledger is the plan-run layer's. No `secret_scan` key refuses.
- **The instance schema gains `secret_scan` and `review`** (the job, the review's login, the
  re-request label, the five tags and the two bounds, as §4 lists them). `fix_limits` is E18's,
  in the next PR.
- **Hook-path imports are standard library only.** `GhApi`, its errors and `git_bytes` moved to
  `trimtab/capture/ghapi.py`, re-exported from `capture/sources.py`. The hook runs Python with
  `-I -S`, where PyYAML (reached through `capture/sources.py`) is not found; so did the recorder
  under `-I` on a host that installs PyYAML for the user only, which left the recorder without a
  pass. Both now import without it.

**Residuals accepted.**
- A git alias (`git -c alias.x=push x`) or a push through a binary the guard does not name is not
  read; the push still faces E22 at merge.
- The hook's 10 s limit holds the adapter to 6 s for several GitHub reads. A slow read refuses
  the push (closed), and the run retries.
- A bare push in a shallow clone refuses, because the gate's git refuses shallow history.
- `update-branch`, a contents write and a ref update by REST carry no source commit, so on a ready
  PR they refuse (E17) and cannot take the register-commit exception.

**Review round 1 (three passes) changed these, and added these residuals.**
- **Read as well:**
  - A command word the shell builds, followed by a push or another word the shell builds, when the
    command names `push` or `plan/`.
  - An HTTP method the shell builds.
  - A PR or issue number the shell builds in a close, merge or `update-branch` route.
  - A GraphQL `updatePullRequest` with a `state`, every `updatePullRequestBranch`, and string
    escapes in a ref or commit mutation.
  - A merge into a `plan/*` base, by `gh pr merge` or `PUT pulls/N/merge` (the PR's base is looked
    up, so every merge now needs that read; an unreadable base refuses).
- **Routes are anchored to `repos/<owner>/<name>/`** and contents is matched before refs, so a
  contents path that looks like a ref route is still contents. A ref write to another repository
  than the facts are read for is refused, after the rows that read nothing (E14, E15, E16).
- **Git configuration that steers a push.** `-c` keys under `remote.`, `push.`, `url.`, `alias.`,
  `include`, `branch.` and `core.sshCommand`, `--config-env`, and the variables `GIT_CONFIG_*`,
  `GIT_DIR` and kin on the command refuse. The repository's effective configuration is read for
  every push: a mirror remote refuses (E15), a bare push with `remote.<r>.push` refuses, and
  `push.default=matching` refuses when local `plan/*` branches exist.
- **Where a push goes.** For a push that writes `plan/*`, the destination is the named remote's
  `pushurl`, else its `url`, or the literal URL; it must be the repository the facts are read for.
  `url.<base>.insteadOf` refuses. Facts, diffs and local branches come from the directory the push
  runs in (`-C`).
- **`--all` carries `-f`, `--force-with-lease` and `--delete` into each local `plan/*` branch.** A
  first word the shell builds, before a `plan/*` refspec, may be an option and refuses.
- **The prefilter** also passes a brace expansion that can spell `git` or `push`, and the
  `git-push` binary.
- **E12's cap.** The code holds the owner's three rounds (§5a). AGW-4's text says two; changing
  the rule is the owner's, in a Trimtab PR of its own.

Residuals added:
- A command built from variables defined outside the command (`$G $S origin x` where `G` and `S`
  came from the environment) is not seen by the prefilter and is not read.
- Configuration set by an earlier command (`git config remote.origin.push …`) is read when the push
  runs, not when it is set; a push is then refused if the effective setting steers it.
- A sourceless write (`update-branch`, a contents write, a ref update with no sha) on a draft whose
  head is failing or conflicted refuses, as it does on a ready PR, because the register-commit shape
  cannot be shown for it.

**Review round 2 (three passes) changed these, and added these residuals.**
- **Read as well:**
  - A REST route that ends in `graphql` is REST; only a bare `graphql` path is GraphQL.
  - A directory change (`cd`, `pushd`, `popd`, `env -C`, `--chdir`) or a variable that steers git
    (`GIT_*`, `HOME`, `XDG_CONFIG_HOME`) anywhere in the command text, including nested strings and
    earlier segments. A push after such a change is read only if it names no plan branch.
  - A command that assembles `git` and its subcommand from variables inside the command.
  - A write to a ref, contents, merge, rename, PR-update or PR-close route whose path carries a
    query string.
  - `gh pr close`, `merge` and `update-branch` with no selector take the PR from the checked-out
    branch's upstream (`branch.<b>.merge`), as `gh` does.
  - A remote word the shell builds (it can split into options or refspecs of its own), a refspec with
    no `:dst` while `remote.<r>.push` maps it, `-c alias.*`, GraphQL `mergePullRequest` and
    `enablePullRequestAutoMerge`.
- **Configuration is read as a push sees it:** global and system configuration are read for the
  steering keys, though never for objects. The gate's own reads still ignore them.
- **A 404 is absence only where the repository answers.** A branch or PR that returns 404 while the
  repository itself is unreadable is a refusal. Every other 404 is a `FactsError`. A PR is read once
  for its head and base.
- **A push after a `cd` that names no plan branch is no longer refused** (round 1 over-refused it).

Residuals added:
- **Alias residual stays.** A stored alias (`alias.p=push` in a config file) used as `git p …` never
  reaches the prefilter; only `-c alias.*` on the command is read. E22 is the bound.
- **Commands that run a string**, such as `git rebase -x`, `git submodule foreach`,
  `git bisect run` and `git filter-branch --exec`, and a renamed copy of the git binary, are not read.
- **`--all` reads facts once per local `plan/*` branch.** Each is a handful of `gh` calls against
  the adapter's 6 s limit. No timing has been measured; a slow read refuses.
- **Not done in this PR** (medium and low findings left for the owner's decision): refusal text still
  quotes words from the command in a few places, `cancelled` runs count as E12 rounds, activity
  paging may need cursors, a binary change to the progress record can pass as register-only, E19 reads
  only the latest head, selector URLs are matched case-sensitively, and `merge-upstream` of a
  `plan/*` branch is not read.

**Triage after round 2 (4e0e8d3), and review round 3's HIGH findings.** Earlier rounds above are
unchanged; this records what changed since and supersedes their "Not done in this PR" list.

Changed in 4e0e8d3:
- REST branch fields are normalised (`refs/heads/`, `heads/`, padding) before the `plan/` test.
- A binary change to the progress record is neither register-only nor progress-only.
- A configuration read needs none of the object checks, so a shallow, partial or alternates clone
  pushes like any other (round 3 removed the check; 4e0e8d3 had kept it).
- Git booleans are read as git reads them, integers included.
- `gh` selectors: `GH_REPO` or `GH_HOST` in the command, a repository option in the attached forms,
  a number selected after a directory change, and a URL the guard cannot read all refuse.
- A scan workflow that never runs on a branch that has runs of others reads "unreadable", so a typo
  cannot switch E19 off. E19 still reads the latest head, as the row says.
- Refusal text names the kind of problem, not words from the command or `gh`'s stderr.
- GraphQL `updatePullRequest` refuses for a `state` argument or variable, not the word in a body.
- Branch activity is one page of 100 events, and a full page refuses: the endpoint pages by a cursor
  in a Link header (`after=`), which `gh api` does not return, and ignores `page=`.

Changed for round 3's HIGH findings:
- **Prefilter:** a backslash before a newline inside a word, a brace sequence (`{a..b}`), and a
  command that assigns variables and expands them all reach the adapter.
- **Dynamic command word:** only the command word is judged, so `git add src/*.py` and
  `git diff "$A" "$B"` pass again (round 2 refused them). A command word built from variables in a
  command that assigns variables refuses.
- **State changed earlier in the same command.** A name change (`switch`, `checkout`, `branch`), a
  content change (`commit`, `merge`, `reset`, `rebase`) and a configuration change (`config`,
  `remote`) are told apart. A push that names a plan branch after a name or content change, a bare or
  `HEAD` push after a name change, and a bare or destination-less push after a configuration change all
  refuse. A plan run therefore commits and pushes in separate commands. An ordinary
  `git commit … && git push origin feature/x` passes.
- **`push.default=upstream`** maps a refspec with no `:dst` onto the branch's upstream; it refuses
  when any branch's upstream is a `plan/*` branch.
- **`git subtree`, `git-subtree` and a `{}` refspec** (`find -exec`) are not read and refuse. GraphQL
  `createLinkedBranch` is judged like `createRef`.
- **gh placeholders** (`{owner}`, `{repo}`, `{branch}`) on a ref, contents, merge or PR route refuse.
- **`gh pr update-branch` and `merge`** carry the repository of `-R` or the URL to the write, so it is
  judged against that repository's facts or refused; a branch selected in another repository refuses.
  `gh repo set-default` (a `remote.*.gh-resolved` setting) refuses, because gh then acts on a
  repository that may not be origin's.
- **`git -C ~/x`** refuses: the guard does not expand a tilde.

Left on purpose, still bounded by E22: the cost of the prefilter's new alternatives is unmeasured
beyond the guard suite's long-command cases; `cancelled` runs count as E12 rounds; selector forms
`http://…` refuse rather than parse; the unmeasured 6 s budget; a push from a repository reached by
`cd` is judged without that repository's configuration; a gh alias, a legacy `.git/remotes` push
line, and a command assembled wholly from variables that the command does not itself assign.

**claude-review on the ready PR (comment on PR 166).**
- **Prefilter, brace groups.** `g{i,}t pu{s,}h origin HEAD:plan/x` names neither `git` nor `push` whole and
  none of the earlier brace patterns matched it. Any brace group with a comma, or a `..` sequence, now
  reaches the adapter, which reads a brace group as a word the shell builds. The braces of the payload's
  own JSON have other braces or no comma between them, so they do not match.
- **E19 allows a push while the scan is `pending`.** This is the row's own text ("pending allows writes but
  refuses ready"), so a push made before the scan finishes can introduce a secret that the scan then
  fails; the next guarded write is refused, and ready is refused. The server-side E22 job and the
  operator's own scanner merge gate bound it. It is a residual, not a gap in the row.
- **Times are parsed, not compared as text.** Branch-activity times and the PR's opening are RFC 3339
  with their offset; a time that cannot be parsed, or has no offset, refuses.

**claude-review on 9e10bd5.** A push built only from command substitutions (`$(printf gi)t pu$(echo s)h
origin HEAD`) named no `git`, `push` or `gh` and held no brace group, so the prefilter exited 0. Any
command holding a substitution (`$(` or a backquote) now reaches the adapter, which refuses a command word
assembled from a substitution and other characters (`$(printf gi)t`, `g$(echo i)t`). A substitution followed
by `/`, `.` or `-` (`$(dirname "$0")/x.sh`) is a path and passes, as does a substitution in an argument. The
cost is that a command with a substitution starts python3 (about 50 ms), and a command word that is a
substitution plus letters is refused. Still not read: a push whose every word is a bare substitution
(`$(echo git) $(echo push) origin x`) and a substitution run through a shell string, which the first
"state and strings" residual already names; E22 bounds both.

## Amendment 2: the ledger and the pure review rows, 2a of the plan-run layer

Amendment 1 is unchanged. The plan-run layer (this record's third PR) lands in three parts, 2a, 2b and
2c, at the owner's choice of 2026-11-13; each cites this record. This amendment is appended as each part
lands, and records what that part built and chose.

**2a ships** the pieces with no caller yet, so each is tested on its own and nothing reads them until 2b:
- **The ledger store** (`trimtab/planledger.py`, `guardstate.append`): the §1 path, six event types
  (`push`, `round`, `draft`, `rerequest`, `stop`, `conflict`), a version and an injected clock on every
  line. A file is opened without following a link, must be private and regular, is locked for the append
  and is bounded at `guardstate.MAX_BYTES`. A malformed line, an unknown version or type is an error, never
  skipped. `start` refuses when the part's branch is already on the remote and leaves an existing ledger as
  it is. A repeated pass on a head, `stop` reason, `draft` or `conflict` is written once (REL-1).
- **Cursor paging** (`GhApi.call_with_headers`, `GhApi.cursor_pages`): `gh api -i` and the `after=` cursor
  of the Link header's `rel="next"`. `page=` is never sent. The page limit reached with a next link still
  standing is an error, as is a next link with no cursor. E13 reads the activity events through it in 2b.
- **`fix_limits`** in `instance.json` (E18): `markers` and `thresholds`, inline lists. Absent means no E18
  rows are shown. Present with no `markers`, it takes `instance.DEFAULT_FIX_MARKERS`; `thresholds` are
  patterns that must compile and have no default.
- **The pure rows** (`trimtab/planreview.py`): `check_e5`, `check_e6`, `check_e7`, `check_e8`, `check_e9`,
  `check_e10`, `check_e13`, `check_e18`, `check_e23` and `check_round_start`, one decision function each;
  `parse_facts` for the E3 lines; `thread_key`; `next_part` for §6. A fact that could not be read is the
  caller's `FactsError`.
- **The E3 parser** reads only lines that begin with a facts marker, after an Actions timestamp. A marker
  inside a longer line, such as a model's output echoed into the log, is not read.

**Choices.**
- **`fix_limits.markers` is inline**, not "a file of literal strings" (E18's text). Reading a file as an
  object at `trimtab_sha` needs a second read for no gain: the list is the project's, merged by its admin.
  Rejected: a path to a file in the instance repository. It can move to a file later without loosening.
- **E9 also refuses a fixed reply whose thread is not yet closed** by a later E3 line from someone other than
  the agent. The row says a thread "counts as closed only when" so; the check reads that as ready needing
  it. Tighter than a looser reading, and E22 sees the same facts.
- **E13's ledger-to-events agreement is exact:** the ordered `(before, after)` pairs must equal the ledger's
  `(old, new)` pairs. A push the ledger did not see (a merge made on GitHub) breaks it, which is a stop.
- **E18 judges added and removed line text**, so `planrows.Change` gains `removed_lines`. A removed
  threshold line the plan's item section does not name refuses even where nothing replaces it.
- **The rows are in `planreview.py`, not `planrows.py`**, so the write rows keep their size and `planrows`
  stays the one module with the push reader. It imports `Change`, `FactsError` and `Refusal` from it.

**Not in 2a (so the manifest has no entries for these rows yet).** A row is "shown" only with a hook that
calls it, so E5-E11, E13, E18, E21 and E23 get their manifest entries in 2b, with the subcommands
(`plan-ready-check`, `plan-rerequest-check`, `plan-push-check`, `plan-resume-check`), the facts readers and
the guard wiring. 2c holds E22 and its lock field. The mutation check for 2a's rows was run by hand: with
each decision function replaced by one that allows, at least one of its tests fails.

**Review round 1 (three passes) changed these in 2a.**
- **The E3 parser splits the log on `\n` only** (`str.splitlines()` also splits on U+2028, `\x0b`, `\x0c`,
  `\x85` and a bare `\r`, which let a repository filename start a forged `resolved` line) and accepts a
  `path` of `[A-Za-z0-9._/@+-]` only. A path that breaks either way fails the whole read.
- **E18 pairs threshold lines by text with the numbers masked**, so an unrelated added line cannot stand in
  for a removed one; a removed line with no replacement refuses; a replacement the plan names exactly may be
  lower. Markers match without regard to case or spacing, the defaults are wider (`xfail`, `pytest.skip(`,
  `if: false`, `--no-verify`, `# pyright: ignore`), and `fix_limits.markers: []` is refused rather than
  switching the check off. Negative numbers are read as negative.
- **E7 takes the latest verdict per head**, as E6 does. **E10** refuses when a ledger push is not on the
  branch rather than leaving it uncounted. **E23** takes the heads, not a count. **E9** refuses a thread with
  no anchor commit.
- **The ledger** checks every directory level on read and append, requires each line's type fields, and
  `guardstate.append` takes the lock before it reads the size. **Link headers** are read whole (repeated
  headers joined, `rel` anywhere in an entry); a header that says `next` in a form this reader cannot place is
  an error, as is a page limit below 1 or a caller-set `page`, `after` or `per_page`.

**Review round 2 (three passes) changed these in 2a.**
- **E18's number reading:** a hyphen is a minus only after a non-word character (`ubuntu-22.04` is a name and
  a number); a decimal (one dot) compares as a number and a dotted version (two or more dots) part by part;
  removals are matched strictest first, to the lowest replacement that still holds, named replacements last,
  so the diff's order does not matter. A binary change to a test file, or to a path a threshold pattern
  matches, refuses, because git shows no lines for it. `conftest.py` and `tests.py` are test files.
- **E9** passes when any one fixed reply cites a valid commit, so a corrected reply can follow a bad one.
- **The E3 parser** refuses a resolved thread with no resolver, an open one with a resolver, and a thread id
  twice in one run.
- **The ledger** refuses a line whose `head`, `old` or `new` is not a full SHA or whose `pass` is not one of
  the three, a bool as a PR number, and a push to the zero SHA; `start` creates the file exclusively.
  `guardstate.append` waits for the lock at most about two seconds and raises `GuardStateError` for every
  `OSError`, so a hook never meets an untyped error or a lock held for good.
- **Link headers:** `rel` is case-insensitive, and `next` is looked for outside the `<url>` parts, so a
  repository named `nextjs-x` does not turn its last page into an error.

**Residuals recorded here (not fixed in PR 166 or 2a); E22 bounds the shell-spelling ones.**
- E18 judges "lowers a number", so a threshold where a lower number is stricter (`max-complexity`), and a
  threshold line that is only added, are not caught; `fix_limits.thresholds` should name higher-is-stricter
  limits. A binary change to a file that is neither a test nor path-matched is not judged. `elif: false`
  matches the `if: false` marker (a false refusal, named lines fix it). E18 with no `fix_limits` key is "not
  shown", which 2b's wiring must keep as a refusal. In 2b, `Ledger.push`'s `commits` for an `old` of zeros
  must be bounded by the merge-base.
- A `fix_limits.thresholds` pattern is the admin's and is only compiled; a catastrophic pattern would stall
  the hook, which fails closed at the 6 s deadline. `Thread.commit` is not in the E3 line, so 2b fills it
  from the review comment before E9 can pass. The `once` de-duplication reads outside the lock, so two
  hooks at once can write one line twice; readers treat that as one.
- The facts job is a separate job with no model step (§4), which is what keeps model output out of the
  log's line starts; the parser's own checks above are a second layer, not a nonce binding.
- A push spelled with a glob (`git pu?h` with a file named `push` in the directory), a push whose every
  word is a bare substitution, a stored git alias, commands that run a string (`git rebase -x`,
  `git submodule foreach`, `git bisect run`, `git filter-branch --exec`) and a legacy `.git/remotes` push
  line are not read.
- PR 166's third review round, medium and low: a bare push on a new branch under `push.default=current`;
  `gh issue close <URL>` refused; GraphQL close and merge refused for every PR; a refusal text that names the
  `-C` directory; two weak tests; the unused `before` parameter in `check_git`; unused imports in
  `capture/sources.py`.
- A `cancelled` run counts as an E12 round, and the 6 s hook budget is unmeasured.
- The ledger, E10, E11 and E23 rest on a file the session's account can write; the ADR 0028 residual stands.

## Amendment 3: the wiring, 2b of the plan-run layer

Amendments 1 and 2 are unchanged. 2b wires 2a's pure rows to live hooks: a row counts as shown only
where a hook calls it (§2), so this is the part that earns the manifest entries. 2c still holds E22
and its lock field, so the gate cannot pass yet.

**2b ships.**

- **The facts the review rows read** (`planfacts.GitHubFacts`): the branch-activity events, oldest
  first, each with its actor, read through the Link cursor (`GhApi.cursor_pages`), which replaces
  Amendment 1's one-page read; the part's updates now come from those events; a PR's review comments
  and each comment's anchor commit from one read; each E3 facts run's log through
  `planreview.parse_facts`, with every `Thread.commit` filled from the comment the thread names; the
  merge-base and its tree; the anchored line's text for E8's key; the branch's commits; each ledger
  entry's commits, bounded by the merge-base where it created the branch; the last commit answering a
  CI review or a failing check; `on_default`; the progress-record names and every PR's head ref for
  §6; and `Change.removed_lines`, which E18 judges.
- **The checks** (`planchecks`): `ready` (E5, E7, E8, E9, E19-pending), `rerequest` (E6, E10), `push`
  (E18 and E12 with the ledger's conflicts), `resume` (E13), `draft` and `round_start` (E23). Each
  returns one `Verdict`: allowed, refused with the row's own words, or unreadable, and names what the
  caller must record (the head an update answered while it conflicted, the reason a part stops).
- **The subcommands** `trimtab plan-ready-check`, `plan-rerequest-check`, `plan-push-check` and
  `plan-resume-check`: 0 allows, 1 refuses, 2 is a failed read. They report only.
- **The acts** (`planacts`): what a hook calls. It builds the part's context from the branch, asks a
  check, and writes what §1 gives the hooks — the update, `conflict`, `rerequest`, `round` and `stop` —
  and holds §1a's watch-only set.
- **guard-github** reads the ready mark (`gh pr ready`, a REST `draft` edit, and the GraphQL
  mutation), the re-request label in any spelling (`gh pr edit`/`gh issue edit`, the REST label
  routes), a reply's outcome tag, returning the PR to draft, and E23 at `gh pr create`; and it
  records every allowed `plan/*` ref write in the ledger.
- **guard-paths** gains `hook_event_name` and `cwd` fields, a Skill branch for E11's recorder and
  E23's sixth-round refusal, and the E21 branch: in a run session, unless the gate's pass holds for
  the current key, it refuses every Edit, Write, MultiEdit and NotebookEdit and every Bash command
  except the installed `bin/trimtab check-enforcement` as the whole command (named by a path that
  resolves to it, as round 1 changed), and it refuses any write on a `plan/*`
  branch whose resume check has not passed for its head.
- **E21's key** (`gate.pinned_key`, `gate.pass_holds`, `enforcement.guardgate`): the default-branch
  head by `git ls-remote … HEAD` under 3 s with only the pinned configuration, the lock and the
  instance's base as git objects, and the install digest from local reads. A guard that finds no pass
  starts one recorder, under a start lock, and refuses. (Amendment 5 narrows when it starts one.)
- **The manifest** maps E5–E11, E13, E18, E20, E21 and E23, each to its hook, its decision function
  and the refusal tests that fail when that function is replaced by one that allows. Only E22 is
  still unmapped, so `trimtab check-enforcement` still fails, and no run starts.

**Choices.**

- **E20 gets its entry here**, not with E22's PR. It had none, and `entry_problem` refuses any base
  row the manifest does not map, so the gate could never pass without it. Rejected: leaving it to 2c
  with E22 — the entry is three lines, and forgetting it would read as a missing row rather than as
  unfinished work. Its decision is `gate.decide`, whose refusal tests are the gate's own.
- **E23 is read at `gh pr create` in guard-github**, and only its sixth-round half sits in
  guard-paths. Rejected: both halves in guard-paths, which would have to read `gh pr create` out of a
  Bash command that guard-github already parses.
- **A ref write with no source commit refuses**, in a run as well as on a ready PR: `update-branch`,
  a contents write and a ref update with no sha carry no commit, so no ledger entry could cover them
  and E13 would then read the branch as holding work no run made. A broad write (`--all`, `--mirror`,
  `--prune`) that touches a `plan/*` branch refuses for the same reason. Rejected: recording such a
  write anyway, which would vouch for a head the ledger never saw. This tightens Amendment 1, where
  those writes passed on a draft PR with a passing scan.
- **A round is pre-draft when the branch has no open PR**, a server fact, rather than when the
  ledger holds no `draft` entry. Rejected: the ledger's own entry — at the PreToolUse of
  `gh pr create` the PR has no number yet, so nothing could write it there; `Ledger.draft` therefore
  stays unused until something reads a PR number at a point where one exists.
- **E13 is read on every guarded write, and no verdict is kept.** An earlier draft of this record gave
  the ledger a seventh event, `resume`, holding E13's verdict for one head, so the check ran once per
  head; round 3 removed it (see "Review round 3"). Rejected: that entry, and a cache file of its own,
  because each is one more line the session's account can write and would then stand in for the whole
  check.
- **An act's lookup is read strictly only in a run.** Outside a plan run, a fact a lookup cannot read
  (a PR's head branch, the branch a PR is opened from) is no plan row's business and the command
  passes; inside a run it refuses. Rejected: refusing every unreadable lookup, which would block an
  ordinary interactive `gh pr ready` whenever gh cannot answer, for a row that governs runs — and
  E22 re-checks every server-side row at merge either way.
- **E18's exception is read from the plan's item section** at the merge-base: the item's numbered
  entry and the lines indented under it, or its heading and the lines under it; every non-empty line
  counts, and so does the content of each inline code span, which is how a plan names a line inside a
  sentence. Rejected: code spans alone, which would refuse a line the plan names in prose.
- **E21 runs its adapter even for the report command.** `trimtab check-enforcement` is recognised in
  Python, not in bash. Rejected: a bash-side match, which would duplicate the rule in a second
  language where the two could drift apart.
- **The guard-github half of E21 refuses every command the prefilter sent it**, not only the ones it
  would otherwise judge as writes. guard-paths already refuses the whole shell in a run without a
  pass, so this is the half that holds where only guard-github is registered, and it needs no
  read-versus-write reading of its own. Forward link: Amendment 5 excepts the report command.
  Forward link: ADR 0083 keeps this and narrows which sessions are runs for it, so a shallow, detached
  checkout is no run.

**Measurements (ENG-6.1).** Taken before review round 1 and **not** repeated since: rounds 1 and 2 added a
Skill gate, a rebuilt key, an `ls-remote` credential helper and a bare-repository probe, so the run-session
rows below are a floor, and the figure is still to be re-taken. 20 calls of `hooks/guard-paths.sh` per case
on the workstation, against `main`'s hook as the baseline:

| Case | Before | After |
|---|---|---|
| Read, interactive | 17.8 ms | 17.1 ms |
| Bash, interactive | 17.6 ms | 19.5 ms |
| Write, interactive | 17.7 ms | 20.6 ms |
| Bash, run session, gate failing | 13.1 ms | 275.4 ms |
| Bash, run session, the report command | 10.9 ms | 286.1 ms |

So the E21 branch costs about 3 ms in an interactive session (one classifier call) and about 265 ms
on a guarded call in a run, before any network read: a python start under `-I -S`, the local reads of
the key, and the digest. The `ls-remote` is bounded at 3 s and the adapter at 8 s, inside the hook's
10 s. The first write on each head also pays E13's reads. Amendment 1's 6 s budget for guard-github
is still unmeasured.

**Residuals (2b's own; the shell-spelling class of Amendment 1 and 2a's residuals stand).**

- **E9's hunk is read by line number.** The E3 facts carry a path and a line, so a fixed commit
  counts when one of its hunks for that path covers the thread's line. A finding whose line moved
  between the reviewed commit and the fix is judged at the old number, and a fix that only moves the
  line passes. The row says "changes lines in the thread's hunk"; the facts hold nothing finer.
- **The activity read is bounded at 20 pages of 100 events.** Past that it is a failed read, so a
  long-lived branch stops rather than being judged on part of its history.
- **A label, a reply, a ready mark or a draft conversion spelt in GraphQL is refused in a run**
  rather than read: each names the PR or the thread by an ID this guard cannot read. Outside a run
  they are no plan row's business and pass.
- **§6 reads every PR in the repository**, bounded at 2000; past that a new part refuses.
- **`Ledger.draft` has no writer** (above), and `plan-resume-check`'s `--head` is the caller's, where
  the guard uses the branch's remote head.
- **The E11 recorder's registration is still the operator's control PR**, so E11 and E23 read as not
  live until it lands, and `trimtab check-enforcement` says so.
- **Every guarded call in a run costs the key's reads and E13's**, since no verdict is kept; the cost is
  unmeasured since round 1 and is the figure still to be re-taken (ENG-6.1).
- **A session that runs a review pass outside the Skill tool records nothing**, as E11 intends, so a
  round run any other way does not count — and a session that cannot reach gh cannot record one
  either, which is a stop rather than an uncounted round.

**Review round 1 (three passes) changed these.** The passes found 5 CRITICAL, 24 HIGH, 11 MEDIUM and 9
LOW between them, de-duplicated; everything in 2b's own scope is fixed here, and what is left is named
under the residuals below.

- **Nothing rests on a ref the session can write.** `origin/<default>` and `origin/<branch>` are checked
  against the heads the server reports before any merge-base, tree, diff, plan-text or ancestry read
  (`planfacts.default_sha`, `branch_sha`). A local ref the server does not agree with is a failed read,
  so a `git update-ref` cannot move the merge-base — which would have moved E8's keys and
  `outside_diff`, emptied E13's commit list and let the plan text name any marker.
- **A part's first push is judged, and possible.** The merge-base of a branch that is not yet on the
  remote is taken from the commit being sent, so E18's limits can be read at all (the plan was read at
  `origin/<branch>`, which does not exist then: every part's first push refused), and E18 now judges
  that push, where it had returned an allow before any row (E12 still counts nothing: there is no head
  it answers).
- **§5a's exception is implemented.** For a merge of the default branch, E18 judges the merge commit's
  diff from its default-branch parent, so a threshold `main` itself lowered is not the run's change.
  E7's register-commit shape is still read on the plain diff from the remote head.
- **E8's deferral can be accepted.** The facts of a review whose `tree` is the merge-base's are read by
  commit (`facts_runs_for`), because such a review runs on the default branch and never on the part's
  branch; before this `base_keys` was always empty, so no deferral could ever pass.
- **E7's alternative carries its naming clause.** Every register file the head adds must be named in an
  E3-listed thread's deferral reply, not merely have the register-commit shape; without it a run could
  commit any content as a register entry and have ready accept a head no review saw.
- **Every thread any run listed is answered.** The ready mark reads the latest line per thread id across
  runs, so a thread an earlier run opened and the latest run leaves out still needs its reply.
- **E21's key no longer needs objects the checkout may not hold.** The lock and the pinned base come
  from the pass itself; the head (by `ls-remote`) and the install digest are rebuilt and the whole key is
  compared. Both are files of the default branch, so they change only when its head does, and that head
  is read. Reading them as objects made the gate unopenable after a merge mid-run, since the run may use
  no command that could fetch.
- **The one command E21 leaves open is the installed `bin/trimtab`**, named by a path that resolves to
  it. A basename match accepted any file a run had called `trimtab`, which is arbitrary code in the one
  place the row allows none.
- **guard-github reads a run as guard-paths does**: the flag, or a checked-out `plan/*` branch
  (ADR 0041's signals). A session on a plan branch without the flag was a run to one guard and not the
  other, so its acts went ungated.
- **A review pass is gated and weighed.** The E21 branch covers the Skill tool too, ahead of the
  recorder, so a run whose gate has not passed mints no round; and a pass whose own result says it
  errored records none.
- **Spellings now read:** a PR opened by `POST …/pulls` or the GraphQL `createPullRequest` (E23), the
  `…/comments/{id}/replies` route and an edit of a review comment (§1a), a review posted on the PR, a
  REST label replacement or clear (both are removals §1a does not allow), `gh issue` in the fail-closed
  lists, an alias that stops at a plan act, a quoted git-configuration assignment that steers a push,
  and a dry run — which writes nothing the ledger could record, so it is unreadable rather than judged.
- **One flake is no longer a permanent stop.** The latest attempt of each job decides, for the
  secret-scan job and the facts job, and a facts run whose latest attempt did not pass (a superseded or
  cancelled run) holds no facts rather than failing the read.
- **The recorder's "at most one"** is the recorder's own lock, probed rather than a lock the guard took
  and released, and the guard says on stderr whether it started one.
- **`ls-remote` carries the clean fetch's pinned credential helper**, so a private project answers it.
- **Smaller fixes.** A write is recorded once per `(branch, old, new, run)`, so a command that also runs
  quoted text cannot record it twice and break E13's pair equality; `parts_of` raises rather than
  reading "no parts" when a level above the plan is not private; an item or part that is a bool is
  refused; a version's parts compare as integers (`float()` overflows past 308 digits); two outcome tags
  that share a word refuse rather than letting one reply read as another; `_head` turns a failed read
  into the row's refusal; the branch a PR is opened from is read as `gh` reads it (the branch's merge
  ref); and two unused option tables are gone.
- **Tests.** Each test takes a part of its own, so none reads another's rounds (a random method order
  now passes over four seeds); E13's refusal is driven through the real act rather than a recording
  stand-in; the hook tests build their environment instead of copying the developer's; and the key,
  `ls_remote`, both adapters' entry points, the fail-closed arms and every new spelling have cases.

**Residuals added.**

- **§1's residual list is unchanged by E13.** The Consequences above say a forged ledger buys at most E10,
  E11 and E23. An earlier draft added E13 to that list through a `resume` entry; round 3 removed the entry
  and reads E13 on every write instead, at the cost recorded under "Review round 3".
- **A round whose result the harness does not report still counts.** Only a `tool_response` that says
  error stops a round being recorded; a payload with no result records as before, so a pass that failed
  silently counts. The harness promises no shape here.
- **The activity reader does not read `activity_type`.** Every row it feeds fails closed on a shape it
  does not know, but E13's meaning would change silently if GitHub added a type.
- **A refusal can still quote git's stderr** in one place (`_refusal`), so a message may echo an argument
  of the command; no token, header or environment value reaches a refusal, a log or a ledger line.
- **E12's and E17's register-shape exception is unchanged.** Only E7's gained the naming clause, because
  E12 and E17 ask whether a push is register-shaped, not whether it answers a thread.
- **`gh pr create --label` and `POST …/issues` with labels** attach a label without reaching E6 or E10,
  since a label given at creation is not a label write this guard reads.

Two of round 1's fixes were settled by the guard suite's own pinned cases, and are choices in their own
right:

- **`HOOK_ALLOW_HARNESS=1` lifts E21's guard-paths half**, as it lifts the allowlist and plan-scope
  layers (ADR 0041). The first reading here refused in a run whatever the operator exported, on the
  ground that a run is always narrower; the suite's case "the operator export lifts a run too" pins the
  opposite, and an override is the operator's decision, never the agent's (CFG-2). E22's server-side
  re-check still binds the run's PR at merge. Rejected: ignoring the export, which would also leave the
  harness undevelopable inside a run.
- **The acts 2b added refuse an unreadable route only in a run.** A `{owner}`/`{repo}` placeholder or a
  query string on a label, reply, review or PR-create route is a refusal in a plan run, where those rows
  govern, and no plan row's business outside one — the same rule as every other act's lookup. The routes
  Amendment 1 shipped (a ref, contents, a merge, a rename, a PR close) keep their unconditional
  refusals. Rejected: refusing them in every session, which would have turned the suite's pinned
  interactive reply from an allow into a block for a row that governs runs.

**Review round 2 (the security pass reported; the other two passes were cut off) changed these.**

- **`PlanSupport.in_run` reads the classifier's three signals.** The run flag, a checked-out `plan/*`
  branch, and a record that the session was autonomous earlier (the record `sm_recorded` reads, with the same
  rule that a link on its path counts as recorded). A git that fails inside a repository counts as a run,
  never as interactive, since `tools.Git` refuses a shallow clone, alternates or a partial clone and a session
  could otherwise make itself interactive to guard-github alone and mark its own PR ready by GraphQL. A
  detached HEAD in a readable repository is no run by itself. guard-github hands the payload's `session_id`
  to the support it builds.
- **`ls-remote` runs inside a bare repository made for the read.** Git discovers a repository upward from its
  directory and reads that repository's configuration, so a read in a plain temp directory took an
  `insteadOf` planted in any repository above it, and with it the one server-verified element of E21's key.
  Rejected: `GIT_CEILING_DIRECTORIES` alone, which stops the search but not a parent that is itself the
  temp directory.
- **A dry run is judged and not recorded**, where round 1 had refused it. That refusal reached every dry-run
  push of any branch, which the guard allowed before 2b and which writes nothing. Every row still reads it.
- **The plan is read at the merge-base of the branch's server-verified tip**, not of a bare `origin/<branch>`
  name a session can move; and E7's register-file naming matches a whole path, not a piece of one.

**Residuals named by round 2; round 3 fixed the first two, see below.**

- **The ledger entry for a push is written at PreToolUse, before the push runs.** (Fixed in round 3.)
- **The `resume` entry is a line the session's account can write.** (Removed in round 3.)
- **Every guarded write in a run costs a GitHub read for the branch head and a `gh auth token` spawn**, on top
  of the key's `ls-remote`, against the adapter's 8 s deadline. Neither is cached beyond the pass.
- **Round 2's `/trimtab-review` and `/code-review` passes did not complete** (a usage limit cut them off); round 3
  ran all three on the next head.

**Review round 3 (all three passes, on 412edbb) changed these.**

- **The production wiring is tested.** `LazyFacts`, the facts the guard actually builds, delegated 13 of the
  readers `planacts` and `planchecks` call and raised AttributeError on the rest, so the real guard refused
  a second push and every ready mark while every test, which injects a fake, passed. It now delegates any
  reader the real facts have, and a test builds the wrapper and calls every public reader of `GitHubFacts`.
- **The branch is read as the classifier reads it.** `symbolic-ref --short` prints `heads/plan/x` when a tag
  has the branch's name; `head_branch` strips the prefix, so `git tag plan/x; git switch plan/x` no longer
  makes a session interactive to guard-github alone. `in_run` is also remembered per directory, not once.
- **A branch that is not on the remote needs no ledger yet.** `resume_ok` asked for the ledger before it
  looked for a remote head, and nothing starts a part's ledger before its first push or review pass, so a run
  could not edit a file on a fresh branch.
- **No E13 verdict is kept.** The `resume` ledger event is removed; E13 is read on every guarded write. The
  security pass would not accept it as "the same class as a forged push line", since it replaces the whole
  check (the chain of events by the agent, the ledger pairs, the scope of the diff) with one line the
  session's account can write. Rejected: keeping it with the owner's acceptance, which leaves E13 resting on
  a file the rule's own text says must be a record no agent can write. Cost: a GitHub read and a few git reads
  on every write, unmeasured, bounded by the adapter's 8 s deadline, and failing closed.
- **A recorded push that never landed no longer strands the part.** The ledger entry is written before the push
  runs, so a denied prompt, a rejected push or the network leaves one the server never saw. E13 and E10 now
  drop an entry whose new head is on neither the branch nor the default branch before they compare; every
  entry that did land still has to match a server event exactly (E13) and still counts as a push after the
  round (E10). This does not loosen what a push could do: a dropped entry contributes no coverage to a
  branch commit, and a landed one is judged as before. It changes 2a's "refuses rather than leaving it
  uncounted" for an entry that is not on the branch, which was the part that stranded a run.
- **Re-request labels are read on every route that sets them.** A `labels` field on a PATCH of an issue or PR
  (a replacement, so a removal §1a does not allow), `--label` when a PR is created (it emits `labeled`, which
  starts a CI review, with no open PR for E6 and E10 to judge, so it refuses), and the GraphQL mutations that
  clear labels, edit or submit review comments, or carry `labelIds`. Before this each started a CI review or
  changed a judged reply without reaching a row.
- **A push is recorded against the checkout it was judged in.** With `-C`, the rows read that checkout, and the
  ledger entry and E18's diff read the hook's own directory; `pushed` now takes the facts and directory the
  push was judged with.
- **Smaller:** the `ls-remote` probe directory is made exclusively, so one planted before the read fails
  closed (a same-uid process can still write into it after, which ADR 0028 already accepts); the recorder
  child inherits the start lock and holds it for its life, so a second refused call finds it taken;
  `reports_only` allows only the subcommand's own options and their values (not `--server`: Amendment 5); E21's guard-paths half resolves
  the package root with `readlink -f`, as the other branches do; guard-github falls back to the process's
  directory rather than `/` when the payload has none; `session_id` wiring, `BRANCH_TIP` in the CLI, bundled
  dry-run shapes and the record's edge cases have tests.

**Residuals named by round 3.**

- **A dry run is not judged by E18 and E12's ledger conflicts.** The recording act is where they run, and a
  dry run skips it; every row that reads the push (E14-E17, E19) still judges it. Nothing is written, so
  nothing opens; the earlier wording said "every row".
- **A partial clone, a shallow clone or one with alternates counts as a run for guard-github.** `tools.Git`
  refuses them, which `in_run` reads as a git failure and fails closed; the shell classifier reads without
  those checks and says interactive. So an interactive session in such a clone has every GitHub command
  refused once the gate runs. Strict, never looser.
  *Status (2026-11-26): the sentence above is superseded in part by ADR 0083, for the branch read only.*
  *A shallow or detached checkout is no run unless its branch is `plan/*`, so an interactive session there*
  *is no longer refused. A git that fails otherwise inside a repository is still a run, and a partial clone*
  *or one with alternates is read the same way as a shallow one.*
- **The measurements are still the round-1 figures**, and the `ls-remote` probe's `git init` runs outside
  its 3 s bound. Re-taking them (ENG-6.1) needs a run with a real default-branch head.
- **The E9 hunk is read by line number, the activity read is bounded at 20 pages, and a round whose result
  the harness does not report still counts** (round 2's residuals, unchanged and re-judged by the security pass as
  accepted).

**After the PR was ready (CI's `lint-test` and `claude-review`) changed these.**

- **A detached HEAD is no plan branch; only a git that fails to answer refuses.** Round 3's E21 and review-recorder
  arms refused any call where git named no branch inside a repository. CI checks a pull request out detached, so
  `lint-test` refused everything a test did, and in a run it would stop even the command that switches back
  (guard-paths already refuses a run's file writes off a `plan/*` branch, ADR 0041). `PlanSupport.branch_unreadable`
  tells a detached HEAD, no repository and a failed git apart. Reproduced in a clean detached clone.
- **E13 judges a file tool's own checkout, not only the session's.** An Edit or Write of a file in another
  worktree or sibling clone that sits on a `plan/*` branch was judged by the session's `cwd`, so it went unjudged
  while the session stood elsewhere. The directory is the file's nearest existing parent when the file is outside
  the session's directory. A report command is also refused when the payload gives no usable directory, instead of
  being resolved against the hook process's own.
- **Residual: a Bash command's own `git -C other` or `cd` is still judged by the session's `cwd`.** guard-paths does
  not confine Bash writes (ADR 0041), and resolving a directory from shell text is the open-ended spelling class
  this record bounds with E22, so E13 does not follow it. The sentence in the PR body that "no write lands on a branch
  whose resume check has not passed" holds for the file tools and for Bash run in the checkout it names.
- **Tests no longer depend on `.pyc` files.** The install digest covers every file under `hooks/` and `trimtab/`,
  and a fresh checkout has none, so a pass armed before Python wrote them never held. The arming helpers pin the
  digest; its own binding is tested in `test_enforcement_gate`.

## Amendment 4: E22, the server-side job and the lock's derived field, 2c of the plan-run layer

Amendments 1 to 3 are unchanged. 2c ships E22 and the lock field §2 deferred to it, so every row E5 to E23 now has
a manifest entry and `trimtab check-enforcement` can show all of them. What is still the operator's is named under
"Not in this PR".

**2c ships.**

- **The lock's derived field** (`enforcement` in `.claude/trimtab.json`, `config.check_enforcement`), written by
  `trimtab bump` as it writes `base_sha`, and nowhere else. It holds, as the instance and the doctrine record give
  them at `trimtab_sha`: `base_repo`; `rows`, each of E1 to E23 with its owner and the SHA-256 of its text as merged;
  `jobs`, this project's job for each row it names; and `instance`, the instance keys the plan-run rows read
  (`accounts`, `secret_scan`, `review`, `fix_limits`). The lock reader refuses a field of any other shape, a field
  with no `base_sha`, and an instance key the instance's own reader refuses. `bump` needs `--repository owner/name`
  wherever the instance names a record, since the jobs are per project; its confirmation token covers the field, so
  a dry run cannot be applied to a different one; `apply` refuses a lock whose field moved since the dry run and reads
  the rewrite back.
- **`check-enforcement --server`** (`gate._gather_server`) reads its rows from that field, with no instance checkout.
  The lock is the default-branch head's, as the server reports it (the same check as outside `--server`); the code
  checkout must be the commit the lock's `base_sha` names, or nothing is vouched for. The manifest is read at that
  commit, the base's `lint-test` is read from `base_repo`, and the project's jobs from the field. Liveness and the
  checkout comparison are skipped, as §2 says. Outside `--server` the field, where the lock has one, must equal what
  the instance and record derive, so a lock edited by hand fails the local check too.
- **`plan-ready-check --server`** (`planchecks.server`) runs the ready mark's own rows (E5, E7, E8, E9, E19), then
  reads E12, E14, E15 and E16 from the branch-activity events and E18 on the diff from the merge-base to the head. The
  instance's keys come from the lock (`gate.server_instance`). Each activity event now carries its `activity_type`.
  The decision is `planchecks.check_server_rows`, which is E22's manifest function.
  - E14: every event is the agent account's, which is how the server shows a plan run made the push.
  - E15: no event is a force push, and the events chain unbroken from the merge-base (or the branch's creation) to the head.
  - E16: no event deletes the branch, and the PR is open.
  - E12: no more than three heads, each answered by a later push while failing or reviewed, as `check_e12` counts them.
- **`templates/workflows/plan-gate.yml`**: job `plan-gate`, on `pull_request` (opened, synchronize, reopened,
  ready_for_review), read-only permissions, every action pinned by SHA. It checks the project out at the PR's base
  commit, reads `base_sha` and `base_repo` from that lock, checks the base out at `base_sha` in its own directory, and
  runs both commands from it. The PR's head is fetched as objects and never checked out. The template sits under
  `templates/`, so it is not a live workflow here; the project adopts it as its own control change.

**Choices.**

- **The lock carries the instance's plan keys.** The server job has no instance, and E5 to E9, E18 and E19 need the
  agent, the review's login and tags, the fix limits and the scan job. Rejected: fetching the instance in CI, which
  the project's token cannot read (ADR 0015). Rejected: asking the project to repeat the keys in its own workflow,
  which is a second copy to drift and a file an agent's PR could edit. Cost: the lock grows, and a change to those keys
  in the instance needs a bump to reach the server.
- **A draft's run judges the gate and not the ready check.** Every attempt on a head must pass, so a failing
  ready check on a draft would void the pass of the same head once the PR is marked ready. `ready_for_review` is a
  trigger so the ready run exists. Rejected: skipping the whole job on a draft, which leaves a skipped run on the head.
- **The base is the lock's, not the default branch's.** The code that judges is the commit `base_sha` names, in a
  checkout of `base_repo`, so a project is judged by the base it was reviewed against. Rejected: running the PR's
  own tree, which could change what judges it, as plan-scope also refuses.
- **E12, E14, E15, E16 and E18 are one decision function.** `check_server_rows` calls each row's own function, so
  the manifest names one and the mutation test replaces it. Rejected: one entry per row, since the server reads them
  together and a second E22 entry cannot exist.
- **E6, E10, E11, E13 and E23 are not re-checked.** They rest on the ledger, which a CI runner does not have (§1).
  E13's server half, who made each push and that the chain is unbroken, is E14 and E15 above.

**Residuals.**

- **Conflict-only CI-fix rounds are not counted on the server**, since the conflict fact is recorded by the push check
  into a ledger the job does not have; E12's server count is weaker by those rounds, as Amendment 1 already said.
- **E14 on the server is the actor, not the environment.** An agent account pushing with `TRIMTAB_PLAN_RUN` unset
  is indistinguishable from one with it set. The ledger half of E13 covers that where a session exists.
- **E18 on the whole diff judges main's own changes after a merge only through the merge-base**, so a branch that
  has not merged the default branch while it moved is judged against the old base. That diff is the run's own.
- **The base repository must be readable by the workflow's token.** A private base needs the project to change the
  checkout's `token`, which is a control change.
- **The server job and `check-enforcement` read the activity endpoint once per run**, bounded at 20 pages like every
  reader here; a branch past that stops rather than being judged on a part of its history.
- **The job's cost is unmeasured** (ENG-6.1): it makes one gate read, one ready-check read and the E5 to E9 reads, in
  CI where no session waits on it.

**Not in this PR (the operator's).** Adopting `plan-gate.yml` in a project, and the approver reading the job (SEC-7,
ControlTower); registering E11's recorder in `settings.base.json`; Amendment 3's residuals; the hook-cost re-measure;
`HOOK_ALLOW_HARNESS` for E21's guard-paths half. Until the project adopts the workflow and its lock carries the field,
`--server` fails closed.

**Review round 1 (three passes) changed these.** No CRITICAL; one HIGH from each of two passes.

- **Only a PR aimed at the default branch is judged.** The job took `base_sha` and `base_repo` from the lock at the PR's
  base commit, so a PR aimed at a branch of the agent's own carried a lock of its choosing, ran code of its choosing,
  passed, and was then retargeted to the default branch, which starts no run (ADR 0047). The lock step now refuses any
  other base branch, and `base_repo` may not open a segment with a dot.
- **E15 on the server is an allowlist.** An event is a `push`, or the first is a `branch_creation`; any other kind
  refuses, and a row with no `activity_type` is a failed read. A rewrite still chains, so the kind was E15's only signal
  and a denylist let an unknown kind through.
- **`bump` refuses a repository the instance names no jobs for**, as `check-enforcement` does, so a typo cannot write a
  lock whose project rows all fail in CI only. An unhashable row owner is a bad lock, not a crash.
- **The template's header states the approver's contract**: a draft run passes without the ready check, so the approver
  also needs one attempt on the head with `draft=false`, or whose `plan-ready-check` step passed.
- **`commands/trimtab-bump.md`** passes `--repository`.

**Residuals named by round 1.**

- **The derived field is shape-checked on the server and re-derived only where an instance exists.** A hand-edited
  lock that weakens E14 or E18 is caught by the local `check-enforcement`, not by the server job. The lock is
  admin-merged and refused to agents; the admin should merge lock edits only from `/trimtab-bump`.
- **A failed `plan-gate` run counts toward E12's rounds**, since E12 counts every failed run on the branch. Transient
  failures (the default branch moving mid-run, activity lag) can spend rounds. Excluding the job's own runs is E12's
  to decide, not this PR's.
- **The first checkout keeps the token** so the later fetch can use it; it is read-only.
- **E12's count is written twice** (`check_e12` and `planchecks.server`); a change to one must change both.

**Review round 2 (three passes) changed these.** No CRITICAL; one HIGH.

- **E22's project half is the running job, in `--server`.** E22 is a BOTH row, so `decide` wants a project job with a
  passing `push` run on the default branch. `plan-gate` runs on `pull_request` only, so it has none, and the gate would
  have failed on every run. In `--server` the row's project half is not read from job records (`gate.SERVER_JOB_ROW`);
  its base half (the manifest entry, the base's CI) still is. Outside `--server` the row still needs a named project job
  with a push run, which the project may satisfy with any push-triggered job that stands for adopting the workflow.
  Rejected: excluding E22 from the command's exit decision, which would let a failed base half through; and loosening
  the push-run rule for every project row, which the doctrine does not allow.
- **The `base_repo` rule is the instance reader's**: only the segments `.` and `..` are refused, so `acme/.github` is a
  valid base, and `base_sha` is matched whole (`fullmatch`), so a trailing newline is not a SHA.
- **The template's header adds that the approver requires the PR's base to be the default branch at merge**, since a
  retarget starts no run.

**Residuals named by round 2.**

- **A `ready_for_review` attempt can fail if the review or the scan job has not finished at the moment of ready.** The
  agent marks ready only after E7 and E19 hold (E7, E19 and the ready check itself), so this is a sequencing fault of a
  careless caller, not a bypass, but the approver's rule for telling a transient attempt from a real one is the
  operator's.
- **`bump --repository` is not compared with the project's origin.** A repository the instance also lists writes that
  project's jobs into this lock; the server then fails closed, and the admin merges the bump.
- **The code checkout's repository is compared by SHA only**, not by `base_repo`.
- **`server()` takes the PR's draft state and base from the workflow**, not from the code.
- **A deleted-and-recreated branch is an unreadable fact (exit 2), not E16's refusal (exit 1)**, since the reader
  raises on a deletion first; the job fails either way.

**Review round 3 (three passes) changed these.** No CRITICAL or HIGH; three MEDIUM, fixed.

- **The bump PR shows what the derived field changes** (`bump.field_changes`): each row whose text or owner changed,
  each job added, removed or changed, each changed instance key with its old and new value (cut at 200 characters),
  and a changed `base_repo`. The admin merges a lock edit only from that PR, so it is their only review surface; the
  dry run prints the same lines.
- **`FULL_SHA` is anchored with `\A…\Z`**, so it refuses a prefix, a suffix and a trailing newline with `match` as
  with `fullmatch`, for any caller.
- **`bump.apply` says a lock that no longer parses is not the one the dry run read**, apart from a field that moved,
  and the staleness test now exercises the field comparison with a parseable lock (it passed before for the wrong
  reason).

**Residuals named by round 3.**

- **A plan branch created at another branch's tip hides earlier rounds from server-side E12.** The chain accepts a
  creation at any commit, as a part's first push is one; E18 on the whole diff bounds what it can carry.
- **`--server` shows E22's project half whichever job runs it.** Adoption of `plan-gate` is evidenced only by the
  approver reading that job by name and path.
- **`bump` asks for a hand removal of the field** where the new instance names no record, which the command doc
  otherwise forbids; the case is rare and the removal passes the local check.
- **`COMMIT_SHA` still accepts a trailing newline.** It reaches git only as an argument, so it fails closed.
- **`_plan_ready_server` exits 1, not 2, on an exception outside the four it names**; the job fails either way.

## Amendment 5: a guard-started recorder runs, and the report command passes the path scan (2026-12-22)

Status: proposed; accepted when the PR that adds it merges. No row changes. It narrows three earlier statements: §2, §3
and Amendment 3 say that a guard finding no pass starts the recorder, which now holds only where a recorder could help;
the note that the guard-github half refuses every command the prefilter sends it now has one exception, the report
command; and that command, which Amendment 3 lets a run give with any of its options, may no longer carry `--server`.
The rest of Amendments 1 to 4 stands.

**Context.** Two faults in E21's wiring (§3, Amendment 3) stopped a consuming project's plan run on 2026-12-21. The
run started in the main checkout and moved into a new worktree. The worktree has no `settings.local.json`, which git
ignores, so its install digest differs from the one the session's pass was written for.

- **No guard-started recorder ever ran.** `guardgate.start_recorder` gave the recorder module the project and not the
  `record` subcommand. The module's `main` exits 0 on arguments it does not take, and its output went to `/dev/null`,
  so the guard said "a recorder was started" on every call while the old pass and a status of `passed` stayed. The
  test beside it checked only that the module was named in the command. The other differences from the session-mode
  hook's start (`-S`, the working directory, no epoch) are not causes: given `record`, the real child runs with all three.
- **The one permitted command was refused.** `plan_gate` allowed `bin/trimtab check-enforcement`, then guard-paths'
  strict scan (ADR 0097) refused its path, because the installed `bin/` is live control plane. The hook test ran with
  a config directory that linked no `bin`, so the scan had nothing to match. guard-github refused it as well: its
  prefilter sends on most calls that carry a `description`, as Claude Code's do, and the adapter then refused them all.

**Decision.**

- `start_recorder` passes `record`. No epoch is passed: the recorder takes the one current when it starts, as
  its code already said.
- **A dead recorder leaves a reason.** The guard writes a file for the project, named as the cache's is with
  `.started.status` ("died before it could say why"), beside the cache and points the child's stderr at it. The
  recorder says its outcome there, and the next refusal that starts a recorder, or fails to, prints the last line,
  with the project's status line, control characters replaced by spaces and cut at 1000 characters. The recorder also
  replaces the status line once it knows its project and before it reads anything else, so a killed one no longer
  leaves `passed`. These files are read for the message only, never for the decision, and one that cannot be written
  costs the reason, not the recorder: the old one is removed, so it is not relayed as the new recorder's. The
  recorder is stopped at 300 s, as the session-mode hook's is, because it holds both locks for its whole life. The
  `.status` suffix means both of the session start's clears already remove them.
- **The checkout is judged, not the directory.** Now that a guard's recorder writes passes, the call's directory
  matters: from a subdirectory the project's settings read as absent, so a pass could be sealed without them
  (`disableAllHooks` included) and evicted the checkout's own. The guard and the recorder, whoever started it, both
  resolve the checkout's top directory first. git and the nearest `.git` must agree on it, or nothing is allowed but
  the report command. That command resolves it the same way, so it judges the settings the guards do, and exits 2
  where it cannot. `--server` runs in CI on a directory it is given, and is unchanged. Each guarded call pays one
  more `git rev-parse` for this, bounded at 2 s.
- **A read that failed for now keeps the pass.** When the `ls-remote` of the default-branch head fails, or reading or
  checking the pass, the epoch or the install runs into a timeout, a killed git or a passing operating-system error, the
  call is refused and no recorder is started: a recorder removes the pass first, and says nothing the failed read did
  not. The pass and epoch are read again after the head, and a failure there is no mismatch either. Neither
  is a file or directory of the install that vanishes while it is read. A cached file that is no pass, or a link planted
  there, is a recorder's to replace.
- **No epoch starts no recorder.** Only a session that is already a run when it starts writes one, so a recorder could
  write no pass. An epoch that cannot be read is said to be that, by the guard and by the recorder, and starts none
  either. That is judged before the head is read: an epoch lost during that read costs one recorder that writes nothing,
  and the next call says there is none.
- **Every refusal `guardgate.holds` gives ends in one verdict.** The last `trimtab:` line opens with one of three, then
  the cause. `Retry once`: a recorder was started, the head could not be read although gh has a token, or the cause,
  anywhere in its chain, is a timeout, a killed process or a passing operating-system error. `Wait and retry`: a recorder is still running, often for another checkout, so waiting it out
  must not use up the retry this checkout's own recorder needs. `Do not retry`: an answer, which waiting does not
  change: no checkout, roots that disagree, an origin that is not a github.com repository, an unreadable instance, no
  epoch, a path the system refuses (permission, a link, missing), a recorder switched off or missing, or, where a pass
  is cached and the head could not be read, gh without a token. git's own words are kept, and so is what was wrong with
  gh's token. A refusal from outside `holds` has no verdict. An adapter that failed on the call, one that died under
  guard-paths, and E13's resume check out of time, which is named as E13's, say to make the call once more and then
  stop. One that died under guard-github, and a call with no directory or whose command is not text, block without that
  instruction.
- **The deadline cannot be taken for a read's own failure.** The adapters' alarm raised a `TimeoutError`, which the
  reads it interrupts catch: a slow gh became "no token", the check went on with no alarm left, and the hook's `timeout`
  killed it before it said anything. It now raises `guardgate.OutOfTime`, which is not an `Exception`; `holds` turns it,
  and any fault nobody expected, into a refusal with a verdict.
- **The next step ends in stopping, and passes time without `sleep`.** E21 refuses `sleep`, so telling a run to wait a
  minute told it to do what it could not. Both guards now give the report command, by its installed path with
  `--repository`, as the way to wait: it first waits, for at most 60 s, while a recorder is at work. `Retry once`
  allows one more call and `Wait and retry` five, so the waits outlast a recorder's 300 s; then the run stops and
  reports, even where the report shows every row or is itself refused. Where both guards refuse one call, `Do not
  retry` wins, then `Wait and retry`. The project's name is printed above the verdict once it is known, because a run
  may read no remote to find it. A merge can leave the
  checkout's origin ref behind, and the report then asks for a `git fetch`. E21 refuses that too, so it is a reason to
  stop and not a step.
- **Each guard names the narrowest override of its own half, and what else it lifts.** guard-paths names
  `HOOK_ALLOW_HARNESS`, not `HOOK_ALLOW_PATHS`, which also lifts its deny lists; it still lifts the write allowlist, the
  refusal to edit harness files, the plan's write scope, E13's resume check and the Bash-write detector. guard-github has only `HOOK_ALLOW_GITHUB`, which lifts all of it.
- **guard-github lets the report command past E21.** It asks the same `reports_only`, and then judges the command as
  it judges any other. This loosens that guard for exactly the command guard-paths already allowed. As there, a call
  that names no absolute directory has no exception.
- **Three of ADR 0018's objections to an exemption are met, and the fourth accepted.** It rejected one for the installed CLI
  because the CLI has many subcommands, some of which write, because metacharacters would need refusing, and because every spelling of the path
  would need matching. This one covers one subcommand that writes nothing, in a run only, accepts only literal words,
  and compares the resolved file, not its spelling. The fourth, that a guard change carries a review cost, is paid here:
  E21 leaves a blocked run no other command. Everything else still calls `trimtab` by name.
- **The report runs no program from the session's PATH.** `bin/trimtab` started through `/usr/bin/env bash` and took
  `python3` and its helpers from PATH. A run that could write while a pass held could leave a `bash` in a directory
  PATH names first (`~/.local/bin` often is), and the one command allowed with no pass would run it. The launcher now
  names `/bin/bash -p`, `/usr/bin/dirname` and `/usr/bin/readlink`, and for the report sets PATH to the system's
  directories before anything else runs. `-p` ignores `BASH_ENV` and exported functions.
- **A run may not give the report `--server`.** That form is CI's, where `python3` must be the one PyYAML was installed
  into, so it keeps the caller's PATH. `reports_only` therefore refuses it, and any word bash would not pass on exactly
  as typed: `--repo {.,--server}` was one value to `shlex` and two words to bash. A path holding a space or another
  such character cannot be given.
- **`TRIMTAB_ENFORCEMENT_RECORDER=0` stops a guard's start too**, as it does the session-mode hook's.
- **The report command is named by exit code.** `plan_gate` exits 3 for exactly the command `reports_only` accepts.
  guard-paths then leaves out the first word, which the adapter resolved to the installed file, and scans the rest as
  before. `reports_only` also refuses a carriage return, which splits words for `shlex` and not for bash, and a first
  word that is not a plain path as typed (a bare name, `~`, a glob, a brace, a quote, an assignment): a link planted
  at that literal name would resolve to the installed file while bash ran another.

**Options rejected.**

- *Exit 0 from the hook for the report command.* Its arguments would go unscanned.
- *Match the command again in bash.* Amendment 3 rejected a second copy of the rule, which could drift.
- *Take `bin/trimtab` out of the control-plane roots.* Every command naming it would pass, writes included.
- *Make the recorder treat a bare project as `record`.* It hides the next wrong call as this one was hidden.
- *Take git's top directory alone.* The project's own `core.worktree` can point it at a directory without the settings.
- *Take the nearest `.git` alone.* git passes over an empty one, so a subdirectory holding one would look like a root
  while `origin` came from the repository above.
- *Start no recorder on any failed check of the pass.* A pass for a base no longer installed fails that check for good,
  so only a new session would recover. Only a failure that may pass by itself is waited out.
- *Judge a failure by its message.* REL-5 prefers a type to matching text, and the causes are already chained.
- *Let guard-github's prefilter drop the report command.* That is a second copy of the rule, in bash.
- *Allow `git fetch origin` while the gate fails.* It writes to the checkout and runs what its configuration names.
- *Print the reason after the verdict's line.* The verdict would no longer be the last line, which is what the text
  tells a run to read.
- *Name `/usr/bin/python3` for every command.* CI installs PyYAML into the Python its setup step puts on PATH, so
  `plan-scope`, `plan-gate` and `--server` would fail there.
- *Have the guard refuse a call whose PATH looks planted.* The hook sees its own PATH, not the one the shell will use.
- *Allow `sleep` while the gate fails.* It is a second permitted command, and the report can do the waiting.
- *Let the report's own reads be the wait.* After a merge the checkout's origin ref is behind, so the report stopped
  after two reads, and a run used up its waits while its recorder was still working.
- *Count a running recorder's wait as the retry.* A run that moved into a worktree spent its one retry on the main
  checkout's recorder and stopped before its own could write a pass.
- *Shorten gh's token read inside a guard.* It moves the race and leaves the swallowed deadline.
- *Key the cache by checkout as well as repository.* See the first residual: a change to the cache's contract, which the
  fault did not need. (Amendment 6 makes this change.)

**Residuals.**

- **One cache slot per repository.** Checkouts of one repository whose project settings differ evict each other's pass.
  Each eviction costs a refusal and a recorder run, and it fails closed, but two checkouts used in turn may keep
  doing it. Worktrees with the same settings share a digest and do not. (Removed by Amendment 6.)
- **That the hook runner does not kill the child is not tested against Claude Code itself.** The child has its own
  session (`start_new_session`), as the session-mode hook's has through `setsid`.
- **A recorder stopped at its limit leaves the general reason.** Its own last words are lost if it must be killed; the
  status line it replaced at the start says it did not finish.
- **Every other `trimtab` command still takes `python3` from PATH.** E21 refuses them all while no pass holds. While one
  does, a run can already run any program it can write, so a planted `python3` gives it nothing new.
- **The report trusts the system's directories and the installed base**, as the guards themselves do. It also trusts
  the shell that starts it: Claude Code's Bash tool loads the user's own shell files first, and a function defined
  there under the command's path would run instead. A session that can write those files while a pass holds can
  already forge the gate (Consequences).
- **A slow start can lose a guard's own words.** The hook's `timeout` counts from the hook's start and the adapter's
  alarm from its own, so after about a second of earlier work the `timeout` fires first. The call is still refused, and
  guard-paths says to make it once more and then stop, but it blames the gate even where E13's check was the slow one.
  Moving either limit changes the time every guarded call may take, and how often this happens is not measured.
- **The report may outlast the Bash tool's default two minutes** when its reads are slow after a full wait. A run treats
  that as a failed read. How long either takes is not measured.
- **Where there is no report command to give, waiting is five calls in a row.** That needs an installed base whose path
  is missing or not plain.
- **With `HOOK_ALLOW_HARNESS=1` the adapter does not run**, so the strict scan still refuses the report command there.
- **A session started below the checkout's root reads settings nobody judges.** Claude Code takes the launch
  directory's `.claude/settings.json`, hooks included, as project settings (ADR 0061). E21 judges the checkout's root.
  Before this amendment it judged the call's directory, which saw such a file and missed the root's. Judging both
  needs the launch directory, which a guard is not given.
- **A nested repository counts as its own checkout.** A call from inside one is judged by its own origin and settings,
  as it was before.
- **A session that becomes a run midway may have no epoch.** It is refused until the operator starts a new one.
- **A recorder that cannot name its project removes every project's pass**, as it did before (§3). Naming it now takes
  one more git read, bounded at 30 s there rather than the guard's 2 s, so that a busy disk does not cause it.
- **Some lasting faults get one retry.** An operating-system error outside the list of lasting ones may be permanent, and
  a server that refuses a valid token looks like one that is down. Each costs one refused call more.
- **The reason file has no size limit.** Only its last line is relayed, cut at 1000 characters, and each start replaces
  the file. One past 1 MiB is not relayed at all.
- **A refusal relays error text**: git's and gh's messages and paths, which the session could read for itself. gh's
  token is never in them.
- **No test has a spawned recorder write a pass.** The test that writes one hands the guard's own arguments to the
  recorder in the test process, with GitHub faked; the test that spawns the real child stops at the origin check,
  before any network read. A spawned pass needs GitHub, so only a live run shows the two together.

**Tests.** `test_enforcement_recorder.GuardStarted` (a pass that holds for a worktree without the local settings and
from a subdirectory, an unread head), `test_enforcement_gate.FindsTheCheckoutsRoot`,
`test_plan_gate.TheRecorderProcess` (the real child, a raise, a kill, a planted link, the reasons relayed, and the
one verdict each cause gives), `test_plan_gate.TheRefusalsNextStep` (the command given is one the gate allows, and every
path ends in stopping), `test_enforcement_gate.TheCommand` (the report judges the checkout's root),
`test_plan_gate.TheReportOnAnInstalledBase` (both whole hooks, with chaining and arguments still refused, and programs
planted first on PATH that must not run), `test_plan_gate.TheReportsWait` (the wait and its limit) and
`test_plan_gate.TheAdaptersEntryPoints` (the deadline).

## Amendment 6: a pass is a checkout's (2026-12-22)

Status: proposed; accepted when the PR that adds it merges. No row changes. It narrows §2's cache: a pass is named by
its repository and its checkout, not its repository alone, and it records that checkout (cache schema 5). It removes
Amendment 5's first residual, "One cache slot per repository", and reverses that amendment's rejection of keying the
cache by checkout. The rest of Amendments 1 to 5 stands.

**Context.** The install digest reads the checkout's own `.claude/settings*.json` (§2), and Amendment 5 judges the
checkout's root. A plan run starts in the main checkout and moves into a worktree, whose git-ignored
`settings.local.json` is missing, so the two need different passes. With one file per repository, the worktree's
recorder cleared the main checkout's pass before it read anything, and the main checkout's recorder cleared the
worktree's. Each move cost a refusal and a recorder run, and a run that kept moving kept paying. Code review of
PR #256, a parallel fix of Amendment 5's two faults, found the eviction, and that fix keyed the cache this way.

**Decision.**

- `gate.cache_name(repository, checkout)` is the SHA-256 of the repository, case-folded, a NUL, and the checkout as
  `checkout_root` returned it: its real top directory, taken as given and not resolved again, so a link swapped in
  after the gather cannot give the pass another checkout's name. The guard and the recorder both take the checkout
  from `checkout_root`. The pass body carries `"checkout"`, and a pass is accepted only when its body equals the one
  this checkout's key would write, so a file copied under another checkout's name is no pass.
- The recorder clears, writes and reports only its own checkout's pass. Another checkout's pass of the same
  repository is left, as another repository's already was. A recorder that cannot name its repository still clears
  every pass (§2, Amendment 5).
- `gate.clear_pass` takes the repository and the checkout together, or neither (every pass). Either one alone
  raises, so no caller can clear by repository alone, or clear everything by mistake.
- The reason file of a guard-started recorder and the status line are named the same way, so a refusal in one
  checkout relays that checkout's last recorder, not another's.
- With no pass for the call's checkout, the guard now says "no pass is cached for this checkout".

**Options considered.**

- *A pass per checkout* (chosen).
- *Keep one pass per repository, and let a recorder skip its clear when the cached pass already holds for its own
  key.* The recorder would have to read before it clears, and one killed between the two could leave a pass it never
  judged. It also leaves the eviction itself, since the two checkouts' keys differ.
- *Name the pass by the install digest instead of the checkout.* The recorder clears its pass before it reads
  anything (§2, "The order"), and it learns the digest only by reading, so it could not name the file it must clear
  first. A pass for settings since changed would also never be cleared, since no later recorder names it.
- *Give the worktree the main checkout's `settings.local.json`.* The file is the operator's and git ignores it. Copying
  it is a write E21 exists to judge, and other settings can still differ between checkouts.

**Consequences.**

- A run that works in a new worktree pays one recorder run before its first write there, once, and then holds both
  passes.
- Schema 4 passes, named by repository alone, are never read again. They go at the next run session's start, which
  clears every pass and status line; an interactive session's start clears nothing.
- A removed worktree's pass stays until the next run session's start. No call names that checkout, so it is never
  read.

**Residuals.**

- **A recorder that finds a row not shown no longer revokes another checkout's pass.** Some rows are facts about the
  repository rather than the checkout, read only by a recorder and not in the key, such as a CI job's result at the
  default-branch head. Before, any recorder that found one failing removed the repository's one pass. Now it removes
  its own checkout's, and a sibling checkout's pass holds until its key or the epoch moves. It takes a server fact
  that changes at an unchanged head within one session. Accepted by the operator (2026-12-22), rather than have a
  failing recorder read every pass's body to find the repository's others.
- Two checkouts that resolve to one real path share a pass, as one checkout would.

**Tests.**

- `test_enforcement_gate.CachesAPass`: a pass is its checkout's alone; two checkouts hold one each; clearing one
  leaves the other; clearing every pass removes both; a pass moved to another checkout's name is no pass; a checkout
  whose path is not UTF-8 holds its own pass; a repository or a checkout cleared without the other is refused.
- `test_enforcement_recorder.GuardStarted`: a worktree has no pass until its own is written; the worktree's and the
  main checkout's passes both hold; a pass for other settings in the same checkout is still said to be that.
- `test_enforcement_recorder.Records` and `Clears`: a recorder leaves another checkout's pass of the same repository
  alone; one that cannot name its repository, and the session-start clear, remove every checkout's pass.
- `test_plan_gate.TheRecorderProcess`: another checkout's reason and status are not relayed as this one's.
- Measured: making `cache_name` and the body ignore the checkout fails eight tests, the pass-is-its-checkout's,
  moved, not-UTF-8 and clearing-one cases in `CachesAPass`, the leaves-another-checkout's case in `Records`, both
  worktree cases in `GuardStarted`, and the reason-and-status case in `TheRecorderProcess`. Naming the reason and
  status files by repository alone fails the reason-and-status test. Clearing nothing when no repository is given
  fails the four clear-every-pass tests.

## Amendment 7: a new part's pull-request list is read several pages at a time (2026-12-28)

Status: proposed; accepted when the PR that adds it merges. No row changes, and no fact a row rests on. §6 still takes
the highest part from the same three sources, the head refs of every pull request (`state=all`) among them, and a failed
read of any still refuses. guard-github's 6 s deadline is unchanged. Amendments 1 to 3 call that budget unmeasured:
this measures it for a part's first push only. The rest of Amendments 1 to 6 stands.

**Context.** Whatever starts a part's ledger reads every pull request in the repository (§6): the part's first push, or a
review pass recorded before it, whose recorder has a 6 s deadline of its own. So does a push with no ledger to a branch
already on the remote, which is then refused. They were read 100 at a time, one after another. In a consuming project
with 1,418 pull requests guard-github refused that push with `OutOfTime`, four times out of four. The same call also read
the branch's head three times, each a 404 and then a read of the repository to confirm it.

**Decision.**

- `GhApi.pages_at_once` reads the list with up to 8 pages in flight. It asks for pages before it knows they exist, so
  the list is sorted oldest first, where a new pull request joins the end and moves no page. Every page before the first
  short one must be full and every page after it empty; otherwise the list changed while it was read, which refuses. A
  pull request opened meanwhile leaves the pages fitting, and may not be seen, as before. A page that fails or has the
  wrong shape refuses, as does a list past the limit.
- The deadline ends the wait at once. The requests run in daemon threads, so neither the guard nor the interpreter's
  exit waits for one in flight. However the read ends, the gh processes it still has running are killed and no more
  start (`tools.gh_runner`'s `stoppable`). An alarm raises in the main thread only, so without that they would outlive the
  guard, holding the token, with nothing left to time them out. A deadline that lands during the stopping does not cut
  it short.
- The stopping waits at most 0.2 s for a gh that is just starting, so that the refusal is not held up. One slower
  than that is killed once it has started. Only if the guard exits first can it outlive the guard.
- The refusal says why the list could not be read.
- `GitHubFacts` reads a branch's head and a repository's record once each. A failed read is not kept.

**Options rejected.**

- *Raise the deadline.* The hook's own timeout is 10 s (ADR 0110), and the time grows with the repository.
- *Ask only for pull requests with this part's head ref.* It says whether this part exists, not which is the highest, so
  a later part would go unseen. That is a weaker fact than §6 names.
- *List the branches instead.* A merged part's branch may be deleted; its pull request keeps the name (§6).
- *Keep the list between calls.* The session could write the file it is kept in.
- *Read the number of pages from the first answer, then the rest.* It costs one more round trip in series.
- *More pages in flight.* 12 and 16 gave no clear gain over 8 (below).
- *Stop at the first short page, without waiting for the pages past it, or forgive one of them that fails.* Those pages
  show that the list did not change while it was read. The time it would save was not measured.

**Measurements.** The whole decision on a part's first push, 1,418 pull requests.

- Before, `tests/trimtab/bench_first_push.py` (gh faked, with the delay of each call as measured one at a time): refused at
  6 s; 15.4 s with no deadline. Of that, 11.3 s is the 15 pages in series, 3.6 s nine small reads and 0.55 s E21's
  reads and the token.
- After, the same benchmark: 4.4 s. It does not model GitHub answering more slowly when asked for several pages at once,
  and it charges an empty page as much as a full one, which is likely too much.
- After, with real reads of about 2 MB a page, three runs each: 4.0 to 5.1 s with 8 in flight, 4.4 to 4.7 s with 12, 4.0
  to 4.8 s with 16. Those came before the stopping of gh processes was added; with it, 8 in flight took 4.1 to 5.0 s and,
  in its final form, 3.7 to 4.5 s, five runs each. That includes E21's `ls-remote` and not the hook's own start. A script outside the repository timed
  them, by calling the guard's decision on a local checkout: nothing was pushed. The recorder was not timed.

**Consequences.**

- **About 1 s is left at the slowest run.** A loaded machine or a slow GitHub can still pass the deadline. That refuses,
  as before, and the call may be made again.
- Up to eight requests past the end of the list, each answered with an empty page. A small repository pays them too, and
  one of them that fails refuses the part's start, where the serial read had already stopped. The call may be made again.
- **The list still refuses past 2,000 pull requests**, so a repository that reaches that many can start no new part.
  Raising it, or reading less, is a decision of its own.
- A branch created on the server while one call is judged is not seen by that call. Three reads narrowed that gap and did
  not close it; E13 and E22 read the server's events afterwards.

**Tests.** `test_first_push.FirstPush` (the whole decision: allowed, a later part on any page, an unread page, each read
made once) and `test_first_push.EveryPage` (order, limit, the bound, a list that changed, a failed page, the deadline).
`test_first_push.StoppedRequests` (no gh process outlives a failed page, the deadline or both) and `test_first_push.ReadOnce`
(a failed read is not kept).

## Amendment 8: a moved default branch no longer locks a run (2026-12-28)

Status: proposed; accepted when the PR that adds it merges. No row changes, and E21 and E13 refuse what they refused.
This replaces one point of Amendment 5: that the report asks for a
`git fetch` where the checkout is behind, and a run then stops. The rest of Amendments 1 to 7 stands.

**Context.** A merge moves the default branch on the server and leaves the checkout's `origin/<default>` behind. A run
may not run `git fetch` while the gate fails (E21), so nothing it could do brought the ref up to date. That cost it twice.

- **The report showed no row.** `check-enforcement` read the lock through the checkout's own ref, found it behind, and
  exited 2 asking for the refused `git fetch`. The rows that really failed stayed hidden. The recorder did not have
  this fault: it fetches into a repository of its own (§2).
- **A pass did not free the run.** Once a part's branch is on the server, E13 reads the merge-base with the default
  branch, and refuses where the local ref is not the server's head (§5). The recorder's pass left that ref as it was, so
  every write, `git fetch` among them, was refused with a pass in place. E18 reads the same ref for the push that
  creates the branch. `test_leaves_e13_a_default_branch_it_can_judge` shows the read both rest on failing before the
  recorder's pass and answering after it.

**Decision.**

- **The report reads as the recorder does.** `check-enforcement` fetches the default branch into a temporary repository
  and removes it afterwards. It changes nothing in the checkout. It refuses a `--repository` that is not the checkout's
  own, which the checkout's ref used to show, and ends by itself after 110 s, the wait for a recorder included.
  `--server` is unchanged: CI fetches its own checkout.
- **The recorder brings `origin/<default>` to the server's head before it writes a pass**, with its history
  (`tools.Git.track`). It does so only once every row is shown. If it cannot, there is no pass, and the status says why.
  Where the server moved or did not answer in between, it judges the rows again and tries once more, since a run is
  told to stop after one refused retry. It does not start that try after 90 s of judging, or once a later session has
  begun.
- **No git command that writes runs in the checkout**, whose files and configuration a session can change at any moment.
  git fetches into a new repository, with the clean fetch's pinned configuration, reading the checkout's objects so as
  not to download them again. `trimtab/enforcement/placing.py` then copies the packs and sets the ref as git's files
  backend does: the packs' indexes last, and the ref under its `.lock`.
- **What is written stays in the checkout's repository.** Each directory, from the root down, is opened once, from the
  one before it and never through a link, so one swapped for a link meanwhile is not the one written to. A linked
  worktree is accepted only where the repository it names lists this checkout's path as its worktree; any other `.git`
  that is not the checkout's own directory refuses. No reflog is written, so none can be turned to another file.
- **A fetch that is cut off ends with every process it started.**
- **The ref moves only to the head the rows were judged at**, only from the value read before the fetch, and replaces a
  symbolic ref without following it. A shallow or partial clone, grafts, alternates or a ref store other than files
  refuse.
- The guards' next step no longer mentions a `git fetch`, which the report no longer asks for.

**Options rejected.**

- *Allow `git fetch origin` while the gate fails.* Amendment 5 rejected it: it writes to the checkout and runs what its
  configuration names.
- *Run the fetch in the checkout with pinned options.* A `url.<base>.insteadOf` cannot be pinned off by name, and each
  new git setting that names a command would need its own pin.
- *Import with `git index-pack` and `git update-ref` in the checkout, after checking it for links.* This was built and
  reviewed first. `update-ref` appends to a reflog, so a linked reflog took text of the session's choosing outside the
  checkout, and a linked ref directory took the write to another branch. git 2.54 also runs a hook that the configuration
  names, which `core.hooksPath` does not reach. A check made first left a moment in which each could still be planted.
- *Let E13 read the temporary repository.* It would have to outlive the recorder, where the session could write it.
- *Drop E13's comparison with the server's head.* It is what stops a session moving the ref itself (§5).
- *Have the guard fetch.* It has 6 s, and refuses when they pass.

**Measurement.** Bringing a clone of this repository from eight merges behind to the head took 0.6 s and 0.6 MB, over the
network (2026-12-28). The report's own fetch and a whole download were not measured.

**Consequences.**

- The recorder now writes to the checkout: packs, and one remote-tracking ref, which its linked worktrees share. An
  ordinary `git fetch` does the same, but this move has no reflog entry.
- **`placing` depends on how git's files backend stores a ref and a pack.** Another ref store refuses, and the ref and
  its commit are read back through git before a pass is written.
- `placing` does less than git in some cases. It ignores `core.sharedRepository`, so under a tight umask other members
  of a group cannot read what it wrote. A ref's name held by empty directories inside one another refuses, where git
  clears them. A directory the session moves while it is held open takes the write with it, to where the session could
  itself have written; the ref is then not where it is read back, so there is no pass unless it is moved back.
- A checkout made at the very path where another repository still lists a deleted worktree counts as that repository's
  worktree, as git counts it.
- **A linked worktree that is behind and whose `.git` names a path now reached through a link gets no pass**, for example
  after its repository moved and left a link behind. `git worktree repair` does not change that file; making the
  worktree again does.
- **A submodule, a `--separate-git-dir` checkout or a linked `.git` that is behind gets no pass.**
- **Only the default branch is brought up to date.** Where a checkout's copy of the part's own branch is behind, E13
  refuses every write, `git fetch` included, and the operator fetches.
- Objects the session forged in the checkout can make the fetch leave out what they stand for. The rows are not judged
  from them. What E13 reads from such history is as forgeable as before this amendment.
- **A checkout that is behind and is shallow, a partial clone, or has grafts or alternates now gets no pass.** It got one
  before, which E13 or E18 then refused from the part's first push on. The report does not show this: it reads only its own
  copy. The guards' `trimtab:` line gives the reason.
- A default branch that moves again during both tries gives no pass. The next refused call starts another recorder.
- A checkout that was never fetched downloads the whole history, within the clean fetch's 60 s. One too large for that
  never gets there by itself, and the operator fetches once. A kill can leave a `tmp_*` file among the packs, which
  `git gc` removes; a pack without its index, which it does not; or the ref's `.lock`. The operator removes those two.
  A rename that fails part-way can leave such a pack too. A recorder or report that is killed outright can leave its
  fetch running for as long as the server or the disk holds it.
- The report now makes a network fetch each time.
- **A session that moves the ref itself while a pass holds still locks itself out**: E13 refuses, and no recorder starts
  while the pass holds. The next move of the default branch, or a new session, mends it.

**Tests.** `test_stale_default_branch`: the report on a checkout that is behind, and that it changes no ref; E13 after a
pass; the history whole; nothing else moved; a linked worktree, by whole or relative paths; a checkout never fetched, or
whose path is not text; a branch name with a slash; an empty directory or another ref in the ref's way; a planted
configuration that runs nothing; planted symbolic refs; planted links, and a directory swapped for one during the write;
a git directory that is not the checkout's own, or is reached through a link; what a failed copy or a fetch cut off
leaves; a merge between the two fetches; no pass where the server keeps moving, the fetch or the import failed, the ref
moved or was locked meanwhile, the clone is shallow, a row is not shown, a later session has begun or the time is up;
and `git fetch` still refused under E21. `test_enforcement_gate.TheCommand`: a checkout of another project. Taking out
any one of the head comparison, the check of the checkout, the refusal of links, the worktree's back-pointer, the ref's
lock or the comparison with the ref's earlier value fails one of them.

## Amendment 9: the restated rows E8, E11, E20 and E23 (2026-12-29)

Status: proposed; accepted when the PR that adds it merges. Four rows change, as the instance's own decision record on
the review loop (its record 0055, decision 10, "the restating record" below) restates them. It replaces §5's three fixed
passes and limit of five, Amendment 2's `complete_rounds`, and E8's comparison with a review of the merge-base. The text
above stays as written. No other row changes.

**Context.** The restating record lets `review-triage` choose a round's passes and allows ten rounds before the draft.
This base still counted a round as complete on three fixed passes, ignored every other skill, and refused a sixth round.
A run that followed the doctrine could therefore not open its draft, and one that ran the fixed three could open it
without a pass triage had selected.

**Decision.**

1. **E11: a round is what triage selects for that head.** It is complete when every pass triage selects for that exact
   head, at least one, has run and returned on it; a row is met by the skills it names or by one of its substitutes. The
   guard recomputes the selection from the head's diff and takes nothing from the session. Triage alone decides: where
   it fails or selects nothing, no round on that head is complete and the run stops. The review loop outside a plan run
   keeps ADR 0107's fallback.
2. **One copy of the logic.** `planrounds_reader` prints what `reviewround_reader.Facts.required` returns, in a process
   of its own, since a hook's interpreter has no PyYAML (ADR 0105 decision 9). The matching of a skill to a
   row and the list of passes still to run are functions of `reviewround` that the review loop and this guard both call.
3. **The recorder records any selected pass**, by the skill's full name. Any other skill records nothing. A plugin's
   skill of the same name as another's is a different pass, as in the review loop.
4. **E23: ten pre-draft rounds; an eleventh refuses at its first pass.** The draft opens on a head with a complete round,
   or on the single-parent commit after it when that commit only adds that round's register entries and, in the part's
   progress record, its one outcome line and links to those entries (`planrows.round_commit`).
5. **E10 reads the same rounds.** `Ledger.complete_rounds` takes the recomputed selection, so no caller can use the old
   meaning.
6. **E8: a deferral is accepted below HIGH on a line the change does not add.** What a review of the merge-base found is
   no longer read. The line is judged in the commit the finding was raised on, the head reviewed by the first facts run
   that lists the thread, because a later push moves line numbers. The thread's key must match that commit's line, or
   the deferral refuses. The diff is read as text, so an attribute cannot hide an added line. The comparison with the
   merge-base's review had covered both cases.
7. **E20 reads the four rows from the restating record as merged**, and the rest from the doctrine record. The manifest
   holds the restated text's hashes. An instance without the restating record keeps the first text of the four, which no
   longer matches, so they are not shown and no run starts.

**A decision measures from the server's default-branch head; recording a pass, from the local copy.** A pass must not go
unrecorded because the default branch moved during it. A session that moves its local copy can only have more or fewer
skills recorded: what counts is recomputed from the server's head when a draft or a re-request is judged. The eleventh
round's refusal is a decision, so it uses the server's head.

**Options rejected.**

- *Require the three fixed passes when triage fails, as ADR 0107 does.* An earlier commit of this change did. It makes
  every run depend on three skills triage did not choose, and the operator wants triage to be the only thing that does.
- *Accept the rows a failed triage did resolve.* They are known to be incomplete, so a round could pass with a review
  the change needs left out.
- *Take the selection from the triage report.* The session writes it.
- *Store the selection in the ledger when the first pass is recorded.* It would be a second fact to keep true, and one
  made from the local copy of the default branch.
- *Import the triage code into the hook.* It needs PyYAML, and the hook runs without site-packages.
- *Keep the old meaning where a ledger was written before this change.* Old lines are still read, and their passes count
  by the same names; whether a round is complete is judged by the new rule.
- *Name the restating record in the instance file.* That is a schema change for one path. A second restatement would be
  the reason to make it.

**Measurement.** The reader as the guard starts it, on this repository's own merges, five runs each (2026-12-29): one
head 0.45 s, two 0.53 s, eight 0.86 s (medians; the slowest was 0.91 s). It is stopped at 3 s, inside the adapters' 6 s.
A larger repository was not measured.

**Consequences.**

- A reader that fails or takes over 3 s refuses the act. In the recorder it leaves the pass unrecorded, and the pass is
  run again.
- Each completed call on a `plan/*` branch of a skill the triage table names, or of a fixed pass, now costs the reader
  and one GitHub read. A call before a pass costs neither until ten heads have rounds. Any other skill is answered from
  the table alone, so a reader that fails does not refuse it; where the table cannot be read, triage is asked.
- **A failed triage stops the run**, for example on a file it cannot classify. One of this repository's last eight
  merges would have failed it (2026-12-29). The operator mends the triage table or the declaration, and the run goes on.
- Triage's own fixed rows still name `code-review`, `trimtab-review` and `security-review`, with no substitute. A base
  or instance that drops one of those skills has to change those rows first.
- **A row whose only skill cannot run in the session can never be met**, so its round never completes. The run stops, and
  the operator installs the skill or names a substitute in the instance's triage table.
- A ledger holding a pass outside the fixed three is refused by a base from before this change, so moving the base back
  in the middle of a part locks that part.
- A round commit whose outcome runs over one line, or that also edits another part of the record, needs a round of its
  own.
- A lock written before this change holds the first text's derived rows, so `/trimtab-bump` has to rewrite it.

**Tests.** `test_planchecks.DraftCheck` and `RerequestCheck`: the selection, substitutes, failed and empty triage, another
plugin's skill, an unreadable selection, and each shape a round commit may and may not have. `test_planfacts_review`: the
reader run for real, against the review loop's own answer. `test_plan_review_record`, `test_planledger` and
`test_planreview`: recording, old ledgers and the limits. `test_enforcement_record` and `test_enforcement_gate`: the
restated rows as merged, a record that cannot be parsed, and an instance without one. `test_planchecks.ReadyCheck` and
`test_planfacts_review`: deferrals, a line whose key does not match, a line a later push moved, and one an attribute hides.
