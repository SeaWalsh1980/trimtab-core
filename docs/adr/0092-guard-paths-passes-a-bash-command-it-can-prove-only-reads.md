# 0092. guard-paths passes a Bash command it can prove only reads

## Status

Accepted on merge. This changes a security control (SEC-7). The operator
authorised it in chat on 2026-12-15 as item F1, "guard-paths read-only
classifier", of the guard false-positive audit. It lands in a pull request of
its own.

It supersedes in part:

- ADR 0002, for its rule that a Bash command naming the live control plane is
  refused, reads included;
- ADR 0039, for the same rule on a repository's harness (layer 1), and for
  its Consequence that `cat .claude/settings.json`, `git diff .github/` and a
  glob reaching `CLAUDE.md` are refused;
- ADR 0059, for its rejected option "Let layer 1 pass read-only git verbs".

Those records are edited only to mark this and link here (ENG-7.3). Their
write rules are unchanged.

## Context

guard-paths refuses any Bash command whose text names a protected path:

- the live control plane (ADR 0002);
- a repository's harness: `.claude/`, `CLAUDE.md`, `.github/`, CODEOWNERS
  and the authorised plans (ADR 0039);
- the secrets names and directories (`.env`, keys, `.ssh`, credentials).

It refuses reads as well as writes. The principle was "a path set is
enumerable; a verb set is not": deciding whether a command writes was seen as
semantic detection, which SEC-4 forbids as the sole defence.

That principle has a measured cost. Over 30 days on the operator's
workstation, across 2,051 sessions, guard-paths refused 2,015 unique
commands:

| Kind | Share |
|---|---|
| Pure reads | 50% |
| Writes | 34% |
| Program runs | 15% |

The glob rule alone fired 491 times. `grep -c REQUIRE *.md` and `wc -c *` at
a repository root are refused because the shell would expand them to
`CLAUDE.md`. `grep 'C*' f` is refused too, although the quoted word is no
glob. Each refusal costs two or three turns and often drops work.

The Read tool already reads every one of those files. Only Read is exempt
from the control-plane and harness checks. So refusing a Bash read protects
no file the session cannot already read. Sessions now use Bash for reads by
default, so "use the Read tool" is no fix.

## Decision

When the strict scan refuses a Bash command, guard-paths asks
`trimtab.bashread` whether the command only reads. The module runs through
`hooks/run_module.py` with `-I -S -B`. A read it can prove is judged like the
Read tool: the control-plane and harness checks do not apply to it, and the
secrets checks (`check_path`) do.

The module reads the raw command from the payload. guard-paths' own parse
flattens line breaks, which would hide a second command. The module proves a
read only when all of the following hold:

1. **A quote-aware lexer understands every character.** It refuses to prove:
   - `$` in any form, backticks, `(`, `)`, `{`, `}`, `$'…'`;
   - a line break or carriage return;
   - an unquoted leading `#`;
   - `~user`, or a `~` after `=` or `:`;
   - a word that mixes quoted text with a glob.
2. **Only these operators appear:**
   - `|`, `|&`, `&&`, `||` and `;`;
   - redirects to `/dev/null`;
   - fd duplication (`2>&1`, `>&2`);
   - `<` from a file;
   - `<<<`.

   Any other redirect, a heredoc, `&` and `;;` are refused.
3. **Every simple command is on an allowlist, with flag rules:**

   | Command | Refused flags or forms |
   |---|---|
   | `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `egrep`, `fgrep` | none |
   | `pwd`, `echo`, `printf`, `basename`, `dirname`, `realpath`, `readlink` | none |
   | `stat`, `du`, `nl`, `cut`, `comm`, `cmp`, `diff`, `od`, `strings` | none |
   | `column`, `tr`, `jq`, `true`, `false`, `whoami`, `uname`, `which` | none |
   | `md5sum`, `sha1sum`, `sha256sum`, `sha512sum`, `b2sum`, `cksum` | none |
   | `rg` | `--pre*`, `--hostname-bin` |
   | `sed` | `-i`, `--in-place`, `-f`, any unknown flag. The script is parsed: only addresses, `p d D n N g G h H x l q Q z P = F`, `{ }`, labels, `a i c` text, `y`, and `s` with flags `g p i I m M` and digits. So `w`, `W`, `e`, `r`, `R`, `s///w` and `s///e` are refused |
   | `find` | `-exec*`, `-ok*`, `-delete`, `-fprint*`, `-fls` |
   | `sort` | `-o` (also inside a cluster), `--output`, `--compress-program` |
   | `file` | `-C`, `--compile` |
   | `tree` | `-o`, `-R`, `--output` |
   | `uniq` | a second operand |
   | `git` | global flags other than `-C`, `--no-pager`, `-P`, `--no-optional-locks` and `--no-replace-objects` (so `-c` is refused). Subcommand flags `--output`, `--ext-diff`, `-O*` and `--open-files-in-pager`. Read subcommands only: `status`, `log`, `show`, `diff`, `blame` and the like. `branch` and `tag` pass only to list. `remote` passes bare, with `-v`, `get-url` or `show`. `stash` passes for `list` and `show`, `worktree` for `list`, and `reflog` except `expire` and `delete`. `config` passes only to get or list |
   | `gh` | `api` only as a GET: no `-f`, `-F`, `--field`, `--raw-field` or `--input`, no `-X` or `--method` other than GET, no header naming a method, no `graphql`. Otherwise only the listed `view`, `list`, `diff`, `checks` and `status` verbs, `search`, and top-level `status`. `--web` is refused |
   | `cd` | allowed only with one plain directory, outside a pipeline. Later relative words are judged against it |

   The command word must be a plain name. A path, a quoted or escaped word, or
   an assignment prefix is refused.
4. **The secrets check passes for every word that may name a path:**
   - the word itself, and its absolute form against the working directory
     and any `cd`;
   - a flag's value after `=`;
   - the tail of a short-flag cluster (`-f.env`);
   - the part after `:` (`HEAD:.env`);
   - each `<` target.

   An unquoted glob is expanded the way bash would, with `nocaseglob`, and
   every match is checked. The guard's existing caps still apply: three
   wildcard parts and 1,000 matches. A glob over a cap is not proved.

A quoted word is never a glob. `grep 'C*' f` names no `CLAUDE.md`.

A recursive read is judged by what it reaches, not only by what it names.
`grep -r tok ~/.claude` names no secret, but prints
`~/.claude/.credentials.json`. So `rg`, `diff`, `git grep` and a recursive
`grep` (`-r`, `-R`, `-d`) are not proved when a directory operand, a glob, or
the working directory is `~/.claude` or holds it.

The strict scan runs first, in a subshell, so a command it passes costs no
Python start. Only a refusal reaches the classifier. If the classifier
cannot prove the read, or fails in any way (no `python3`, a crash, a timeout,
unreadable output), the strict refusal stands. The new path only ever
narrows a refusal, so failing here fails closed.

This is no semantic detection. The module infers nothing about intent. It is
a deterministic allowlist with a parser that refuses what it does not fully
understand, which is the kind of control SEC-4 requires.

## Options considered

| Option | Why it lost |
|---|---|
| **Status quo:** refuse every Bash command that names a protected path, reads included | Half of 2,015 refusals a month were reads of files the Read tool reads anyway. The refusals protect no file and cost turns and dropped work |
| Pass any command whose verb is a reader, by a regex on the first word | Misses `;`, `$()`, redirects and flag-borne writes (`sed -i`, `find -delete`, `sort -o`). Needs a quote-aware parser, which is what this does |
| Classify in bash inside the hook | Quote-aware lexing and per-command flag rules in bash would be long and hard to test. Python under `run_module.py` is isolated (ADR 0035) and unit-tested |
| Judge writes by their destination too (`grep x .github/ci.yml > /tmp/o`) | A separate decision (audit item F2), not authorised here |

## Consequences

- A read of the harness or the live control plane passes in Bash as it does
  in Read: `cat .claude/settings.json`, `git diff .github/`,
  `ls ~/.claude/hooks`, `grep -c REQUIRE *.md`. The routine probe that
  proved the guard live with `ls ~/.claude/hooks` now passes. A write-shaped
  probe (`touch ~/.claude/hooks/x`) is still refused, and the matrix pins
  both.
- **Unchanged:**
  - every write, program run and unparsed form that names a protected path
    is refused as before;
  - the secrets checks refuse `.env`, keys, `.ssh` and
    `~/.claude/.credentials.json` in a proved read too;
  - `hooks/bash-writes.sh` still reports a shell write after it ran
    (ADR 0066), and CODEOWNERS still gates the merge.
- **Accepted residual: programs set by the repository's config.** A read-only
  `git` command still runs what that config names: `core.pager`,
  `core.fsmonitor`, `diff.external`, textconv drivers. guard-paths never
  stopped a program run that names no protected path (`sh x.sh`), so setting
  such a config and then running `git diff` opens no route that did not exist
  before. ADR 0039 already records that a path built at run time is out of a
  path guard's reach.
- **Accepted residual: tools that read their own config.** `rg` reads
  `RIPGREP_CONFIG_PATH`, which may hold `--pre`. A command cannot set that
  variable inline, since an assignment prefix is not proved. Shell state does
  not persist between Bash calls.
- **Unchanged residuals of the strict scan.** The classifier runs only on a
  command the strict scan refused, so it cannot tighten one the strict scan
  passes. Today the strict scan passes some secret reads, and this record
  leaves them as they were:
  - `git show HEAD:.env`;
  - `grep -f.env x` and `grep --file=.env x`;
  - `cd ~/.ssh && cat config`;
  - a path inside backticks.

  Closing them is a separate change.
- A proved read costs one Python start, about 25 ms, but only for a command
  the strict scan refused. A command the strict scan passes costs one
  subshell more than before.
- CI's base-matrix step (`tests/base-guard-tests.sh`) runs `main`'s guard
  tests against this change's hooks. It goes red on this pull request,
  because eight of `main`'s cases expect a read to be refused. That is by
  design, as in ADR 0087, and a human merges over it. The eight cases:
  - `bash cat of a live rule`;
  - `bash ls of the live config dir itself`;
  - `bash grep -r over the live rules dir`;
  - `routine probe: ls the default config dir's hooks`;
  - `harness: bash naming a nested .claude path`;
  - `harness: bash naming a relative harness path`;
  - `bypass: a glob that expands to CLAUDE.md`;
  - `bypass: a glob in a directory above the repository`.

  Each now has a write-shaped twin that stays refused.
- The guard gains an optional dependency: `python3` with the package beside
  `hooks/`. If it is missing, every refusal stands, as before this record.
