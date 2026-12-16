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
#   The prefix never lifts the force-push rule: the model can type a prefix
#   itself, so it is no override for a rule that must hold
#   (docs/adr/0036-guard-bash-refuses-force-pushes-and-pushes-to-the-default-branch.md).
#
# Not guarded here (docs/adr/0096-guard-bash-drops-the-rm-gcs-and-default-branch-rules.md):
# recursive rm, GCS bulk deletes and pushes to the default branch. The
# machines hold no keys, the cloud account is read-only, and the server's
# ruleset refuses a push to the default branch.
# Override for a whole session:  export HOOK_ALLOW_DESTRUCTIVE=1
#   (must be exported before launching claude, or set in settings env —
#    an inline prefix on the Bash tool's command never reaches this process)
#
# KNOWN LIMITATION — matching is over the whole command string, including
# heredoc bodies, commit messages and --grep arguments: text that is data and
# will never execute. Anchoring the keywords to a command-word start (below)
# removes the accidental hits, but a command that legitimately *quotes*
# `terraform destroy` in documentation or test data still blocks. Telling
# code from data properly means parsing shell, which is not worth it here. Prefer writing such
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
# both land here. Everything after the parse is a bash builtin: jq/python3 and
# cat are this guard's whole external surface.
if [[ -z "$payload" ]]; then
  echo "guard-bash: empty hook payload. Blocking (fail closed)." >&2
  exit 2
fi

# Extract .tool_input.command, using jq if present, else python3.
# A parse failure must be distinguishable from an empty command: the former
# blocks, the latter is allowed. Trusting the output alone conflates them.
if command -v jq >/dev/null 2>&1; then
  if ! cmd=$(printf '%s' "$payload" | jq -r '.tool_input.command // ""' 2>/dev/null); then
    echo "guard-bash: cannot parse hook payload. Blocking (fail closed)." >&2
    exit 2
  fi
elif command -v python3 >/dev/null 2>&1; then
  # -I: isolated, so a json.py in the working directory (the repository under
  # work) or a PYTHON* variable cannot stand in for the standard library.
  if ! cmd=$(printf '%s' "$payload" | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
c = (d.get("tool_input") or {}).get("command") or ""
print(c if isinstance(c, str) else json.dumps(c))' 2>/dev/null); then
    echo "guard-bash: cannot parse hook payload. Blocking (fail closed)." >&2
    exit 2
  fi
else
  echo "guard-bash: needs jq or python3. Run: sudo apt install jq" >&2
  exit 2
fi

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

# --- force push (the inline prefix does not lift this) --------------------
# A push that forces without a lease is refused: --force and the prefixes git
# accepts for it, a short-flag cluster with an f before any o (after o the
# rest is -o's value), a +refspec, and --mirror, which forces too. This runs
# BEFORE the ALLOW_DESTRUCTIVE prefix is honoured: the model can type that
# prefix itself. Only an exported HOOK_ALLOW_DESTRUCTIVE lifts it.
# A push to the default branch is not judged here: the server's ruleset
# refuses it (docs/adr/0096-guard-bash-drops-the-rm-gcs-and-default-branch-rules.md).
# One regex over the whole command, backslash-newlines joined: `git`, its
# global options and their values, `push`, then the flag before the next
# separator or line, so a later command's -f is not read as the push's.
# A global option's value may be quoted and hold spaces (`-C "my dir"`), and
# the flag itself may be quoted whole (`"--force"`, `'-f'`): the shell strips
# those quotes before git reads the word (review of #229). A flag the shell
# builds (`$F`, `$(echo -f)`) is not seen: ADR 0096 records the gap.
block_push() {
  cat >&2 <<EOF
BLOCKED by guard-bash: $1

Command: $cmd

A force push is refused; a rewrite of a pull-request branch uses
--force-with-lease. The ALLOW_DESTRUCTIVE prefix does not lift this rule. Do
not retry it by another route; if it is genuinely required, stop and ask the
operator to run it themselves.
EOF
  exit 2
}
pcmd=${cmd//$'\\\n'/ }
FP_SQ="'[^']*'"
FP_DQ='"[^"]*"'
FP_VAL="($FP_DQ|$FP_SQ|[^-[:space:];&|\"'][^[:space:];&|]*)"
FP_OPT="-[^[:space:];&|\"'=]*(=($FP_DQ|$FP_SQ|[^[:space:];&|]*))?"
FP_FLAG="--forc?e?|--mirr?o?r?|-[a-np-zA-Z]*f[a-zA-Z]*|\\+[^[:space:];&|\"']+"
FORCE_PUSH="(^|[^[:alnum:]_.-])git([[:space:]]+$FP_OPT([[:space:]]+$FP_VAL)?)*[[:space:]]+push([[:space:]][^;&|"$'\n'"]*)?[[:space:]]($FP_FLAG|\"($FP_FLAG)\"|'($FP_FLAG)')([[:space:];&|]|$)"
[[ "$pcmd" =~ $FORCE_PUSH ]] \
  && block_push "git push that forces without a lease (use --force-with-lease on a pull-request branch)"

# --- escape hatch: one command ------------------------------------------
# The prefix lifts the rules below for the one simple command it stands
# before, and only when nothing else rides along: no separator, pipe,
# background job or line break, and no substitution, anywhere in the text,
# quoted or not. `ALLOW_DESTRUCTIVE=1 true; terraform destroy` used to lift
# every rule for the command after the `;`. The model can type the prefix
# itself, which is why it lifts nothing that must hold (the force-push rule
# above).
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
# whitespace, or a shell separator. Unanchored, `mkfs` and `dropdb` matched
# inside any longer identifier (`mkfsck`, `dropdbname`).
CMD_START='(^|[[:space:];&|(])'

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

# Terraform
[[ "$cmd" =~ terraform[[:space:]]+destroy ]]              && block "terraform destroy"
[[ "$cmd" =~ terraform[[:space:]]+apply.*-auto-approve ]] && block "terraform apply without review"
[[ "$cmd" =~ terraform[[:space:]]+state[[:space:]]+rm ]]  && block "terraform state rm"

# Kubernetes
[[ "$cmd" =~ kubectl[[:space:]]+delete ]] && block "kubectl delete"

# Git history rewriting. A force push is handled by the rule above.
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
