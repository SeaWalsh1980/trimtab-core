# 0113. A merge of the default branch is not a harness write

## Status

Accepted when the pull request that carries it merges. It changes a security control (SEC-7),
`trimtab/adapters/bash_writes.py`, authorised in chat by the operator on 2026-12-30 for this behaviour and nothing
wider. It amends ADR 0066
(`docs/adr/0066-a-detector-judges-bash-writes-against-the-write-allowlist.md`), whose text stays but for a dated
amendment that links here.

## Context

- An autonomous plan run merged `origin/main` into its `plan/*` branch, cleanly. The merge brought in two merged pull
  requests that had changed files under `.claude/`. The detector exited 2 and named both files and their directories
  as harness paths, so the run stopped. Both files were identical to the default branch's.
- Every run that merges the default branch after a harness change stops this way, and a run must merge it to resolve
  a conflict (ADR 0063 §5a).
- The commit check is not the cause: it reads merges by combined diff and names nothing here. The harness walk is. It
  fingerprints every entry under `.claude/` by lstat, a merge rewrites those files and their directories, and nothing
  asked whether the new content was the default branch's. A failing test confirmed it.

## Decision

1. **The snapshot records two more commits before the call:** HEAD, and the one `refs/remotes/origin/HEAD` leads to.
   `SNAPSHOT_VERSION` is 4. The default branch is never read after the call, because a call can move that ref itself.
2. **The call merged the default branch** when that recorded commit is an ancestor of HEAD now and was not an ancestor
   of the recorded HEAD.
3. **After such a merge, a harness path the walk found changed is not reported when it holds exactly what that commit
   holds:**
   - a file: HEAD and that commit give it the same mode and blob, `git status` does not list it, no index flag hides
     it, and its bytes on the disk, hashed by the detector itself, are that blob, with the same executable bit;
   - a deletion: HEAD tracked it before the call, and it is now in neither HEAD, nor that commit, nor on the disk;
   - a directory: it was one before and after, and one of those files or deletions is directly in it. Anything else
     changed in it is still reported by name.
4. **Anything unread exempts nothing:** no `origin/HEAD`, an unborn HEAD, a git call that fails, a file that cannot be
   opened. The paths are then reported as before.
5. **The commit check is unchanged.** A harness path that one of the call's own commits changed is still reported, even
   when it ends as the default branch has it.
6. **Cost:** two git calls more before the call. After it, at most six more in all, and only when a harness path moved;
   none is per path. All are under the phase's one deadline.

## Options considered

| Option | Why it lost |
|---|---|
| Skip harness paths whenever HEAD is a merge commit | A merge of any branch, or an edit folded into the merge, would pass |
| Compare with `origin/<default>` as it is after the call | A call can move the ref to its own commit and then merge it. A fetch and merge in one call is reported instead |
| Compare content alone, with no merge required | `git checkout origin/main -- <file>` would pass, and with it a run choosing which harness files to take |
| Trust `git status` and HEAD's tree without hashing the file | A clean filter or an index flag makes other bytes on the disk read as clean |
| Hash through git (`hash-object`) | It is one more call that reads the repository's configuration; hashing the bytes here needs neither |
| Also exempt a directory the merge made or removed | Wider than what was authorised; see the first residual |
| Have the run lift the detector for a merge | Only the operator sets a lift, and it switches the detector off for the whole session |

## Consequences

- A plan run can merge the default branch after a harness change and go on.
- **A directory the merge makes or removes is still reported**, with its parent directory, though not the files in it.
  So a default branch that adds a skill in a folder of its own, or empties a folder, still stops a run. Two tests pin
  this. Exempting such a directory needs its own authorisation.
- **A symbolic link the merge brings is still reported**, as is a file git changes at checkout (line endings, a smudge
  filter), since its bytes are not the blob's.
- **A fetch and merge in one call may still be reported.** Run them as two calls.
- **More than a merge meets decision 2.** A fast-forward, a rebase onto the default branch, a reset to it and a switch
  to a branch that holds it all do. The harness is then exactly the default branch's.
- **A forged ref passes.** An earlier call can point `refs/remotes/origin/<default>`, or `origin/HEAD`, at a commit of
  its own. The next call's snapshot records that commit as the default branch's, and merging it is not reported. The
  detector asks no server: it runs on every Bash call. ADR 0066 already accepts that it is no defence against a command
  built to evade it. For a pull request, `plan-scope` on the server judges the diff from the real base, and the plan-run
  checks refuse a local ref that is not the server's head. A grafts file in the repository can mislead the ancestor
  check the same way.
- **A write undone within the call leaves no name.** Where an exempt file explains a directory's change, a file made
  and removed in that directory by the same call no longer shows as the directory's own report.
- **A snapshot from before the upgrade is refused once.** A call in progress while the base is updated is reported
  as unjudged.

## Measurements

On the workstation, 2026-12-30, medians of 12 runs each, in a repository with 2,000 harness files, old and new code in
turn:

- before the call: 72 and 77 ms old, 74 and 75 ms new;
- after a call that changed nothing: 76 and 84 ms old, 77 and 78 ms new;
- after a merge that changed all 2,000 files: 107 ms (five runs).

Each condition of decisions 1 to 3 that code can drop was removed in turn, in a copy. Every one of the 11 changed copies
failed at least one test.
