# 0114. A findings refusal can be corrected, and a second session is refused before it reviews

## Status

Accepted when the pull request that carries it merges. The operator authorised it in chat on 2026-12-31, for the
behaviour below and nothing wider. It amends ADR 0104 decisions 4, 5, 9 and 10 and ADR 0105 decision 4, and rewrites
neither.

## Context

A plan run stopped in its second review round, after about 1.5 million tokens of review. Three causes were in this base:

- **A project's rule IDs were refused.** The shape took one prefix of two to six letters. All 17 rule files of the
  consuming project use prefixes such as `CT-LOGGING-AND-PII`, so no finding citing one could be submitted.
- **The refusal could not be acted on.** It said that a row "has a path, line, category or rule out of shape", naming
  neither row, field nor value. The session guessed, was refused again, and stopped as the message told it to.
- **The run could not have finished anyway.** Three sessions had worked on the branch, two of them on the loop's heads,
  and `verdict` stops on that. Nothing said so until the passes had run.

## Decision

1. **A rule ID may have several parts, digits included, up to 64 characters**: `CT-B2B-ORDERS-1`,
   `CT-LOGGING-AND-PII-3`, `ENG-7.2`. One shape (`reviewround_shape.RULE`) still serves the block and the ledger. No
   contract version changes: old lines stay valid (the length cap is new, and no real ID comes near it), and an older
   base refuses a new one. For that reason the accepted values of a field in the block or the ledger, which are read
   strictly, may be widened within a version. Narrowing them needs a new one, and so does a new value of a field
   that a reader of the command's JSON branches on, such as `verdict`, unless its own record says why not.
2. **A refusal of a field names the row, the field, the value and what the field accepts**, for up to five problems,
   and counts the rest. A value is cut at 80 characters. A character outside printable ASCII is named by row and code
   point, and by field where the row's cells can be told apart; text of the wrong length by its length; a row with the
   wrong cells by its number.
3. **A file out of shape may be corrected and submitted again.** The message says that no findings were recorded, and
   for which pass. Every file a command submits is read before any is recorded.
   - **What a pass said is not a fault of shape.** These are refused and are a stop: a line that is not at the head, one
     finding at two severities or with two origins, more than 200 rows, two different files for one pass in a
     command, an answer the pass left out, and a severity, origin or line that is not an accepted value written another
     way (`HIGH` and `L12` may be corrected, `blocker` may not). The only way past them is to choose an answer or drop
     a row, which is not the session's to do. An origin the pass left out may be corrected, because it is always
     `unknown`, the answer that never files a finding as old.
   - Once a pass has a submission on the head it stands. A different or malformed one is refused, and the message says
     to stop, not to run it again.
4. **On a `plan/*` branch, `/review-triage` is refused when another session ran the loop.** No round opens. The test is
   the verdict's own (`reviewround.loop_sessions`): a `trimtab review-round` call by another session on one of the
   loop's heads or on this one.
5. **On every branch, `trimtab review-round status` reports that conflict** as a reason the loop is not enforced. RVL-1
   already bars running the loop then.
6. **The plan skill runs `/review-triage`, then `trimtab review-round verdict --run`, then the passes.** The verdict also
   sees commits that no session or user is credited with, which needs GitHub and so is too slow for the hook. Triage
   goes first because its refusal records nothing (see Consequences).
7. **A finding that cites a project's security rule is security detail.** Its ID is read as a category is, and also by
   its parts: `sec`, `appsec`, `infosec`, `mfa`, `login`, `oidc` and the words of `SECURITY_WORDS`, trailing digits aside.
   The session's own decisions, which the PR comment prints, are read for such IDs by the same function, inside a longer
   word too (`SEC-2-compliant`). A word and a number alone is judged there by the security words only, so
   `session-2` stays plain. Most of these IDs could not be submitted before decision 1. Accepting them without this would let their detail into a comment
   on a repository not known to be private.

Nothing here lets a change pass that did not pass before, or lets a session take over another's loop.

## Options considered

| Option | Why it lost |
|---|---|
| Take the accepted IDs from the project's rule files | The ledger would then need the project's rules to read its own lines, and a rule removed later would make it unreadable |
| Use the rule registry's wider ID shape (`items.ITEM_ID`) | It takes letters and dots after the last hyphen, so a slip such as `ENG-seven` would pass |
| Drop an unknown rule ID to `-` and record the rest | It changes what the pass said without telling anyone |
| Let a second, different file replace a recorded one | A session could then edit findings away after seeing the verdict |
| Offer a correction for every refusal of a findings file | The first version did. The review passes showed that it invited a session to settle a pass's contradiction, by keeping the lower severity for example |
| Raise the ledger's version for the wider IDs | An older base would then refuse every new ledger, not only one that holds such an ID |
| Run the verdict before `/review-triage` | The first version did. A second session that ran it on the loop's head was recorded there, which ended the first session's loop |
| Refuse `/review-triage` on every branch | A review that only reports, which RVL-1 allows on someone else's change, starts with that skill |
| Have the hook check the commits' authors as well | It needs GitHub reads inside the hook's few seconds, and a slow read would block a sound run |

## Consequences

- A second session on a plan branch still cannot finish it. It now learns that at once. Letting it take over is a
  separate proposal, since it loosens a control.
- **Looking can still end another session's loop.** Every `trimtab review-round` call, `status` included, is recorded
  against its session before it runs. RVL-1 asks for `status` before the loop, so a second session that runs it on
  one of the loop's heads makes every later verdict a stop, for the first session too. That is older than this record.
  A commit by the second session does the same, so the plan skills make this a stop with no write.
- **A later session can still resume a branch and learn only at its round that it cannot finish.** The plan skills
  still tell a run to resume its part's branch; this record does not change that.
- **The doctrine's own text still says to stop on this refusal.** RVL-1 lets a refusal be answered only when the guard
  could not read the command. Until the instance adds this case, a session that follows RVL-1 to the letter stops.
- "Correct only the shape" rests on the session's word, as copying a pass's findings already does (ADR 0104).
- The guard keeps no count of refused files, as before. The message and the plan skills say to stop when a corrected
  problem is named again. A refused file records no findings, so repeating it passes nothing; it costs only the calls.
- Some words read as security that are not, so a finding citing a project rule such as `CT-SESSION-2` is withheld on a
  repository not known to be private. If it is due to be filed there, the verdict is a stop (`security_unfileable`), and
  stays one for the branch.
- The reading covers findings already recorded, so an open loop that cites such an ID, `AUTH-1` for example, may newly
  withhold it or stop.
- A security rule whose ID holds none of these words is not recognised. RVL-1 still bars disclosing its detail.
- An operator who types `/review-triage` does not raise the Skill hook. `status` and `verdict` still report the conflict.
- An older base refuses a ledger line that holds one of the new IDs, so a branch reviewed under this version cannot go
  back to an earlier one part way.

## Amendment 1: a resumed plan run may take the loop over (ADR 0115, 2027-01-01)

- Decision 3: a stray `|` no longer hides an answer the pass left out. Such a row is a stop, not an offer to correct it.
- Decision 4: the refusal stands until the session takes the loop over with `trimtab review-round resume`, which its
  message names. The test is now `reviewround.ownership`, which replaced `loop_sessions`.
- Decision 5: on a `plan/*` branch `status` also tells a session that does not own the loop that another does.
- "Nothing here … lets a session take over another's loop" stays true of ADR 0114. ADR 0115 adds the one way to do it.
