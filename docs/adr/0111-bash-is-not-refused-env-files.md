# 0111. guard-paths does not refuse env files in Bash

## Status

Accepted when the pull request that carries it merges. It loosens a security
control, by the operator's decision. It replaces, for `.env` only, the rule in
ADR 0097 that `cat .env` stays refused. ADR 0108's inspector is unchanged.

## Context

The Bash scan checks every word of a command, not only file operands. `.env`
and `.key` are common words in commands that open no such file: a commit
message, a grep pattern, a jq filter. Each was refused, and sessions lost many
ordinary commands to it. The operator's machines hold no `.env` files
(ADR 0094).

## Decision

1. In the Bash scan, `.env`, `.env.*` and a file named exactly `.key` are not
   refused.
2. Every other entry stays refused in Bash: `server.key`, `*.pem`, SSH keys,
   credentials files and the credential-store directories. A name that also
   matches one of those, such as `.env.pem` or `secrets/.env`, stays refused.
3. The file tools (Read, Grep, Edit, Write, MultiEdit, NotebookEdit) refuse
   env files and `.key` as before.

## Consequences

- **A session can read, copy or overwrite any `.env` file with Bash, on every
  machine and in every project that uses this base.** This includes plan runs.
  The file tools' refusal is then a reminder, not a barrier. A machine that
  holds real values in a `.env` file should not take this version.
- A file named exactly `.key` is not protected in Bash.
- Prose or code naming another protected pattern, such as `x.key`, is still
  refused.
