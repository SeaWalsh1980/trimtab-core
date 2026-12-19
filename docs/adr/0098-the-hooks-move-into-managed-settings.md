# 0098. The hooks move into managed settings

## Status

Proposed (draft). This changes a security control (SEC-7): where Claude Code
reads the trimtab hooks from, and which hooks, MCP servers and launch flags a
session may add. It needs the operator's authorisation in chat before it is
marked ready, and a by-hand check on one machine (below) before it is used on
a second.

It builds on `docs/opt-install.md` (PR #230): the install under a root-owned
`/opt/trimtab` and the locked `~/.claude`. It closes the gaps listed there
under "What the lock does not cover". No hook changes. `settings.base.json`
does not change, and neither does `bootstrap.sh`.

## Context

After `opt-install.sh` and `lock.sh`, the kernel refuses a session's writes to
the hooks, `settings.json` and the rules. That protects the files. It does not
stop a session from starting Claude Code without them. Each of these gaps
makes **new** sessions run without the guards:

1. **Renaming `~/.claude`.** The home directory is the user's, so
   `mv ~/.claude ~/.claude.old && mkdir ~/.claude` works. The new directory
   holds no `settings.json`, so it registers no hooks.
2. **`CLAUDE_CONFIG_DIR`** pointing at a fresh directory, or
   **`claude --settings <file>`**.
3. **A repository's `disableAllHooks: true`** in `.claude/settings.json` or
   `settings.local.json`. It turns user hooks off for sessions in that
   repository.
4. **Plugins.** `~/.claude/plugins/` stays the user's. An enabled plugin's
   hooks and scripts load from there, so editing an installed plugin runs that
   code in the next session.
5. **User-scope MCP servers in `~/.claude.json`.** That file is the user's. A
   server added there starts a process in the next session.

Claude Code's managed settings are the OS-level answer. A root-owned file at a
fixed system path holds the policy, and user, project, local and `--settings`
values cannot override it.

### What the Claude Code docs say

Read on 2026-12-16 from
[managed-settings](https://code.claude.com/docs/en/managed-settings.md),
[hooks](https://code.claude.com/docs/en/hooks.md),
[settings](https://code.claude.com/docs/en/settings.md),
[settings-reference](https://code.claude.com/docs/en/settings-reference.md),
[managed-mcp](https://code.claude.com/docs/en/managed-mcp.md) and
[plugins/org](https://code.claude.com/docs/en/plugins/org.md). Parts of
hooks.md and settings-reference.md (both long) were read only in summary.
Points that matter here and come from those parts are marked *(summary)*.

- **Location.** On Linux and WSL the files are
  `/etc/claude-code/managed-settings.json`, an optional
  `/etc/claude-code/managed-settings.d/*.json`, merged after it in
  alphabetical order, and `/etc/claude-code/managed-mcp.json`.
- **Precedence.** Managed first, then `--settings`, then local, project and
  user. In the docs' words: "Nothing in your own settings files or --settings
  overrides a managed key." The few exceptions only let a lower scope
  tighten something, such as `disableClaudeAiConnectors` or a lower
  `maxEffortLevel`.
- **Hooks merge.** "user, project, and local settings add their own hooks
  without removing managed ones."
- **`disableAllHooks`.** "Only managed settings can disable managed hooks."
  Set anywhere else, it disables project, local and in most cases user and
  plugin hooks, but managed hooks keep running.
- **`allowManagedHooksOnly: true`.** Managed hooks and in-process Agent SDK
  hooks run, and so do hooks from plugins that the managed `enabledPlugins`
  force-enables. Everything else is blocked: "user, project, and local
  hooks, hooks and mods from other installed plugins, and hooks declared in
  agent frontmatter". It also limits `statusLine` and `fileSuggestion` to
  managed settings, blocks other plugins' monitors, disables command-sourced
  plugins, blocks marketplace `headersHelper` commands, and stops `/goal`.
- **MCP.** A `managed-mcp.json` takes exclusive control: "users can't use the
  servers in .mcp.json and ~/.claude.json files or in plugins. They also
  can't add servers with the --mcp-config CLI flag." It also suppresses the
  claude.ai connectors unless managed settings set `allowAllClaudeAiMcps`.
  Some in-process servers (IDE, desktop) still load *(summary)*.
  `allowManagedMcpServersOnly: true` makes only the managed
  `allowedMcpServers` count. `deniedMcpServers` still merges from every
  source.
- **`disableSideloadFlags: true`** rejects `--plugin-dir`, `--plugin-url`,
  `--agents` and `--mcp-config` at startup.
- **Hook commands** run through `sh -c`, so `$HOME` in a command is expanded
  by the shell. A hook that cannot start, exits with any code other than 0 or
  2, or times out is a **non-blocking error**: the tool call goes ahead. The
  `onFailure: "block"` field (Claude Code v2.1.295 or later) makes that
  failure block the action instead.
- **A file that does not parse.** "Claude Code refuses to start and prints an
  error naming the source". A file only root can read is skipped, and the
  session starts without it.
- **Changes.** Managed files are "reloaded when a file changes". Direct
  edits to hooks are picked up by the file watcher *(summary)*.
- **Other admin sources.** Server-managed settings and MDM rank above the
  file. By default the highest-ranked source that delivers any key wins and
  the others are ignored. These machines use neither.
- **Not stated anywhere read:** that `CLAUDE_CONFIG_DIR` leaves the managed
  path alone. The path is a fixed system path and no page says the variable
  moves it, but this is checked by hand below rather than assumed.

## Decision

Add `scripts/opt/managed-settings.sh`. Run as the operator after `lock.sh`, it
writes two root-owned files, mode 0644, into `/etc/claude-code`, and reads
them back.

### `managed-settings.json`

```jsonc
{
  "allowManagedHooksOnly": true,
  "allowManagedMcpServersOnly": true,
  "disableSideloadFlags": true,
  "hooks": {
    "PreToolUse": [
      { "matcher": "Read|Grep|Edit|Write|MultiEdit|NotebookEdit|Bash",
        "hooks": [ { "type": "command",
                     "command": "\"/opt/trimtab/data/trimtab/core/<sha>/hooks/guard-paths.sh\"",
                     "timeout": 10,
                     "onFailure": "block" } ] },
      // ... every registration in the live settings.json, same order
    ],
    "SessionStart": [ /* the liveness check, now testing <sha>/hooks */ ]
  },
  "env": { "TRIMTAB_INSTANCE": "/opt/trimtab/instance",
           "TRIMTAB_SECRET_PATTERNS": "..." }
  // + any of the instance's policy keys (below)
}
```

- **Hooks** are copied from the live `settings.json`. Bootstrap has already
  merged and checked the base, instance and machine layers there: no
  registration dropped, no `HOOK_ALLOW_*`, no `disableAllHooks`. Every
  `"$HOME/.claude/hooks/"` becomes the physical hooks directory,
  `readlink -f ~/.claude/hooks`, which is under `/opt/trimtab` and root's.
  Copying `$HOME/.claude/hooks/` as written would close nothing, because
  renaming `~/.claude` would leave the managed hooks pointing at nothing, and
  a hook that cannot start does not block.
- **`onFailure: "block"`** goes on the five PreToolUse guards (`guard-paths`,
  `guard-bash`, `guard-security`, `guard-mcp`, `guard-github`). They already
  fail closed inside (ADR 0001). This makes Claude Code fail closed too when
  a guard cannot start, crashes or times out. The other hooks record, warn or
  classify, so they keep the default: their failure does not stop the
  session.
- **`env`** carries only the `TRIMTAB_*` keys. Managed `env` beats user `env`
  per variable, so a session's own config directory cannot repoint
  `TRIMTAB_INSTANCE`. No other key is copied. `HOOK_ALLOW_*` is never
  written, and the script refuses if any source names one.
- **`allowManagedHooksOnly: true`** closes gap 4 for hooks, and blocks the
  user-scope copies of the same hooks, which stay in `settings.json` (see
  Rollback). Without it every hook would run twice.
- **`disableAllHooks` is not set.** Left to the managed scope, which is the
  only scope that can turn managed hooks off. That closes gap 3.
- **`allowManagedMcpServersOnly: true`**, with **`managed-mcp.json`** (below),
  closes gap 5.
- **`disableSideloadFlags: true`** closes the launch flags that sit next to
  `--settings` in gap 2: a plugin or MCP config from a path the session
  writes.

The instance may add, in an optional root-owned
`managed.instance.json`, only `allowedMcpServers`, `deniedMcpServers`,
`allowAllClaudeAiMcps`, `enabledPlugins`, `strictKnownMarketplaces` and
`blockedMarketplaces`. Each one narrows what loads or names what may load. Any
other key is refused, so an instance cannot set `disableAllHooks` or turn
`allowManagedHooksOnly` off.

### `managed-mcp.json`

The instance's optional `managed-mcp.instance.json`, which must be exactly
`{"mcpServers": {...}}`, else `{"mcpServers": {}}`. The base names no server.

### Where the deployment comes from

The base names no deployment, and the public scrub rejects repository names
and home paths. So the script reads everything deployment-specific at run
time: the hooks directory from the link, the env from the generated
`settings.json`, and the policy and servers from the instance clone in
`/opt/trimtab/instance`. Its only fixed paths are `/opt/trimtab` and
`/etc/claude-code`.

### Refusals

The script writes nothing when any of these holds:

- `settings.json` is not root's;
- the hooks directory or any directory above it is not root's (`chain_safe`,
  as `lock.sh`), because a managed file that trusts files the operator owns
  protects nothing;
- a hook script it names is missing or not executable;
- a command still names `.claude/hooks` or `CLAUDE_CONFIG_DIR` after the
  rewrite;
- an instance file is not root's, sets a key outside the list, or does not
  parse;
- a source names `HOOK_ALLOW_*`.

It parses each file again before writing, because a file that does not parse
stops Claude Code from starting on the machine. It writes each file to
`<name>.new` and renames it into place, the MCP file first.

### Updates

The hooks path holds the base snapshot's sha, which changes when an update
moves the pin. `update.sh` now runs `managed-settings.sh` after it locks
again, whenever `managed-settings.json` exists. If that fails it says
**MANAGED SETTINGS ARE STALE** and exits 1. `--check` compares without writing.

### Rollback

`scripts/opt/managed-settings.sh --remove` deletes both files. Bootstrap keeps
writing the hooks into `~/.claude/settings.json`, so new sessions fall back to
today's behaviour, user-scope hooks included. To leave `/opt` as well, follow
the rollback in `docs/opt-install.md`.

## Before and after

| Gap | Before (lock only) | After (lock + managed settings) |
|---|---|---|
| `mv ~/.claude ~/.claude.old && mkdir ~/.claude` | new sessions have no hooks | the guards run from `/etc` and `/opt`. Rules, `CLAUDE.md` and skills are missing, and the SessionStart liveness check says `GUARDS OFF: missing ... rules bin CLAUDE.md`. That wording is wrong now, because the guards are on (see Consequences). |
| `CLAUDE_CONFIG_DIR=/tmp/x claude` | no hooks | the guards run (to be confirmed by hand). guard-paths protects `/tmp/x` as the config directory, and `/opt` and `/etc` are the kernel's. |
| `claude --settings f.json` | `f.json` may set `disableAllHooks` or its own hooks | it cannot override a managed key. Its hooks do not run. Its `disableAllHooks` does not reach managed hooks. |
| a repository's `disableAllHooks: true` | turns the guards off in that repository | has no effect on the guards |
| a repository's or the user's own hooks | run | blocked |
| an edited plugin's hooks, monitors or agent-frontmatter hooks | run | blocked, unless the instance force-enables the plugin |
| `--plugin-dir`, `--plugin-url`, `--agents`, `--mcp-config` | load what they name | Claude Code refuses to start |
| a server in `~/.claude.json` or a project's `.mcp.json` | starts | does not load. `claude mcp add` fails. |
| a guard that cannot start or times out | the tool call goes ahead | the tool call is blocked |
| a session writes `/etc/claude-code/*` | n/a | EACCES, because the directory and files are root's |

## What breaks for the operator

From the docs above. None of this was observed in a running session.

- **Your own hooks** in `~/.claude/settings.json`, any project's
  `.claude/settings*.json` or a plugin do not run. To add one, put it in the
  instance's settings, then run `update.sh`.
- **The status line** from user settings is no longer read: under
  `allowManagedHooksOnly`, `statusLine` and `fileSuggestion` come from
  managed settings only. `/goal` cannot run.
- **MCP.** Servers in `~/.claude.json` and `.mcp.json`, plugin servers, and
  the claude.ai connectors are gone. Adding a server fails with "enterprise
  MCP configuration is active and has exclusive control over MCP servers".
  To keep any, list them in the instance's `managed-mcp.instance.json`. To
  keep the claude.ai connectors, set `allowAllClaudeAiMcps: true` in
  `managed.instance.json`, optionally with `allowedMcpServers` naming which
  ones. The desktop app's own in-process servers are stated to still load
  *(summary)*. Check them by hand.
- **Plugins.** Plugin hooks and monitors stop unless the instance
  force-enables the plugin in `enabledPlugins`. Command-sourced plugins are
  disabled. Skills and commands from plugins still load. Their scripts run
  through Bash, which the guards see.
- **`disableAllHooks`** in your own settings no longer turns the guards off.
  To debug without them, run `managed-settings.sh --remove` (sudo), then put
  them back with `managed-settings.sh`.
- **Launch flags.** `--plugin-dir`, `--plugin-url`, `--agents` and
  `--mcp-config` make Claude Code refuse to start.
- **A guard bug now blocks.** A guard that crashes, hangs past its timeout or
  is missing blocks every tool call it matches, instead of letting it
  through. That is the intent. The way out is `--remove`.
- **The whole machine.** Managed settings apply to every account on the
  machine, root included, and to the desktop app's Code tab. Another account
  gets the operator's guards, with `TRIMTAB_INSTANCE` pointing at
  `/opt/trimtab/instance`.
- **sudo per update.** `update.sh` already asks for it. The refresh adds two
  `install` and two `mv` steps.
- **A broken file stops every session on the machine.** The script parses
  what it writes. Only a hand edit of `/etc/claude-code` can break it.
- **Version floor.** `onFailure` needs Claude Code v2.1.295 or later. The
  docs do not say what an older version does with the field. Assume it is
  ignored, so the guard hooks fail open on start failure, as they do today.

## What is still not covered

- **Rules and doctrine** live in `~/.claude/CLAUDE.md` and `rules/`, so a
  renamed config directory loses them. Claude Code also reads a managed
  `CLAUDE.md` from `/etc/claude-code/`. Putting the doctrine there is a
  separate change.
- **Permission rules** still merge from user and project settings.
  `allowManagedPermissionRulesOnly` would end that. It would also break
  "Yes, and don't ask again", so it is not proposed.
- **`--dangerously-skip-permissions`.** The hooks still run under it.
  `permissions.disableBypassPermissionsMode` could forbid the mode. That is
  left to the operator.
- **`HOOK_ALLOW_*`** exported into a nested `claude` that a session starts.
  This is unchanged from today. Pinning the keys empty in managed `env` would
  remove the operator's own overrides, so it is not done.
- **Another Claude Code binary**, or one older than the managed keys it
  ignores. The kernel cannot tell which program reads `/etc`.
- **Server-managed settings or MDM** would replace this file under the
  default first-wins rule. These machines have neither. If one is ever added,
  set `managedSourcesBehavior` or move the policy there.

## Testing

`tests/opt-managed-tests.sh` needs no sudo and touches no real `/etc`,
`/opt` or `~/.claude`. It runs in a private user namespace, as
`tests/opt-lock-tests.sh` does (`unshare --map-auto --map-root-user
--mount`), with `/tmp` a fresh tmpfs, and with the real `~/.claude`,
`~/.local/share/trimtab`, `/opt` and `/etc` remounted read-only. The managed
directory is a sandbox path, named through `TRIMTAB_MANAGED_DIR`. `lib.sh`
honours that variable only with `TRIMTAB_OPT_TEST=1`, and names it in a
warning otherwise, like the other test overrides. The test builds a locked
layout directly (the snapshot's hooks are this checkout's, and
`settings.json` is `settings.base.json` plus an env), then checks:

- the script refuses on an unlocked install and creates nothing;
- it installs root's files, mode 0644, in a root 0755 directory;
- every hook is rewritten to the snapshot, none names `.claude/hooks`, and
  every script named exists;
- exactly the five guards carry `onFailure: "block"`;
- the env is cut to `TRIMTAB_*`, the three policy keys are true and
  `disableAllHooks` is absent;
- the operator can read both files and cannot append, delete, rename the
  directory or add a drop-in;
- a re-run writes nothing, and `--check` agrees;
- it refuses an instance policy that sets `disableAllHooks` or
  `allowManagedHooksOnly`, and a policy file that is not root's;
- an allowed policy and the instance's MCP servers reach the files;
- it refuses a `HOOK_ALLOW_*`, a missing hook script, a hook still naming the
  config directory, and an operator-owned hooks directory, leaving the
  managed file as it was;
- outside test mode, `TRIMTAB_MANAGED_DIR` is ignored and named;
- `update.sh`, with a shim that moves to a new snapshot, rewrites the
  managed hooks to the new sha. A refused refresh fails the update with
  **MANAGED SETTINGS ARE STALE**. With no managed file, it creates none.

It cannot run Claude Code. On one machine, after `lock.sh`,
`managed-settings.sh` and `smoke-test.sh`, the operator checks by hand, in
new sessions:

1. `/hooks` lists every trimtab hook as managed, under
   `/opt/trimtab/data/trimtab/core/<sha>/hooks`, once only.
2. A call a guard refuses is still refused.
3. `CLAUDE_CONFIG_DIR=$(mktemp -d) claude`: the same call is still refused.
   This is the check for the point the docs leave open.
4. In a scratch repository with `.claude/settings.json` set to
   `{"disableAllHooks": true}`: still refused.
5. `claude mcp add` fails. The servers and connectors the operator needs are
   listed in `/mcp`.
6. Temporarily make one guard non-executable (`sudo chmod -x`): its tool
   calls are blocked, not allowed. Restore it.
7. `claude --plugin-dir /tmp` refuses to start.

## Options considered

- **Keep `$HOME/.claude/hooks/` in the managed commands.** Rejected. Renaming
  `~/.claude` would leave every managed hook missing, and a missing hook does
  not block unless `onFailure` says so. Even then, every call would be
  blocked with no guard running, which is a denial of service rather than
  enforcement.
- **A stable link, `/opt/trimtab/hooks -> data/.../<sha>/hooks`**, so the
  managed file never changes on update. It is simpler to keep in step. But
  it is one more path that `opt-install.sh`, `lock.sh` and the smoke test
  must own, and updates already run as root. Possible later.
- **Have `bootstrap.sh` write the managed file.** Rejected. Bootstrap runs as
  the operator and never asks for sudo, and the file would have to be
  root's. The `/opt` scripts already own every privileged step.
- **Drop the hooks from the user `settings.json`.** Rejected for now. They
  make `--remove` a complete rollback, and `allowManagedHooksOnly` already
  stops them running twice.
- **`strictPluginOnlyCustomization`.** It would block user and project
  skills, agents, hooks and MCP servers outright. That is broader than the
  gaps and would remove the operator's own skills. Not proposed.

## Consequences

- Gaps 1 to 5 in `docs/opt-install.md` move from "not covered" to covered for
  the hooks, with the remaining holes listed above. That doc points here.
- The SessionStart liveness check still tests `$HOME/.claude/rules`, `bin`
  and `CLAUDE.md`. After a rename it reports "GUARDS OFF" while the guards
  run. The message errs toward caution. Rewording it is a change to
  `settings.base.json`, outside this record.
- guard-paths keeps refusing writes that name `~/.claude`, `~/.claude.json`
  and a repository's `.claude/settings*.json` (ADR 0097, in draft PR #233). Those refusals
  become defence in depth rather than the only line.
- `update.sh` exits 1 if the refresh fails. The install is still locked then,
  and the managed file still names the previous snapshot. Bootstrap's
  retention keeps the current and the previous snapshot, so those hooks are
  still on disk and the guards still run, one version behind. A second update
  with the refresh still failing deletes that snapshot. Then the guards block
  every call they match (`onFailure`), and the other hooks fail without
  blocking, until the refresh succeeds or `--remove` runs.
