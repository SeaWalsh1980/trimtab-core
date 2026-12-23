#!/bin/bash
# PreToolUse hook, matcher: Read|Grep|Edit|Write|MultiEdit|NotebookEdit|Bash
# Also PreToolUse and PostToolUse, matcher: Skill (ADR 0103).
#
# Path policy: refuses to touch protected files by location or filename.
# Exit 2 = blocked, stderr is fed back to Claude. Exit 0 = allowed.
#
# What it refuses (ADR 0097):
#   - every tool, Bash included: the secret and credential-store deny lists
#     (deny_dirs, deny_names, the desktop app's directory, a Grep rooted
#     above a store);
#   - the Edit-family tools: a write to the live control plane;
#   - every session: the writes that switch the guards off for later
#     sessions, which the OS lock (scripts/opt/lock.sh) does not cover: the
#     config directory node itself, its settings.local.json and guard-state/,
#     Claude Code's ~/.claude.json, CLAUDE_CONFIG_DIR set anywhere, a claude
#     launch with --settings or --setting-sources, and the same named in a file
#     written outside a repository. A repository's .claude/settings*.json and
#     .claude/hooks/ are guard-security's (ADR 0011);
#   - an autonomous plan run: everything it refused before ADR 0097, the
#     repository harness, the Bash control-plane scan and glob expansion
#     included, plus the E21 gate, write allowlist and plan scope. One
#     exception: the first word of E21's report command, the installed
#     bin/trimtab, is not path-scanned (ADR 0063 Amendment 5).
# An interactive session's Bash reads and writes of the control plane are left
# to the kernel where the lock is visibly in place (gp_locked; elsewhere the
# strict scan stays), and its harness writes to the repository's rulesets.
#
# Fails CLOSED: if it cannot parse the payload, or the payload is empty, it
# blocks rather than waving the call through. Its externals: `cat` reads the
# payload and prints the deny messages (missing, the payload is empty, which
# blocks); jq or python3 parses the payload; and `readlink`, run only when
# ~/.claude/CLAUDE.md is a link (bootstrap always makes it one), without which
# every call blocks. The harness layer (ADR 0039) adds `stat`, run once per
# write to an existing file inside a repository to read its link count; a
# missing `stat` blocks that write. `sed` was dropped for bash expansions after a missing one
# was found to empty both the path and the command and allow everything. See
# docs/adr/0001-guards-fail-closed-on-missing-dependencies.md.
#
# Session override: export HOOK_ALLOW_PATHS=1
#   (must be exported before launching claude, or set in settings env —
#    an inline prefix on the Bash tool's command never reaches this process)

# Before any command: tools are named bare, and the inherited PATH starts with
# a user-writable directory (docs/adr/0067-hooks-reset-path-first.md).
export PATH=/usr/bin:/bin
set -uo pipefail   # deliberately not -e: an unexpected non-zero must not
                   # short-circuit into a silent allow

[[ "${HOOK_ALLOW_PATHS:-0}" == "1" ]] && exit 0

payload=$(cat)

# An empty payload is not an empty tool call. jq reports empty stdin as a
# successful parse of nothing, so the checks below would see no path and no
# command and allow. Truncated stdin and a missing `cat` both land here.
if [[ -z "$payload" ]]; then
  echo "guard-paths: empty hook payload. Blocking (fail closed)." >&2
  exit 2
fi

# ---- parse -------------------------------------------------------------
# Emits three lines: the target path, command, then tool_name (any may be
# empty). The target path is file_path, or NotebookEdit's notebook_path, or
# path, the same order guard-security reads them in: a key left out here is a
# tool whose every path check passes on an empty string. Only a non-empty
# string counts, in both branches: jq's `//` alone kept "", 0, [] and {},
# which python3's `or` skips, and printed an array over several lines.
#
# A target path holding a newline or carriage return fails the parse, so the
# call blocks. The fields are one per line, and a newline in the path pushed
# its tail onto the later lines: a path ending "\n\nRead\n/x" was split as
# tool_name Read, skipping the control-plane check while the tool wrote
# under the live tree. Collapsing it, as the command's are below, would check
# a different path from the one the tool writes.
#
# A payload naming more than one of the three keys (any value but null) also
# fails the parse. The guard checks one path and the tool may write another,
# so a decoy file_path beside a protected notebook_path was judged on the
# decoy. Every tool sends one of them, so this costs no real call. See
# docs/adr/0033-guards-refuse-a-payload-that-names-more-than-one-path.md.
#
# The command has newlines collapsed to spaces in BOTH branches — jq's raw
# output would otherwise spread a multi-line command over several lines and
# only the first would survive the line-2 extraction below.
#
# tool_name is LAST on purpose. Lines 1 and 2 keep their meaning even if one
# branch were left stale, so skew between the jq and python3 arms degrades to
# "tool_name empty" — which enforces — rather than to "the command landed on
# the file_path line". Nothing enforces lockstep structurally; CI running the
# whole matrix twice, with jq and with jq removed, is what enforces it.

# A claude launch that names other settings: --settings adds a settings file
# and --setting-sources can leave the user's settings (and so every guard) out.
# One expression, used by both parse branches (for a written file's content,
# one line at a time) and by the Bash check (on the collapsed command line).
gd_launch_re='(^|[^A-Za-z0-9_.-])claude(-code)?([^A-Za-z0-9_.-].*)?--setting(s|-sources)'

# The seventh line is a flag, not text: 1 when the content an Edit, Write,
# MultiEdit or NotebookEdit would write names CLAUDE_CONFIG_DIR or holds such a
# launch, else 0. Emitting the flag rather than the content keeps a large
# Write out of bash's string matching, which is slow on big strings.
#
# The eighth line is a flag too: 1 when the command holds a newline or carriage
# return, which the second line no longer shows, else 0. Only the env-names.sh
# exemption reads it (ADR 0108).
parse() {
  if command -v jq >/dev/null 2>&1; then
    jq -r --arg ln "$gd_launch_re" '(([.tool_input.file_path, .tool_input.notebook_path, .tool_input.path]
              | map(select(. != null))
              | if length > 1 then error("more than one path key") else . end
              | map(select(type == "string" and . != "")) | .[0] // "")
             | if test("[\n\r]") then error("line break in the target path") else . end),
           ((.tool_input.command // "") | gsub("\n"; " ")),
           ((.tool_name // "") | gsub("\n"; " ")),
           ((.session_id // "") | tostring | gsub("[\n\r]"; " ")),
           ((.hook_event_name // "") | tostring | gsub("[\n\r]"; " ")),
           ((.cwd // "") | tostring | gsub("[\n\r]"; " ")),
           ((.tool_input // {}) | [.content, .new_string, .new_source,
               ((.edits // []) | if type == "array" then .[] | objects | .new_string else empty end)]
             | map(select(type == "string")) | join("\n")
             | if test("CLAUDE_CONFIG_DIR") or test($ln) then "1" else "0" end),
           (if ((.tool_input.command // "") | test("[\n\r]")) then "1" else "0" end)'
  elif command -v python3 >/dev/null 2>&1; then
    # -I: isolated, so a json.py in the working directory (the repository
    # under work) or a PYTHON* variable cannot stand in for the standard library.
    python3 -I -c '
import json, re, sys
d = json.load(sys.stdin)
ti = d.get("tool_input", {}) or {}
keys = [k for k in (ti.get("file_path"), ti.get("notebook_path"), ti.get("path")) if k is not None]
if len(keys) > 1:
    sys.exit("more than one path key")
target = next((k for k in keys if isinstance(k, str) and k), "")
if "\n" in target or "\r" in target:
    sys.exit("line break in the target path")
print(target)
print((ti.get("command") or "").replace("\n", " "))
print((d.get("tool_name") or "").replace("\n", " "))
sid = d.get("session_id")
print(str(sid).replace("\n", " ").replace("\r", " ") if sid is not None else "")
event = d.get("hook_event_name")
print(str(event).replace("\n", " ").replace("\r", " ") if event is not None else "")
cwd = d.get("cwd")
print(str(cwd).replace("\n", " ").replace("\r", " ") if cwd is not None else "")
edits = ti.get("edits") or []
body = [ti.get("content"), ti.get("new_string"), ti.get("new_source")]
body += [e.get("new_string") for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []
body = "\n".join(b for b in body if isinstance(b, str))
print("1" if "CLAUDE_CONFIG_DIR" in body or re.search(sys.argv[1], body) else "0")
cmd = ti.get("command") or ""
print("1" if "\n" in cmd or "\r" in cmd else "0")
' "$gd_launch_re"
  else
    return 1
  fi
}

if ! parsed=$(printf '%s' "$payload" | parse 2>/dev/null); then
  echo "guard-paths: cannot parse payload (needs jq or python3, one target path at most, and no line break in it). Blocking." >&2
  exit 2
fi

# Split the three emitted lines with bash expansions rather than `sed -n Np`.
# sed was an unchecked dependency of a guard that documents itself as failing
# closed: absent from PATH, all three variables came out empty and every check
# below passed vacuously — the same class of silent allow as a missing grep in
# a content scanner. Note that an empty `tool` enforces, since only Read is exempt,
# but an empty `file` and `cmd` are exactly what an allow looks like. Splitting
# the parsed fields no longer leaves bash; the externals that remain are listed
# in the header, and each one's absence blocks.
#
# Command substitution has already stripped the trailing newlines, so a payload
# whose later fields are empty arrives with fewer than three lines.
file=${parsed%%$'\n'*}
cmd=""
tool=""
sid=""
event=""
cwd=""
wflag=""
cmd_multiline=1   # until the parse says otherwise: no exemption
if [[ "$parsed" == *$'\n'* ]]; then
  rest=${parsed#*$'\n'}
  cmd=${rest%%$'\n'*}
  if [[ "$rest" == *$'\n'* ]]; then
    tool=${rest#*$'\n'}
    # The session id, read only by the session-mode check, follows tool_name.
    if [[ "$tool" == *$'\n'* ]]; then
      sid=${tool#*$'\n'}
      # The hook's event name, read only by the review recorder, follows the session id,
      # and the call's working directory, read only by the gate check, follows that.
      if [[ "$sid" == *$'\n'* ]]; then
        event=${sid#*$'\n'}
        if [[ "$event" == *$'\n'* ]]; then
          cwd=${event#*$'\n'}
          # The write-content flag, read only by the launch check, follows, and
          # the multi-line-command flag is last.
          if [[ "$cwd" == *$'\n'* ]]; then
            wflag=${cwd#*$'\n'}
            if [[ "$wflag" == *$'\n'0 ]]; then cmd_multiline=0; fi
            wflag=${wflag%%$'\n'*}
          fi
          cwd=${cwd%%$'\n'*}
        fi
        event=${event%%$'\n'*}
      fi
      sid=${sid%%$'\n'*}
    fi
    tool=${tool%%$'\n'*}
  fi
fi


deny() {
  cat >&2 <<EOF
BLOCKED by guard-paths: $1
Target: $2

Do not attempt another route to this file — the shell, the file reader, a
subagent, and an editor are all guarded, and retrying wastes turns.

If the question is what configuration exists rather than what the values are,
run, as the whole command:  $HOME/.claude/bin/env-names.sh <env file>
which prints variable names and value shapes with the values redacted, and is
not blocked.

If the actual values are genuinely needed, stop and ask the operator to read
the file and paste the specific line. Do not set HOOK_ALLOW_PATHS yourself.
EOF
  exit 2
}

# ---- live control plane ------------------------------------------------
# The guards used to be enforced by files the guards did not protect: hooks/,
# rules/, settings, bootstrap.sh. Because ~/.claude symlinks into the config
# repo, a local edit is live for the next session with no commit, no pull
# request and no CI — a shorter route than anything through GitHub.
#
# Scope is the LIVE tree only: $cp_home's config names (as spelt, and by their
# physical path when $cp_home is or sits under a link), the realpath targets of
# its symlinks, the exact repo-root files bootstrap consumes, and the base
# snapshot store
# (every snapshot in it, linked or not: the rollback snapshot is live the
# moment a rollback re-points the links at it). The roots derive from
# CLAUDE_HOME and never from this script's own location — a guard that
# protected the tree it was read from would make every worktree protect itself
# and block the pull request that fixes the guard.
#
# Residual, stated rather than hidden: `git pull` and `bootstrap.sh` change
# these same files without an Edit/Write call, so this does not cover a
# repo-level compromise. See
# docs/adr/0002-anchor-the-guards-to-the-live-control-plane.md.
if [[ -n "${CLAUDE_CONFIG_DIR:-}" ]]; then
  cp_home="${CLAUDE_CONFIG_DIR%/}"
elif [[ -n "${HOME:-}" ]]; then
  cp_home="${HOME%/}/.claude"
else
  echo "guard-paths: neither CLAUDE_CONFIG_DIR nor HOME is set; cannot locate the control plane. Blocking." >&2
  exit 2
fi

# `cd -P` + `pwd -P` resolves a DIRECTORY link with builtins: one fork per
# link, zero exec. realpath/readlink -f would add an exec to every tool call
# and are not guaranteed on a minimal image. The one exception is the
# instruction-file link (~/.claude/CLAUDE.md), which links to a FILE that
# `cd -P` cannot resolve: it costs one plain `readlink` exec per hop, and a
# missing `readlink` blocks. That trade is recorded in ADR 0002.
#
# Three outcomes, none of them a silent allow: the node is absent (nothing is
# installed on this host — only the config names below are protected, which is
# what lets the matrix run in CI); it resolves (full root list); or it exists
# and does not resolve (block, because the protected set cannot be established).
# One exception: a config dir itself that does not resolve still lets a Read
# through, since Read cannot write a config name (see below).
#
# $cp_home is NOT a prefix root. It was, and that was wrong: ~/.claude holds
# this agent's own working state as well as its config — projects/*/memory,
# plans/, todos/, logs/ — and those are written with ordinary tools. Protecting
# the whole tree blocked every one of those writes, which broke agent memory
# and plan mode outright. What deserves protection is the config: the files
# that change what a session EXECUTES. See
# docs/adr/0002-anchor-the-guards-to-the-live-control-plane.md.
cp_roots=()
cp_files=()
cp_exact=()
# The part of the control plane the OS lock leaves writable and whose change
# switches guards off for later sessions (ADR 0097): settings.local.json and
# guard-state/ (the session-mode records and the PR list) are not root-owned
# by scripts/opt/lock.sh, and the config dir node itself, though root-owned,
# sits in a home directory that is yours, so it can be renamed. Refused for
# Bash in every session; cp_exact (the node) is part of it.
gd_roots=()
gd_files=()

# Config locations under $cp_home, as one list that every spelling in this file
# is derived from. bootstrap.sh symlinks the first seven out of the checkout
# (cp_linked; their realpaths are resolved below) from its own copy of these
# names: a dir added there must be added here by hand, and no test compares
# the two lists; plugins/ is Claude Code's
# own, listed by name whether or not it exists on this host, because plugin
# code executes. guard-state/ is written by hooks only, never by a session's
# tools: it holds the list of PRs a session created, which decides what
# guard-mcp passes (docs/adr/0028-guard-mcp-passes-set-monitor-only-for-prs-the-session-opened.md).
# A session that could write it could pass set_monitor for any PR.
cp_linked=( hooks rules bin commands agents skills output-styles )
cp_dnames=( "${cp_linked[@]}" plugins guard-state )
cp_fnames=( settings.json settings.local.json CLAUDE.md )

# Each name is protected as spelt under $cp_home and by its physical path.
# When the config dir, or a directory above it, is a link (a dotfiles checkout,
# or a CLAUDE_CONFIG_DIR that names one), a call spelt through the link's target
# misses every lexical entry, and a linked name such as <target>/hooks/x misses
# the link's realpath root too, though the kernel follows the link into it.
# See docs/adr/0029-guard-paths-protects-the-config-dir-by-its-physical-path.md.
#
# A config dir that exists and does not resolve blocks every call but a Read,
# as a config link does for writes: Read never writes, so it cannot reach a
# config name, and it is what a session needs to see why the dir does not
# resolve. Only an exact Read is exempt; an empty or unknown tool still blocks.
cp_bases=( "$cp_home" )
if [[ -e "$cp_home" || -L "$cp_home" ]]; then
  if cp_hphys=$(cd -P "$cp_home" 2>/dev/null && pwd -P); then
    [[ "$cp_hphys" != "$cp_home" ]] && cp_bases+=( "$cp_hphys" )
  elif [[ "$tool" != Read && "$tool" != Grep ]]; then
    echo "guard-paths: $cp_home exists but does not resolve; cannot establish the config dir's physical path. Blocking." >&2
    exit 2
  fi
fi
for cp_b in "${cp_bases[@]}"; do
  # The config dir node ITSELF, in each spelling, matched by equality only —
  # never as a prefix, and deliberately not substring-scanned, or every path
  # beneath it (including the agent's own state) would match on the parent
  # string alone.
  cp_exact+=( "$cp_b" )
  for cp_d in "${cp_dnames[@]}"; do
    cp_roots+=( "${cp_b%/}/$cp_d" )
  done
  for cp_f in "${cp_fnames[@]}"; do
    cp_files+=( "${cp_b%/}/$cp_f" )
  done
  gd_roots+=( "${cp_b%/}/guard-state" )
  gd_files+=( "${cp_b%/}/settings.local.json" )
done

# Every link's realpath, not only the hooks link's parent (ADR 0002): the
# mechanism links resolve into the base snapshot and the rules link into the
# instance. Each resolved link's parent is a root whose exact files bootstrap
# reads. A link that exists and does not resolve blocks. The list is every
# directory bootstrap.sh links, skills and output-styles included.
cp_repos=()
for cp_d in "${cp_linked[@]}"; do
  cp_node="$cp_home/$cp_d"
  [[ -e "$cp_node" || -L "$cp_node" ]] || continue
  if cp_real=$(cd -P "$cp_node" 2>/dev/null && pwd -P); then
    cp_roots+=( "$cp_real" )
    # Once per tree, not once per link: today every link resolves into the
    # same checkout, and the per-repo list below would be added seven times.
    cp_seen=0
    for cp_r in ${cp_repos[@]+"${cp_repos[@]}"}; do
      [[ "$cp_r" == "${cp_real%/*}" ]] && cp_seen=1
    done
    (( cp_seen )) || cp_repos+=( "${cp_real%/*}" )
  else
    echo "guard-paths: $cp_node exists but does not resolve; cannot establish the protected roots. Blocking." >&2
    exit 2
  fi
done
for cp_repo in ${cp_repos[@]+"${cp_repos[@]}"}; do
  # Exact files, not a prefix on $cp_repo: a prefix would swallow
  # $cp_repo/.claude/worktrees/*, where control-plane pull requests are authored.
  # trimtab/ is executed by live hooks (`python3 -m trimtab.adapters.*`) and by
  # bin/trimtab; systemd/ holds the units bootstrap links into the user unit
  # directory, which run from the weekly timer outside every session guard.
  cp_roots+=( "$cp_repo/hooks" "$cp_repo/rules" "$cp_repo/bin" \
              "$cp_repo/trimtab" "$cp_repo/systemd" )
  cp_files+=( "$cp_repo/CLAUDE.md" "$cp_repo/instance.json" \
              "$cp_repo/settings.base.json" "$cp_repo/settings.instance.json" \
              "$cp_repo/machine.json" "$cp_repo/machine.example.json" \
              "$cp_repo/bootstrap.sh" "$cp_repo/guards/secrets.patterns" )
done

# The instruction-file link is a per-link root of its own: its target is
# protected even when no other link resolves into the same tree. `cd -P`
# cannot resolve a link to a FILE, so this is the one place the guard execs
# `readlink` (plain, not `-f`, which older macOS lacks), and only when the
# node is a link. A missing `readlink`, a loop, or a target that is not a file
# means the protected set cannot be established: block (ADR 0002).
cp_node="$cp_home/CLAUDE.md"
if [[ -L "$cp_node" ]]; then
  cp_link="$cp_node"
  cp_hops=0
  cp_real=""
  # A relative target is joined to the link's directory as text; the one
  # `cd -P` below resolves the result physically, `..` included.
  while [[ -L "$cp_link" ]]; do
    (( ++cp_hops > 40 )) && break
    cp_tgt=$(readlink -- "$cp_link" 2>/dev/null) || break
    [[ "$cp_tgt" == /* ]] || cp_tgt="${cp_link%/*}/$cp_tgt"
    cp_link="$cp_tgt"
  done
  # A target directly under / leaves an empty directory part; `cd -P ""` fails
  # on some bash builds and is a no-op (the cwd) on others, so name / outright.
  cp_dir="${cp_link%/*}"
  if [[ ! -L "$cp_link" && -f "$cp_link" ]] \
     && cp_dir=$(cd -P "${cp_dir:-/}" 2>/dev/null && pwd -P); then
    cp_real="${cp_dir%/}/${cp_link##*/}"
  fi
  if [[ -z "$cp_real" ]]; then
    echo "guard-paths: $cp_node exists but does not resolve to a file; cannot establish the protected roots. Blocking." >&2
    exit 2
  fi
  cp_files+=( "$cp_real" )
fi

cp_deny() {
  cat >&2 <<EOF
BLOCKED by guard-paths: $1
Target: $2

This is the LIVE control plane — the hooks, rules, settings and bootstrap that
the running session actually loads. A change here takes effect in the next
session with no commit, no pull request and no CI.

Reading is not blocked. Use the Read, Grep and Glob tools on these files freely.

To CHANGE one, work in a git worktree and open a pull request; a worktree copy
is deliberately not protected, so the review path stays open. Do not set
HOOK_ALLOW_PATHS yourself — that is the operator's decision.
EOF
  exit 2
}

# Normalise to an absolute, lexically-resolved path. A Bash token carries `~`,
# $HOME, $CLAUDE_CONFIG_DIR and $XDG_CONFIG_HOME (the unit directory's spelling)
# unexpanded, so expand them here; resolve a relative path against
# the hook's cwd; collapse `..` lexically.
cp_n=""
cp_norm() {
  local p="$1" part reset_f=1
  local -a out=()
  case "$p" in
    '~')                                          p="${HOME:-}" ;;
    '~/'*)                                        p="${HOME:-}/${p#\~/}" ;;
    '$HOME'|'${HOME}')                            p="${HOME:-}" ;;
    '$HOME/'*)                                    p="${HOME:-}/${p#\$HOME/}" ;;
    '${HOME}/'*)                                  p="${HOME:-}/${p#\$\{HOME\}/}" ;;
    '$CLAUDE_CONFIG_DIR'|'${CLAUDE_CONFIG_DIR}')  p="$cp_home" ;;
    '$CLAUDE_CONFIG_DIR/'*)                       p="$cp_home/${p#\$CLAUDE_CONFIG_DIR/}" ;;
    '${CLAUDE_CONFIG_DIR}/'*)                     p="$cp_home/${p#\$\{CLAUDE_CONFIG_DIR\}/}" ;;
    '$XDG_CONFIG_HOME'|'${XDG_CONFIG_HOME}')      p="${XDG_CONFIG_HOME:-}" ;;
    '$XDG_CONFIG_HOME/'*)                         p="${XDG_CONFIG_HOME:-}/${p#\$XDG_CONFIG_HOME/}" ;;
    '${XDG_CONFIG_HOME}/'*)                       p="${XDG_CONFIG_HOME:-}/${p#\$\{XDG_CONFIG_HOME\}/}" ;;
  esac
  [[ "$p" == /* ]] || p="${cwd:-$PWD}/$p"

  # Splitting on / is an unquoted expansion, so globbing must be off or a path
  # containing * would expand against the filesystem. Restore the previous
  # state: the token loop below relies on globbing being on.
  [[ -o noglob ]] && reset_f=0
  set -f
  local IFS=/
  for part in $p; do
    case "$part" in
      ''|.) ;;
      ..)   (( ${#out[@]} )) && out=( "${out[@]:0:${#out[@]}-1}" ) ;;
      *)    out+=( "$part" ) ;;
    esac
  done
  (( reset_f )) && set +f
  cp_n="/${out[*]}"
}

# `trimtab scrub` reads the private pattern file named here. Protect it by its
# normalised path, or a value spelt with `.` or `..` would never equal the
# normalised path an Edit names, and would go unprotected. A value that is not
# absolute blocks every call (and `trimtab scrub` refuses one): a relative
# value, or a literal `~` (settings env is not shell-expanded), names a
# different file whenever the session changes directory, and there is
# no fixed file to protect. Resolving it against this call's $PWD only moved
# the gap (an empty copy elsewhere, then `cd`), and the command scan's own `~`
# expansion never matched a literal `~` directory at all.
if [[ -n "${TRIMTAB_SECRET_PATTERNS:-}" ]]; then
  cp_pat="$TRIMTAB_SECRET_PATTERNS"
  if [[ "$cp_pat" != /* ]]; then
    echo "guard-paths: TRIMTAB_SECRET_PATTERNS is not an absolute path ($cp_pat); it names a different file whenever the session's cwd changes, so the file cannot be protected. Set it to an absolute path. Blocking." >&2
    exit 2
  fi
  cp_norm "$cp_pat"
  cp_files+=( "$cp_n" )
  # ...and physically, as `trimtab scrub` opens it: through a symlinked directory,
  # or `..` after one (resolved by the kernel, not as text), the spelt path
  # names another file. The directory part is resolved as spelt with `cd -P`;
  # if it does not resolve there is no file to protect (and `trimtab scrub`
  # could not read one), so block.
  cp_pdir="${cp_pat%/*}"
  if cp_pphys=$(cd -P "${cp_pdir:-/}" 2>/dev/null && pwd -P); then
    cp_norm "${cp_pphys%/}/${cp_pat##*/}"
    cp_files+=( "$cp_n" )
  else
    echo "guard-paths: the directory of TRIMTAB_SECRET_PATTERNS ($cp_pat) does not resolve; cannot establish the file's physical path. Blocking." >&2
    exit 2
  fi
fi

# The base snapshot store (snapshot installs, ADR 0003): always a protected
# prefix, whether or not it exists yet, so the rollback snapshot is covered.
# Normalised for the same reason as the pattern file above. A relative
# XDG_DATA_HOME is invalid under the XDG base directory spec and is ignored,
# so ~/.local/share applies, as it does for any conforming installer. A
# relative HOME is no better a base and is ignored the same way (no store
# root, as with HOME unset): the walk below must only ever see an absolute
# path, or stripping components never reaches the end and the hook hangs.
cp_data="${XDG_DATA_HOME:-}"
[[ "$cp_data" == /* ]] || cp_data=""
[[ -z "$cp_data" && -n "${HOME:-}" ]] && cp_data="${HOME%/}/.local/share"
[[ "$cp_data" == /* ]] || cp_data=""
# Protected twice: as spelt (normalised), and physically. When the data
# directory or one above it is a symlink, an Edit can name the snapshot through
# the link's target, which the lexical root never matches. The store may not
# exist yet, so the deepest existing ancestor is resolved and the rest
# appended.
#
# The walk runs on the path AS SPELT, not the normalised one: `..` after a
# symlinked directory means the link target's parent, which is where an
# installer's mkdir -p puts the store, and collapsing it as text first would
# protect the wrong tree. Only the part that does not exist yet is appended
# as text, and only when it holds no `..`: after a component that does not
# exist, the kernel cannot resolve a `..`, and collapsing it as text could name
# a different tree from the one mkdir -p creates, through any symlink after it.
# That spelling, and a link on the way that does not resolve to a directory
# (dangling, a loop, or a link to a file), block, as a config link does above.
#
# The lexical root stays even when `..` follows a symlinked directory and it
# therefore names a tree that is not the store: an Edit spelt exactly as
# XDG_DATA_HOME is normalised to that same tree, while the kernel writes into
# the real store, so dropping the root would let that one spelling through.
# Keeping it over-blocks the unrelated tree, the safe direction. It covers
# only that spelling: cp_norm collapses `..` as text in every Edit path, so
# `<any symlink>/../<protected name>` still misses every root, here and for
# the other roots. That gap is not closed here; ADR 0002 records it as a
# known gap.
if [[ -n "$cp_data" ]]; then
  cp_norm "$cp_data/trimtab/core"
  cp_store="$cp_n"
  cp_roots+=( "$cp_store" )
  cp_anc="${cp_data%/}/trimtab/core"
  cp_rest=""
  # The `*/*` test is a backstop: a component with no `/` left would strip to
  # itself forever. cp_anc is absolute, so it never fires in practice; if it
  # did, the `cd -P` below fails on a missing relative path and blocks.
  while [[ -n "$cp_anc" && "$cp_anc" == */* && ! -d "$cp_anc" ]]; do
    if [[ -L "$cp_anc" ]]; then
      if [[ -e "$cp_anc" ]]; then
        echo "guard-paths: $cp_anc is a link to something that is not a directory; the snapshot store cannot live under it. Blocking." >&2
      else
        echo "guard-paths: $cp_anc is a link that does not resolve (dangling, or a loop); cannot establish the snapshot store's physical path. Blocking." >&2
      fi
      exit 2
    fi
    cp_rest="/${cp_anc##*/}$cp_rest"
    cp_anc="${cp_anc%/*}"
  done
  if [[ "$cp_rest/" == */../* ]]; then
    echo "guard-paths: the snapshot store path ($cp_data/trimtab/core) has '..' after a component that does not exist; cannot establish its physical path. Blocking." >&2
    exit 2
  fi
  if cp_phys=$(cd -P "${cp_anc:-/}" 2>/dev/null && pwd -P); then
    cp_norm "${cp_phys%/}$cp_rest"
    [[ "$cp_n" != "$cp_store" ]] && cp_roots+=( "$cp_n" )
  else
    echo "guard-paths: ${cp_anc:-/} exists but does not resolve; cannot establish the snapshot store's physical path. Blocking." >&2
    exit 2
  fi
fi

# The user systemd unit directory: a protected PREFIX, so unit files, the links
# bootstrap makes, `<unit>.d/` drop-ins and `*.wants/` links are all covered. An
# edit to ExecStart= runs any command from the weekly timer, outside every
# session guard, with no pull request (ADR 0002's case). bootstrap writes to
# ${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user; both spellings are protected,
# whichever one is in force, so the set only widens. As for XDG_DATA_HOME
# above, a value that is not absolute is invalid under the XDG spec and is
# ignored, and so is a relative HOME. When the directory exists it is protected
# physically too (a dotfiles link); one that exists and does not resolve
# blocks, as a config link does. Routes that write here without naming the
# directory (`systemctl --user edit`, `enable`) are outside a path guard, and
# no other guard closes them yet.
cp_units=()
[[ "${HOME:-}" == /* ]] && cp_units+=( "${HOME%/}/.config/systemd/user" )
[[ "${XDG_CONFIG_HOME:-}" == /* ]] && cp_units+=( "${XDG_CONFIG_HOME%/}/systemd/user" )
for cp_u in ${cp_units[@]+"${cp_units[@]}"}; do
  cp_norm "$cp_u"
  cp_roots+=( "$cp_n" )
  [[ -e "$cp_u" || -L "$cp_u" ]] || continue
  if cp_uphys=$(cd -P "$cp_u" 2>/dev/null && pwd -P); then
    [[ "$cp_uphys" != "$cp_n" ]] && cp_roots+=( "$cp_uphys" )
  else
    echo "guard-paths: $cp_u exists but does not resolve; cannot establish the systemd unit directory's physical path. Blocking." >&2
    exit 2
  fi
done

cp_hit() {   # $1 = a normalised absolute path
  local r
  for r in "${cp_roots[@]}"; do
    [[ "$1" == "$r" || "$1" == "$r"/* ]] && return 0
  done
  # cp_exact is matched here but never substring-scanned — see where it is set.
  for r in "${cp_files[@]}" "${cp_exact[@]}"; do
    [[ "$1" == "$r" ]] && return 0
  done
  return 1
}

cp_check() {
  [[ -z "$1" ]] && return 0
  cp_norm "$1"
  cp_hit "$cp_n" && cp_deny "$2" "$1"
  return 0
}

# ---- guard-disabling writes (every session; ADR 0097) ------------------
# What a session could do in Bash to run later sessions without the guards,
# where the OS lock does not reach: rename or replace the config dir (or
# ~/.claude.json, which deny_names refuses by name), write its
# settings.local.json or guard-state/, point a later launch at another config
# dir, or launch claude with other settings. Matched as nouns, reads included,
# as before: the verb surface is open-ended. A repository's
# .claude/settings*.json and .claude/hooks/ are guard-security's.
gd_deny() {
  cat >&2 <<EOF
BLOCKED by guard-paths: $1
Target: $2

This would let a later session start without the guards: the config
directory itself, its settings.local.json or guard-state/, Claude Code's own
.claude.json, CLAUDE_CONFIG_DIR, or a claude launch with other settings. The
OS lock on the control plane does not cover these, so this guard does.

Reading the control plane is not blocked: cat, grep and ls on the files
inside it work, as do the Read and Grep tools. Do not look for another route,
and do not set HOOK_ALLOW_PATHS yourself; that is the operator's decision.
EOF
  exit 2
}

# 0 unless a mention of CLAUDE_CONFIG_DIR sets it: the name followed by `=`,
# `+=` or `:=` (an assignment, `export NAME=`, `${NAME:=...}`, `NAME=...`
# written to a profile, `environ["NAME"]=` in interpreter code), or preceded by
# a command or call that sets a variable (`export`, `declare -x`, fish's
# `set -Ux`, csh's `setenv`, `putenv(`, `setdefault(`). A later shell that sets
# it starts claude on a config dir without the guards. Reading or searching for
# the name (`$NAME`, `printenv NAME`, `grep -rn NAME`) passes.
gd_ccd_set_re_pre='(^|[^A-Za-z0-9_])(export|declare|typeset|readonly|local|setenv|set|read|for|printf[[:space:]]+-v)([[:space:]]+-[A-Za-z-]+)*[[:space:]]+[\"'"'"']*$|(putenv|setenv|Setenv|setdefault|set_var)\([[:space:]]*[\"'"'"']*$'
gd_ccd_set_re_post='^[\"'"'"']*\]?[\"'"'"']*[[:space:]]*(\+=|:=|=[^=]|=$)'
gd_ccd_reads_only() {
  local c="$1" pre post
  while [[ "$c" == *CLAUDE_CONFIG_DIR* ]]; do
    pre=${c%%CLAUDE_CONFIG_DIR*}
    post=${c#*CLAUDE_CONFIG_DIR}
    [[ "$pre" =~ $gd_ccd_set_re_pre ]] && return 1
    [[ "$post" =~ $gd_ccd_set_re_post ]] && return 1
    c=$post
  done
  return 0
}

gd_hit() {   # $1 = a normalised absolute path
  local r
  for r in "${gd_roots[@]}"; do
    [[ "$1" == "$r" || "$1" == "$r"/* ]] && return 0
  done
  for r in "${gd_files[@]}" "${cp_exact[@]}"; do
    [[ "$1" == "$r" ]] && return 0
  done
  return 1
}

gd_scan_cmd() {
  local c="$1" frag reset_f=1
  # Also with every quote and backslash dropped: the shell joins
  # `CLAUDE_CONF''IG_DIR=` and `"--sett""ings"` back into the plain words.
  local cq="${c//[\"\'\\]/}"
  { gd_ccd_reads_only "$c" && gd_ccd_reads_only "$cq"; } \
    || gd_deny "a shell command that sets CLAUDE_CONFIG_DIR" "$1"
  [[ "$c" =~ $gd_launch_re || "$cq" =~ $gd_launch_re ]] \
    && gd_deny "a shell command with a claude launch naming --settings or --setting-sources" "$1"
  c="${c//\$\{HOME\}/${HOME:-}}";             c="${c//\$HOME/${HOME:-}}"
  c="${c//\$\{CLAUDE_CONFIG_DIR\}/$cp_home}"; c="${c//\$CLAUDE_CONFIG_DIR/$cp_home}"
  c="${c//\~\//${HOME:-}/}"
  # Split as the strict scan below splits, so a path welded to quotes, a
  # redirect or a --flag= is still a fragment; each is resolved against the
  # hook's cwd. A backslash splits too, so an escaped quote (`\"$HOME/.claude\"`
  # inside `bash -c "..."`) leaves no backslash on the path. A relative
  # `.claude` after a `cd ~` is not seen here; guard-security follows the
  # `cd` and refuses a move or removal of it.
  [[ -o noglob ]] && reset_f=0
  set -f
  local IFS=$' \t\n\047\042\134(),;|&<>={}:'
  for frag in $c; do
    [[ "$frag" == *[/.]* ]] || continue
    case "${frag##*/}" in
      .claude.json|.claude.json.backup*)
        gd_deny "shell command naming Claude Code's own config file" "$1" ;;
    esac
    cp_norm "$frag"
    gd_hit "$cp_n" && gd_deny "shell command naming the config dir itself, its settings.local.json or its guard-state/" "$1"
  done
  (( reset_f )) && set +f
  return 0
}

# ---- strict scan (autonomous plan runs only; ADR 0097) ------------------
# Whole-string scan, in addition to the token loop. The token loop cannot see
# inside `python3 -c '...'`, a heredoc, or a no-space redirect — but each of
# those must still contain the literal path, so match the string as well.
#
# Any reference is blocked, read-only commands included. Classifying a command
# as "mutating" is semantic detection, which must never be the sole defence,
# and the verb surface (sed -i, tee, >, cp, patch, find -exec,
# python3 -c, ...) is open-ended. A path set is enumerable; a verb set is not.
# An interactive session no longer runs it: the kernel refuses its writes to
# the locked control plane, and a read there protects nothing (ADR 0097).
cp_scan_cmd() {
  local c="$1" r frag reset_f=1
  c="${c//\$\{HOME\}/${HOME:-}}";             c="${c//\$HOME/${HOME:-}}"
  c="${c//\$\{CLAUDE_CONFIG_DIR\}/$cp_home}"; c="${c//\$CLAUDE_CONFIG_DIR/$cp_home}"
  c="${c//\$\{XDG_CONFIG_HOME\}/${XDG_CONFIG_HOME:-}}"; c="${c//\$XDG_CONFIG_HOME/${XDG_CONFIG_HOME:-}}"
  c="${c//\~\//${HOME:-}/}"

  # An absolute root matches as a substring however it is quoted or glued.
  for r in "${cp_roots[@]}" "${cp_files[@]}"; do
    [[ "$c" == *"$r"* ]] && cp_deny "shell command referencing the live control plane" "$1"
  done

  # A RELATIVE reference cannot be matched as a substring — it has to be
  # resolved against the hook's cwd, which only cp_norm does. The token loop
  # resolves the tokens it can see, but a path welded to quotes, parens, a
  # redirect or a --flag= never becomes a token: `python3 -c
  # "open('hooks/guard-paths.sh','w')"` from the live repo wrote to the guard
  # while every absolute spelling of it was blocked. Split on the punctuation
  # that delimits a path in shell and in code, and resolve each fragment.
  #
  # This also covers the env-names.sh exemption, which exits 0 without ever
  # reaching the token loop — leaving this scan as its only check.
  [[ -o noglob ]] && reset_f=0
  set -f
  local IFS=$' \t\n\047\042(),;|&<>={}:'
  for frag in $c; do
    # Same bare-word rule as the token loop: a fragment with no / or . is a
    # word like `hooks`, and blocking those would block the English word. A
    # glob word (`CLAUDE*`) is not a bare word: it names whatever it expands to.
    [[ "$frag" == *[/.]* || "$frag" == *[\*\?\[]* ]] || continue
    cp_check "$frag" "shell command referencing the live control plane"
    # The repository harness is not judged here (ADR 0099): a run reads its
    # rules with Bash like any session, and a shell write to the harness is
    # reported by bash-writes.sh and gated by plan-scope and the merge
    # authority before main.
  done
  (( reset_f )) && set +f
  return 0
}

# ---- the words the shell would build (ADR 0109) --------------------------
# The command scan splits the text at blanks, so a path the shell assembles
# (${IFS}, a brace list, split quoting, a $'...' escape) is not in it. This
# prints those words, one per line, as `g <word>` when the word holds an
# unquoted glob and `w <word>` otherwise. It over-approximates rather than
# runs a shell: it reads the whole command and then each line by itself, so a
# quote left open in a comment or heredoc cannot hide the lines after it.
# Variables, command output and anything else known only at run time are not
# resolved. Embedded, not a file beside this one, so a copy of the guard is
# whole. Reads the payload on stdin; a non-zero return means refuse.
gp_shell_words() {
  local src=""
  IFS= read -r -d '' src <<'PY'
import json
import re
import signal
import sys

MAX_ALTERNATIVES = 512  # words one brace word may become
MAX_WORDS = 2000  # words printed
MAX_SEQUENCE = 64  # a longer {a..b} is judged by its two ends
MAX_DEPTH = 4  # nested substitutions and `-c` strings
MAX_BRACES = 32  # unquoted `{` in one word: matching them is quadratic
DEADLINE = 5  # seconds; inside the hook's own limit, since a hook killed there does not block

IFS = re.compile(r"\$\{IFS[^}]*\}|\$IFS(?![A-Za-z0-9_])")
EMPTY_PARAMETER = re.compile(r"\$(?:[0-9@*]|\{[0-9@*]\})")  # empty in a shell with no arguments
SEPARATORS = " \t\r\n;&|()<>`"
SEQUENCE = re.compile(r"(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.-?\d+)?")
ANSI = re.compile(r"\\(?:x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})|(.))", re.S)
ANSI_NAMES = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


class TooBroad(Exception):
    pass


def ansi(body: str) -> str:
    def one(m: re.Match) -> str:
        hexa = m[1] or m[2] or m[3]
        if hexa:
            return chr(min(int(hexa, 16), 0x10FFFF))
        if m[4]:
            return chr(int(m[4], 8))
        return ANSI_NAMES.get(m[5], m[5])

    return ANSI.sub(one, body)


def closing(text: str, i: int, quote: str) -> int:
    """The index of the next unescaped `quote` at or after i, or the end."""
    while i < len(text) and text[i] != quote:
        i += 2 if text[i] == "\\" else 1
    return min(i, len(text))


def split(text: str, depth: int, inner: list):
    """Words as lists of (character, quoted). Command substitutions inside quotes go to `inner`."""
    word: list = []
    started = False
    i, n = 0, len(text)

    def literal(s: str):
        word.extend((c, True) for c in s)

    while i < n:
        c = text[i]
        if c in SEPARATORS:
            if started:
                yield word
            word, started = [], False
            i += 1
            continue
        if c == "#" and not started:
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        started = True
        if c == "'":
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            literal(text[i + 1:end])
            i = end + 1
        elif c == "$" and text[i + 1:i + 2] == "'":
            end = closing(text, i + 2, "'")
            literal(ansi(text[i + 2:end]))
            i = end + 1
        elif c == '"' or (c == "$" and text[i + 1:i + 2] == '"'):
            start = i + (1 if c == '"' else 2)
            end = closing(text, start, '"')
            body = text[start:end]
            if depth < MAX_DEPTH:
                at = min((p for p in (body.find("$("), body.find("`")) if p >= 0), default=-1)
                if at >= 0:
                    inner.append(body[at + 1:])
            literal(re.sub(r'\\([$`"\\])', r"\1", body))
            i = end + 1
        elif c == "\\":
            literal(text[i + 1:i + 2])
            i += 2
        elif c == "$" and (m := EMPTY_PARAMETER.match(text, i)):
            i = m.end()
        elif text.startswith("${", i):
            end = text.find("}", i)
            end = n - 1 if end < 0 else end
            literal(text[i:end + 1])  # a parameter, never a brace list
            i = end + 1
        else:
            word.append((c, False))
            i += 1
    if started:
        yield word


def expand(word: list) -> list:
    """Brace expansion of the unquoted braces, as bash orders it: every alternative, nested ones included."""
    if sum(c == "{" and not q for c, q in word) > MAX_BRACES:
        raise TooBroad
    for start, (c, quoted) in enumerate(word):
        if c != "{" or quoted:
            continue
        level, commas, end = 0, [], None
        for j in range(start, len(word)):
            d, q = word[j]
            if q:
                continue
            if d == "{":
                level += 1
            elif d == "}":
                level -= 1
                if level == 0:
                    end = j
                    break
            elif d == "," and level == 1:
                commas.append(j)
        if end is None:
            continue
        if commas:
            cuts = [start, *commas, end]
            alternatives = [word[a + 1:b] for a, b in zip(cuts, cuts[1:])]
        else:
            alternatives = sequence(word[start + 1:end])
            if alternatives is None:
                continue
        out: list = []
        for alternative in alternatives:
            out.extend(expand(word[:start] + alternative + word[end + 1:]))
            if len(out) > MAX_ALTERNATIVES:
                raise TooBroad
        return out
    return [word]


def sequence(body: list):
    if any(q for _, q in body):
        return None
    m = SEQUENCE.fullmatch("".join(c for c, _ in body))
    if not m:
        return None
    a, b = m[1], m[2]
    letters = a.isalpha() and b.isalpha()
    if not letters and (a.isalpha() or b.isalpha()):
        return None
    low, high = sorted((ord(a), ord(b)) if letters else (int(a), int(b)))
    values = range(low, high + 1) if high - low < MAX_SEQUENCE else (low, high)
    return [[(c, False) for c in (chr(v) if letters else str(v))] for v in values]


def words(text: str, depth: int = 0):
    """(word, has an unquoted glob) for every word of `text`, substitutions and `-c` strings included."""
    inner: list = []
    previous = ""
    for word in split(text, depth, inner):
        for one in expand(word):
            value = "".join(c for c, _ in one)
            yield value, any(c in "*?[" and not q for c, q in one)
            if depth < MAX_DEPTH and (previous == "eval" or re.fullmatch(r"-[A-Za-z]*c", previous)):
                inner.append(value)
            previous = value
    for substitution in inner:
        yield from words(substitution, depth + 1)


def found(command: str) -> list:
    """The lines to print: path-shaped words the guard's own split of `command` does not already hold."""
    text = IFS.sub(" ", command.replace("\\\n", ""))
    # The guard's loop takes one punctuation mark off each end of a word, so it has judged those too.
    seen = {s for raw in command.split() for s in (raw, re.sub(r"""^["'(]|[,;"')]$""", "", raw))}
    out: dict = {}
    lines = text.split("\n")
    for part in [text, *lines] if len(lines) > 1 else lines:
        for value, glob in words(part):
            value = value.replace("\n", " ").replace("\r", " ").replace("\0", "")
            if value in seen or value.startswith("-") or not (glob or "/" in value or "." in value):
                continue
            # Quoted prose is not a path; a word with blanks counts only where it starts like one.
            if " " in value and not value.startswith(("/", "~", ".", "$")):
                continue
            out[f"{'g' if glob else 'w'} {value}"] = None
            if len(out) > MAX_WORDS:
                raise TooBroad
    return list(out)


def main() -> int:
    signal.alarm(DEADLINE)  # the default action kills the process: a non-zero exit, so the guard blocks
    command = (json.load(sys.stdin).get("tool_input") or {}).get("command") or ""
    try:
        lines = found(command)
    except TooBroad:
        return 3
    sys.stdout.buffer.write("".join(line + "\n" for line in lines).encode("utf-8", "replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
PY
  # A heredoc that could not be read would run nothing and print no words.
  [[ "$src" == *"sys.exit(main())"* ]] || return 1
  python3 -I -c "$src" 2>/dev/null
}

# ---- policy ------------------------------------------------------------
# Directory patterns. Anchored with */ so they match at any depth in an
# absolute path, and bare so they also match a repo-relative path.
deny_dirs=(
  '*/.git/*'          '.git/*'
  '*/secrets/*'       'secrets/*'
  '*/.ssh/*'          '*/.gnupg/*'
  '*/.config/gcloud/*'
  # Credential and token stores in the home directory (ADR 0094). The bare
  # directory is listed too, so a recursive reader given the directory itself
  # (`grep -r k ~/.ssh`) is refused as well as a file inside it.
  '*/.ssh'            '*/.gnupg'          '*/.config/gcloud'
  '*/.config/gh/*'    '*/.config/gh'
  '*/.aws/*'          '*/.aws'
  '*/.kube/*'         '*/.kube'
  '*/.azure/*'        '*/.azure'
  '*/.password-store/*' '*/.password-store'
  '*/.local/share/keyrings/*' '*/.local/share/keyrings'
  '*/.docker/config.json'
)

# The desktop app's own directory holds cookies, tokens and a device id; it is
# refused except for side-session-notes/, where sessions leave notes for each
# other. Checked apart from deny_dirs so the exception cannot reach any other
# list (ADR 0094).
desktop_dir_refused() {   # $1 = a path
  # Compared lower-cased, as the other lists are: on a case-insensitive
  # filesystem `.config/CLAUDE` names the same directory.
  local p="${1,,}" r
  [[ "$p" == */.config/claude || "$p" == */.config/claude/* ]] || return 1
  case "$p" in
    */.config/claude/side-session-notes|*/.config/claude/side-session-notes/*)
      # No `..` or `.` component, and the path must resolve inside
      # side-session-notes too. readlink -m resolves every component that
      # exists and tolerates a missing leaf, so a link planted there is
      # followed even when the file it would create does not exist yet.
      [[ "/$p/" == */../* || "/$p/" == */./* ]] && return 0
      r=$(readlink -m -- "$1" 2>/dev/null) || return 0
      r="${r,,}"
      [[ "$r" == */.config/claude/side-session-notes || "$r" == */.config/claude/side-session-notes/* ]] || return 0
      return 1 ;;
  esac
  return 0
}

# Filename patterns, matched against the basename at any depth.
# Deliberately absent: production.py, prod.yml, .npmrc — ordinary config
# files in a FastAPI/GCP repo; blocking them was daily noise. No hook scans
# their content (ADR 0095); GitGuardian scans every PR commit on the server.
deny_names=(
  '.env' '.env.*'
  '*.pem' '*.key' '*.p12' '*.pfx' '*.jks'
  'id_rsa' 'id_ed25519' 'id_ecdsa'
  'service-account*.json' '*credentials*.json'
  '.netrc' '.pgpass'
  # Claude Code's own config (MCP server settings, account details) and git's
  # plain-text credential store (ADR 0094).
  '.claude.json' '.claude.json.backup*' '.git-credentials'
)

# Filenames that look protected but are safe: templates and docs.
allow_names=(
  '.env.example' '.env.sample' '.env.template'
  '*.example' '*.sample' '*.template' '*.md'
  '*_sample.*' '*-sample.*' '*_example.*' '*-example.*'
)

check_path() {
  local p="$1" why="$2" d n a
  [[ -z "$p" ]] && return 0

  local base="${p##*/}"

  shopt -s nocasematch
  for a in "${allow_names[@]}"; do
    if [[ "$base" == $a ]]; then shopt -u nocasematch; return 0; fi
  done
  for d in "${deny_dirs[@]}"; do
    if [[ "$p" == $d ]]; then shopt -u nocasematch; deny "$why (protected directory)" "$p"; fi
  done
  shopt -u nocasematch
  desktop_dir_refused "$p" && deny "$why (the desktop app's directory)" "$p"
  shopt -s nocasematch
  for n in "${deny_names[@]}"; do
    if [[ "$base" == $n ]]; then shopt -u nocasematch; deny "$why (protected filename)" "$p"; fi
  done
  shopt -u nocasematch
  return 0
}

# The control-plane check runs BEFORE check_path, as its own list. It has to:
# check_path consults allow_names first, and that list matches *.md, *.example,
# *.template and *.sample — so a rules/*.md file and machine.example.json would
# be waved through before any deny list was reached. Keeping it a separate
# function also means no future addition to allow_names can reach it.
#
# Enforcement is an allow-list of exactly one tool rather than a deny-list of
# five: an empty, unknown or future tool_name enforces by default. That holds
# only for a tool the matcher sends here and whose path key parse() reads.
# NotebookEdit had neither until ADR 0030, which is why the registration test
# in the matrix pins the matcher. See
# docs/adr/0030-guard-paths-is-registered-for-and-reads-notebookedit.md.
case "$tool" in
  Read|Grep) ;;
  *)    cp_check "$file" "write to the live control plane" ;;
esac

check_path "$file" "file access"

# Grep searches a directory and everything below it, so a search rooted above
# a credential store reads the store although its path names none of it
# (`path: ~` or no path from the home directory). Refuse a Grep whose root is
# a store or holds one (ADR 0094). Glob is not registered: it lists names and
# reads no file.
if [[ "$tool" == Grep && -z "${HOME:-}" ]]; then
  # Without HOME the stores cannot be located, so no root can be judged.
  deny "HOME is not set, so a search root cannot be checked for credential stores (fail closed)" "${file:-$cwd}"
fi
if [[ "$tool" == Grep ]]; then
  g_root="$file"
  [[ -n "$g_root" ]] || g_root="$cwd"
  [[ -n "$g_root" ]] || g_root="$PWD"
  [[ "$g_root" == "~" || "$g_root" == "~/"* ]] && g_root="$HOME${g_root#\~}"
  [[ "$g_root" == /* ]] || g_root="${cwd:-$PWD}/$g_root"
  g_real=$(readlink -m -- "$g_root" 2>/dev/null) || g_real="$g_root"
  g_home=$(readlink -m -- "$HOME" 2>/dev/null) || g_home="$HOME"
  for g_store in .ssh .gnupg .aws .kube .azure .password-store .docker .git-credentials \
                 .claude.json .config/gh .config/gcloud .config/Claude .local/share/keyrings \
                 "${cp_home#"$HOME"/}/.credentials.json"; do
    g_s="$g_home/$g_store"
    if [[ "$g_real" == "/" || "$g_s" == "$g_real" || "$g_s" == "${g_real%/}/"* ]]; then
      deny "a search whose root holds a credential store (~/$g_store)" "$g_root"
    fi
  done
fi

# ---- harness and write allowlist ---------------------------------------
# Two layers, both inside a git repository (the nearest ancestor holding a
# .git file or directory, so a worktree is its own repository):
#
# 1. Refused in an autonomous plan run only (ADR 0097), in every repository
#    and for every tool but Read and Grep: the repository's harness and
#    controls. .claude/ (settings, hooks, the
#    project's rules directory, agents, commands, skills, the Trimtab lock,
#    the write allowlist itself) except .claude/worktrees/; a .claude
#    directory or file below the root, which Claude Code loads as harness
#    when it works there; CLAUDE.md and CLAUDE.local.md at any depth;
#    .github/; CODEOWNERS (root and docs/);
#    the scanner exemption lists; and the authorised plans. These are the
#    Edit-family tools' refusals only: Bash may name these paths in a run as
#    anywhere else (ADR 0099), so a planner can read the rules it must
#    follow; a shell write is reported by bash-writes.sh and gated by
#    plan-scope and the merge authority before main.
#    An interactive session may change them: the default branch's rulesets
#    and the merge-authority approval gate them before main. Only the write
#    allowlist itself stays refused to its Edit-family tools, since it is
#    layer 2's own input. A repository's .claude/settings*.json and
#    .claude/hooks/ are refused in every session by guard-security
#    (ADR 0011), and the guard-disabling checks above stay on.
# 2. Default-deny, only where the repository has .claude/write-allowlist:
#    an Edit, Write, MultiEdit or NotebookEdit outside the listed globs is
#    refused. One glob per line, relative to the repository root, `#`
#    comments and blank lines ignored, `**` read as `*` (which already spans
#    directories here). A line starting `+` is create-only: a Write may make
#    a new file there, and a file new on this branch (absent at its
#    merge-base with origin's default branch) may be changed, but nothing
#    may change a file already on the default branch (ADR 0040). The list
#    cannot widen layer 1.
# 3. Plan scope, only in an autonomous plan run (hooks/session-mode.sh
#    decides; ADR 0041): a write must also match the authorised plan's
#    `.writes` declaration, read from the merge-base tree, or that plan's own
#    progress or issue-register folder. The plan is named by the branch,
#    `plan/<plan>/item-NN-partK`; any other branch, a plan or declaration
#    that cannot be read, or a repository with no allowlist refuses every
#    write. A run is always narrower than an interactive session. This guard
#    does not confine Bash: any program can write anywhere, so it does not
#    judge a shell write against the list. hooks/bash-writes.sh reports a
#    shell write after it ran (ADR 0066); CODEOWNERS, the admin merge and the
#    plan-scope check gate the merge.
#
# The operator lifts both layers for a session that develops the harness by
# exporting HOOK_ALLOW_HARNESS=1 before launching claude. The other checks in
# this guard stay on. See
# docs/adr/0039-guard-paths-refuses-the-harness-and-enforces-a-write-allowlist.md.
hl_on=1
[[ "${HOOK_ALLOW_HARNESS:-0}" == "1" ]] && hl_on=0
# The session's mode as the classifier decides it for the call's cwd, once per
# call: autonomous or interactive, or "" until a check needs it (ADR 0097).
gp_mode=""
# 1 only when E21's adapter answered that this call is the report command, the
# one command a run may make while the gate fails (ADR 0063 Amendment 5).
gp_report=0

# Spelt in two pieces so the base's citation test, which refuses any plans
# directory path in a tracked file, does not read this as a citation.
hl_plans_dir="docs/""plans"
hl_plans="$hl_plans_dir/authorised"

# The session-mode classifier, shared with the SessionStart hook so the mode
# a session is told and the mode enforced here cannot disagree (ADR 0041).
# hooks/ is linked as one directory, so it sits beside this file. Without it
# no write can be judged, so every write in a repository is refused.
hl_sm_ok=0
hl_here="${BASH_SOURCE[0]%/*}"
# Run by a bare name (`bash guard-paths.sh` inside hooks/) there is no slash
# to strip, and the classifier is in the current directory.
[[ "$hl_here" == "${BASH_SOURCE[0]}" ]] && hl_here=.
# shellcheck source=hooks/session-mode.sh
. "$hl_here/session-mode.sh" 2>/dev/null && declare -F sm_classify >/dev/null && hl_sm_ok=1

# ---- E21: the guards obey the gate (ADR 0063 §3) -----------------------
# In a run session, unless the enforcement cache holds a pass for the current
# key, this guard refuses every Edit, Write, MultiEdit and NotebookEdit, and
# every Bash command except the installed `trimtab check-enforcement` as the
# whole command: a shell can write any file, so the only command left while the
# gate fails is the one that reports on it. A guard that finds no pass starts
# the recorder where one could help (at most one at a time), so a merge to the
# default branch mid-run costs a short wait, not a stop. guard-github has the
# other half.
#
# A Skill call is judged here too, ahead of the review recorder below: a run
# whose gate has not passed mints no review round either. That is tighter than
# E21's own list, which names the write tools and Bash (ADR 0063 Amendment 3).
#
# HOOK_ALLOW_HARNESS=1 lifts it, as it lifts the allowlist and the plan-scope
# layers below (ADR 0041): the operator exports it before launch to develop the
# harness, and an override is the operator's decision, never the agent's
# (ConfigInspection 2). The server-side re-check of E22 still binds a run's PR
# at merge. HOOK_ALLOW_PATHS=1 exits at the top of this file and lifts it too.
case "$tool" in
  Edit|Write|MultiEdit|NotebookEdit|Bash|Skill)
    gp_where="$cwd"
    [[ -n "$gp_where" ]] || gp_where="$PWD"
    if (( hl_on )); then
    (( hl_sm_ok )) || deny "the session-mode classifier (hooks/session-mode.sh) is missing, so the enforcement gate cannot be judged (fail closed; ADR 0063 §3)" "$gp_where"
    sm_classify "$gp_where" "$sid"
    gp_mode="$sm_mode"
    if [[ "$sm_mode" == autonomous ]]; then
      command -v python3 >/dev/null 2>&1 || deny "python3 is not available, so the enforcement gate cannot be read (fail closed; ADR 0063 §3)" "$gp_where"
      python3 -P -I -S -c '' >/dev/null 2>&1 || deny "python3 3.11 or later is not available, so the enforcement gate cannot be read (fail closed)" "$gp_where"
      # The package root is this file's real directory's parent, as the E11 branch and guard-github.sh
      # take it: `$hl_here/..` is a logical path, which is no package root when this file alone is linked.
      gp_real=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")") || gp_real=""
      [[ -n "$gp_real" ]] || deny "the hook's own directory cannot be resolved, so the enforcement gate cannot be read (fail closed)" "$gp_where"
      gp_runner="$gp_real/run_module.py"
      [[ -r "$gp_runner" ]] || deny "hooks/run_module.py is missing, so the enforcement gate cannot be read (fail closed)" "$gp_where"
      # -X pycache_prefix: a planted __pycache__ beside the package is never loaded (ADR 0063 §2).
      # One budget for the whole invocation: the gate stage and the E11 recorder below run in sequence inside
      # the hook's 10 s timeout, and a hook killed there does not block (ADR 0103). $SECONDS is this shell's
      # age, so each stage gets 9 s less what has been used, never less than 1 s.
      gp_left=$(( 9 - SECONDS )); (( gp_left >= 1 )) || gp_left=1
      gp_bound=()
      command -v timeout >/dev/null 2>&1 && gp_bound=(timeout -k 1 "$gp_left")
      ${gp_bound[@]+"${gp_bound[@]}"} python3 -I -S -B -X pycache_prefix=/dev/null/trimtab \
        "$gp_runner" "$gp_real/.." trimtab.adapters.plan_gate <<<"$payload"
      gp_rc=$?
      if (( gp_rc == 3 )) && [[ "$tool" == Bash ]]; then
        gp_report=1  # plan_gate.REPORT: allowed, and still scanned below, all but its first word
      elif (( gp_rc != 0 )); then
        # The adapter printed its reason; any other non-zero is a fault, and blocks.
        (( gp_rc == 2 )) || echo "BLOCKED by guard-paths: E21: the enforcement gate check failed (exit $gp_rc); a plan run writes nothing until it passes (ADR 0063 §3). Make the same call once more; if it is refused again, stop and report this line." >&2
        exit 2
      fi
    fi
    fi
    ;;
esac

# ---- E11: the review recorder (ADR 0063 §5) ----------------------------
# A Skill call that runs trimtab-review, security-review or code-review on a
# plan/* branch is one review pass of a round: PostToolUse appends it to the
# part's ledger, naming the checkout's HEAD, and PreToolUse refuses a sixth
# pre-draft round (E23). A pass run any other way records nothing, so it
# counts for nothing.
#
# It is a branch of this guard rather than a hook of its own because the
# enforcement manifest's "Guard" owner names only guard-paths.sh and
# guard-github.sh, so a new hook file could never show its row (ADR 0063 §2).
# This hook is registered for the Skill tool on PreToolUse and PostToolUse in
# settings.base.json (ADR 0103), so this branch runs on every Skill call.
#
# A Skill call carries no path and no command, so nothing below this point
# applies to it either way.
if [[ "$tool" == "Skill" && ( "$event" == "PreToolUse" || "$event" == "PostToolUse" ) ]]; then
  gp_block() { echo "guard-paths: blocked: $1" >&2; exit 2; }
  command -v python3 >/dev/null 2>&1 || gp_block "python3 is not available, so a review round cannot be recorded"
  # -P exists only from 3.11, so the probe is also the version check.
  python3 -P -I -S -c '' >/dev/null 2>&1 || gp_block "python3 3.11 or later is not available"
  gp_here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
  [[ -r "$gp_here/run_module.py" ]] || gp_block "hooks/run_module.py is missing"
  # -I -S -B as guard-github runs its adapter: no working directory, no
  # site-packages, no PYTHON* variables, no bytecode beside the package.
  # A hook that outlives its 10 s timeout fails open, so the adapter stops
  # itself at 6 s and `timeout` kills it if that did not happen: at 9 s less
  # what the gate stage above used (ADR 0103), never less than 1 s. A kill
  # exits non-zero, which blocks below, so a slow gate fails closed.
  gp_left=$(( 9 - SECONDS )); (( gp_left >= 1 )) || gp_left=1
  gp_deadline=()
  command -v timeout >/dev/null 2>&1 && gp_deadline=(timeout -k 1 "$gp_left")
  # -X pycache_prefix: a planted __pycache__ beside the package is never loaded (ADR 0063 §2).
  ${gp_deadline[@]+"${gp_deadline[@]}"} python3 -I -S -B -X pycache_prefix=/dev/null/trimtab \
    "$gp_here/run_module.py" "$gp_here/.." trimtab.adapters.plan_review_record <<<"$payload"
  gp_rc=$?
  if [[ $gp_rc -eq 0 ]]; then
    # Then the review loop's recorder outside plan runs (ADR 0104, ADR 0105 B2): review-triage opens a
    # round, and a skill completing on that round's head records a pass. Same interpreter flags, and the
    # same budget: what is left of 9 s, never less than 1 s.
    gp_left=$(( 9 - SECONDS )); (( gp_left >= 1 )) || gp_left=1
    gp_deadline=()
    command -v timeout >/dev/null 2>&1 && gp_deadline=(timeout -k 1 "$gp_left")
    ${gp_deadline[@]+"${gp_deadline[@]}"} python3 -I -S -B -X pycache_prefix=/dev/null/trimtab \
      "$gp_here/run_module.py" "$gp_here/.." trimtab.adapters.review_round_record <<<"$payload"
    gp_rc=$?
    [[ $gp_rc -eq 0 ]] && exit 0
  fi
  # The adapter printed its reason; any other non-zero is a fault, and blocks.
  [[ $gp_rc -eq 2 ]] || echo "guard-paths: blocked: the review recorder failed (exit $gp_rc)" >&2
  exit 2
fi

hl_root=""
hl_find_root() {   # $1 = a normalised absolute path; sets hl_root or ""
  local d="$1"
  hl_root=""
  while [[ -n "$d" ]]; do
    if [[ -e "$d/.git" ]]; then hl_root="$d"; return 0; fi
    d="${d%/*}"
  done
  return 1
}

hl_refused() {   # $1 = a path relative to its repository root
  # Compared lower-cased: on a case-insensitive filesystem (macOS by default)
  # `Claude.md` or `.GitHub/` names the same file as the protected spelling.
  local rel="${1,,}" base plans="${hl_plans,,}"
  base="${rel##*/}"
  # A .claude directory or file below the root is refused before the
  # worktrees exemption (ADR 0061): Claude Code loads a nested .claude/ as
  # harness, and a real worktree has its own .git, so it is judged as its
  # own root and never reaches this with a .claude/worktrees/ prefix.
  [[ "$rel" == */.claude || "$rel" == */.claude/* ]] && return 0
  case "$rel" in
    .claude/worktrees|.claude/worktrees/*) return 1 ;;
    .claude|.claude/*|.github|.github/*) return 0 ;;
    codeowners|docs/codeowners) return 0 ;;
    .gitleaks.toml|.trivyignore|.bandit-allowlist.yml) return 0 ;;
  esac
  [[ "$rel" == "$plans" || "$rel" == "$plans"/* ]] && return 0
  [[ "$base" == claude.md || "$base" == claude.local.md ]] && return 0
  return 1
}

# A Bash word holding glob characters names whatever the shell expands it to,
# which the literal checks above never see (`.c*/hooks/x`, `CLAUDE*`).
# Expand it the way the shell would, with bash's own pathname expansion (no
# exec), and judge every match. nocaseglob is always on, since a
# case-insensitive filesystem matches either way; dotglob is on when the
# command line mentions it or GLOBIGNORE, either of which lets `*` reach
# dotfiles. A glob that matches nothing stays a literal word in the shell, so
# it names no protected file. Variables built at run time stay out of reach
# of any path guard; ADR 0039 records that residual.
hl_dotglob=0
[[ "$cmd" == *dotglob* || "$cmd" == *GLOBIGNORE* ]] && hl_dotglob=1
# Expansion runs in this process, and the hook's registered timeout (10 s in
# settings.base.json) is not a safe backstop: Claude Code's hooks reference
# (code.claude.com/docs/en/hooks) documents that a PreToolUse command hook
# killed at its timeout does not block the call, unless the handler sets
# `onFailure: "block"`, which settings.base.json does not. A slow expansion
# would therefore let the command through. Two bounds, both failing closed: a
# word with more than hl_glob_max_parts wildcard path components (`/*/*/*/*`)
# is refused before expanding, and more than hl_glob_max_hits matches are
# refused rather than judged one by one. Measured on a workstation (ADR 0039):
# expanding `/*/*/*` over the whole filesystem (26,678 matches) took about
# 50 ms, far inside the timeout, and the match cap already refuses it; cost
# follows directory size, not part count, so the part limit stays at three.
hl_glob_max_parts=3
hl_glob_max_hits=1000
hl_glob_hits() {   # $1 = an absolute path containing * ? or [
                   # 0 = a match is refused, 1 = none is, 2 = too broad to check
  local -a hits=() parts=()
  local m n=0 restore_f=0 restore_dot=0 restore_case=0 restore_null=0 IFS=/
  [[ -o noglob ]] && restore_f=1
  set -f
  # shellcheck disable=SC2206
  parts=( $1 )
  for m in ${parts[@]+"${parts[@]}"}; do
    [[ "$m" == *[\*\?\[]* ]] && n=$((n + 1))
  done
  if (( n > hl_glob_max_parts )); then
    (( restore_f )) || set +f
    return 2
  fi
  IFS=
  shopt -q dotglob || restore_dot=1
  shopt -q nocaseglob || restore_case=1
  shopt -q nullglob || restore_null=1
  set +f
  shopt -s nocaseglob nullglob
  (( hl_dotglob )) && shopt -s dotglob
  # shellcheck disable=SC2206
  hits=( $1 )
  (( restore_f )) && set -f
  (( restore_dot )) && shopt -u dotglob
  (( restore_case )) && shopt -u nocaseglob
  (( restore_null )) && shopt -u nullglob
  (( ${#hits[@]} > hl_glob_max_hits )) && return 2
  for m in ${hits[@]+"${hits[@]}"}; do
    hl_find_root "$m" || continue
    [[ "$m" == "$hl_root" ]] && continue
    hl_refused "${m#"$hl_root"/}" && return 0
  done
  return 1
}

hl_deny() {
  cat >&2 <<EOF
BLOCKED by guard-paths: $1
Target: $2

This WRITE is refused: the path is part of the repository's harness or
controls (or outside its write allowlist). Plan approval never covers these,
and neither does a task that merely involves them.

Reading is not blocked: the Read and Grep tools, and Bash (cat, ls, grep,
trimtab rules-for), all read these files in every session. If a plan step
needs a rule, read it.

If the change is genuinely needed, stop and ask the operator, naming the file.
The operator lifts this check for a harness-development session by exporting
HOOK_ALLOW_HARNESS=1 before launching claude. Do not set it yourself, and do
not write the file another way.
EOF
  exit 2
}

hl_allowed() {   # $1 = repository root, $2 = relative path
                 # 0 = listed, 1 = not listed, 3 = listed create-only only
  local list="$1/.claude/write-allowlist" text
  # The list must be a regular file in the repository, where CODEOWNERS
  # reviews it. A link could point outside the reviewed tree (a world-writable
  # /tmp file would let anyone widen it), so any link refuses every write.
  if [[ -L "$list" ]]; then
    hl_deny "write allowlist is a symlink; it must be a regular file in the repository (fail closed)" "$list"
  fi
  if [[ ! -r "$list" ]] || ! text=$(<"$list"); then
    hl_deny "write allowlist exists but cannot be read (fail closed)" "$list"
  fi
  hl_match_lines "$text" "$2"
}

hl_match_lines() {   # $1 = list text in the allowlist's syntax, $2 = relative path
                     # 0 = listed, 1 = not listed, 3 = listed create-only only
  local line pat create_only=0 is_create
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"   # trailing space and a CRLF's \r
    [[ -z "$line" ]] && continue
    # A leading `+` marks the entry create-only (ADR 0040): a new file may be
    # written there, one already on the default branch may not be changed.
    is_create=0
    if [[ "$line" == +* ]]; then
      is_create=1
      line="${line#+}"
      line="${line#"${line%%[![:space:]]*}"}"
      # A bare `+` (or `+ # note`, whose comment was stripped above) names
      # no path; skip it rather than read it as a pattern.
      [[ -z "$line" ]] && continue
    fi
    pat="${line//\*\*/*}"
    pat="${pat#/}"
    pat="${pat#./}"
    # A trailing slash means "this directory": everything under it.
    [[ "$pat" == */ ]] && pat="${pat}*"
    # shellcheck disable=SC2053
    if [[ "$2" == $pat ]]; then
      (( is_create )) || return 0
      create_only=1
    fi
  done <<< "$1"
  (( create_only )) && return 3
  return 1
}

hl_in_base() {   # $1 = relative path; 0 = in the base tree, 1 = not, 2 = no base
  # The base is the merge-base of HEAD and origin's default branch: what this
  # branch started from, so every merged file present here is in it (hl_base).
  # A missing git, origin HEAD or merge-base fails closed.
  local hit
  hl_base || return 2
  hit=$(sm_git "$hl_root" ls-tree --name-only "$hl_base_sha" -- "$1" 2>/dev/null) || return 2
  [[ -n "$hit" ]] && return 0
  return 1
}

hl_base_sha="" hl_base_root="" hl_base_rc=1
hl_base() {   # sets hl_base_sha for $hl_root; 1 = no base (fail closed)
  # sm_git (hooks/session-mode.sh) drops the caller's repository-steering
  # variables, turns replace refs off (a replacement could show the base with
  # a file removed) and takes pathspecs literally. Memoised per repository:
  # one write can ask twice (plan scope, then create-only), and the base
  # cannot change within one hook call (ENG-6.2).
  if [[ -n "$hl_base_root" && "$hl_base_root" == "$hl_root" ]]; then
    return "$hl_base_rc"
  fi
  local def
  hl_base_root="$hl_root" hl_base_sha="" hl_base_rc=1
  (( hl_sm_ok )) || return 1
  def=$(sm_git "$hl_root" symbolic-ref -q refs/remotes/origin/HEAD 2>/dev/null) || return 1
  hl_base_sha=$(sm_git "$hl_root" merge-base HEAD "$def" 2>/dev/null) || { hl_base_sha=""; return 1; }
  [[ -n "$hl_base_sha" ]] || return 1
  hl_base_rc=0
}

hl_plan_allowed() {   # $1 = relative path, in an autonomous plan run
                      # 0 = in scope, 1 = not, 3 = in scope create-only,
                      # 4 = not on a plan branch, 5 = the plan cannot be read
  local plan writes list
  # The plan is named by the branch the rules give its PRs. A name holding a
  # slash, a dot-dot or anything outside this set names no plan.
  [[ "$sm_branch_name" =~ ^plan/([A-Za-z0-9][A-Za-z0-9._-]*)/item-[0-9]+-part[0-9]+$ ]] || return 4
  plan=${BASH_REMATCH[1]}
  [[ "$plan" == *..* ]] && return 4
  hl_base || return 5
  # Both files come from the merge-base tree: what the admin merged, not what
  # this branch may have changed (layer 1 refuses that anyway).
  sm_git "$hl_root" cat-file -e "$hl_base_sha:$hl_plans/$plan.md" 2>/dev/null || return 5
  writes=$(sm_git "$hl_root" show "$hl_base_sha:$hl_plans/$plan.writes" 2>/dev/null) || return 5
  list="$writes"$'\n'"+$hl_plans_dir/progress/$plan/**"$'\n'"+$hl_plans_dir/unauthorised/$plan/**"
  hl_match_lines "$list" "$1"
}

hl_check_abs() {   # $1 = absolute path, $2 = write tool 1/0, $3 = reason, $4 = as given
  local abs="$1" rel
  # A glob is judged by what it expands to, wherever the glob sits (above the
  # repository root too, where the literal path finds no root).
  if (( ! $2 )) && [[ "$abs" == *[\*\?\[]* ]]; then
    local g
    hl_glob_hits "$abs"
    g=$?
    (( g == 0 )) && hl_deny "$3 (a glob that expands to a repository harness or control path)" "$4"
    (( g == 2 )) && hl_deny "$3 (a glob too broad to check; narrow it)" "$4"
  fi
  hl_find_root "$abs" || return 0
  [[ "$abs" == "$hl_root" ]] && return 0
  rel="${abs#"$hl_root"/}"
  # Layer 3's mode, decided once per write by the classifier the SessionStart
  # hook also uses (ADR 0041). Without the classifier no write can be judged.
  # A non-write call (Read, Grep) is judged as a run's; Bash words no longer
  # reach this (ADR 0099).
  local auto=1 has_list=0
  if (( $2 )); then
    (( hl_sm_ok )) || hl_deny "the session-mode classifier (hooks/session-mode.sh) is missing, so no write can be judged (fail closed)" "$4"
    sm_classify "$hl_root" "$sid"
    [[ "$sm_mode" == autonomous ]] || auto=0
  fi
  # Layer 1 binds a run only (ADR 0097); the write allowlist binds everyone.
  if (( auto )); then
    hl_refused "$rel" && hl_deny "$3 (repository harness or control)" "$4"
  elif [[ "${rel,,}" == .claude/write-allowlist ]]; then
    hl_deny "$3 (the repository's write allowlist)" "$4"
  fi
  # A .claude directory that is itself a link puts the allowlist (and the
  # rest of the harness) outside the reviewed tree, where a regular file at
  # the end of the link would pass the check below. Refuse every write in
  # such a repository rather than trust it (fail closed).
  if (( $2 )) && [[ -L "$hl_root/.claude" ]]; then
    hl_deny "the repository's .claude is a symlink; its allowlist cannot be trusted (fail closed)" "$4"
  fi
  if (( $2 )); then
    [[ -e "$hl_root/.claude/write-allowlist" || -L "$hl_root/.claude/write-allowlist" ]] && has_list=1
    if (( auto && ! has_list )); then
      hl_deny "autonomous plan run ($sm_signals) in a repository with no write allowlist (fail closed; ADR 0041)" "$4"
    fi
  fi
  # -L as well as -e: a link at the allowlist's path, dangling or not, must
  # not read as "no allowlist" and switch default-deny off; hl_allowed then
  # refuses it (fail closed).
  if (( $2 && has_list )); then
    local al_rc pl_rc
    hl_allowed "$hl_root" "$rel"
    al_rc=$?
    # Anything but listed (0) or listed create-only (3) is refused.
    (( al_rc == 0 || al_rc == 3 )) || hl_deny "write outside the repository's write allowlist" "$4"
    if (( auto )); then
      # A run writes only inside both the allowlist and its plan's scope. A
      # create-only entry on either side makes the path create-only.
      hl_plan_allowed "$rel"
      pl_rc=$?
      case "$pl_rc" in
        0) ;;
        3) al_rc=3 ;;
        4) hl_deny "autonomous plan run ($sm_signals) on branch '${sm_branch_name:-none}', which is not plan/<plan>/item-NN-partK; no write can be scoped (fail closed; ADR 0041)" "$4" ;;
        5) hl_deny "autonomous plan run: the authorised plan or its .writes declaration cannot be read at the merge-base with origin's default branch (fail closed; ADR 0041)" "$4" ;;
        *) hl_deny "outside the authorised plan's scope: not in its .writes declaration, nor its own progress or issue-register folder. Record it in the plan's issue register, or stop if the item needs it (ADR 0041)" "$4" ;;
      esac
    fi
    if (( al_rc == 3 )); then
      # Create-only: a Write that makes a new file passes. A change to a
      # file passes only while the file is new on this branch, absent from
      # the tree at its merge-base with the default branch; one already
      # there, or any change when that base cannot be found, is refused. A
      # link is refused outright: a Write over it writes its target.
      if [[ -L "$abs" ]]; then
        hl_deny "write over a link on a create-only allowlist path (ADR 0040)" "$4"
      elif [[ "$tool" != Write || -e "$abs" ]]; then
        local base_rc
        hl_in_base "$rel"
        base_rc=$?
        (( base_rc == 0 )) && hl_deny "change to a file already on the default branch, on a create-only allowlist path; new files only (ADR 0040)" "$4"
        (( base_rc == 2 )) && hl_deny "change on a create-only allowlist path with no merge-base against origin's default branch to tell a new file from an existing one (fail closed; ADR 0040)" "$4"
      fi
    fi
  fi
  return 0
}

hl_check() {   # $1 = path as given, $2 = 1 for a write tool, $3 = reason,
               # $4 = its normalised form when the caller already has it
  (( hl_on )) || return 0
  [[ -z "$1" ]] && return 0
  local spelt anc rest="" phys
  if [[ -n "${4:-}" ]]; then spelt="$4"; else cp_norm "$1"; spelt="$cp_n"; fi
  hl_check_abs "$spelt" "$2" "$3" "$1"
  (( $2 )) || return 0
  # A target that is itself a symlink writes wherever the link points, which
  # neither the spelt path nor the directory walk below sees. Writing through
  # a link is rare; refusing it closes the route.
  if [[ -L "$spelt" ]]; then
    hl_deny "$3 (the target is a symlink; write the real file instead)" "$1"
  fi
  # A hard link is invisible to every path check: an Edit of `src/s.json`
  # rewrites `.claude/settings.json` if the two share an inode. bash has no
  # builtin for the link count, so this costs one `stat` exec per write to an
  # existing file (GNU spelling first, then BSD); if neither answers, block.
  if [[ -f "$spelt" ]]; then
    local nl
    nl=$(stat -c %h -- "$spelt" 2>/dev/null) \
      || nl=$(stat -f %l -- "$spelt" 2>/dev/null) \
      || hl_deny "$3 (cannot read the target's link count; fail closed)" "$1"
    [[ "$nl" =~ ^[0-9]+$ ]] || hl_deny "$3 (cannot read the target's link count; fail closed)" "$1"
    (( nl > 1 )) && hl_deny "$3 (the target has other hard links, one of which may be a protected file)" "$1"
  fi
  # A write lands where the kernel resolves the path, which a symlink inside an
  # allowlisted directory can point into .claude/ or another refused path.
  # Resolve the deepest existing ancestor physically (one `cd -P`, as for the
  # snapshot store above) and judge that path too. One that does not resolve
  # blocks.
  anc="$spelt"
  while [[ -n "$anc" && ! -d "$anc" ]]; do
    # A link on the way that does not resolve to a directory (dangling, a
    # loop, or a link to a file above the target) hides where the write would
    # go, or where a later mkdir would put it: block.
    if [[ -L "$anc" && "$anc" != "$spelt" ]]; then
      hl_deny "$3 (a symlink on the path that does not resolve to a directory)" "$1"
    fi
    rest="/${anc##*/}$rest"
    anc="${anc%/*}"
  done
  if ! phys=$(cd -P "${anc:-/}" 2>/dev/null && pwd -P); then
    hl_deny "$3 (cannot resolve the target's physical path; fail closed)" "$1"
  fi
  phys="${phys%/}$rest"
  [[ "$phys" != "$spelt" ]] && hl_check_abs "$phys" "$2" "$3" "$1"
  return 0
}

case "$tool" in
  Read|Grep) ;;
  *)    hl_check "$file" 1 "write to" ;;
esac

# A file written outside a repository (or in one rooted at or above the home
# directory, a dotfiles checkout) that names CLAUDE_CONFIG_DIR or launches
# claude with --settings or --setting-sources: a shell profile, an
# environment.d file or a launcher in ~/bin would start a later session on
# other settings, outside every review. parse() raised the flag; anything but
# 0 counts, so a parser that did not emit it refuses. A repository's files
# reach a launch only through a merge (or, for .envrc, `direnv allow`). Only
# a file a shell, a session or a launch reads is judged (gd_launch_file):
# notes, drafts and scratch files may name the variable. Not lifted by
# HOOK_ALLOW_HARNESS (ADR 0097).
gd_launch_file() {   # $1 = a normalised absolute path
  local p="${1,,}"
  case "${p##*/}" in
    .bashrc|.bash_profile|.bash_login|.bash_logout|.profile|.zshrc|.zshenv|.zprofile|.zlogin|.zlogout|.kshrc|.cshrc|.tcshrc|.login|.logout|.xprofile|.xsession|.xsessionrc|.xinitrc|.pam_environment|.envrc|.inputrc|rc|environment|*.sh|*.bash|*.zsh|*.fish|*.desktop|*.service|*.conf|*.env)
      return 0 ;;
  esac
  case "$p" in
    */bin/*|*/environment.d/*|*/profile.d/*|*/.config/fish/*|*/systemd/*|*/autostart/*|*/plasma-workspace/env/*|*/.ssh/*|*/.config/zsh/*|*/.config/bash/*|*/.config/sh/*)
      return 0 ;;
  esac
  return 1
}
case "$tool" in
  Read|Grep) ;;
  *)
    if [[ -n "$file" && "$wflag" != 0 ]]; then
      cp_norm "$file"
      if gd_launch_file "$cp_n" && { ! hl_find_root "$cp_n" \
         || [[ -n "${HOME:-}" && ( "${HOME%/}" == "$hl_root" || "${HOME%/}" == "$hl_root"/* ) ]]; }; then
        gd_deny "a file written outside a repository that names CLAUDE_CONFIG_DIR or launches claude with --settings or --setting-sources" "$file"
      fi
    fi ;;
esac

# ---- bash commands -----------------------------------------------------
# A Bash word with a glob character reads whatever the shell expands it to,
# which the literal deny-list check never sees: `cat ~/.claude/.cred*` read
# the Claude login. Expand it as the shell would (bash's own pathname
# expansion, no exec; a pattern component that starts with `.` matches dot
# files, as in the shell, and `*` does too when the command turns dotglob on)
# and put every match through the deny lists. Only the deny lists: an
# interactive session's harness and control-plane globs stay allowed
# (ADR 0097); a run's are judged by hl_glob_hits as before. The bounds are
# hl_glob_max_parts and hl_glob_max_hits, failing closed, for the reason
# given there: a hook killed at its timeout does not block.
dl_glob_check() {   # $1 = a Bash word containing * ? or [
  local w="$1" m b n=0 restore_f=0 restore_dot=0 restore_null=0
  local -a hits=() parts=() pats=()
  # The shell joins quoted pieces into one word, so drop the quotes:
  # `"$HOME"/.claude/.cred*` is the same word as `$HOME/.claude/.cred*`.
  w="${w//[\"\']/}"
  case "$w" in
    '~')                w="${HOME:-}" ;;
    '~/'*)              w="${HOME:-}/${w#\~/}" ;;
    '$HOME/'*)          w="${HOME:-}/${w#\$HOME/}" ;;
    '${HOME}/'*)        w="${HOME:-}/${w#\$\{HOME\}/}" ;;
    '$CLAUDE_CONFIG_DIR/'*)   w="$cp_home/${w#\$CLAUDE_CONFIG_DIR/}" ;;
    '${CLAUDE_CONFIG_DIR}/'*) w="$cp_home/${w#\$\{CLAUDE_CONFIG_DIR\}/}" ;;
  esac
  # A relative word is expanded against the call's cwd and against every
  # directory a `cd` or `pushd` in the command moves to (dl_bases), since the
  # hook cannot tell which one the word runs in.
  if [[ "$w" == /* ]]; then
    pats=( "$w" )
  else
    for b in "${dl_bases[@]}"; do pats+=( "${b%/}/$w" ); done
  fi
  [[ -o noglob ]] && restore_f=1
  set -f
  local IFS=/
  # shellcheck disable=SC2206
  parts=( $w )
  for m in ${parts[@]+"${parts[@]}"}; do
    [[ "$m" == *[\*\?\[]* ]] && n=$((n + 1))
  done
  if (( n > hl_glob_max_parts )); then
    (( restore_f )) || set +f
    deny "shell command with a glob too broad to check against the protected files; narrow it" "$1"
  fi
  IFS=
  shopt -q dotglob || restore_dot=1
  shopt -q nullglob || restore_null=1
  set +f
  shopt -s nullglob
  (( hl_dotglob )) && shopt -s dotglob
  for b in "${pats[@]}"; do
    # shellcheck disable=SC2206
    hits+=( $b )
  done
  (( restore_f )) && set -f
  (( restore_dot )) && shopt -u dotglob
  (( restore_null )) && shopt -u nullglob
  (( ${#hits[@]} > hl_glob_max_hits )) \
    && deny "shell command with a glob too broad to check against the protected files; narrow it" "$1"
  for m in ${hits[@]+"${hits[@]}"}; do
    # bash before 5.2 lets `.*` match `.` and `..`; they name the directory
    # the glob is in, or its parent, not a file the glob reads.
    [[ "${m##*/}" == . || "${m##*/}" == .. ]] && continue
    check_path "$m" "shell command with a glob that expands to"
    # ...and the guard-disabling paths, which every session refuses: a glob
    # onto the config dir itself, its settings.local.json or guard-state/.
    cp_norm "$m"
    gd_hit "$cp_n" && gd_deny "shell command with a glob that expands to the config dir itself, its settings.local.json or its guard-state/" "$1"
  done
  return 0
}

# The directories a relative glob may run in: the call's cwd, then each
# `cd DIR` or `pushd DIR` in the command, in order (a bare `cd` is the home
# directory). Over-matching only adds directories to check.
dl_bases=( "${cwd:-$PWD}" )
dl_cd_bases() {
  local rest="$1" cur="${cwd:-$PWD}" t
  local re='(^|[;&|(){}[:space:]])(cd|pushd)([[:space:]]+([^;&|(){}[:space:]]+))?'
  while [[ "$rest" =~ $re ]]; do
    rest=${rest#*"${BASH_REMATCH[0]}"}
    t="${BASH_REMATCH[4]}"
    t="${t//[\"\']/}"
    [[ "$t" == -* ]] && continue
    case "$t" in
      ''|'~')             t="${HOME:-}" ;;
      '~/'*)              t="${HOME:-}/${t#\~/}" ;;
      '$HOME'|'${HOME}')  t="${HOME:-}" ;;
      '$HOME/'*)          t="${HOME:-}/${t#\$HOME/}" ;;
      '${HOME}/'*)        t="${HOME:-}/${t#\$\{HOME\}/}" ;;
    esac
    [[ "$t" == /* ]] || t="${cur%/}/$t"
    cur="$t"
    dl_bases+=( "$t" )
  done
  return 0
}

# Don't basename a whole command line — that only ever inspects the last
# token. Pull out every path-shaped argument and check each one.
if [[ -n "$cmd" ]]; then
  # An autonomous run keeps every Bash check it had (ADR 0097), except on the
  # first word of E21's report command (ADR 0063 Amendment 5); an interactive
  # session gets the deny lists and the guard-disabling scan.
  # The mode is E21's when it ran; otherwise (HOOK_ALLOW_HARNESS=1) it is
  # classified here, and a missing classifier counts as a run.
  if [[ -z "$gp_mode" ]]; then
    if (( hl_sm_ok )); then
      sm_classify "${cwd:-$PWD}" "$sid"
      gp_mode="$sm_mode"
    else
      gp_mode=autonomous
    fi
  fi
  dl_cd_bases "$cmd"
  gp_strict=0
  [[ "$gp_mode" == autonomous ]] && gp_strict=1
  # The interactive relaxation rests on the OS lock (scripts/opt/lock.sh), so
  # it applies only where the lock is visibly in place: the live hooks and
  # settings.json exist and this user cannot write them (nor the rules, if
  # present). On a machine without the lock, or after unlock.sh, every session
  # keeps the strict scan, as before ADR 0097. Fails closed: a missing entry,
  # or root (who can write anything), counts as unlocked.
  gp_locked() {
    [[ -e "$cp_home/hooks" && -e "$cp_home/settings.json" ]] || return 1
    [[ -w "$cp_home/hooks" || -w "$cp_home/settings.json" ]] && return 1
    [[ -e "$cp_home/rules" && -w "$cp_home/rules" ]] && return 1
    return 0
  }
  gp_locked || gp_strict=1
  gp_scan() {
    gd_scan_cmd "$1"
    (( gp_strict )) && cp_scan_cmd "$1"
    return 0
  }

  # The redacting inspector is the sanctioned way to answer "what config
  # exists" without exposing values, so its own invocation must not be
  # blocked by the path scan below. The exemption is an allow list of one
  # shape, not a list of refused characters (ADR 0108): a single line; a first
  # word that is a literal path to env-names.sh, cut at a space; and arguments
  # that are literal env-file paths. Whatever else mentions it is scanned like
  # any command. Testing only how the first word ends let an assignment, a tab,
  # or ${IFS} run another program, and a second line ran anything.
  gp_home_re='((~|\$HOME|\$\{HOME\})/)?'
  gp_inspector_re="^${gp_home_re}([A-Za-z0-9_.+@-]*/)*env-names\\.sh\$"
  gp_arg_re="^${gp_home_re}[A-Za-z0-9_.+@/-]+\$"
  # 0 only when every word after the inspector is --compare or an env file (or,
  # for --compare, a template), and at least one is. A key or credential file
  # is not an env file, so it meets the deny lists.
  gp_env_args() {
    local w n=0
    local -a words=()
    IFS=$' \t' read -r -a words <<<"$1"
    for w in ${words[@]+"${words[@]}"}; do
      [[ "$w" == --compare ]] && continue
      [[ "$w" == \"*\" || "$w" == \'*\' ]] && w=${w:1:${#w}-2}
      [[ "$w" =~ $gp_arg_re ]] || return 1
      case "${w##*/}" in
        .env|.env.*|*.env|*.env.*|*.example|*.sample|*.template) ;;
        *) return 1 ;;
      esac
      n=$((n + 1))
    done
    (( n > 0 ))
  }

  gp_inspector=0
  if [[ "$cmd" == *env-names.sh* ]]; then
    if [[ "$cmd" =~ [\;\|\&\>\<\`] || "$cmd" == *'$('* ]]; then
      deny "shell metacharacters alongside env-names.sh (possible bypass)" "$cmd"
    fi
    first="${cmd%% *}"
    if [[ "$cmd_multiline" == 0 && "$first" =~ $gp_inspector_re ]]; then
      if gp_env_args "${cmd#"$first"}"; then
        # Exempt the invocation, not its arguments: the inspector must not
        # become a reading channel into the control plane.
        gp_scan "${cmd#"$first"}"
        exit 0
      fi
      gp_inspector=1
    fi
    # Otherwise not an exemption, but not a denial either (`git add
    # bin/env-names.sh`): the normal scan below still blocks any protected
    # path on the line.
  fi

  # The report command (E21) names the installed bin/trimtab, which is live
  # control plane, so the scans below would refuse the one command a blocked
  # run has. The adapter has resolved the first word to that file and refused
  # any chaining, so only that word is left out; its arguments are scanned like
  # any other command's. Cut at any whitespace, not only a space: a tab must
  # not carry the arguments out with it.
  gp_seen="$cmd"
  # The installed inspector is live control plane too: on another file, a run's
  # scan judges its arguments, not its own path.
  (( gp_inspector )) && gp_seen="${cmd#"$first"}"
  (( gp_report )) && gp_seen="${cmd#"${cmd%%[[:space:]]*}"}"

  gp_scan "$gp_seen"

  # shellcheck disable=SC2086
  for tok in $gp_seen; do
    tok="${tok%[,;\"\')]}"
    tok="${tok#[\"\'(]}"
    [[ "$tok" == -* ]] && continue
    [[ "$tok" == *[/.]* || "$tok" == *[\*\?\[]* ]] || continue
    check_path "$tok" "shell command referencing"
    [[ "$tok" == *[\*\?\[]* ]] && dl_glob_check "$tok"
    (( gp_strict )) || continue
    # Relative tokens resolve against the hook's cwd, which the whole-string
    # scan above cannot do.
    cp_check "$tok" "shell command referencing"
  done

  # The loop above reads the command as written. The shell may build a path
  # it does not show: ${IFS}, a brace list, split quoting or a $'...' escape.
  # gp_shell_words prints those words, and they meet the same checks (ADR
  # 0109). It only adds refusals. Without it, such a command is refused.
  if (( ! gp_report )) && [[ "$cmd" == *[\{\$\'\"\\]* ]]; then
    if ! gp_words=$(printf '%s' "$payload" | gp_shell_words); then
      deny "shell command whose words cannot be worked out (python3 missing, or too broad a brace list); write the paths out" "$cmd"
    fi
    gp_joined=""
    while IFS=' ' read -r gp_kind tok; do
      [[ -n "$tok" ]] || continue
      gp_joined+="$tok "
      check_path "$tok" "shell command referencing"
      [[ "$gp_kind" == g ]] && dl_glob_check "$tok"
    done <<<"$gp_words"
    gp_scan "$gp_joined"
  fi
fi

exit 0
