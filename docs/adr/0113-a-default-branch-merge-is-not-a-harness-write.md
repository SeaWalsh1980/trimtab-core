# 0113. A merge of the default branch is not a harness write

## Status

Accepted when the pull request that carries it merges. It changes a security control (SEC-7),
`trimtab/adapters/bash_writes.py`, authorised in chat by the operator on 2026-12-30 for this behaviour and nothing
wider. The same day the operator authorised the narrower rules that a review of the first version asked for (see
Measurements). It amends ADR 0066
(`docs/adr/0066-a-detector-judges-bash-writes-against-the-write-allowlist.md`), whose text stays but for a dated
amendment that links here.

## Context

- An autonomous plan run merged `origin/main` into its `plan/*` branch, cleanly. The merge brought in two merged pull
  requests that had changed files under `.claude/`. The detector exited 2 and named both files and their directories
  as harness paths, so the run stopped. Both files were identical to the default branch's.
- Every run that merges the default branch after a harness change stops this way.
- The commit check is not the cause: it reads merges by combined diff and names nothing here. The harness walk is. It
  fingerprints every entry under `.claude/` by lstat, a merge rewrites those files and their directories, and nothing
  asked whether the new content was the default branch's. A failing test confirmed it.

## Decision

1. **The snapshot records two more commits before the call:** HEAD, and the one `refs/remotes/origin/HEAD` leads to.
   `SNAPSHOT_VERSION` is 4. The default branch is never read after the call, because a call can move that ref itself.
2. **The call merged the default branch** when that recorded commit is an ancestor of HEAD now and was not an ancestor
   of the recorded HEAD.
3. **After such a merge, a harness path the walk found changed is not reported when the default branch changed it and
   it holds exactly what the recorded commit holds.** The default branch changed it when that commit differs on the path
   from the merge-base of that commit and the recorded HEAD. Then:
   - a file: HEAD and that commit give it the same mode and blob, `git status` does not list it, no index flag hides
     it, its bytes on the disk, hashed by the detector itself, are that blob, with the same executable bit, and it is
     not writable by everyone;
   - a deletion: HEAD tracked it before the call, and it is now in neither HEAD, nor that commit, nor on the disk;
   - a directory: it was one before and after, with the same permissions; one of those files or deletions is directly
     in it; and every other changed entry directly in it is exempt too or reported by name.
4. **Anything unread exempts nothing, and the report says why.** No `origin/HEAD`, a git call that fails, a file that
   cannot be opened: the paths are reported as before, with the reason. When the phase's deadline is spent, the call is
   reported as one that could not be judged, without names, as for any other read. A failure while the snapshot is
   taken blocks the call, as before.
5. **The commit check is unchanged.** A harness path that one of the call's own ordinary commits changed is still
   reported, even when it ends as the default branch has it. A merge commit's combined diff leaves out a path that
   equals either parent, so a change folded into the merge is not seen there; decision 3's "the default branch changed
   it" is what keeps the branch's own harness changes from being dropped that way.
6. **Cost:** two git calls more before the call. After it, at most seven more in all, and only when a harness path
   moved; none is per path. All are under the phase's one deadline.

## Options considered

| Option | Why it lost |
|---|---|
| Skip harness paths whenever HEAD is a merge commit | A merge of any branch, or an edit folded into the merge, would pass |
| Compare with `origin/<default>` as it is after the call | A call can move the ref to its own commit and then merge it. A fetch and merge in one call is reported instead |
| Compare content alone, with no merge required | `git checkout origin/main -- <file>` would pass, and with it a run choosing which harness files to take |
| Compare with the default branch alone, not with where the branches last met | The first version did. One call could merge and also delete, or revert, the branch's own harness change in the merge commit, and nothing reported it |
| Trust `git status` and HEAD's tree without hashing the file | A clean filter or an index flag makes other bytes on the disk read as clean |
| Hash through git (`hash-object`) | It is one more call that reads the repository's configuration; hashing the bytes here needs neither |
| Exempt a directory whenever one exempt file is in it | The first version did. A file that was already changed and takes another branch's content is not named (ADR 0066), and its directory's report was the only sign of it |
| Also exempt a directory the merge made or removed | Wider than what was authorised, and the operator kept it so; see the first residual |
| Also exempt a merge that has stopped on a conflict | Wider than what was authorised; see the second residual |
| Ask the server where the default branch is | A network call on every Bash call, and wider than what was authorised |
| Have the run lift the detector for a merge | Only the operator sets a lift, and it switches the detector off for the whole session |

## Consequences

- A plan run can merge the default branch after a harness change and go on, when the merge is clean and adds or empties
  no harness directory.
- **A directory the merge makes or removes is still reported**, with any parent directory no exempt file explains,
  though not the files in it. So a default branch that adds a skill in a folder of its own, or empties a folder, still
  stops a run. Two tests pin this. Exempting such a directory needs its own authorisation.
- **A merge that stops on a conflict is still reported**, whichever file conflicts: HEAD has not moved, so decision 2
  is not met, and the harness files the merge brought are on the disk. This stops a run that merges to resolve a
  conflict (ADR 0063 §5a). The call that concludes such a merge is not reported. A test pins both.
- **A clone with no `origin/HEAD` has no exemption.** The report says so and names the remedy,
  `git remote set-head origin -a`.
- **A symbolic link the merge brings is still reported**, as is a file git changes at checkout (line endings, a smudge
  filter), since its bytes are not the blob's. A test pins each. Under a umask that leaves new files writable by
  everyone, every merged file is reported.
- **Other permission changes on a merged file are not reported.** Git records only the executable bit. A `chmod` beside
  the merge that gives the group write access, or takes access away and leaves the file readable, leaves no name.
- **A fetch and merge in one call may still be reported.** Run them as two calls.
- **More than a merge meets decision 2.** A fast-forward, a rebase onto the default branch, a reset to it and a switch
  to a branch that holds it all do. Only the paths that then equal the default branch are exempt; what the other branch
  has of its own is reported.
- **A forged ref passes.** An earlier call can point `refs/remotes/origin/<default>`, or `origin/HEAD`, at a commit of
  its own. The next call's snapshot records that commit as the default branch's, and merging it is not reported. The
  detector asks no server: it runs on every Bash call. ADR 0066 already accepts that it is no defence against a command
  built to evade it. What stands behind it is on the server: `plan-scope` judges a plan pull request from the real base,
  and CODEOWNERS and the admin's merge cover any other. Until then the changed harness is live in that checkout and
  unreported, which removes for this case the first of the gates that
  `docs/adr/0099-plan-runs-read-the-repository-harness-with-bash.md` counts on. A grafts file in the repository can
  mislead the ancestor check the same way.
- **A write undone within the call leaves no name.** Where an exempt file explains a directory's change, a file made
  and removed in that directory by the same call no longer shows as the directory's own report.
- **A snapshot from before the upgrade is refused once.** A call in progress while the base is updated is reported
  as unjudged.

## Measurements

On the workstation, 2026-12-30, medians of 12 runs each, in a repository with 2,000 harness files, old and new code in
turn:

- before the call: 76 and 78 ms old, 70 and 68 ms new;
- after a call that changed nothing: 83 and 82 ms old, 69 and 70 ms new, so no added cost shows;
- after a merge that changed all 2,000 files: 111 ms (five runs).

A review of the first version found, and tests driven through the hook then reproduced, that one call could drop the
branch's own harness change beside the merge, hide a file that was already changed, or change permissions, each
unreported. Decision 3 is the narrower rule that followed.

Eighteen conditions of decisions 1 to 5 were each removed in turn, in a copy, and the tests run. Sixteen removals failed
a test. The other two change nothing a test could see: when the recorded HEAD already holds the default branch, no path
differs from the merge-base, and only a directory can have an exempt entry in it.
