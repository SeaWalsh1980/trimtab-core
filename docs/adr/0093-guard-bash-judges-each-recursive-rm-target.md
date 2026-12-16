# 0093. guard-bash judges each recursive rm target

## Status

Accepted on merge. This changes a security control (SEC-7). The operator
authorised it in chat on 2026-12-16 as item B1, "guard-bash recursive rm", of
the guard audit. It lands in a pull request of its own.

This record replaces guard-bash's scratch-path principle: "a recursive rm
passes when the command text contains a scratch path". No REQUIRE or PROHIBIT
changes.

## Context

guard-bash refuses a recursive or forced `rm` unless the command text
contains `/tmp/`, `/var/tmp/` or `./` followed by one of `build`, `dist`,
`node_modules`, `__pycache__`, `.venv` or `target`. Replaying the hook showed
that this substring test fails both ways.

**Bypasses.** These are allowed today:

- `rm -rf ~/Documents /tmp/x`, because one target is in scratch;
- `rm -rf / # /tmp/`, because a comment names scratch;
- `rm -rf /home/x/tmp/…`.

**False positives.** These are refused today, 311 times in 30 days on the
operator's workstation:

- `rm -rf build`, written without `./`;
- `rm -rf "$TMPDIR/x"`, the variable spelling of a scratch path;
- `rm -rf "$scratchpad/…"`;
- `rm config.txt` and `rm -f notes`: the pattern reads any word holding an
  `f` as a force flag.

## Decision

guard-bash's `rm` pattern now errs wide, because it only decides whether the
command is judged. It reads the command with quotes and backslashes removed,
so `\rm`, `r''m` and `rm -\rf` count. It takes `rm` after a quote, backtick,
`/` or `=` as well as after whitespace or a separator (`bash -c 'rm -rf ~'`,
`/bin/rm`, `x=rm; $x -rf`). It fires when any later word is a short flag
holding `r`, `R` or `f`, or a long flag starting `--r` or `--f`, so options
after operands (`rm ~ -rf`) and `--recursive` count. Before, all of these
passed unjudged. When the pattern fires, `trimtab.rmtargets` judges the
command.
The hook runs it through `hooks/run_module.py` with `-I -S -B`, bounded by
`timeout` and by the module's own six-second alarm. The alarm matters where
`timeout` is missing, as on stock macOS: a hook that outlives Claude Code's
hook timeout is a non-blocking error, and the rm would run. The module splits the command with a quote-aware lexer and finds
every `rm` in command position. That includes a position after `then`, `do`,
`sudo`, `command`, `exec`, `nohup` or `time`.

An `rm` with `-r`, `-R`, `--recursive`, `-f` or `--force` passes only when
every target is one of these:

- **Scratch:** strictly under `/tmp`, `/var/tmp` or `$TMPDIR`. The session
  scratch and the harness scratchpad live there. The path is judged both as
  spelt (normalised, so `/tmp/..` leaves) and at its physical path. The
  physical path resolves the parent as written, so `/tmp/link/../x` is judged
  where the kernel goes: up from the link's target. A trailing slash follows
  a link, and a link without one is removed itself.
  `/tmp` itself is not scratch.
- **Git-ignored:** inside a repository, ignored by it
  (`git check-ignore --no-index`), with no tracked file under it
  (`git ls-files`). It must not be the repository root or its `.git`, and
  within four levels it must hold no `.git`, so a worktree or clone inside an
  ignored directory is refused. A directory too large to search, over 50,000
  entries, is refused. git runs with `core.fsmonitor` off, no system config
  and a three-second bound.

Each of the following refuses the command:

- a variable other than `$TMPDIR` and `$HOME`;
- either of those when it is unset or empty, or when its value would split
  or glob;
- a command that names `TMPDIR`, `HOME` or `CDPATH` other than to expand it,
  in its text or after quote removal (`TMPDIR=/; rm -rf $TMPDIR/x`,
  `read HOME`, `declare T""MPDIR=~`). Their value is read from the session's
  environment, which such a command changes first;
- when the command reads `$TMPDIR`, `$HOME` or `~`, or holds a `cd`: an
  assignment or a command that can set a variable under a name built at run
  time (`declare`, `typeset`, `local`, `export`, `readonly`, `read`,
  `mapfile`, `printf -v`, `let`, `unset`, `.`, `source`, `eval`, `builtin`);
- command or process substitution, backticks, `$'…'`, braces, subshells,
  heredocs;
- an `rm` word outside command position: `xargs rm`, `git rm`,
  `bash -c "rm …"`, or quoted text that names it;
- an unknown rm flag;
- a relative target after a `cd` that cannot be followed. A `cd` is followed
  only when it is the whole simple command, `cd <dir>`, starts the line or
  follows `;` or `&&`, and is followed by `&&` or the end. The directory then
  holds only along that `&&` chain. So these are not followed: a `cd` after
  `||`, before `;` (it may fail and leave the shell where it was) or `&`
  (a background shell), behind a prefix (`command cd`, `builtin cd`,
  `A=1 cd`, `then cd`), in a pipeline, or a relative one when `CDPATH` is
  set;
- when a recursive or forced rm is judged, a line that also runs `ln`,
  `mv`, `cp`, `tee`, `install`, `rsync`, `tar`, `unzip` or `cpio`, redirects
  output anywhere but `/dev/null`, runs `git config`, or names `.gitignore`,
  `info/exclude` or `excludesFile`. The judge reads the filesystem before any
  of the line runs, so such a command could make a target a link out of
  scratch (`ln -s ~ /tmp/h && rm -rf /tmp/h/x`) or make it ignored first.

Any fault refuses too: no python3, a crash, or a timeout. A plain `rm`
without `-r` or `-f` is not judged here. Each match of an unquoted glob is
judged; a glob that matches nothing is judged as written.

The `ALLOW_DESTRUCTIVE=1` prefix still lifts the rule, because changing it is
audit item B3, a separate decision.

## Options considered

| Option | Why it lost |
|---|---|
| **Status quo:** a substring test for a scratch path | Allows `rm -rf ~/Documents /tmp/x` and refuses `rm -rf build`; see Context |
| Keep the named build directories (`./build`, `./dist`, …) by name | A name says nothing about the contents: a tracked `build/` or a `dist/` holding release artefacts is not disposable. Git's own ignore rules are the project's statement of what is disposable |
| Refuse every recursive rm outside `/tmp` | The 311 monthly refusals are mostly build output and scratch the session made. Removing ignored build output is routine |
| Resolve every variable from the hook's environment | The hook's environment is not the shell's after earlier commands in the same line (`x=/; rm -rf $x/…`, `cd / && rm -rf $PWD/x`). Only `$TMPDIR` and `$HOME` are taken, and only when the command never names them otherwise |

## Consequences

- The bypasses above are refused, and the matrix pins each one.
  `rm -rf build`, `rm -rf "$TMPDIR/x"` and `rm config.txt` pass where they
  should.
- `rm -rf ./build` in a repository that does not ignore `build/` is now
  refused. It passed by name before. `main`'s matrix pins it as allowed, run
  from this checkout, where `build/` is not ignored. CI's base-matrix step
  therefore goes red on that one case by design, as in ADR 0087, and a human
  merges over it.
- **Accepted residual: set up, then remove.** The judge reads paths, not
  what earlier commands put there. Within one command it refuses the writers
  listed above, so `mv ~/x /tmp/y && rm -rf /tmp/y` is refused. Across two
  Bash calls, or through a writer it does not know (a script, `python -c`),
  data moved into scratch, a link planted there or a widened ignore rule
  still lets a later rm pass. The substring test allowed all of that too.
- **Accepted residual: ignored is not disposable.** An ignored file that
  matters, such as `.env`, can be removed. guard-paths still refuses any
  Bash command that names `.env`, keys or the harness, so those stay
  refused.
- `git rm -r` and a commit message quoting `rm -rf` stay refused, as before.
  The trigger now fires after a quote, and the judge refuses `rm` in quoted
  text. A quoted message with `rm` and no flag after it (`-m "rm old
  files"`) no longer fires the trigger.
  Telling data from code there is out of scope.
- guard-bash gains python3, git, `readlink` and `dirname` as dependencies,
  for a recursive or forced rm only. Without python3 the rm refuses (fail
  closed).
