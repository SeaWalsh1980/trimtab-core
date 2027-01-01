# In-session review rounds

Paths such as `plan-run/SKILL.md` are relative to the skills directory, two levels above this file.

Step 5 of plan-item/SKILL.md (the rounds before the draft), and the one round after each CI fix in
plan-pr/SKILL.md (trimtab-core ADRs 0060, 0062, 0070; the counts are the doctrine record's, the
instance's decision record that trimtab-core ADR 0063 designs against).

## A round

A round has three steps, in this order. The first two show, before any pass is paid for, whether it can finish
(trimtab-core ADR 0114):

1. Run `/review-triage` on the branch's current head. On a `plan/*` branch the guard refuses it when another session
   ran this branch's loop. A run that resumed this branch takes the loop over first, as
   plan-run/references/in-flight.md ("Take the review loop over") says; any other session stops with no write
   (plan-run/references/stops.md) and commits nothing.
2. Run `trimtab review-round verdict --run` from the checkout, as a command of its own, without `cd`:
   - `review`: go on to step 3.
   - `stop`: stop now. A commit is credited to no one, for example, or an earlier round was left incomplete. If its
     reason is that no session call is recorded on this head, the guard did not record the command: run it once more,
     exactly as above.
   - `fix` or `done`: this head's round is already complete. Act on it.
   - no verdict (exit 2): run it once more. A second failure is a stop.
3. Run every pass the verdict lists as missing, in parallel, folded into one report. In a new round that is every pass
   triage selected for the head. Never run a pass again once its submission is recorded on the head: it stands.

Call each pass through the Skill tool by the name triage
gives, plugin prefix included: the guard records no other call. Triage alone decides the passes: add
none and leave none out. When it fails or selects nothing, that is a stop: name its reason in the
report. The guard works out the selection itself from the head's diff, so a round with a selected
pass left out, or on a head where triage fails, is incomplete, whatever the report says. A selected
pass this session cannot run, because its skill is not installed, is a stop unless triage names a
substitute that is.

A pass that fails or returns nothing usable is named in the report, and the round is incomplete
until it runs. Run a failed pass again once on the same head; a second failure there is a stop.
Grade each finding at the higher of the pass's own severity and the doctrine's finding-severity
rule: raise a pass's grade, never lower it. Whether a finding is within the item's scope is decided
only as plan-item/references/scope.md says.

**Say where each finding came from.** Tell every pass the merge-base, and to give each finding one origin
after reading the code there: `introduced` (the change causes it), `worsened` (the merge-base has it and
the change makes it more likely, wider or more harmful), `pre-existing` (the merge-base has it and the
change does not make it worse) or `unknown` (the pass cannot tell). Submit the pass's own answer in the
`origin` column of the findings block, never yours; a pass that gave none is `unknown`.

**A findings file the guard calls malformed may be corrected,** when its message says to submit it again. Correct the
shape of the row and field it names, change nothing the pass found, and submit the file again. Go on while each refusal
names a new problem; the same problem named twice is a stop. Never choose a severity, an origin or a line for a pass:
`HIGH` may become `high`, and an origin the pass did not give is `unknown`, but any other answer it left out is a stop.

For any other refusal of a submission, do what its own message allows, once. It is a stop when the message says so or
allows nothing, or when the same refusal comes back.

Each finding outside the item's scope becomes its own register entry, unless an entry already
records it. One graded CRITICAL or HIGH is also a stop, in any round, unless
`trimtab review-round verdict` files it as pre-existing (trimtab-core ADR 0112) or as documentation
alone (below). The command decides that, never the session. Every finding in the verdict's `pre_existing` list goes at the top of the PR
body, above everything but the title line, under `## Older CRITICAL or HIGH findings, not fixed here`:
severity, place, what is wrong, and a link to its register entry. One the verdict marks `security` goes
there only where the repository is known to be private.

**A HIGH about documentation alone is not a stop either,** when the verdict lists it under `documentation`: the change
made a comment, a docstring or a document out of date on a line it does not touch (trimtab-core ADR 0115). Again the
command decides, never the session, and never by the category alone. Write its register entry, and list it in the PR
body under `## Documentation this change makes out of date` with the same four facts, under the same rule for
`security`. Do not fix it: the line is outside the change.

Each round's outcome goes into the progress record (plan-item/references/records.md). The guard records each round in the part's
ledger (E11); the record is the run's account, the ledger the count.

## Before the draft: one to ten rounds

| After round | In-scope findings | Then |
|---|---|---|
| 1 to 9 | None | The review ends. Open the draft (plan-item/SKILL.md step 6). |
| 1 to 9 | Any, whatever their severity | Fix every one (within the fix limits), push, and start the next round. The authorised plan covers these fixes: `/trimtab-review`'s "never auto-remediate" does not apply to them. An in-scope finding the fix limits forbid fixing is a stop, never a register entry. |
| 10 | A CRITICAL or HIGH | Not fixed in session: a stop. |
| 10 | Only MEDIUM or LOW | Not fixed in session: each becomes its own register entry. Then open the draft. |

Ten is a ceiling, not a target: a round with no finding within scope ends the review at once.

The commit after the last round may add only these, or the guard asks for another round on it:

- new register entry files of this item and part;
- in this part's progress record, one outcome line for the round just run, on a single line,
  `- round N (<head sha>): <outcome>`, and lines that hold only a link to one of those new entries.

It changes and removes no existing line. Write the rest of the record, `## Status` and `## Next`
included, before the round.

## After each CI fix: one round

Once the draft is open, each CI fix round (plan-pr/SKILL.md) gets exactly one round on its new head
before a re-review is requested or the PR is marked ready:

| The round finds | Then |
|---|---|
| Nothing within scope | Push the round's outcome line (and any register entries it wrote) as the one push after its head, then request the re-review. |
| In-scope findings it can fix | Fix them, with the outcome line and any register entries, in that one push, then request the re-review. Those fixes get no further round: the next CI review alone covers them. |
| An in-scope finding it cannot fix (any severity) | A stop. |
| Out-of-scope findings | Register entries, in the same one push; a CRITICAL or HIGH among them is a stop, unless the verdict lists it under `pre_existing` or `documentation`: then add it to that list in the PR body too. |
