# 0115. A resumed plan run takes over the review loop, and its own records are not a fix

## Status

Accepted when the pull request that carries it merges. It loosens review controls. The operator approved all six parts
and the correction of decision 7 in chat on 2026-12-31, and on 2027-01-01 the background check of decision 1 and its
reach over a run that stopped before its first review call, which the proposal did not have. It amends
ADR 0104 decisions 5, 6, 9 and 10 and its fix limits, ADR 0105's Amendment 1 on resumed parts, ADR 0107
decision 2, ADR 0112 decision 3, ADR 0114 decisions 3, 4 and 5 and a residual of ADR 0066, and rewrites none of them.

## Context

A plan run stopped twice in review and could not be finished on its branch. None of the reasons was a fault in its code:

- **Sessions.** `verdict` stops when two sessions ran the loop, and on commits the current session did not make. The
  doctrine has a stopped run resumed on its own branch, which is always a new session.
- **Rounds.** An interrupted round is never complete, so every later verdict stops on it. The ledger is append-only and
  keyed by branch name, and the stop record the doctrine asks for moves the head as well.
- **The run's own records.** The fix limits judge everything after round 1's head, and protect all of `docs/plans/`. The
  plan skill requires each round's outcome in the part's progress record, and a register entry for each filed finding. So
  a plan run that needed a second round was stopped with `fix_limits`.
- **Documentation.** A docstring the change makes out of date, in a file the plan may not write, stopped the run as a
  HIGH off the change's lines. Nobody in the run is allowed to fix it.
- **Merges.** A merge made with `git -C <worktree>` from another checkout was credited to no one: the recorder read only
  the checkout the call ran in.
- **Looking.** Every `trimtab review-round` call was recorded, so a second session that only looked ended the first
  one's loop.

`trimtab plan-resume-check` (E13) already shows that a plan branch holds nothing but the run's own work: every update is
the agent account's, unbroken from the first push, and each push is in the part's ledger, which only hooks write. The
guards run that check in a hook, on every write to a resumed branch.

## Decision

1. **`trimtab review-round resume` takes the loop over.** As with `submit`, guard-github decides and records it before the
   command runs, and the command only reports.
   - It records a `resume` event (session, head, the session it follows, the number of rounds) only when all of these
     hold: the branch is `plan/<plan>/item-NN-partK`; claude was launched with `TRIMTAB_PLAN_RUN=1`; the enforcement gate
     holds (E21); the local head is the pushed one; E13 passes on it; the plan's `plan:blocked` stop, if it has one, was
     cleared by the admin, as `check-inflight` judges it; and an earlier session is there to follow. Any read that fails
     refuses and records nothing.
   - **Whether the stop was cleared is checked in the background.** `check-inflight` reads every event since the plan
     merged: 38 s on a real repository, where a hook has 6. E13 takes 2.5 s there. So the first `resume` starts the check
     and is refused, as E21 starts its recorder (ADR 0063 §3). Its result serves the same session, branch and head for ten
     minutes.
   - A refusal because a fact could not be read says so, and may be tried again. One that found the stop standing is final.
   - **Two things are read again, live, before the takeover is recorded** (1.5 s): the stopped PR's label and events, and
     the repository's newest hundred issue events. If `plan:blocked` was put on or taken off anything since the check
     began, or a hundred events do not reach back that far, the check starts again.
   - **The loop has one owner:** the session of its first call, then of its latest takeover. On a `plan/*` branch a call by
     any other session is refused and not recorded; one recorded all the same is a stop. A session that was replaced
     cannot take the loop back, so two live sessions cannot pass it between them.
   - **Commits.** One counts when a hook recorded it as made by an owner, before another took over from it. The author
     check (ADR 0105 decision 5) covers them all. Every other commit still stops the run.
   - A run that stopped before its first review call never owned the loop. The next one follows it, and any other such run
     before it, by the commits recorded before the next one began. The proposal asked for an owner; this goes further,
     because without it such a run's commits belong to no one and its branch cannot be finished.
   - `verdict`, `status`, `/review-triage` and the recorder ask one function who the owner is (`reviewround.ownership`).
2. **A takeover closes a round its earlier owner left incomplete,** once the head has moved; on the same head the round
   goes on with the passes still missing. A closed round still counts towards the ten. The findings its passes recorded
   are judged in the next round, at their severity, each at the line that still holds its text. One whose text is gone
   has nothing left to judge, and the verdict names it.
   - **A session cannot close a round it worked in.** The ledger names the session that ran each pass. A round in which
     the new owner ran one of the round's passes, before or after the takeover, is its own to finish. Otherwise it could
     read a finding in a pass's output, submit nothing and drop the round.
   - A round that was complete is judged as any other. What it listed to fix, `resume` prints as `to_fix`: the new session
     fixes what still stands before it opens a round, since a finding raised again there reads as stuck.
3. **In a plan run, a HIGH off the change's lines that is only about documentation is filed and listed, not a stop.** Every
   finding any pass raised at that place has the category `documentation`, none is a security finding, and the line holds no
   code at the head. The command decides that (`prose`), and every doubt keeps the stop:
   - a Python line wholly in a comment or docstring, by `tokenize` and `ast`, and not a comment a tool acts on or a
     doctest example;
   - a line of a `.md` file outside its front matter, code blocks and HTML comments. Markdown that steers an agent or a
     tool (instruction files, rules, skills, agents, commands, plans, any dot directory, the project's own rules) never
     counts, nor does any line of a file whose code blocks cannot be followed;
   - no other file type, and no file that does not parse.

   The severity stays HIGH (NRM-2). The verdict lists it under a new `documentation` key, and the run lists it in the PR
   body. One that comes back as a CRITICAL stops the run, unless it is older than the change.
4. **A commit made through a literal `git -C <path>` is credited to that worktree's branch.** Only for a git command that
   commits, in a worktree of the same clone, at most three in a command. The paths it changes are judged first, as a call
   run there would be, and a commit that changes a refused one is reported and not credited. That worktree's write
   allowlist is a file nobody judged, so the list where the call ran must allow the paths too. A path the shell builds
   is not followed.
5. **A plan part's own records are not a fix.** On its branch the fix limits skip this part's progress record and new
   register entries of this item and part, and nothing else. Another part's record, an authorised plan, its `.writes` file,
   a changed or deleted entry and a binary file still break them. The guard's rule on the commit after the last round (E23)
   is unchanged.
6. **Looking does not join the loop.** On a `plan/*` branch, the guard lets `status` through from a session that does not
   own the loop and does not record it, before anyone owns the loop too. It reports that another session does. Every other
   action is refused there, naming `resume`. The proposal let `verdict` through as `status` is; refusing it is stricter.
7. **A stray `|` in a findings row no longer hides an answer the pass left out** (ADR 0114 decision 3). The first cells are
   read by position, so a row with too many cells and no severity is a stop, not an offer to correct its shape.

8. **`resume` prints JSON:** `head`, `owner` (`this session`, `another session`, `none` or `unknown`), `taken_over`, `at`,
   `rounds` and `to_fix`. Exit 0 when this session owns the loop, or nobody does and there is nobody to follow. Exit 1
   otherwise, which includes a takeover the guard should have recorded and did not. The verdict gains the code
   `rounds_used`, for a tenth round left incomplete.

## What still stops a run

A commit no owner made; an E13 failure; a stop the admin has not cleared; two live sessions; an eleventh round; a stuck
finding; a CRITICAL off the lines that is not old; a HIGH off the lines that is neither old nor documentation alone; a broken fix limit;
the secret scan; an unfileable security finding.

## Options considered

| Option | Why it lost |
|---|---|
| Start a new part for every resume | It works, and costs a human branch deletion and a rebuilt change each time, which is not unattended |
| Key the ledger by head or session, so a new session starts clean | The ten-round limit and earlier findings would vanish with each restart |
| Accept any commit by the agent's identity | The author field is the session's to write (ADR 0104 decision 6) |
| Accept any commit E13 covers, without a recorded maker | Simpler, and it would credit the unrecorded merge. But nothing would then tie a commit to a session whose calls the guards judged |
| Let the command, not the hook, write the takeover | The ledger's worth is that only hooks write it |
| Read the stop from the stopped PR alone, in the hook | Fast enough, but it does not find which PR stopped last, nor a second thing in flight |
| Trust the background result alone for ten minutes | A stop set in that time would be missed |
| Read again only which PRs carry the label | The first version did. A stop set and then removed by the run's own account in that time was missed |
| Let a replaced session take the loop back | The first version did, and two live sessions could then pass it back and forth |
| Call every pass recorded before a takeover the earlier session's | The first version did. A session could run the passes, then take over, and close the round whose findings it had read |
| Require a `plan:blocked` stop before a takeover | A session that was lost left none, and its branch may be resumed today |
| Drop an abandoned round's findings, since the next round reviews everything | A restart could then be used to lose a finding |
| Lower a documentation finding to LOW | NRM-2 forbids it |
| Trust the category alone | The session copies it into the file, and a wrong word would wave a real fault through |
| Drop `docs/plans/` from the protected paths | A fix could then edit the authorised plan it is judged by |
| Tell the run to write its records only after the last round | A stop part way would leave no record, and a stop record is itself such a write |
| Follow `git -C` into any checkout whose origin is this repository | Only that checkout's own configuration says so |

## Consequences

- A run that stops for an outside reason can be restarted on its own branch, with its work, rounds and findings.
- More rests on E13 and on the ledgers only hooks write. Someone who can write those files could already defeat the loop
  (ADR 0028's residual), and the background result is one more such file.
- `resume` takes about 4 of the hook's 6 seconds on a real repository. Running out of time refuses and records nothing.
- Stopping any PR, of any plan, or a hundred issue events in the repository, during the ten minutes costs the session one
  more wait.
- A replaced session that is opened again cannot go on with the part. A new session can.
- A lost session that is in fact alive is not detected at the takeover. Its next call is refused, its later commits are
  credited to no one, and the verdict stops on them.
- Another session's commit, made in a worktree while this session's own `git -C` commit there runs, would be credited to
  both. The same was true of a shared checkout.
- What a call leaves uncommitted in another worktree is still not judged.
- A pull request can reach review with a known HIGH about documentation, listed in its body with its place, severity
  and text. Which files steer an agent is a list of names, so one under a name not on it would be listed, not stop.
- Ledgers gain a `resume` event and a `session` on each `pass`, and an older base refuses to read either. A branch reviewed under this version cannot go
  back to an earlier one part way.
- The verdict JSON gains `documentation`, within `OUTPUT_VERSION` 1, for the reasons ADR 0107 gives for its additions.
- The reads of one PR's stop moved from `planlabels` to `planstops`, since a hook cannot import PyYAML.
- **It does not rescue a branch whose commit was never recorded.** Nothing here rewrites a ledger.
- **Landing order.** The instance's doctrine says that every off-line HIGH not filed as pre-existing is a stop (APR-2,
  RVL-1), and that a commit is the session's only when its own hook recorded it. It changes in the pull request that moves
  the instance's pin to this one's merge commit.
