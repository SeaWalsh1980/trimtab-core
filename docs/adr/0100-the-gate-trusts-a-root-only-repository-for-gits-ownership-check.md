# 0100. The gate trusts a root-only repository for git's ownership check

## Status

Accepted on merge (PR #239). Adds to ADR 0063 §2 ("git itself"); it changes
nothing else in that record.

## Context

- `opt-install.sh` moves the instance to `/opt/trimtab/instance`, and the lock
  makes everything under `/opt/trimtab` root-owned and writable only by root
  (`docs/opt-install.md`). The gate's git runs as the operator, not as root.
- git refuses to work in a repository another user owns ("dubious ownership")
  unless `safe.directory` names it. `opt-install.sh` adds the instance to
  `safe.directory` in the operator's global git config for that reason.
- The gate's `git_env` (ADR 0063 §2) reads no global or system config:
  `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`. A session can write
  `~/.gitconfig`, so the gate must not depend on it.
- Together these meant the gate's git refused the locked instance, so
  `trimtab check-enforcement` failed on every `/opt` install.
- Constraint: the fix must not let config a session can write decide what the
  gate trusts, and must not trust a repository a session can write.

## Decision

`Git.argv` resolves the repository path once and uses that resolved path both
for `-C` and for the trust decision. It adds `-c safe.directory=<resolved path>`
only when all of these are root-owned and writable only by root (`_root_only`):

- the resolved path and every directory above it (`_root_only_tree`);
- its `.git`;
- its `.git/config`.

Any other repository gets no entry, and the gate never passes a wildcard.

## Options considered

- **Chosen: `-c safe.directory=<realpath>`, only for a root-only repository.**
  The entry is on the gate's own command line, so no session-writable file
  takes part. It names one path, and only a path no session can create or change.
- **Rely on opt-install's global `safe.directory`.** Rejected: that would mean
  reading `~/.gitconfig`, which a session can write. Once that file is read, any
  other setting in it steers the gate's git, which is what `git_env` exists to
  prevent.
- **A root-owned file as `GIT_CONFIG_GLOBAL`.** Rejected: it adds a file that
  install has to create and keep root-only, and that the gate has to check before
  each run. It also puts config back into the gate's git that its pins do not
  control. One `-c` entry on the command line does the same job with nothing to
  maintain.
- **Re-enable system config (`/etc/gitconfig`).** Rejected: it is root-owned,
  but it can hold any setting (helpers, `core.fsmonitor`, `include`), so
  everything in it would reach the gate. Install would also have to edit
  system-wide config on every machine.
- **`safe.directory=*`.** Rejected: it switches off git's ownership check for
  every repository, including ones another user owns and a session planted. That
  check is the protection this decision keeps.
- **Run git as root.** Rejected: the gate runs as the operator and cannot become
  root without sudo. Running git as root over session-writable checkouts would
  also give root to whatever those repositories configure.

## Consequences

- The gate reads the locked `/opt` instance again. A trial in
  `tests/opt-lock-tests.sh` runs the gate's `Git` against
  `/opt/trimtab/instance`, locked and with no global config, and expects
  `rev-parse HEAD` to succeed.
- A repository a session owns, or one with a session-owned `.git` or
  `.git/config` under a root-owned folder, gets no entry. git then refuses it as
  before, so the gate fails closed.
- Accepted risk: only the path, its ancestors, `.git` and `.git/config` are
  checked. Anything else under `.git` (objects, refs, the hooks directory)
  depends on the lock making all of `/opt/trimtab` root-only. Objects are
  re-hashed (ADR 0063 §2), and hooks are off by pin.
- Accepted risk: in a linked worktree, `.git` is a file that points to a common
  directory, and that common directory's config is not checked here. Only root
  can write a root-only `.git` file, so only root could point it elsewhere.
- Accepted risk: ownership is judged once per command, then git runs. No
  session can change a root-only path in between, and the judged path and the
  used path are the same string, so a session-owned symlink cannot redirect it
  afterwards.
- In the opt-lock test's user namespace the real root appears as the overflow
  uid, so the trial runs in a chroot whose own `/` belongs to the namespace's
  root. That trial passes the git binary explicitly, so the binary trust check
  (`trusted`) is not covered there; unit tests cover it.
