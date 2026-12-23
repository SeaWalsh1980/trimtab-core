# 0111. In Bash, guard-paths refuses only the login stores

## Status

Accepted when the pull request that carries it merges. It loosens a security
control, by the operator's decision. It narrows ADR 0097 decision 1 (every tool
keeps the deny lists) for Bash. ADR 0108's inspector is unchanged.

## Context

The Bash scan checks every word of a command, not only file operands. The names
of a project's secret files are common words in commands that open no such
file: a commit message, a jq filter (`.[].key`), a listing of `src/secrets/`,
`cat .git/config`. Each was refused, and sessions lost many ordinary commands,
and the tokens spent working around them, to files that do not exist: the
operator's machines hold no `.env` files or project keys (ADR 0094).

They do hold logins: Claude's, and on the dev machines the bot's GitHub token,
an SSH signing key and a read-only GCP account (ADR 0097).

## Decision

1. In the Bash scan these are not refused: `.env`, `.env.*`, `*.pem`, `*.key`,
   `*.p12`, `*.pfx`, `*.jks`, `service-account*.json`, `*credentials*.json`,
   `secrets/` and `.git/`.
2. Bash is still refused the login stores: `~/.ssh`, `~/.gnupg`,
   `~/.config/gh`, `~/.config/gcloud`, `~/.aws`, `~/.kube`, `~/.azure`, the
   other directories of ADR 0094, `id_rsa` and its kind, `.netrc`, `.pgpass`,
   `.git-credentials`, `.claude.json` and `.credentials.json`. A path matching
   both lists is refused.
3. The guard-disabling checks and the control-plane scan are unchanged.
4. The file tools (Read, Grep, Edit, Write, MultiEdit, NotebookEdit) keep every
   entry.

## Consequences

- **A session can read, copy or overwrite any project secret file with Bash, on
  every machine and in every project that uses this base**, plan runs included.
  A machine that holds such files should not take this version.
- Bash can write `.git/hooks` and `.git/config`, which run code on later git
  commands. `git config` could already do so.
- Prose naming a login store (`~/.ssh`, `id_rsa`) is still refused.
