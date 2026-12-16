#!/bin/bash
# PreToolUse hook, matcher: Bash
#
# Blocks destructive infrastructure commands. Exit 2 = blocked, stderr is fed
# back to Claude as the reason. Exit 0 = allowed.
#
# Fails CLOSED: a payload that cannot be parsed blocks rather than allowing.
# Claude Code treats every exit code except 2 as non-blocking, so a guard
# that errors out (missing jq, bad JSON, empty stdin) looks identical to a guard
# that is allowing everything — unless it deliberately exits 2.
# See docs/adr/0001-guards-fail-closed-on-missing-dependencies.md.
#
# Override for a single command by prefixing it with:  ALLOW_DESTRUCTIVE=1
#   — only when the rest is one simple command: no ; & | newline, backtick,
#   $( $' or process substitution anywhere, and no eval or shell -c.
#   The prefix never lifts the push rules: the model can
#   type a prefix itself, so it is no override for a rule that must hold
#   (docs/adr/0036-guard-bash-refuses-force-pushes-and-pushes-to-the-default-branch.md).
# Override for a whole session:  export HOOK_ALLOW_DESTRUCTIVE=1
#   (must be exported before launching claude, or set in settings env —
#    an inline prefix on the Bash tool's command never reaches this process)
#
# KNOWN LIMITATION — matching is over the whole command string, including
# heredoc bodies, commit messages and --grep arguments: text that is data and
# will never execute. Anchoring the keywords to a command-word start (below)
# removes the accidental hits, but a command that legitimately *quotes*
# `rm -rf` in documentation or test data still blocks. Telling code from data
# properly means parsing shell, which is not worth it here. Prefer writing such
# content with a file-writing tool over a heredoc — this hook sees Bash
# commands only, so Write/Edit are unaffected.

# Before any command: tools are named bare, and the inherited PATH starts with
# a user-writable directory (docs/adr/0067-hooks-reset-path-first.md).
export PATH=/usr/bin:/bin
set -uo pipefail   # deliberately not -e: an unexpected non-zero must not
                   # short-circuit into a silent allow

payload=$(cat)

# An empty payload is not an empty command. jq reports empty stdin as a
# successful parse of nothing, which the empty-command allow below then waves
# through; only the python3 branch raised. Truncated stdin and a missing `cat`
# both land here. Everything after the parse is a bash builtin, except that
# the push rules' tokeniser runs python3 (or jq) again for a command the parse
# did not tokenise: a `bash -c` code string, a jq-parsed command over
# TOK_JQ_MAX, or a push spelled only across quotes. A recursive or forced rm
# runs python3 (trimtab.rmtargets, which runs git to read ignore status) and
# refuses without it (ADR 0093). Beyond those, jq/python3 and cat are this
# guard's whole external surface.
if [[ -z "$payload" ]]; then
  echo "guard-bash: empty hook payload. Blocking (fail closed)." >&2
  exit 2
fi

# The push rules' quote-aware tokeniser, defined here so the payload parse
# below can run it in the same interpreter. One regular-expression scan over
# a command (backslash-newlines joined), so its cost is linear. Each piece is
# one line, a tag and its text, newlines in quoted text flattened to spaces:
#   W  whitespace          C  a comment (`#` at the start of a word)
#   R  a redirection       O  an operator (a newline is printed as `;`)
#   Q  quoted text, quotes and escapes removed
#   L  unquoted literal text
# The same pattern is written for python3 and for jq; the guard matrix checks
# that the two agree. jq's scan is superlinear in the number of pieces, so
# past TOK_JQ_MAX characters it is not trusted to finish within the hook
# timeout: the parse leaves such a command untokenised, and the push rules
# then need python3 for it.
read -r -d '' TOK_PY <<'PY' || true
import re
_TOK = re.compile(
    r"(?P<W>[ \t]+)|(?P<C>(?<![^ \t\n;&|()`])#[^\n]*)|(?P<R>&>>?|[0-9]*[<>]+[&|]?)"
    r"|(?P<O>&&|\|\||\|&|;;|[;&|()`\n])|(?P<S>'[^']*'?)|(?P<D>\"(?:[^\"\\]|\\[\s\S])*\"?)"
    r"|(?P<B>\\[\s\S]?)|(?P<L>[^ \t\n;&|()`<>'\"\\]+)|(?P<A>[\s\S])")
_DQ = re.compile(r'(?:[^"\\]|\\[\s\S])*')
def tok(s):
    out = []
    for m in _TOK.finditer(s.replace("\\\n", " ")):
        k, v = m.lastgroup, m.group()
        if k == "S":
            v = v[1:]
            k, v = "Q", v[:-1] if v.endswith("'") else v
        elif k == "D":
            k, v = "Q", re.sub(r'\\([\\"$`])', r"\1", _DQ.match(v, 1).group())
        elif k == "B":
            k, v = "Q", v[1:]
        elif k == "O":
            v = ";" if v == "\n" else v
        elif k == "A":
            k = "L"
        out.append((k + v).replace("\n", " "))
    return out
PY
read -r -d '' TOK_JQ <<'JQ' || true
gsub("\\\\\n"; " ")
| [ match("(?<W>[ \\t]+)|(?<C>(?<![^ \\t\\n;&|()`])#[^\\n]*)|(?<R>&>>?|[0-9]*[<>]+[&|]?)|(?<O>&&|\\|\\||\\|&|;;|[;&|()`\\n])|(?<S>'[^']*'?)|(?<D>\"(?:[^\"\\\\]|\\\\[\\s\\S])*\"?)|(?<B>\\\\[\\s\\S]?)|(?<L>[^ \\t\\n;&|()`<>'\"\\\\]+)|(?<A>[\\s\\S])"; "g")
    | .captures | map(select(.string != null)) | .[0] ]
| .[]
| .name as $k | .string as $v
| if $k == "S" then "Q" + ($v[1:] | if endswith("'") then .[:-1] else . end)
  elif $k == "D" then "Q" + ($v[1:] | capture("^(?<c>(?:[^\"\\\\]|\\\\[\\s\\S])*)").c
                            | gsub("\\\\(?<x>[\\\\\"$`])"; .x))
  elif $k == "B" then "Q" + $v[1:]
  elif $k == "O" then "O" + (if $v == "\n" then ";" else $v end)
  elif $k == "A" then "L" + $v
  else $k + $v end
| gsub("\n"; " ")
JQ
TOK_JQ_MAX=32768

# Extract .cwd (first line, newlines flattened), the command's tokens (a count
# line, then that many piece lines; -1 when not tokenised) and
# .tool_input.command (the rest), using jq if present, else python3. Only a
# command whose plain text names push or git is tokenised here: a plain-text
# test is linear, where stripping quotes first in jq was not. A push spelled
# across quotes with no git beside it (`$G p"u"sh`) is left to the push rules,
# whose own check strips quotes and tokenises it then.
# The cwd is the Bash tool's working directory, which a bare `git push`
# pushes from; the hook process's own $PWD is the fallback when the payload
# carries none.
# A parse failure must be distinguishable from an empty command: the former
# blocks, the latter is allowed. Trusting the output alone conflates them.
if command -v jq >/dev/null 2>&1; then
  if ! out=$(printf '%s' "$payload" | jq -r --argjson max "$TOK_JQ_MAX" "def tok: $TOK_JQ;"'
      ((.cwd // "") | tostring | gsub("\n"; " ")),
      ( (.tool_input.command // "") as $raw
        | ($raw | if type == "string" then . else tojson end) as $c
        | ( if ($c | length) <= $max and ($c | test("push|git"))
            then [ $c | tok ] | length, .[]
            else -1 end ),
          $raw )' 2>/dev/null); then
    echo "guard-bash: cannot parse hook payload. Blocking (fail closed)." >&2
    exit 2
  fi
elif command -v python3 >/dev/null 2>&1; then
  # -I: isolated, so a json.py in the working directory (the repository under
  # work) or a PYTHON* variable cannot stand in for the standard library.
  if ! out=$(printf '%s' "$payload" | python3 -I -c "$TOK_PY"'
import json, sys
d = json.load(sys.stdin)
print(str(d.get("cwd") or "").replace("\n", " "))
c = (d.get("tool_input") or {}).get("command") or ""
if isinstance(c, str) and ("push" in c or "git" in c):
    pieces = tok(c)
    print(len(pieces))
    for p in pieces:
        print(p)
else:
    print(-1)
print(c)' 2>/dev/null); then
    echo "guard-bash: cannot parse hook payload. Blocking (fail closed)." >&2
    exit 2
  fi
else
  echo "guard-bash: needs jq or python3. Run: sudo apt install jq" >&2
  exit 2
fi
# Split the output into lines: cwd, count, pieces, then the command (which
# may itself span lines). A malformed count is a parse failure.
mapfile -t lines <<<"$out"
pcwd=${lines[0]:-}
ntok=${lines[1]:-}
if ! [[ "$ntok" =~ ^(-1|[0-9]+)$ ]] || (( ${#lines[@]} < 2 + (ntok > 0 ? ntok : 0) )); then
  echo "guard-bash: cannot parse hook payload. Blocking (fail closed)." >&2
  exit 2
fi
PRE_PIECES=()
if (( ntok >= 0 )); then
  PRE_PIECES=( "${lines[@]:2:ntok}" )
  rest=$(( 2 + ntok ))
else
  rest=2
fi
if (( ${#lines[@]} > rest )); then
  printf -v cmd '%s\n' "${lines[@]:rest}"
  cmd=${cmd%$'\n'}
else
  cmd=""
fi
unset lines out
[[ "$pcwd" == /* ]] || pcwd="$PWD"

[[ -z "$cmd" ]] && exit 0

# --- escape hatch: session ------------------------------------------------
[[ "${HOOK_ALLOW_DESTRUCTIVE:-0}" == "1" ]] && exit 0

block() {
  cat >&2 <<EOF
BLOCKED by guard-bash: $1

Command: $cmd

This hook refuses destructive infrastructure commands. Do not retry the same
command or look for an unguarded route. If this operation is genuinely
required, stop and ask the operator to run it themselves in a terminal, or to
re-issue it prefixed with ALLOW_DESTRUCTIVE=1 — do not add that prefix on
your own initiative. The prefix lifts one simple command only: a chained,
piped or substituted command must be split, or run in a terminal.
EOF
  exit 2
}

# --- push rules (the inline prefix does not lift these) -------------------
# A push that forces, or that writes or deletes the default branch, is
# refused. These run BEFORE the ALLOW_DESTRUCTIVE prefix is honoured: the
# model can type that prefix itself, so for a rule that must hold it is no
# override at all. Only an exported HOOK_ALLOW_DESTRUCTIVE lifts them.
# Decision and accepted residuals:
# docs/adr/0036-guard-bash-refuses-force-pushes-and-pushes-to-the-default-branch.md.
block_push() {
  cat >&2 <<EOF
BLOCKED by guard-bash: $1

Command: $cmd

Force-pushing, and pushing to or deleting the default branch, are refused.
Every change reaches the default branch through a pull request; a rewrite of
a pull-request branch uses --force-with-lease. The ALLOW_DESTRUCTIVE prefix
does not lift this rule. Do not retry it by another route; if it is genuinely
required, stop and ask the operator to run it themselves.
EOF
  exit 2
}

# The default branch is taken as main or master. Reading origin/HEAD would
# need git itself, an external command this guard otherwise never runs.
# git also guesses a destination's namespace (`heads/main`, `refs/main` both
# land on refs/heads/main), so those prefixes are peeled off first. Compared
# without case: on a case-insensitive filesystem `Main` is the same ref.
is_default_branch() {
  local n="${1,,}" p
  while :; do
    p=$n
    n=${n#refs/}
    n=${n#heads/}
    [[ "$n" == "$p" ]] && break
  done
  [[ "$n" == main || "$n" == master ]]
}

# Resolve directory $2 against $1 with builtins only (cd and pwd in a
# subshell). A leading ~ is the shell's, so it is expanded here too. Prints
# nothing and fails when the directory does not exist.
resolve_dir() {
  local d="$2"
  # shellcheck disable=SC2088  # the literal tilde is what is being matched
  case "$d" in
    '~')   d="${HOME:-}" ;;
    '~/'*) d="${HOME:-}/${d#\~/}" ;;
  esac
  [[ -n "$d" ]] || return 1
  [[ "$d" == /* ]] || d="$1/$d"
  (cd -- "$d" 2>/dev/null && pwd -P)
}

# The branch HEAD names in the repository containing directory $1, read from
# its HEAD file: the branch, or "" when detached. Fails when no repository
# can be found or read — the caller then refuses, since it cannot tell.
head_branch() {
  local d git line=""
  d=$(resolve_dir / "$1") || return 1
  while [[ ! -e "$d/.git" ]]; do
    [[ "$d" == / ]] && return 1
    d=${d%/*}
    [[ -z "$d" ]] && d=/
  done
  git="$d/.git"
  if [[ -f "$git" ]]; then          # a worktree or submodule: "gitdir: <path>"
    IFS= read -r line <"$git" || [[ -n "$line" ]] || return 1
    [[ "$line" == "gitdir: "* ]] || return 1
    git=${line#gitdir: }
    [[ "$git" == /* ]] || git="$d/$git"
    line=""
  fi
  IFS= read -r line <"$git/HEAD" 2>/dev/null || [[ -n "$line" ]] || return 1
  case "$line" in
    "ref: refs/heads/"*) printf '%s' "${line#ref: refs/heads/}" ;;
    "ref: "*)            return 1 ;;
    *)                   printf '' ;;
  esac
}

# Classify one git push long option by name, abbreviations included: git
# accepts any unique prefix (`--mirr` is --mirror), so a name that is a prefix
# of a dangerous option is taken as that option. A prefix of two options is
# an error to git, so refusing it costs nothing. Sets $lo.
lo=""
long_opt() {
  local o="${1%%=*}" k
  lo=ok
  case "$o" in
    force-with-lease|no-force-with-lease|force-if-includes|no-force-if-includes)
      return 0 ;;
  esac
  for k in force mirror all branches prune delete; do
    [[ "$k" == "$o"* ]] && { lo=$k; return 0; }
  done
  if (( ${#o} >= 3 )) && [[ repo == "$o"* ]]; then lo=repo; return 0; fi
  if (( ${#o} >= 2 )); then
    for k in push-option receive-pack exec; do
      [[ "$k" == "$o"* ]] && { lo=arg; return 0; }
    done
  fi
  return 0
}

# A ref operand the shell would still expand is not the text the guard sees,
# so it cannot be judged: a variable, a substitution, a glob or a brace list.
unjudgeable_ref() {
  [[ -z "$1" || "$1" == *[\$\`\*\?\[\{]* ]]
}

# Directory the next segment runs in: the payload's cwd, moved by `cd`.
# Empty means unknown, which a bare push then refuses.
vcwd="$pcwd"
sub=0            # depth of ( … ) subshells the walk is inside
last_cd=0        # the previous segment was a cd

# A prefix assignment: NAME=, NAME+= or NAME[i]=.
ASSIGN='^[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?\+?='

# git reads its repository and configuration from the environment too, so an
# assignment naming one is remembered for a push. Sets judge's own
# env_dir / env_cfg (bash locals are visible to the functions they call).
note_assignment() {
  local name="${1%%[+=[]*}"
  case "$name" in
    GIT_DIR|GIT_WORK_TREE|GIT_COMMON_DIR) env_dir=1 ;;
    GIT_CONFIG*)                          env_cfg=$name ;;
  esac
}

# judge <continued>: judge one simple command, given as the words in TK; when
# it is a git push, refuse a force spelling or a destination that is the
# default branch. <continued> is 1 when the command runs on into a
# backquoted substitution, so its last operand is not all the guard can see.
TK=()
judge() {
  local -a tk=( "${TK[@]}" ); local i=0 j w a dir n v
  local wrapped=0 wrap_cd=0 xa=0 env_dir=0 env_cfg="" cont="${1:-0}" cdyn=0
  n=${#tk[@]}
  last_cd=0

  # Skip assignments (each noted by note_assignment; a `+=` is one too, never
  # the command word), shell keywords and wrappers to reach the command word.
  while (( i < n )); do
    w=${tk[i]}
    if [[ "$w" =~ $ASSIGN ]]; then
      note_assignment "$w"
      (( i++ )); continue
    fi
    case "$w" in
      sudo|env|exec|nice|ionice|stdbuf|xargs|timeout|time)
        wrapped=1
        [[ "$w" == xargs ]] && xa=1 ;;
      command|builtin|nohup|eval|'{'|'!'|then|do|else|if|while|until) ;;
      *) break ;;
    esac
    (( i++ ))
    while (( i < n )) && [[ "${tk[i]}" == -* ]]; do
      (( wrapped )) && [[ "${tk[i]}" == -C* || "${tk[i]}" == --chdir* ]] && wrap_cd=1
      (( i++ ))
    done
  done
  # Those wrappers' options can take values (`nice -n 5 git`, `sudo -u x
  # git`, `timeout -s KILL 5 git`), so after one the command word is the first
  # token named git, wherever it is. A -C or --chdir on the way (`env -C dir`)
  # moves the directory to one this walk does not follow.
  if (( wrapped )) && [[ "${tk[i]##*/}" != git ]]; then
    while (( i < n )) && [[ "${tk[i]##*/}" != git ]]; do
      [[ "${tk[i]}" == -C* || "${tk[i]}" == --chdir* ]] && wrap_cd=1
      [[ "${tk[i]}" =~ $ASSIGN ]] && note_assignment "${tk[i]}"
      (( i++ ))
    done
  fi

  # A command word the guard cannot read is not assumed not to be git. That
  # is a variable or substitution (`$g push`, `$(command -v git) push`), a
  # glob or brace list the shell expands (`/usr/bin/gi? push`), the `push`
  # or empty word a split substitution leaves behind, or a wrapper whose git
  # never appears literally. When the command carries a `push` operand it is
  # refused (fail closed), as a refspec the shell expands is. `[` and `[[`
  # are the test command, not a glob.
  j=-1
  if (( i < n )); then
    w=${tk[i]}
    if [[ -z "$w" || "${w##*/}" == push ]] \
       || [[ "$w" != '[' && "$w" != '[[' && "$w" == *[\$\`\*\?\[\{]* ]]; then
      j=$i
    fi
  elif (( wrapped )); then
    for (( j=0; j<n; j++ )); do
      [[ "${tk[j]}" == *[\$\`\*\?\[\{]* ]] && break
    done
  fi
  for (( ; j>=0 && j<n; j++ )); do
    [[ "${tk[j]}" == push ]] \
      && block_push "git push through a command word the guard cannot read (fail closed)"
  done
  (( i < n )) || return 0
  w=${tk[i]##*/}

  case "$w" in
    cd|pushd)
      last_cd=1
      (( i++ ))
      while (( i < n )) && [[ "${tk[i]}" == -* && "${tk[i]}" != - ]]; do (( i++ )); done
      if (( i >= n )); then
        v="${HOME:-}"
      else
        v=${tk[i]}
      fi
      if (( sub )) || [[ -z "$vcwd" || "$v" == - || "$v" == *'$'* ]]; then
        vcwd=""
      else
        vcwd=$(resolve_dir "$vcwd" "$v") || vcwd=""
      fi
      return 0 ;;
    popd)
      vcwd=""; return 0 ;;
    bash|sh|dash|zsh|ksh)
      # `bash -c 'git push …'`: the code is the rest of the command, scanned
      # as a command of its own. It runs in a child shell, so a `cd` in it
      # does not move this one (scan_command puts the directory back).
      (( i++ ))
      while (( i < n )) && [[ "${tk[i]}" == -* ]]; do
        if [[ "${tk[i]}" =~ ^-[A-Za-z]*c[A-Za-z]*$ ]]; then
          scan_command "${tk[*]:i+1}"
          return 0
        fi
        (( i++ ))
      done
      return 0 ;;
    git) ;;
    *) return 0 ;;
  esac

  # git's global options, before the subcommand. Inline configuration that
  # can redirect or rename a push is refused outright: it is typed in the
  # command, so it is the model's to choose.
  dir="$vcwd"
  (( wrap_cd || env_dir )) && dir=""
  (( i++ ))
  while (( i < n )); do
    a=${tk[i]}
    case "$a" in
      -C)
        built_from_subst "${tk[i+1]:-}" && cdyn=1
        if [[ -n "$dir" ]]; then dir=$(resolve_dir "$dir" "${tk[i+1]:-}") || dir=""; fi
        (( i+=2 )); continue ;;
      -C?*)
        built_from_subst "${a#-C}" && cdyn=1
        if [[ -n "$dir" ]]; then dir=$(resolve_dir "$dir" "${a#-C}") || dir=""; fi ;;
      --git-dir|--work-tree)
        dir=""; (( i+=2 )); continue ;;
      --git-dir=*|--work-tree=*)
        dir="" ;;
      -c|--config-env)
        v=${tk[i+1]:-}
        v=${v,,}
        case "$v" in
          push.*|remote.*|alias.*|"")
            block_push "git -c ${v%%=*} (inline configuration that can redirect a push)" ;;
        esac
        (( i+=2 )); continue ;;
      --config-env=*)
        v=${a#--config-env=}
        v=${v,,}
        case "$v" in
          push.*|remote.*|alias.*|"")
            block_push "git --config-env ${v%%=*} (inline configuration that can redirect a push)" ;;
        esac ;;
      --namespace|--exec-path|--super-prefix|--attr-source)
        (( i+=2 )); continue ;;
      -*) ;;
      *) break ;;
    esac
    (( i++ ))
  done
  # A subcommand the shell builds (`git $(echo push)`, `git $sub`, a glob)
  # cannot be told from push, so it is refused (fail closed).
  v=${tk[i]:-}
  if (( i < n )) && [[ -z "$v" || "$v" == *[\$\`\*\?\[\{]* ]]; then
    block_push "git with a subcommand the guard cannot read ($v; fail closed)"
  fi
  [[ "$v" == push ]] || return 0
  (( i++ ))
  (( cont )) && block_push "git push with a command substitution in its operands (fail closed)"
  (( cdyn )) && block_push "git push with a -C directory built by a command substitution (fail closed)"
  (( xa ))   && block_push "git push under xargs (its operands arrive at run time; fail closed)"
  [[ -n "$env_cfg" ]] \
    && block_push "git push with $env_cfg set (configuration in the environment can redirect a push)"

  # git push's own options and operands. The first operand is always the
  # repository, even beside --repo (git lets the operand override it).
  local force=0 del=0 every=0 mirror=0 prune=0 seen_remote=0 r src dst cur
  local -a refs=()
  while (( i < n )); do
    a=${tk[i]}
    case "$a" in
      --)
        (( i++ ))
        while (( i < n )); do
          if (( seen_remote )); then refs+=( "${tk[i]}" ); else seen_remote=1; fi
          (( i++ ))
        done
        break ;;
      --*)
        long_opt "${a#--}"
        case "$lo" in
          force)           force=1 ;;
          mirror)          mirror=1 ;;
          all|branches)    every=1 ;;
          prune)           prune=1 ;;
          delete)          del=1 ;;
          repo|arg)        [[ "$a" == *=* ]] || (( i++ )) ;;
        esac ;;
      -*)
        # A short cluster, read letter by letter: `o` takes a value, the
        # rest of the token (`-oci.skip`) or else the next token (`-uo x`).
        v=${a#-}
        while [[ -n "$v" ]]; do
          case "${v:0:1}" in
            f) force=1 ;;
            d) del=1 ;;
            o) [[ -z "${v:1}" ]] && (( i++ )); break ;;
          esac
          v=${v:1}
        done ;;
      *)
        if (( seen_remote )); then
          refs+=( "$a" )
        else
          seen_remote=1
          built_from_subst "$a" \
            && block_push "git push to a repository built by a command substitution ($a; fail closed)"
        fi ;;
    esac
    (( i++ ))
  done

  (( force ))  && block_push "git push --force (use --force-with-lease on a pull-request branch)"
  (( mirror )) && block_push "git push --mirror (overwrites and deletes remote refs)"
  (( prune ))  && block_push "git push --prune (can delete the default branch)"
  (( every ))  && block_push "git push --all / --branches (pushes the default branch)"

  for r in "${refs[@]}"; do
    unjudgeable_ref "$r" \
      && block_push "git push with a refspec the shell would expand ($r; fail closed)"
    [[ "$r" == +* ]] && block_push "git push +refspec (a forced update: $r)"
    if (( del )); then
      dst=$r
    elif [[ "$r" == *:* ]]; then
      src=${r%%:*}
      dst=${r#*:}
      [[ -z "$dst" ]] && dst=$src
    else
      src=$r
      dst=$r
    fi
    if [[ "$dst" == HEAD || "$dst" == @ ]]; then
      [[ -n "$dir" ]] && cur=$(head_branch "$dir") \
        || block_push "git push of HEAD from a directory whose branch cannot be read (fail closed)"
      dst=$cur
    fi
    is_default_branch "$dst" && block_push "git push to the default branch ($dst)"
  done

  if (( ${#refs[@]} == 0 )); then
    # No refspec: git pushes the current branch (push.default=simple).
    [[ -n "$dir" ]] && cur=$(head_branch "$dir") \
      || block_push "bare git push from a directory whose branch cannot be read (fail closed)"
    is_default_branch "$cur" && block_push "bare git push while on the default branch ($cur)"
  fi
  return 0
}

# --- two passes over the command ---------------------------------------------
# Every command is judged twice, and each pass refuses on its own, so the
# union only ever refuses more:
#
# - the naive pass splits on separators without respecting quotes. It sees
#   inside a quoted substitution (`echo "$(git push origin main)"`) and a
#   here-document's lines, which the quote-aware pass keeps as one word;
# - the quote-aware pass reads quotes as the shell does. A quoted `>` is an
#   ordinary character, a quoted `;` does not end the command, and a string
#   that spans spaces (`"/tmp/r >"`) is one word, none of which the naive
#   pass can tell.

# naive_words <segment>: whitespace words with quotes and backslashes removed,
# then redirections dropped: `main>/dev/null` is the operand `main`, and
# `2>`, `>log` or a lone `>` with the word after it go. Sets TK.
naive_words() {
  local -a raw=(); local a pre tgt drop=0
  read -ra raw <<<"$1"
  TK=()
  for a in "${raw[@]}"; do
    a=${a//[\"\'\\]/}
    if (( drop )); then drop=0; continue; fi
    if [[ "$a" == *[\<\>]* ]]; then
      pre=${a%%[<>]*}
      tgt=${a#*[<>]}
      tgt=${tgt#"${tgt%%[!<>&|]*}"}       # the rest of the operator, any length
      [[ -z "$tgt" ]] && drop=1
      [[ -z "$pre" || "$pre" =~ ^[0-9]+$ || "$pre" == '&' ]] && continue
      a=$pre
    fi
    TK+=( "$a" )
  done
}

# naive_pass <command>: each separator is kept at the start of the segment it
# opens, so the walk can tell what a `cd` was joined to: `&&` and `;` move the
# shell; a pipe, `||`, a background `&` or a subshell leave its directory
# unknown. A redirection carrying `&` (`2>&1`, `&>file`, `>&2`, `|&`) is not
# a background job or a separator, so it is folded to its plain form first.
naive_pass() {
  local -a segs=(); local s=$1 x line lead prev next k cont
  s=${s//'&>'/'>'}
  s=${s//'>&'/'>'}
  s=${s//'<&'/'<'}
  s=${s//'|&'/'|'}
  for x in ';' '&' '|' '(' ')' '`'; do s=${s//"$x"/$'\n'"$x"}; done
  while IFS= read -r line; do segs+=( "$line" ); done <<<"$s"
  for (( k=0; k<${#segs[@]}; k++ )); do
    line=${segs[k]}
    lead=${line:0:1}
    case "$lead" in
      '(') (( sub++ )) ;;
      ')') (( sub > 0 )) && (( sub-- )) ;;
      '|') (( last_cd )) && vcwd="" ;;
      '&')
        prev=""
        (( k > 0 )) && prev=${segs[k-1]}
        (( last_cd )) && [[ "$line" != '&' && "$prev" != '&' ]] && vcwd="" ;;
    esac
    [[ "$lead" == [\;\&\|\(\)\`] ]] && line=${line:1}
    next=${segs[k+1]:-}
    cont=0
    [[ "${next:0:1}" == '`' ]] && cont=1
    naive_words "$line"
    judge "$cont"
  done
}

# get_pieces <command> <pre>: the command's tokeniser pieces, into PIECES.
# With <pre> 1 the payload parse already tokenised it (PRE_PIECES); otherwise,
# a `bash -c` code string or a command the parse left untokenised, the
# tokeniser runs here, python3 preferred. A tokeniser that fails, or jq past
# its limit with no python3, refuses the push (fail closed).
get_pieces() {
  local out
  if (( $2 )); then
    PIECES=( "${PRE_PIECES[@]}" )
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    out=$(printf '%s' "$1" | python3 -I -c "$TOK_PY"'
import sys
sys.stdout.write("".join(p + "\n" for p in tok(sys.stdin.read())))' 2>/dev/null) \
      || block_push "the quote-aware tokeniser failed on a command that names push (fail closed)"
  elif (( ${#1} <= TOK_JQ_MAX )); then
    out=$(printf '%s' "$1" | jq -Rsr "def tok: $TOK_JQ; tok" 2>/dev/null) \
      || block_push "the quote-aware tokeniser failed on a command that names push (fail closed)"
  else
    block_push "a command over $TOK_JQ_MAX characters that names push needs python3 to be judged (fail closed)"
  fi
  PIECES=()
  [[ -n "$out" ]] && mapfile -t PIECES <<<"$out"
}

# assemble: from PIECES, set QT to the shell words and operators ("W<word>",
# "O<operator>"), a redirection's target and any comment dropped; and set
# NAIVE_TEXT to the command with its comments removed and its quotes gone,
# which is what the naive pass splits. Taking the naive pass's text from the
# pieces is what lets it skip a comment (`echo done #; git push origin main`
# runs no push) while still seeing inside a quoted substitution, whose text
# stays in the Q piece.
assemble() {
  local p v w="" have=0 skip=0
  QT=()
  NAIVE_TEXT=""
  for p in "${PIECES[@]}"; do
    v=${p:1}
    case "${p:0:1}" in
      W) NAIVE_TEXT+=" ";    assemble_flush ;;
      C) ;;
      R) NAIVE_TEXT+=" $v "; assemble_flush; skip=1 ;;
      O) NAIVE_TEXT+=" $v "; assemble_flush; skip=0; QT+=( "O$v" ) ;;
      Q|L) NAIVE_TEXT+=$v; w+=$v; have=1 ;;
    esac
  done
  assemble_flush
}

# assemble_flush: end assemble's current word (its locals w, have, skip are
# visible here). The word right after a redirection is its target and is
# dropped, which spends the pending skip; any other word is kept.
assemble_flush() {
  if (( have )); then
    if (( skip )); then skip=0; else QT+=( "W$w" ); fi
  fi
  w=""; have=0
}

# quote_pass: judge each simple command in QT between unquoted operators.
quote_pass() {
  local -a items=( "${QT[@]}" "O" ); local it op k cont
  TK=()
  for (( k=0; k<${#items[@]}; k++ )); do
    it=${items[k]}
    if [[ "$it" == W* ]]; then TK+=( "${it:1}" ); continue; fi
    op=${it:1}
    cont=0
    [[ "$op" == '`' ]] && cont=1
    (( ${#TK[@]} )) && judge "$cont"
    TK=()
    case "$op" in
      '(')               (( sub++ )) ;;
      ')')               (( sub > 0 )) && (( sub-- )) ;;
      '|'|'||'|'|&'|'&') (( last_cd )) && vcwd="" ;;
    esac
  done
}

# A word built by a command substitution: `$(…)` or backticks, or the
# placeholder subst_split leaves where one stood.
built_from_subst() {
  [[ "$1" == *'$('* || "$1" == *'`'* || "$1" == *'$SUBST'* ]]
}

# subst_split <command>: OUTER is the command with each top-level `$(…)` and
# `…` replaced by the word $SUBST, and INNER holds their bodies. The split
# respects quotes: single quotes are literal, `$'…'` honours its backslash
# escapes, and a substitution inside double quotes or an unquoted
# here-document still runs. A here-document body inside a substitution is
# skipped whole, so an apostrophe in a commit message is not read as a quote.
# Returns 1 when a substitution is not closed. Both the naive and the
# quote-aware pass split a word at `(` and at a backtick, so
# `git -C $(pwd)/. push origin main` reached neither as one command; this
# pass judges it whole (B2).
# The walk jumps from one special character to the next on a shrinking copy,
# in the C locale: indexing one character at a time copied the whole string
# per step, and a long PR body then ran past the hook's timeout.
subst_split() {
  local LC_ALL=C
  INNER=(); SS_OUT=""
  ss_top "$1" n || return 1
  OUTER=$SS_OUT
}

# ss_top <text> <state>: walks <text>, appending to SS_OUT and INNER. State
# n is plain shell text; h is an unquoted here-document body, where quotes
# are literal but substitutions run. Also s (single quotes), d (double
# quotes) and a (`$'…'`) while walking.
ss_top() {
  local r=$1 q=$2 pre c set spec t b
  local -a hd=()
  while [[ -n "$r" ]]; do
    case $q in
      s) set="[']" ;;
      a) set="[\\\\']" ;;
      d) set='["\\$`]' ;;
      h) set='[\\$`]' ;;
      *) set=$'[\'"\\\\$`<\n]' ;;
    esac
    pre=${r%%$set*}; SS_OUT+=$pre; r=${r:${#pre}}
    [[ -n "$r" ]] || break
    c=${r:0:1}
    case $q$c in
      [adhn]'\') SS_OUT+=${r:0:2}; r=${r:2}; continue ;;
      s"'"|a"'") q=n ;;
      n"'") q=s ;;
      n'"') q=d ;;
      d'"') q=n ;;
      [dhn]'$')
        if [[ "${r:1:1}" == '(' ]]; then
          r=${r:2}; ss_body || return 1
          INNER+=( "$SS_S" ); SS_OUT+='$SUBST'; continue
        elif [[ $q == n && "${r:1:1}" == "'" ]]; then
          SS_OUT+="\$'"; r=${r:2}; q=a; continue
        fi ;;
      [dhn]'`')
        r=${r:1}; ss_tick || return 1
        INNER+=( "$SS_S" ); SS_OUT+='$SUBST'; continue ;;
      n'<')
        if [[ "$r" == '<<<'* ]]; then SS_OUT+='<<<'; r=${r:3}; continue
        elif [[ "$r" == '<<'* ]]; then
          ss_hd_op; SS_OUT+=$SS_T; hd+=( "$SS_HD" ); continue
        fi ;;
      n$'\n')
        SS_OUT+=$c; r=${r:1}
        for spec in ${hd[@]+"${hd[@]}"}; do
          ss_hd_body "$spec"; t=$SS_T; b=$SS_B
          if [[ "${spec:0:1}" == 0 ]]; then
            ss_top "$b" h || return 1; SS_OUT+=${t:${#b}}
          else
            SS_OUT+=$t
          fi
        done
        hd=(); continue ;;
    esac
    SS_OUT+=$c; r=${r:1}
  done
}

# ss_body: the caller's r starts just after `$(`. SS_S is the body up to the
# matching `)`, which is consumed. Returns 1 when it is not closed.
ss_body() {
  local depth=1 q=n pre c set spec
  local -a hd=()
  SS_S=""
  while :; do
    case $q in
      s) set="[']" ;;
      d) set='["\\]' ;;
      a) set="[\\\\']" ;;
      *) if (( ${#hd[@]} )); then set=$'[\'"\\\\()<$\n]'; else set=$'[\'"\\\\()<$]'; fi ;;
    esac
    pre=${r%%$set*}; SS_S+=$pre; r=${r:${#pre}}
    [[ -n "$r" ]] || return 1
    c=${r:0:1}
    case $q$c in
      [adn]'\') SS_S+=${r:0:2}; r=${r:2}; continue ;;
      s"'"|a"'") q=n ;;
      n"'") q=s ;;
      n'"') q=d ;;
      d'"') q=n ;;
      n'(') (( depth++ )) ;;
      n')') if (( --depth == 0 )); then r=${r:1}; return 0; fi ;;
      n'$') if [[ "${r:1:1}" == "'" ]]; then SS_S+="\$'"; r=${r:2}; q=a; continue; fi ;;
      n'<')
        if [[ "$r" == '<<<'* ]]; then SS_S+='<<<'; r=${r:3}; continue
        elif [[ "$r" == '<<'* ]] && (( depth == 1 )); then
          ss_hd_op; SS_S+=$SS_T; hd+=( "$SS_HD" ); continue
        fi ;;
      n$'\n')
        SS_S+=$c; r=${r:1}
        for spec in ${hd[@]+"${hd[@]}"}; do ss_hd_body "$spec"; SS_S+=$SS_T; done
        hd=(); continue ;;
    esac
    SS_S+=$c; r=${r:1}
  done
}

# ss_tick: the caller's r starts just after a backtick. SS_S is the body up
# to the closing backtick, which is consumed. Returns 1 when it is not closed.
ss_tick() {
  local pre
  SS_S=""
  while :; do
    pre=${r%%[\\\`]*}; SS_S+=$pre; r=${r:${#pre}}
    [[ -n "$r" ]] || return 1
    if [[ "${r:0:1}" == '`' ]]; then r=${r:1}; return 0; fi
    SS_S+=${r:0:2}; r=${r:2}
  done
}

# ss_hd_op: the caller's r starts at `<<`. Consumes the operator and its
# delimiter word into SS_T. SS_HD is <quoted 0|1><strip 0|1><delimiter>.
ss_hd_op() {
  local strip=0 qd=0 w="" c pre
  SS_T='<<'; r=${r:2}
  if [[ "$r" == -* ]]; then strip=1; SS_T+=-; r=${r:1}; fi
  pre=${r%%[!$' \t']*}; SS_T+=$pre; r=${r:${#pre}}
  while [[ -n "$r" ]]; do
    c=${r:0:1}
    case $c in
      "'"|'"')
        pre=${r:1}; pre=${pre%%"$c"*}; w+=$pre
        SS_T+=${r:0:${#pre}+2}; r=${r:${#pre}+2}; qd=1 ;;
      '\') w+=${r:1:1}; SS_T+=${r:0:2}; r=${r:2}; qd=1 ;;
      [$' \t\n;&|<>()']) break ;;
      *) w+=$c; SS_T+=$c; r=${r:1} ;;
    esac
  done
  SS_HD=$qd$strip$w
}

# ss_hd_body <spec>: the caller's r starts at a here-document body. Consumes
# it and its delimiter line: SS_B is the body, SS_T all that was consumed
# (SS_B first). An unterminated body runs to the end.
ss_hd_body() {
  local strip=${1:1:1} w=${1:2} t line ln n
  SS_B=""; SS_T=""
  if (( ! strip )); then
    t=$'\n'$r
    if [[ "$t" == *$'\n'"$w"$'\n'* ]]; then
      t=${t%%$'\n'"$w"$'\n'*}; SS_B=${t:1}
      n=$(( ${#t} + ${#w} + 1 )); SS_T=${r:0:n}; r=${r:n}
    elif [[ "$t" == *$'\n'"$w" ]]; then
      t=${t%$'\n'"$w"}; SS_B=${t:1}; SS_T=$r; r=""
    else
      SS_B=$r; SS_T=$r; r=""
    fi
    return 0
  fi
  while [[ -n "$r" ]]; do
    line=${r%%$'\n'*}; ln=$line
    while [[ "$ln" == $'\t'* ]]; do ln=${ln:1}; done
    SS_T+=$line; r=${r:${#line}}
    if [[ -n "$r" ]]; then SS_T+=$'\n'; r=${r:1}; fi
    [[ "$ln" == "$w" ]] && return 0
    SS_B+=$line$'\n'
  done
}

# What makes a command worth judging, once quotes are removed: it names push,
# or it runs git with a subcommand the shell builds (an expansion in the first
# word after git's options and their values), which could be push
# (`git pu${x}sh`, `git -C dir $sub`). Anything else has nothing for these
# rules to judge, and costs no tokeniser run.
GIT_BUILT='(^|[^[:alnum:]_])git([[:space:]]+-[^[:space:]]*([[:space:]]+[^-[:space:]][^[:space:]]*)?)*[[:space:]]+[^[:space:]]*[$`*?[{]'

# scan_command <command> <pre>: both passes, each from the same starting
# directory; the directory and the walk's state are put back after (a `bash
# -c` code string runs in a child shell, so nothing in it moves this one).
# <pre> 1 means the payload parse tokenised this command already.
scan_command() {
  local start=$vcwd s0=$sub l0=$last_cd t nt
  local -a qt=()
  # The quote-stripping substitution is slow on a long command, so it runs
  # only when the plain text does not already name push.
  if [[ "$1" != *push* ]]; then
    t=${1//[\"\'\\]/}
    [[ "$t" == *push* || "$t" =~ $GIT_BUILT ]] || return 0
  fi
  get_pieces "$1" "${2:-0}"
  assemble
  qt=( "${QT[@]}" ); nt=$NAIVE_TEXT
  sub=0; last_cd=0
  naive_pass "$nt"
  vcwd=$start; sub=0; last_cd=0
  QT=( "${qt[@]}" )
  quote_pass
  vcwd=$start; sub=$s0; last_cd=$l0
  # A third pass, only adding refusals: each substitution is judged as a
  # command of its own, and the command around it with the substitution as
  # one word.
  if [[ "$1" == *'$('* || "$1" == *'`'* ]]; then
    local outer x
    local -a inner=()
    subst_split "$1" \
      || block_push "git push beside a command substitution the guard cannot parse (fail closed)"
    outer=$OUTER; inner=( ${INNER[@]+"${INNER[@]}"} )
    # An unchanged command holds no substitution that runs (a `$(` in single
    # quotes is literal); judging it again would recurse without end.
    [[ "$outer" == "$1" ]] || scan_command "$outer" 0
    for x in ${inner[@]+"${inner[@]}"}; do scan_command "$x" 0; done
    vcwd=$start; sub=$s0; last_cd=$l0
  fi
}

# A backslash-newline continues the line, as the shell would join it. The
# top-level command uses the parse's pieces when it produced them.
pcmd=${cmd//$'\\\n'/ }
if (( ntok >= 0 )); then scan_command "$pcmd" 1; else scan_command "$pcmd" 0; fi

# Backstop over the whole string for spellings the segment parser cannot
# reach (an interpreter's inline code, a here-document): a bare --force or a
# short-flag cluster with an f before any o (after o the rest is -o's value),
# after `git push` (or `git -C x push`) and before
# the next separator or line, so a later command's -f is not read as the push's.
BACKSTOP='git[[:space:]]+((-C|-c)[[:space:]]*[^[:space:]]+[[:space:]]+)*push([[:space:]][^;&|'$'\n'']*)?[[:space:]](--force|-[a-np-zA-Z]*f[a-zA-Z]*)([[:space:]]|$)'
[[ "$pcmd" =~ $BACKSTOP ]] \
  && block_push "git push --force (use --force-with-lease on a pull-request branch)"

# --- escape hatch: one command ------------------------------------------
# The prefix lifts the rules below for the one simple command it stands
# before, and only when nothing else rides along: no separator, pipe,
# background job or line break, and no substitution, anywhere in the text,
# quoted or not. `ALLOW_DESTRUCTIVE=1 true; terraform destroy` used to lift
# every rule for the command after the `;`. The model can type the prefix
# itself, which is why it lifts nothing that must hold (the push rules above).
# ANSI-C quoting ($'\x3b', $'\n') spells a separator without one in the text,
# so the prefix lifts nothing for it. Nor for a command that runs other
# commands from its words or its input: a shell or interpreter, eval, source
# or `.`, xargs, find -exec, a here-doc or here-string (`bash <<< '…'`). Any
# such word anywhere in the rest counts, wherever it stands: a list of where
# a runner may sit kept leaking (`xargs sh -c`, `find -exec sh -c`).
AD_RUNNER='(^|[[:space:]/"'"'"'])(eval|source|xargs|parallel|busybox|watch|su|script|ssh|(ba|da|z|k|fi|c|tc|mk)?sh|python[0-9.]*|perl|ruby|node|deno|bun|php|lua|[gmn]?awk|-exec|-execdir|-ok|-okdir)([[:space:]"'"'"']|$)'
AD_DOT='^([[:space:]]+[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*)*[[:space:]]+((env|command|exec|nohup|sudo|doas|time|nice)[[:space:]]+)*\.[[:space:]]'
# Arithmetic `$(( ))` is no substitution: one with no parens or `$` inside
# is dropped before the `$(` test. `$((cmd) )` is a substitution in bash, and
# keeps its `$(`.
AD_ARITH='\$\(\([[:alnum:]_ 	+*/%<>=!~^?:,.-]*\)\)'
if [[ "$cmd" =~ ^[[:space:]]*ALLOW_DESTRUCTIVE=1[[:space:]] ]]; then
  ad_rest=${cmd#*ALLOW_DESTRUCTIVE=1}
  # A redirect that names a descriptor (`2>&1`, `&>f`, `>&2`) is no separator.
  ad_rest=${ad_rest//'&>'/}; ad_rest=${ad_rest//'>&'/}; ad_rest=${ad_rest//'<&'/}
  while [[ "$ad_rest" =~ $AD_ARITH ]]; do
    ad_rest=${ad_rest/"${BASH_REMATCH[0]}"/}
  done
  if [[ "$ad_rest" != *[\;\&\|\`$'\n'$'\r']* && "$ad_rest" != *'$('* \
        && "$ad_rest" != *"\$'"* \
        && "$ad_rest" != *'<<'* \
        && "$ad_rest" != *'<('* && "$ad_rest" != *'>('* ]] \
     && ! [[ "$ad_rest" =~ $AD_RUNNER ]] && ! [[ "$ad_rest" =~ $AD_DOT ]]; then
    exit 0
  fi
fi

# --- rules --------------------------------------------------------------
# Ordered roughly by blast radius.

# A keyword only counts when it BEGINS a command word: start of string,
# whitespace, or a shell separator. Unanchored, `rm` matched inside any word
# ending -rm, so "Terraform from", "perform full" and `git commit -m "platform
# fixes"` were all blocked as a recursive delete. Same class for mkfs/dropdb.
CMD_START='(^|[[:space:];&|(])'
# The rm trigger only decides whether trimtab.rmtargets judges the command, so
# it errs wide (ADR 0093). It reads the command with quotes and backslashes
# removed, so `\rm`, `r''m` and `rm -\rf` are seen as rm. It takes rm after a
# quote, backtick, `/` or `=` too (`bash -c 'rm …'`, `/bin/rm`, `x=rm; $x`),
# and any later word that is a short flag holding r, R or f, or a long flag
# starting --r or --f: options may follow operands (`rm ~ -rf`).
rm_flat=${cmd//[\"\'\\]/}
RM_ANY="(^|[[:space:];&|(\`/=])rm([[:space:];&|)].*)?[[:space:]]-([a-zA-Z]*[rRfF]|-[rf])"

# Recursive or forced rm: every target is judged
if [[ "$rm_flat" =~ $RM_ANY ]]; then
  # Same catch, accurate reason: `docker rm -f` is a container removal, not a
  # recursive unlink. Narrowed to what the rm rule already caught -- a
  # top-level docker rule would also take `docker volume rm`, and widening the
  # guard is a separate decision from correcting a message.
  if [[ "$cmd" =~ ${CMD_START}(docker|podman)([[:space:]]+[a-z]+)*[[:space:]]+rm([[:space:]]|$) ]]; then
    block "docker/podman container removal"
  fi
  # The targets are judged one by one (ADR 0093): each must be strictly under
  # /tmp, /var/tmp or $TMPDIR, or git-ignored with nothing tracked under it.
  # A substring test passed `rm -rf ~/Documents /tmp/x` and `rm -rf / # /tmp/`,
  # and refused `rm -rf build` and `rm -rf "$TMPDIR/x"`. Any fault refuses.
  rm_here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")" 2>/dev/null) || rm_here=""
  [[ -n "$rm_here" && -r "$rm_here/run_module.py" ]] \
    || block "recursive rm: hooks/run_module.py is missing, so the targets cannot be judged (fail closed)"
  command -v python3 >/dev/null 2>&1 \
    || block "recursive rm: python3 is not available, so the targets cannot be judged (fail closed)"
  rm_bound=()
  command -v timeout >/dev/null 2>&1 && rm_bound=(timeout -k 1 8)
  # -X pycache_prefix: a planted __pycache__ beside the package is never loaded (ADR 0063 §2).
  rm_why=$(${rm_bound[@]+"${rm_bound[@]}"} python3 -I -S -B -X pycache_prefix=/dev/null/trimtab \
             "$rm_here/run_module.py" "$rm_here/.." trimtab.rmtargets <<<"$payload" 2>/dev/null)
  rm_rc=$?
  if (( rm_rc != 0 )); then
    block "recursive rm outside a scratch path: ${rm_why:-the targets could not be judged (exit $rm_rc; fail closed)}"
  fi
fi

# Whole-disk or device writes
[[ "$cmd" =~ dd[[:space:]].*of=/dev/ ]] && block "dd writing to a block device"
[[ "$cmd" =~ ${CMD_START}mkfs(\.[a-z0-9]+)?([[:space:]]|$) ]] && block "filesystem creation"

# GCP: anything that deletes, and the SQL/Run/secrets surface specifically
[[ "$cmd" =~ gcloud[[:space:]].*[[:space:]]delete([[:space:]]|$) ]] \
  && block "gcloud delete"
[[ "$cmd" =~ gcloud[[:space:]]+sql[[:space:]]+instances[[:space:]]+(patch|restart|failover|restore-backup) ]] \
  && block "mutating gcloud sql instances operation"
[[ "$cmd" =~ gcloud[[:space:]]+(beta[[:space:]]+)?billing ]] \
  && block "gcloud billing change"
[[ "$cmd" =~ gcloud[[:space:]]+secrets[[:space:]]+(destroy|delete|disable) ]] \
  && block "Secret Manager destruction"
[[ "$cmd" =~ gcloud[[:space:]]+projects[[:space:]]+(delete|set-iam-policy) ]] \
  && block "project deletion or IAM policy replacement"

# GCS bulk delete. `rm` may follow the tool directly (`gsutil rm`,
# `gcloud storage rm`) or after options (`gsutil -m rm`); the pattern used to
# need a word between them, so the direct forms passed.
# A recursive flag must be a whole word: `-r` inside `gs://my-reports/a.txt`
# is no flag.
# The tool may also follow `/` (`/usr/bin/gsutil`), a backtick or a quote
# (`sh -c "gsutil -m rm gs://b/*"`), and `gcloud alpha|beta storage` is the
# same command. Flags and wildcards are judged in the tool's own command only,
# up to the next separator or comment, so `gsutil rm gs://b/a.txt && ls *.log`
# is no bulk delete. A `#` is only taken as a comment when no quote comes
# before it: in `gsutil rm "gs://b/a #x" -r` it is part of an argument.
# `-I` (`--read-paths-from-stdin`) reads the delete list from stdin, so it is
# a bulk delete like `-r`. Wildcards are `*`, `?` and a `[...]` class.
GCS_START=$'(^|[[:space:];&|(`/"\'])'
GCS_WORD=$'[^[:space:];&|\n]'
GCS_SEG=$'[^;&|\n]*'
GCS_FLAG_END=$'([[:space:];&|)`"\']|$)'
GCS_BULK_FLAG='(-[A-Za-z]*[rRI][A-Za-z]*|--recursive|--read-paths-from-stdin)'
GCS_WILD='[*?]|\[[^]]+\]'
if [[ "$cmd" =~ ${GCS_START}(gsutil|gcloud[[:space:]]+((alpha|beta)[[:space:]]+)?storage)([[:space:]]+${GCS_WORD}+)*[[:space:]]+rm[[:space:]]${GCS_SEG} ]]; then
  gcs_seg="${BASH_REMATCH[0]}"
  gcs_pre="${gcs_seg%%[[:space:]]#*}"
  [[ "$gcs_pre" == *[\"\']* ]] || gcs_seg="$gcs_pre"
  [[ "$gcs_seg" =~ [[:space:]]${GCS_BULK_FLAG}${GCS_FLAG_END}|${GCS_WILD} ]] \
    && block "recursive or wildcard object delete"
fi

# Terraform
[[ "$cmd" =~ terraform[[:space:]]+destroy ]]              && block "terraform destroy"
[[ "$cmd" =~ terraform[[:space:]]+apply.*-auto-approve ]] && block "terraform apply without review"
[[ "$cmd" =~ terraform[[:space:]]+state[[:space:]]+rm ]]  && block "terraform state rm"

# Kubernetes
[[ "$cmd" =~ kubectl[[:space:]]+delete ]] && block "kubectl delete"

# Git history rewriting. Pushes are handled by the push rules above.
[[ "$cmd" =~ git[[:space:]]+reset[[:space:]]+--hard ]] && block "git reset --hard"
[[ "$cmd" =~ git[[:space:]]+clean[[:space:]]+-[a-zA-Z]*[dfx] ]] && block "git clean"

# Piping the network straight into a shell
[[ "$cmd" =~ (curl|wget)[[:space:]].*\|[[:space:]]*(sudo[[:space:]]+)?(ba)?sh ]] \
  && block "piping a downloaded script into a shell"

# Database drops
#
# This rule was uppercase-only, and required whitespace on BOTH sides of the
# keyword. Bash =~ is case-sensitive, and quoted SQL puts a quote character
# before the keyword -- so it caught nothing it was written for, not even
# `psql -c "DROP TABLE orders"`. Match either case explicitly rather than with
# `shopt -s nocasematch`, which is global and would quietly relax every other
# rule in this file.
SQL_KEYWORD='([Dd][Rr][Oo][Pp]|[Tt][Rr][Uu][Nn][Cc][Aa][Tt][Ee])'
SQL_BEFORE='(^|[[:space:];&|("'"'"'])'
[[ "$cmd" =~ (psql|mysql)([[:space:]]|$).*${SQL_BEFORE}${SQL_KEYWORD}([[:space:]]|$) ]] \
  && block "SQL DROP/TRUNCATE"
[[ "$cmd" =~ ${CMD_START}dropdb([[:space:]]|$) ]] && block "dropdb"

exit 0
