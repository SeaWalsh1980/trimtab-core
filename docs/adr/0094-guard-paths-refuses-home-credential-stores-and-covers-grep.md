# 0094. guard-paths refuses the home directory's credential stores and covers Grep

## Status

Accepted (2026-12-16). The operator authorised it in an interactive session as
item T1 (guard-paths), part of a plan that cuts the guards down to what
prompt injection and MCP can actually misuse. This record tightens
guard-paths: it adds paths and a tool, and relaxes nothing.

## Context

The operator's machines hold no API keys and no `.env` files (checked on both
dev machines on 2026-12-16). What they do hold is:

- the Claude login (`~/.claude/.credentials.json`);
- the bot's GitHub token (keyring; `~/.config/gh/hosts.yml`);
- GCP credentials for a read-only bot account (`~/.config/gcloud`);
- a private SSH signing key (`~/.ssh`).

Claude Code's own `~/.claude.json` holds MCP server settings, which can carry
keys in `env`, along with account details. The desktop app's
`~/.config/Claude/` holds cookies, tokens and a device id. The operator sees
prompt injection and MCP as the threats that remain, and reading a store,
then sending it somewhere, is the plainest thing an injected instruction can
do.

Before this record, guard-paths refused `~/.ssh/*`, `~/.gnupg/*`,
`~/.config/gcloud/*` and `*credentials*.json`, but had four gaps:

1. `~/.claude.json`, `~/.config/gh/`, `~/.git-credentials`, `~/.aws/`,
   `~/.kube/`, `~/.docker/config.json`, keyrings and `~/.config/Claude/`
   were not refused at all.
2. Only paths *inside* a protected directory were refused, never the
   directory itself, so `grep -r k ~/.ssh` printed the key.
3. The Grep tool was not registered: its matcher was
   `Read|Edit|Write|MultiEdit|NotebookEdit|Bash`. `Grep` with
   `path: ~/.config/gh` read the token unchecked.
4. A search rooted *above* a store (`path: ~`) reads it, although no path in
   the call names it.

## Decision

1. Add these to `deny_dirs`: `~/.config/gh`, `~/.aws`, `~/.kube`,
   `~/.azure`, `~/.password-store`, `~/.local/share/keyrings` (each as the
   directory and everything in it), and `~/.docker/config.json`. Add the
   bare directory form of `~/.ssh`, `~/.gnupg` and `~/.config/gcloud`.
   Like every entry there, they match at any depth.
2. Add `.claude.json`, `.claude.json.backup*` and `.git-credentials` to
   `deny_names`.
3. Refuse the desktop app's directory, `~/.config/Claude/` (either case),
   except `side-session-notes/`, where sessions leave notes for each other.
   The exception:
   - lives in its own check, so it can reach no other list;
   - refuses a `.` or `..` component;
   - refuses a path that exists but resolves outside `side-session-notes/`,
     such as a planted link.
4. Register guard-paths for Grep and treat Grep as a read: the control-plane
   and harness *write* checks skip it as they skip Read. The deny lists
   apply to it. Glob stays unregistered: it lists names and reads no file.
5. Refuse a Grep whose root is a store, holds one, or is `/`. The root is
   its `path`, or the working directory when it has none.

`settings.base.json`, the enforcement manifest's two guard-paths entries
and the registration test move to the new matcher together, because the
enforcement gate compares the manifest with `settings.json` exactly.

## Consequences

- An injected instruction can no longer read any of these stores through
  Read, Grep, Edit, Write or a Bash command that names them.
- A Grep from the home directory, or with `path` set to `~`, `~/.config` or
  `/`, is refused. Search a project directory instead.
- Bash can still reach a store through a path the guard never sees: a
  variable, `$(find ~ -name hosts.yml)`, or a recursive reader given `~`
  (`grep -r token ~`). A path guard cannot close that (ADR 0039's residual).
  This record narrows the easy routes.
- `gh auth token` prints the GitHub token without reading a file. That is
  guard-bash's concern, not this guard's.

## Alternatives rejected

- **Deny reads with file permissions** (`chmod 600` already applies, or
  root ownership): Claude Code runs as the user and must read
  `~/.claude.json` and `.credentials.json` itself, so the operating system
  cannot refuse them to tool calls alone. Only a hook sees which tool asks.
- **Claude Code's own `permissions.deny` rules** (the instance already
  denies `Read(~/.ssh/**)` and `Read(~/.config/gcloud/**)`): they bind the
  Read tool only, not Bash or Grep, and a session's settings can widen them.
  The hook covers every registered tool in one place.
- **Registering Glob too:** it returns file names, not contents. Refusing
  it would block routine listing for no gain.
- **Refusing all of `~/.config/Claude/`, notes included:** it would break
  side sessions' hand-over notes, which the operator relies on.
