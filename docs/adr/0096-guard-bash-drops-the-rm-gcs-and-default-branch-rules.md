# 0096. guard-bash drops the rm, GCS bulk-delete and default-branch rules

## Status

Accepted on merge. This changes a security control (SEC-7). The operator
authorised it in chat on 2026-12-16 as item T6, "guard-bash", of the guard
cut-down. It lands in a pull request of its own.

It narrows ADR 0036: the force-push rule stays, the default-branch rule goes.
ADR 0036 carries a forward link to this record and is otherwise unchanged. It
supersedes the open B1 proposal (PR #222, a per-target rm judge), which is
closed unmerged, and removes the B2 substitution pass (PR #224) and the B5
GCS rule (PR #225) that main had just gained.

The CI step that runs main's guard matrix against this change goes red on the
cases listed under Consequences, by design.

## Context

guard-bash held three rule families that cost far more blocked commands than
the damage they could prevent on the machines that run them:

- **Recursive rm outside a scratch path.** A substring test over the command:
  311 refusals in 30 days on the operator's workstation (ADR 0093's count),
  and it still let `rm -rf ~/Documents /tmp/x` through.
- **GCS bulk delete** (`gsutil … rm -r`, wildcards, `-I`; B5).
- **Push to the default branch.** A quote-aware tokeniser written twice (for
  python3 and for jq), a per-command `judge()` walk, `cd` and `HEAD`-file
  tracking, and B2's `$( )` substitution pass: about 750 of the hook's 1100
  lines, and the part every review round found another edge in.

The operator's threat model for these machines:

- They hold no API keys and no `.env` files. A deleted file is recovered from
  git or by rebuilding a scratch machine.
- The GCP identity is the bot's, read-only (logging, Cloud SQL connect). It
  cannot delete a bucket's objects whatever the command says.
- The GitHub token is the bot's. Every repository's `main` is protected on
  the server by a ruleset that requires a pull request, blocks force-push and
  deletion, and has no bypass; the merge-authority check needs the operator's
  approval. A direct push to `main` is refused by the server.
- The real threats are prompt injection and MCP tools. Those are guarded
  elsewhere (guard-mcp, guard-paths, guard-secrets, guard-github).

## Decision

Remove from `hooks/guard-bash.sh`:

1. the recursive-rm rule, including the `docker`/`podman rm -f` message that
   lived inside it (it fired only when the rm pattern did);
2. the GCS bulk-delete rule (`GCS_START` and the gsutil / gcloud storage rm
   checks);
3. the push-to-default-branch rule: the tokeniser (`TOK_PY`, `TOK_JQ`), the
   payload's `cwd` and token output, `judge()` and its helpers, the naive and
   quote-aware passes and the `$( )` substitution pass.

Keep every other rule: gcloud deletes and the SQL / billing / secrets /
projects surface, terraform destroy / apply -auto-approve / state rm,
kubectl delete, `git reset --hard`, `git clean`, curl or wget piped to a
shell, `dd` to a device, `mkfs`, SQL DROP / TRUNCATE and `dropdb`, with the
`ALLOW_DESTRUCTIVE=1` one-command prefix and the session-wide
`HOOK_ALLOW_DESTRUCTIVE=1` unchanged for them.

Keep the force-push rule, as one regex over the command (backslash-newlines
joined): `git`, its global options and their values, `push`, then, before the
next separator or line, `--force` or a prefix git accepts for it (`--for`,
`--forc`), a short cluster with `f` before any `o`, a `+refspec`, or `--mirror`
or a prefix of it. The flag may be quoted whole (`"--force"`, `'-f'`), and a
global option's value may be quoted and hold spaces (`-C "my dir"`): the
shell strips those quotes before git reads the word. Both were bypasses the
review of #229 found in the first draft. `--force-with-lease` and `--force-if-includes` pass. As
before, the inline prefix does not lift it; only an exported
`HOOK_ALLOW_DESTRUCTIVE` does.

Force-push stays although the ruleset also blocks it on `main`: on a
pull-request branch nothing on the server stops it, and an unleased force
there can drop the operator's or another session's commits silently.

## Options considered

- **Keep the three rules.** Rejected. They protect against damage the
  credentials cannot do (GCS, `main`) or that git and a scratch rebuild undo
  (rm), and they block ordinary work hundreds of times a month. Each block
  also trains the operator to approve overrides without reading.
- **B1: judge each recursive rm target** (PR #222, ADR 0093 there). Rejected.
  It fixed the substring test's bypasses and false positives, but at the cost
  of a Python module, a lexer and a timeout path for a rule the threat model
  no longer needs. Closed unmerged.
- **Keep the default-branch rule but drop the substitution pass.** Rejected.
  The server's ruleset is the boundary and has no bypass; a client-side copy
  that must track every shell spelling adds review load and false positives
  without adding protection.
- **Keep the force-push rule in the tokeniser.** Rejected. Without the
  destination check the tokeniser only served force detection, which a regex
  over one push's text covers for every spelling the matrix tests.

## Consequences

- Now allowed: `rm -rf ~/x`, `rm -rf /home/x/project`, `docker rm -f api`,
  `gsutil -m rm -r gs://b/**`, `gcloud storage rm --recursive …`,
  `git push origin main`, `git push --force-with-lease origin main`, a bare
  `git push` on `main`, `git push --delete origin main`, `--all`, `--prune`.
  The server refuses each push to `main`; the GCP identity cannot delete.
- `gcloud storage buckets delete` still blocks, under the gcloud delete rule.
- The force rule reads text, not shell words, so it inherits the hook's known
  limitation both ways. A flag the shell builds passes: `git push $F`,
  `git push $(echo -f)`, or a flag split across quotes (`-"f"`). The matrix
  holds the first two as known-gap cases that pass. Refusing any `$` word
  after `push` would also refuse `git push origin $BRANCH`. And a commit
  message that contains `git push -f x` unquoted at its end blocks. Accepted: the server still refuses a force push
  to `main`, and the cost of a miss is a lost PR-branch commit.
- guard-bash runs one jq or python3 process per call again, with no second
  tokeniser run, and is about 220 lines.
- guard-github's tokeniser no longer has a twin in guard-bash, so the matrix's
  parity check between the two is removed. Its comment that names guard-bash
  as the source is stale; that file belongs to guard-github's owner.
- Base-expectation cases that flip from 2 to 0: the rm cases outside scratch
  (`rm -rf outside scratch`, `rm -fr`, `sudo rm -rf /`, `rm -rf` after `&&`,
  `;`, a pipe or in a subshell, `rm -r` with no `-f`), `docker rm -f`, every
  GCS bulk-delete case, and every push case that refused a destination or an
  unreadable word rather than a force (pushes to `main`, `--delete`, `--all`,
  `--prune`, bare pushes on `main`, substitutions and unreadable refspecs,
  `-c push.*` configuration), and the jq / python3-only push-to-main cases.
