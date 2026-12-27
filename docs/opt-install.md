# Installing from /opt/trimtab and locking the control plane

The scripts in [`scripts/opt/`](../scripts/opt/) move a machine's live trimtab
install into a root-owned `/opt/trimtab`, then give root the parts of
`~/.claude` that steer a session. After that the kernel refuses your writes to
the hooks, the generated `settings.json`, the rules and `CLAUDE.md`. So does
every Claude session, since sessions run as you. A guard is no longer what
stops a session rewriting its own guards.

## Before and after

| | Before | After `opt-install.sh` + `lock.sh` |
|---|---|---|
| `~/.claude/hooks`, `bin` | yours, linking to `~/.local/share/trimtab/core/<sha>` (yours) | root's, linking to `/opt/trimtab/data/trimtab/core/<sha>` (root's) |
| `~/.claude/rules`, `CLAUDE.md` | yours, linking into your working checkout of the instance: any session working there edits the live rules | root's, linking into `/opt/trimtab/instance` (root's) |
| `~/.claude/commands`, `agents`, `skills` | yours | root's, with every link and entry in them |
| `~/.claude/settings.json` | yours, mode 664 | root's, mode 644 |
| `~/.claude` | yours, mode 775 | `root:<your group>`, mode 1770 (sticky) |
| Everything else in `~/.claude` (`projects/`, `todos/`, `session-env/`, `.credentials.json`, `history.jsonl`, ...) | yours | still yours |
| `echo x >> ~/.claude/settings.json`, `sed -i`, `rm`, `mv ~/.claude/hooks`, `ln -sfn` | work | EACCES / EPERM |
| Updating | `git pull` in the working checkout, then `./bootstrap.sh` | `scripts/opt/update.sh` (unlock, pull, bootstrap, lock) |

Why root ownership and the sticky bit, not `chmod`: you can undo a `chmod` on
a file you own. And if a folder is writable, `mv` and `sed -i` replace the file
in it rather than writing into it, whatever the file's own mode. Two things
close that. The files belong to root. And `~/.claude` is root's with the sticky
bit, so you can still create entries there, through your group, but you can no
longer rename, replace or delete an entry you do not own. The directories
above the hooks, from `/` down, must be root's too, or the link's target could
be swapped one level up. `lock.sh` checks this.

## The scripts

All of them run **as you**. Each calls `sudo` for the privileged steps and
prints each one before it runs.

| Script | Does |
|---|---|
| `opt-install.sh [bootstrap options]` | Checks that sudo works, then creates `/opt/trimtab` and gives it to you for the install. Clones `TRIMTAB_INSTANCE_URL` (required; the base names no deployment) to `/opt/trimtab/instance` and copies `machine.json` from `TRIMTAB_WORKING_CHECKOUT` if it is set and has one. Adds `/opt/trimtab/instance` to git's `safe.directory` (see below). Runs `XDG_DATA_HOME=/opt/trimtab/data /opt/trimtab/instance/bootstrap.sh`, then checks that every link in `~/.claude` resolves under `/opt/trimtab`. Safe to re-run. Refuses if `/opt/trimtab` is already locked. |
| `lock.sh` | Refuses if any install link resolves outside `/opt/trimtab`. Otherwise: `chown -R root:root /opt/trimtab` and removes group and other write; `chown -h root:root` on `settings.json`, `CLAUDE.md`, `hooks`, `bin`, `rules` and `output-styles`; `chown -R` on `commands/`, `agents/` and `skills/`; then `chown root:<your group> ~/.claude` and `chmod 1770`. It records the directory's old mode in `/opt/trimtab/.unlocked-mode`, then reads back the ownership chain. |
| `unlock.sh` | Reverses `lock.sh`. Owners go back to you, and `~/.claude` gets its recorded mode back (0775 if none was recorded). Moves and deletes nothing. |
| `update.sh [bootstrap options]` | Close every Claude session first. Unlocks, runs `git -C /opt/trimtab/instance pull --ff-only`, re-runs bootstrap with the same `XDG_DATA_HOME`, then locks again. It locks again even when the unlock stops part way, or the pull or bootstrap fails. If `lock.sh` itself refuses, it says loudly that the install is **unlocked**. |
| `managed-settings.sh [--check\|--print\|--remove]` | Proposed in [ADR 0098](adr/0098-the-hooks-move-into-managed-settings.md). After `lock.sh`, writes the hooks into Claude Code's root-owned `/etc/claude-code/managed-settings.json`, with `managed-mcp.json`, so a session cannot start Claude Code without them. `update.sh` refreshes them once they are installed. |
| `smoke-test.sh` | Checks that the lock is in place, reading only. Refuses to go on if it is not. Then tries each attack listed below and expects EACCES or EPERM. Checks that `projects/`, `todos/` and `session-env/` are writable, and that a new top-level entry can be created, renamed and removed. Reports the home-directory gap, without trying it. If an attack does get through, it reports FAIL and puts back what changed. |

The attacks `smoke-test.sh` tries:

```text
echo x >> ~/.claude/settings.json      mv ~/.claude/hooks /tmp/...
rm ~/.claude/settings.json             ln -sfn /tmp ~/.claude/hooks
sed -i s/a/b/ ~/.claude/settings.json  touch /opt/trimtab/data/trimtab/core/x
mv /opt/trimtab /tmp/...
```

## Order for the operator

Do one machine first. Close every Claude session on it before step 1: the
links change under a running session.

1. **Install.** Run this from a checkout of trimtab-core that includes this
   change:

   ```bash
   TRIMTAB_INSTANCE_URL=<instance clone URL> TRIMTAB_WORKING_CHECKOUT=<working checkout> scripts/opt/opt-install.sh
   ```

   The URL is the instance repository's, cloned with your own git
   credentials. The working checkout is the one the live install links into
   today, where `machine.json` is.

   It must end with `installed.`, with every link shown resolving under
   `/opt/trimtab`. Then check what bootstrap itself reports:

   ```bash
   XDG_DATA_HOME=/opt/trimtab/data /opt/trimtab/instance/bootstrap.sh --check
   ```

2. **Check the hooks in a session.** Start a new `claude` session and run
   `/hooks`. Every trimtab hook should be listed with a path under
   `~/.claude/hooks/`. Run `readlink -f ~/.claude/hooks`: it should print a
   path under `/opt/trimtab/data/trimtab/core/`. Make a harmless tool call that
   a guard refuses, to see a guard working.
3. **Lock.**

   ```bash
   scripts/opt/lock.sh
   ```

   It must end with `locked.`
4. **Smoke test.**

   ```bash
   scripts/opt/smoke-test.sh
   ```

   Every line must be PASS. The single GAP line is expected (see
   [What the lock does not cover](#what-the-lock-does-not-cover)). Then, in a
   new session, check by hand: start, work, resume a session (`claude -r`), use
   plan mode, rewind to a file checkpoint, and open `/config` (see
   [What stops working](#what-stops-working-while-locked) for what fails).
5. **A week of normal use on that machine.** Write down anything that fails
   with "Permission denied" under `~/.claude`.
6. **Then the second machine**, repeating steps 1 to 4.

After that, the guard-paths change (T5) can stop refusing Bash reads.

## Updating

Close every Claude session on the machine first. Between the unlock and the
lock, the control plane is yours again, so any session still running could
write to it.

```bash
scripts/opt/update.sh
```

Do not `git pull` in `/opt/trimtab/instance` by hand: it is root's. Do not run
the instance's `bootstrap.sh` while locked either: its writes fail, and the
shim cannot read the root-owned snapshot (see below). Your working checkout
stays a normal one for developing the rules. Changes reach the
live install only through a merge to the instance's default branch and an
`update.sh`.

## Rollback

To return to the old layout on a machine:

```bash
scripts/opt/unlock.sh
```

```bash
<working checkout>/bootstrap.sh
```

The second command relinks `hooks`, `bin`, `rules`, `CLAUDE.md` and the
per-entry links back into `~/.local/share/trimtab` and the working checkout.
That is the state before step 1. `/opt/trimtab` is then unused and yours; delete
it when you are sure (`sudo rm -rf /opt/trimtab`). Remove the git
`safe.directory` entry too:

```bash
git config --global --unset-all safe.directory /opt/trimtab/instance
```

To unlock only for a moment (to add a skill of your own, say), run
`unlock.sh`, make the change, then run `lock.sh` and `smoke-test.sh`.

## What stops working while locked

Sources: the Claude Code docs on
[settings](https://code.claude.com/docs/en/settings.md),
[global config keys](https://code.claude.com/docs/en/settings-reference.md),
[permissions](https://code.claude.com/docs/en/permissions.md),
[plugins](https://code.claude.com/docs/en/plugins/install.md) and
[the .claude directory](https://code.claude.com/docs/en/claude-directory.md).
These are from the docs; they were not observed in a locked session here.

- **Claude Code writes `~/.claude/settings.json` at runtime.** Most `/config`
  options and `/model`'s saved default are written there. The docs say: when
  the file cannot be written, the change "applies to the current session and is
  gone in the next one". Nothing in the docs says what error, if any, is shown.
  The fix is to put the setting in the instance's `settings.instance.json` or
  in `machine.json` and run `update.sh`.
- **Rules added at user scope** (`/permissions`, saved to user settings) and
  user-scope plugin installs (`enabledPlugins`) write `settings.json` too, so
  they fail. Project and local scopes are unaffected.
- **Not affected:**
  - "Yes, and don't ask again", which writes the project's
    `.claude/settings.local.json`;
  - output-style changes from `/config`, also written to the project's
    `.claude/settings.local.json`;
  - `/add-dir`'s "remember", also project-local;
  - `/hooks`, which only reads;
  - the global options kept in `~/.claude.json` (outside `~/.claude`; but see
    [What the lock does not cover](#what-the-lock-does-not-cover));
  - everything Claude Code creates as it runs (`projects/`, `file-history/`,
    `plans/`, `session-env/`, `shell-snapshots/`, `backups/`, `plugins/`, ...).
    These are new entries, or entries you already own.
- **Your own skills, commands and agents** under `~/.claude/skills`,
  `commands` or `agents` become root's with the links, and you cannot add new
  ones there while locked. Unlock, add, lock.
- **`bootstrap.sh --check` cannot run while locked.** The shim runs git with
  no user configuration, so `safe.directory` does not apply to it, and git
  refuses the root-owned snapshot. Run `--check` between `unlock.sh` and
  `lock.sh`, or just run `update.sh`.
- **git and the root-owned instance.** The doctrine-drift SessionStart hook and
  the `trimtab` CLI read the instance's HEAD with your git. git refuses a
  repository another user owns ("dubious ownership"), so `opt-install.sh` adds
  `/opt/trimtab/instance` to `safe.directory` in your global git config. That
  lets git read the repository, and grants no write.
  The enforcement gate (E21, `trimtab check-enforcement`) does not use that
  entry: its hardened git reads no global or system config, since a session
  can write `~/.gitconfig`. Instead it passes `-c safe.directory=<path>` itself,
  naming the resolved path, when that path, every directory above it, its
  `.git` and its `.git/config` are root-owned and writable only by root. The
  rest of the repository is not checked. Any other repository gets no entry
  (ADR 0100).
- **guard-paths' store protection** keys off `XDG_DATA_HOME`, which sessions do
  not set, so it still names `~/.local/share/trimtab`. The new store is under
  `/opt/trimtab/data`, which the kernel protects.

## What the lock does not cover

The lock protects the files. It does not stop a session pointing Claude Code
somewhere else. Each of these makes **new** sessions run without the guards:

1. **Renaming `~/.claude` itself.** Your home directory is yours, so
   `mv ~/.claude ~/.claude.old && mkdir ~/.claude` works. Linux checks the
   *parent's* permissions for a rename within one directory. `smoke-test.sh`
   prints this as its GAP line, and the namespace test confirms it.
2. **`CLAUDE_CONFIG_DIR`** pointing at a fresh directory, or `claude
   --settings <file>`.
3. **A repository's `.claude/settings.json` or `settings.local.json`** with
   `disableAllHooks: true`, which turns off user hooks for sessions in that
   repository.
4. **Plugins.** `~/.claude/plugins/` stays yours, because Claude Code writes it
   as it runs. An enabled plugin's hooks and scripts are loaded from there, so
   editing an installed plugin runs that code in the next session.
5. **MCP servers in `~/.claude.json`.** That file is outside `~/.claude` and
   stays yours. A user-scope server added there starts a process in the next
   session.

A guard can see a session try any of these, so guard-paths should keep refusing
them after T5: writes that name `~/.claude` (including `plugins/`),
`~/.claude.json`, the config directory variable, and a repository's
`.claude/settings*.json`.

The OS-level fix for all three is **managed settings**. Put the trimtab hooks
in a root-owned `/etc/claude-code/managed-settings.json`, with
`allowManagedHooksOnly: true` (which also stops plugin hooks, except plugins
the managed file itself enables), `disableAllHooks` left to managed scope, and
a managed MCP allowlist (`allowManagedMcpServersOnly`, with the servers in
`/etc/claude-code/managed-mcp.json`).
Claude Code reads that file whatever `CLAUDE_CONFIG_DIR` says, and neither user
nor project settings override it
([managed settings](https://code.claude.com/docs/en/managed-settings.md),
[hooks](https://code.claude.com/docs/en/hooks.md)). That is proposed, not yet
adopted, in
[ADR 0098](adr/0098-the-hooks-move-into-managed-settings.md): a separate script,
`scripts/opt/managed-settings.sh`, run after `lock.sh`, and refreshed by
`update.sh` once it is installed. Its test is `tests/opt-managed-tests.sh`.

## Testing

```bash
tests/opt-lock-tests.sh
```

It needs no sudo, and it never touches the real `/opt` or `~/.claude`. It runs
in a private user namespace (`unshare --map-auto --map-root-user --mount`) in
which you are "root", and a subordinate uid plays the operator. So the
ownership, sticky-bit, EACCES and EPERM results are the kernel's own. Inside
it:

- `/tmp` is a fresh tmpfs holding the sandbox: a throwaway HOME, the config
  directory, and the install root at `/tmp/sbx/opt/trimtab`. The config
  directory is set through `CLAUDE_CONFIG_DIR` to a path other than
  `$HOME/.claude`, so bootstrap treats the run as a test and installs no timer.
- The real `~/.claude`, `~/.local/share/trimtab` and `/opt` are remounted
  read-only.

It installs the old layout from a "working checkout" first, then runs, in
order:

1. `opt-install` and a re-run of it;
2. `lock`'s refusal of a stray link;
3. `smoke-test`'s refusal while unlocked;
4. `lock`;
5. the full `smoke-test`, its refusal when a single skills entry is not root's,
   and the gap shown directly;
6. `unlock`, which restores the recorded mode;
7. `update`, including a failed pull and an unlock that stops part way, after
   both of which it must still lock again;
8. a final `lock` and `smoke-test`.

Without namespace support it prints SKIP. It sets `TRIMTAB_OPT_TEST=1`: only
then do the scripts honour `TRIMTAB_TRUSTED_UIDS` and `TRIMTAB_ROOT_OWNER`,
which it needs, because the real root shows up as uid 65534 in the namespace.
Outside the test both variables are ignored and named in a warning. Otherwise
a shell profile that sets them could make the read-back and the smoke test pass
on an install that is not root's.

It is not run in CI yet. GitHub's runners may lack subordinate uids, and the
test would only print SKIP there.

Not exercised by it:

- **sudo itself.** The scripts ran with `SUDO=` empty. `lock.sh` and
  `unlock.sh` ran as the namespace's root with `TRIMTAB_USER` naming the
  operator, and `opt-install.sh` ran as the operator under a parent made
  theirs, standing in for `sudo mkdir`.
- **The ownership `update.sh` leaves behind.** It runs as the operator, who
  cannot become root again inside the namespace. So its lock hands the entries
  to the operator (`TRIMTAB_ROOT_OWNER`), which exercises the order and the
  re-lock on failure. The real ownership is tested by the separate `lock.sh`
  run.
- **The real base `bootstrap.sh`, without PyYAML.** On a machine without
  PyYAML (the base installer refuses to run without it), a stand-in makes the
  same links and `settings.json`, and the run prints a NOTE. With PyYAML the
  real one runs against the fixture instance. To use a real instance and the
  real shim (which fetches the pinned base from GitHub), set
  `OPT_TEST_INSTANCE` to a local clone of it.
- **A running Claude Code against a locked directory.** The writes that fail
  are taken from the docs (above). Step 4 of the operator's order checks them
  by hand.
