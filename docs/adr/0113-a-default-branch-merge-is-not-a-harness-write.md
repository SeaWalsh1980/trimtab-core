# 0113. A merge of the default branch is not a harness write

## Status

Accepted when the pull request that carries it merges. It changes a security control (SEC-7),
`trimtab/adapters/bash_writes.py`, authorised in chat by the operator on 2026-12-30 for this behaviour and nothing
wider. The same day the operator authorised the narrower rules that reviews asked for (see Measurements).
It amends ADR 0066 (`docs/adr/0066-a-detector-judges-bash-writes-against-the-write-allowlist.md`), whose text
stays but for a dated amendment that links here.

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
   That ref is read by its full name and must link to a branch under `refs/remotes/origin/`, so a tag or a local
   branch cannot stand in for it. For this rule the default branch is never read after the call, because a call can move
   that ref itself. Each fingerprint now holds the permissions as well as the type, for the directory rule in decision 3.
   `SNAPSHOT_VERSION` is 4.
2. **The call merged the default branch** when that recorded commit is an ancestor of HEAD now and was not an ancestor
   of the recorded HEAD.
3. **After such a merge, a harness path the walk found changed is not reported when only the default branch had changed
   it, it holds exactly what the recorded commit holds, and nothing local was lost.** Each part is needed:
   - *only the default branch changed it*: on that path the recorded commit differs from the merge-base, and the
     recorded HEAD does not. With more than one merge-base this cannot be told, so nothing is exempt;
   - *the whole take*: HEAD now holds every harness change of that kind, wherever `planscope.refused` finds harness and
     control files in the repository, and each one under `.claude/` or in the root's instruction files moved on the
     disk too. If the merge left one out, nothing is exempt;
   - *a file*: `git status` does not list it, no index flag hides it, its bytes on the disk, hashed by the detector
     itself, are that commit's, with the same executable bit, not everyone may write it, and it has no second hard link;
   - *a deletion*: it is gone from HEAD and from the disk;
   - *nothing local lost*: a path HEAD tracked was clean before the call, and a path it did not track was not there;
   - *a directory*: it was one before and after, with the same permissions; one of those files or deletions is directly
     in it; and every other changed entry directly in it is exempt too or reported by name.
4. **Anything unread exempts nothing, and the report says why.** No `origin/HEAD`, more than one merge-base, a git call
   that fails, a file that cannot be opened: the paths are reported as before, with the reason. When the phase's
   deadline is spent, the call is reported as one that could not be judged, without names, as for any
   other read. A failure while the snapshot is taken blocks the call, as before.
5. **The commit check is unchanged.** A harness path that one of the call's own ordinary commits changed is still
   reported, even when it ends as the default branch has it. A merge commit's combined diff leaves out a path that
   equals either parent, so a change folded into the merge is not seen there; decision 3's "only the default
   branch changed it" is what keeps the branch's own harness changes from being dropped that way.
6. **Cost:** two git calls more before the call, or four on a branch with no commit yet. After it, at most seven more in all, and only when a harness path
   moved; none is per path. All are under the phase's one deadline.

## Options considered

| Option | Why it lost |
|---|---|
| Skip harness paths whenever HEAD is a merge commit | A merge of any branch, or an edit folded into the merge, would pass |
| Compare with `origin/<default>` as it is after the call | A call can move the ref to its own commit and then merge it. A fetch and merge in one call is reported instead |
| Compare content alone, with no merge required | `git checkout origin/main -- <file>` would pass, and with it a run choosing which harness files to take |
| Compare with the default branch alone, not with where the branches last met | The first version did. One call could merge and also delete, or revert, the branch's own harness change in the merge commit, and nothing reported it |
| Require only that the default branch changed the path | The second version did. Where both sides had changed a file, taking the default branch's side dropped the branch's own version unreported |
| Judge each path alone | The second version did. A merge commit that took only some of the default branch's harness changes, such as a wider allowlist without its hook, was not reported |
| Accept any one merge-base, or judge each path against all of them | One base can show as the default branch's a change only this branch made. Reading a tree for every base has no fixed cost, and such a history is rare on a run's branch |
| Trust `git status` and HEAD's tree without hashing the file | A clean filter or an index flag makes other bytes on the disk read as clean |
| Hash through git (`hash-object`) | It is one more call that reads the repository's configuration; hashing the bytes here needs neither |
| Exempt a directory whenever one exempt file is in it | The first version did. A file that was already changed and takes another branch's content is not named (ADR 0066), and its directory's report was the only sign of it |
| Also exempt a directory the merge made or removed | Wider than what was authorised, and the operator kept it so; see "A directory the merge makes or removes" below |
| Also exempt a merge that has stopped on a conflict | Wider than what was authorised; see "A merge that stops on a conflict" below |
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
  conflict (ADR 0063 §5a). The call that concludes such a merge reports again a harness file the merge deleted, and a
  harness file it resolves to a mix of both sides. One it settles to either side's content shows only through its
  directory, and not at all when it is written in place; the report of the call that stopped is then the only sign, as
  it was before this change. A test pins each.
- **A harness file both sides changed is reported whenever the merge moves it**, even when it ends as the default
  branch has it, so a run that settles a harness conflict in the default branch's favour stops. The operator chose this
  over losing the branch's version without a word.
- **Keeping the branch's own version of a file both sides changed does not void the exemption.** The default branch's
  change to that file is left out, and its other harness changes pass. Settling such a conflict is ordinary work, and
  the file kept was already the branch's.
- **A history with more than one merge-base has no exemption.** It arises when each branch has merged the other. In a
  shallow clone git may show only one of them, and the wrong one could then be used.
- **A merged file that gains a second hard link before the detector reads it is reported.** One linked before the merge
  is not affected, because git writes a new file.
- **Some clean merges are still reported because a change looks left out**: in a sparse checkout, or with a submodule
  under `.claude/` that is not checked out, when the disk never gets the change; and when the default branch renamed a
  harness file the branch had edited. The report names the paths, not that reason.
- **Outside `.claude/` and the root's instruction files, only HEAD is compared.** A clean filter that hides a stale
  `.github/` file on the disk does not void the exemption; the commit itself is right.
- **A clone with no `origin/HEAD` has no exemption.** The report says so and names the remedy,
  `git remote set-head origin -a`.
- **A symbolic link the merge brings is still reported**, as is a file git changes at checkout (line endings, a smudge
  filter), since its bytes are not the blob's. A test pins each. Under a umask that leaves new files writable by
  everyone, every merged file is reported.
- **Other permission changes on a merged file are not reported.** Git records only the executable bit. A `chmod` beside
  the merge that gives the group write access, or takes access away and leaves the file readable, leaves no name.
- **A fetch and merge in one call may still be reported.** Run them as two calls.
- **More than a merge meets decision 2.** A fast-forward, a rebase onto the default branch, a reset to it and a switch
  to a branch that holds it all do. Decision 3 applies to each alike; what the other branch has of its own is
  reported. Requiring the recorded HEAD to stay in HEAD's history would report all but the fast-forward.
- **A forged ref passes.** An earlier call can point `refs/remotes/origin/<default>`, or `origin/HEAD`, at a commit of
  its own. The next call's snapshot records that commit as the default branch's, and merging it is not reported. The
  detector asks no server: it runs on every Bash call. ADR 0066 already accepts that it is no defence against a command
  built to evade it. What stands behind it is on the server: `plan-scope` judges a plan pull request from the real base,
  and CODEOWNERS and the admin's merge cover any other. Until then the changed harness is live in that checkout and
  unreported, which removes for this case the first of the gates that
  `docs/adr/0099-plan-runs-read-the-repository-harness-with-bash.md` counts on. A grafts file in the repository can
  mislead the ancestor check the same way, and the merge-base too, which decides what the branch itself had changed.
- **A write undone within the call leaves no name.** Where an exempt file explains a directory's change, a file made
  and removed in that directory by the same call no longer shows as the directory's own report. Nor does making or
  removing `.claude/worktrees`, which the walk skips.
- **Local content a clean filter already hid is not missed.** "Clean before the call" is `git status`'s word, so a merge
  that replaces such a file loses that content unreported. What lands is the default branch's.
- **A snapshot from before the upgrade is refused once.** A call in progress while the base is updated is reported
  as unjudged.

## Measurements

On the workstation, 2026-12-30, in a repository with 2,000 harness files. Old and new code took turns call by call, 40
calls each, both from fresh copies; medians, with the middle half of the runs in brackets:

- before the call: 86 ms (84-91) old, 91 ms (88-94) new;
- after a call that changed nothing: 94 ms (91-98) old and new;
- after a merge that changed all 2,000 files: 146 ms, between 133 and 186 (12 runs).

An earlier trial showed the new code as the faster. It had compared a checkout holding compiled Python files with one
that held none. Larger repositories and long histories were not timed; the phase's deadline bounds both.

Reviews narrowed decision 3. Tests driven through the hook reproduced each gap before its fix:

- in the first version, one call could drop the branch's own harness change beside the merge, hide a file that was
  already changed, or change permissions, each unreported;
- in the second, a call could drop the branch's version of a file both sides had changed, take only some of the default
  branch's changes, overwrite an ignored local file or lose an uncommitted edit, be judged from the wrong one of two
  merge-bases, or merge a tag named like the default branch's ref, each unreported;
- in the third, the whole take was checked only under `.claude/` and only in HEAD, so a change left out elsewhere, or
  one that never reached the disk, went unreported.

Thirty-seven conditions were removed or changed in turn, in a copy; 35 failed a test. The other two change nothing a
test can see: the default branch being merged already (it then brings nothing), and the check that an exempt directory
still is one (it holds an exempt entry).
