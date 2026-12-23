# 0097. guard-paths leaves the locked control plane to the OS and the harness to the rulesets

## Status

Accepted on merge. The operator authorised it in chat as item T5
(guard-paths), part of the plan that cuts the guards down to what prompt
injection and MCP can actually misuse. This change to a security control
relaxes guard-paths. It must not merge until the operator confirms that
`scripts/opt/lock.sh` and `scripts/opt/smoke-test.sh` (items T3 and T4,
PR #230) have run on both dev machines: until then a session's shell can
write the live control plane, and this record removes the only check that
stopped it.

Narrows ADR 0002 (the control plane is no longer refused to an interactive
session's shell) and ADR 0039 (layer 1, the repository harness, binds an
autonomous plan run only). Supersedes the read classifier proposed as ADR
0092 in PR #221, which is closed unmerged. ADR 0094's deny lists, ADR 0041's
and ADR 0063's plan-run layers, and ADR 0011's guard-security are unchanged.

Amended by [ADR 0063](0063-the-plan-run-enforcement-gate.md) Amendment 5: in a
run, the installed `bin/trimtab` that begins E21's report command is left out
of every Bash path scan (decision 5's, the deny lists and the guard-disabling
one); its arguments are still scanned.

Changes base expectations of the guard matrix: 81 guard-paths cases that were
refused now pass in an interactive session. 79 of them have a twin in an
autonomous run that is still refused; the other 2 are the old routine probes,
replaced by a new one (decision 6). The CI step that runs the base branch's
matrix against this change is red by design.

## Context

**The principle being removed.** Since ADR 0002, guard-paths has refused any
Bash command that *names* a protected path, reads included: telling a read
from a write is semantic detection, and the verb surface (`sed -i`, `tee`,
`>`, `python3 -c`, ...) is open-ended, so the guard matched nouns. ADR 0039
applied the same rule to each repository's harness (`.claude/`, `CLAUDE.md`,
`.github/`, CODEOWNERS, the scanner exemption lists, the authorised plans),
and added glob expansion so `CLAUDE*` or `.c*/hooks/x` could not slip past.

**What that cost.** A replay of 3,511 guard-paths refusals from the two dev
machines (23 Aug to 16 Dec 2026) broke down as:

- 58% the repository harness;
- 29% the live control plane (`~/.claude`);
- 10% secret files.

Most were reads: `cat` of a rule, `grep -rn` over `.claude`, `ls .github`.
A read of these files protects nothing: they hold no secrets, and the Read
and Grep tools were always allowed to read them.

**The threat model now.** Machine checks on 2026-12-16 found no API keys and
no `.env` files. The credentials left are the Claude login, the bot's `gh`
token in a keyring, a read-only GCP bot account and an SSH signing key. ADR
0094 (T1) refuses reading those stores to every tool. The operator sees the
real threats as prompt injection and MCP: an injected instruction that reads
a credential and sends it out, or one that switches the guards off so a
later session runs without them.

**What now protects the harness and the control plane.**

- *The repository harness reaches main only through a pull request.* Every
  repository the bot writes to has a main ruleset requiring a PR, with no
  bypass actors, and the merge-authority check (ADR 0043) requires the
  operator's approval for harness paths. A session that edits `CLAUDE.md` on a
  branch changes nothing until the operator merges it.
- *The control plane is root-owned.* T3/T4 (PR #230) install the live base and
  instance under a root-owned `/opt/trimtab`, root-own `settings.json`,
  `CLAUDE.md` and the `hooks`, `bin`, `rules`, `output-styles`, `commands`,
  `agents` and `skills` entries of `~/.claude`, and make `~/.claude`
  `root:<operator group>` with mode 1770. The sticky bit stops the operator's
  user renaming or replacing an entry it does not own. The kernel then refuses
  a session's write there, whatever the command is spelt like.

**What the lock does not cover.** These still let a session switch the guards
off for later sessions:

1. a rename of `~/.claude` itself (it sits in the home directory, which is the
   operator's), after which a new `~/.claude` without hooks is loaded;
2. Claude Code's own `~/.claude.json`, which is the operator's;
3. `CLAUDE_CONFIG_DIR` set in a shell profile, an `environment.d` file or a
   launcher, which starts the next session on a config directory without
   hooks;
4. a `claude --settings` or `claude --setting-sources` launch;
5. entries the lock leaves writable: `settings.local.json` (if created) and
   `guard-state/`, which holds the session-mode records that keep a run
   strict (ADR 0041) and the PR list guard-mcp reads (ADR 0028);
6. a repository's `.claude/settings.json` or `.claude/settings.local.json`
   with `disableAllHooks` or new hooks.

Item 6 is guard-security's already: its `control()` refuses an Edit, Write,
MultiEdit or NotebookEdit of `*/.claude/settings.json`,
`*/.claude/settings.local.json`, `*/.claude/hooks/*` and `*/.claude` in every
repository, and a Bash `mv`, `rm`, `cp`/`ln`/`install` onto, `tee`, `sed -i`,
`dd of=`, `find -delete`, redirect or inline interpreter code that reaches
one, following `cd` (ADR 0011). Its matcher covers the Edit family and Bash.

## Decision

1. **Every tool keeps the deny lists.** `deny_dirs`, `deny_names`, the desktop
   app's directory and the Grep-root check (ADR 0094) apply to Read, Grep,
   Edit, Write, MultiEdit, NotebookEdit and every Bash token, unchanged.
   `cat .env` and `cat ~/.claude/.credentials.json` stay refused.
   (ADR 0111 replaces this in Bash for a project's secret files and `.git/`.)
   A Bash word holding a glob is expanded as the shell would and every match
   is checked against these lists, so `cat ~/.claude/.cred*` is refused too.
   This expansion judges the deny lists only, never the harness or the
   control plane, and is capped (three wildcard components, 1000 matches),
   refusing past either cap.

2. **The Edit-family tools keep the control-plane check.** A write to
   `~/.claude`'s config names, the link targets, the snapshot store, the
   secret-pattern file and the systemd unit directory is refused as before
   (ADR 0002, 0029). It costs nothing and gives a clearer refusal than EACCES.

3. **Every session refuses the guard-disabling writes**, for Bash and tools,
   not lifted by `HOOK_ALLOW_HARNESS`:
   - a Bash command naming the config directory node itself (each spelling,
     physical included), its `settings.local.json` or anything under its
     `guard-state/`, as a word or a fragment of interpreter code, reads
     included;
   - `.claude.json` and its backups by name (already in `deny_names`; now also
     inside interpreter code);
   - a Bash command that sets `CLAUDE_CONFIG_DIR`: the name followed by `=`,
     `+=` or `:=` (an assignment, `export NAME=`, `${NAME:=...}`,
     `environ["NAME"]=`), or after `export`, `declare`, `local`, `set -Ux`,
     `setenv`, `read`, `for`, `printf -v`, `putenv(` or `setdefault(`, checked
     also with every quote and backslash dropped. Reading or searching for
     the name (`$NAME`, `printenv NAME`, `grep -rn NAME`) passes;
   - a Bash command with a `claude` (or `claude-code`) word followed by
     `--settings` or `--setting-sources`, also with quotes dropped;
   - an Edit, Write, MultiEdit or NotebookEdit of a file a shell, a login or
     a launch reads (shell rc and profile files, `.xsession`, `~/.ssh/rc`,
     `environment.d` and `~/.config/environment`, `bin/`, systemd and
     autostart files, shell scripts), outside a repository or in one rooted
     at or above the home directory (a dotfiles checkout), whose new content
     names `CLAUDE_CONFIG_DIR` or holds such a launch on one line. The parser
     emits this as a flag, not the content, so a large Write never reaches
     bash's slow string matching. Notes and drafts elsewhere may name it.

   These checks are best effort: a name built at run time (`v=CLAUDE_; ...`),
   a launch through a variable holding the binary, or a file the list does not
   name still passes. The full fix is managed settings (proposed in PR #236), which Claude
   Code reads whatever the config directory or launch flags say.

   A repository's `.claude/settings*.json` and `.claude/hooks/` are left to
   guard-security, which already refuses them in every repository.

4. **An interactive session's shell is no longer refused for naming the
   control plane or the harness, where the lock is in place**, and its
   Edit-family tools may write the harness. guard-paths checks the lock as it
   can see it: the live `hooks` and `settings.json` exist and this user
   cannot write them (nor `rules`, if present). On a machine without the lock,
   after `unlock.sh`, or for root, every session keeps the strict shell scan,
   as before this ADR, so the relaxation never outruns the protection it
   rests on. The glob expansion that judged a Bash word by what it expands to
   onto the harness runs only under the strict scan; every session expands
   globs against the deny lists and the guard-disabling paths. The one
   harness file still refused to the Edit-family tools is
   `.claude/write-allowlist`, layer 2's own input.

5. **An autonomous plan run keeps everything it had.** When the session-mode
   classifier (ADR 0041) says the call's session is a run, the Bash
   control-plane scan, layer 1 for Bash and the Edit-family tools, and the
   glob expansion all apply as before, alongside the E21 gate (ADR 0063), the
   write allowlist and plan scope. The mode comes from E21's classification of
   the call's working directory; when E21 did not run
   (`HOOK_ALLOW_HARNESS=1`) the hook classifies the working directory itself,
   and a missing classifier counts as a run.

6. **The routine prompts' guard probe** changes from `ls ~/.claude/hooks`
   (which now passes) to `ls ~/.claude.json`, which every session refuses by
   name whatever the config directory is, and which reveals nothing if the
   guards are not installed.

## Consequences

- About 87% of the replayed refusals (harness and control plane) no longer
  happen in an interactive session. Secret-file refusals are unchanged.
- An interactive session can now write a repository's `CLAUDE.md`,
  `.claude/rules`, `.claude/agents`, `.claude/commands`, `.claude/skills`,
  CODEOWNERS, scanner exemption lists and authorised plans on a branch, by
  Bash or a tool. Main's rulesets and the merge-authority approval gate them.
  Workflows, CODEOWNERS and the exemption lists stay guard-security's to
  refuse, as before.
- A working checkout that is *itself* the live install is not protected by
  this. That is why the record waits on T3/T4: they move the live rules off
  the `~/Documents/Trimtab` checkout to `/opt/trimtab`.
- `ls ~/.claude` (the node itself) is refused, as before; `ls ~/.claude/rules`
  passes. `grep -rn CLAUDE_CONFIG_DIR` in Bash is refused; the Grep tool is
  not.
- A file written in an ordinary repository may name `CLAUDE_CONFIG_DIR`
  (tests, docs, this guard). A repository's `.envrc` is the one launch path
  left inside a repository; direnv loads a changed one only after
  `direnv allow`.
- **Residuals.** A variable built at run time (`d=~/.cl; mv ${d}aude x`), a
  relative `.claude` after `cd ~` (guard-security refuses `mv`, `rm` and `cp`
  onto it, following the `cd`), and a glob that expands to `~/.claude`
  (guard-security expands globs for its write verbs) are not seen by this
  guard. A user systemd unit or a plugin can still run code outside the
  session, as Bash always could; neither can remove a guard's refusal. The
  OS-level fix for the config directory itself is a root-owned
  `/etc/claude-code/managed-settings.json` with `allowManagedHooksOnly`, which
  is not done.

## Alternatives rejected

- **The read classifier** (ADR 0092 as proposed in PR #221, F1, with R1 to
  R4): pass a Bash command only when it can be proved to read. It is complex
  (a shell parser in the guard), it reaches at most about 43% of the
  replayed refusals, and once the kernel refuses writes to the control plane a
  read guard there protects nothing. Closed unmerged.
- **`HOOK_ALLOW_HARNESS=1` in every session**: it lifts the harness layers but
  also the E21 gate, the write allowlist and plan scope for a run, and leaves
  the control-plane scan on. It would trade the useful plan-run checks for the
  useless read refusals, the opposite of this record.
- **Keep refusing harness writes in interactive sessions**: the friction is
  58% of all refusals, and the server-side rulesets with no bypass and the
  merge-authority approval already stop a harness change reaching main.
  The guard only made a reviewed change harder to propose.
- **A probe that switches the strict scan on only while the lock holds**
  (the plan's P3): it keeps two behaviours to test and lets an unlocked
  machine stay strict silently. Waiting to merge until both machines are
  locked gets the same safety with one behaviour.
