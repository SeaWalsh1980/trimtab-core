#!/bin/bash
# PreToolUse hook, matcher: Bash. Registered in settings.base.json; changing
# that registration is a security-control change (ADR 0011).
#
# Refuses the GitHub writes the operator owns: a PR opened as anything but a
# draft, an approving review, resolving a review thread, API writes to the
# default branch (and `gh repo sync --force`), deleting a workflow run or its
# logs, and dispatching a workflow; and, for plan runs, the writes to a plan/*
# ref and the closing of a plan PR (E12, E14-E17, E19). The rules, the spellings
# read and the residuals are in trimtab/adapters/guard_github.py,
# docs/adr/0037-guard-github-refuses-the-github-writes-the-operator-owns.md,
# docs/adr/0055-guard-github-refuses-deleting-runs-and-dispatching-workflows.md
# and docs/adr/0063-the-plan-run-enforcement-gate.md.
# Exit 2 = blocked, with a message that names the rule and never quotes the
# command.
#
# Fails CLOSED (ADR 0001): an empty payload, a payload that is not a JSON
# object, a missing or too-old python3, a missing loader or an adapter error
# all block. The bash prefilter below decides only that a command cannot be
# about GitHub, and a payload that hides its text from it (a JSON \u escape,
# ANSI-C quoting) goes to the adapter.
#
# Fast path: python3 starts only for a command naming gh, graphql, a
# github.com host, a gh subcommand (pr create, api, …) or a push, once quotes
# and backslashes are removed. Anything else exits after one bash startup.
#
# Session override: export HOOK_ALLOW_GITHUB=1
#   (must be exported before launching claude — an inline prefix on a Bash
#    command never reaches this process). The operator's decision only.

# Before any command: tools are named bare, and the inherited PATH starts with
# a user-writable directory (docs/adr/0067-hooks-reset-path-first.md).
export PATH=/usr/bin:/bin
set -uo pipefail   # deliberately not -e: an unexpected non-zero must not
                   # short-circuit into a silent pass

[[ "${HOOK_ALLOW_GITHUB:-0}" == "1" ]] && exit 0

block() {
  echo "guard-github: blocked: $1" >&2
  exit 2
}

payload=$(cat) || block "the hook payload could not be read"
[[ -n "$payload" ]] || block "empty hook payload"
trimmed="${payload#"${payload%%[![:space:]]*}"}"
[[ "$trimmed" == "{"* ]] || block "the hook payload is not a JSON object"

# JSON's whitespace escapes (\n, \t, …) become spaces, so a command on its own
# line still starts a word; then quotes and backslashes go, so g"h" and g\h
# read as gh. A \u escape or $'…' can spell any letter, so either sends the
# payload to the adapter.
# A backslash before a newline joins the lines (`pu\<newline>sh` is `push`); in the JSON it is the four
# characters `\\\n`. It goes first, before the escape for the newline would turn it into a space.
bsnl='\\\n'
flat=${payload//"$bsnl"/}
flat=${flat//\\[nrtbf]/ }
flat=${flat//[\"\'\\]/}
# Besides the names, gh's own subcommands: a command word the shell builds
# (${G}h, /usr/bin/g?) hides `gh` but not what follows it.
about_github='(^|[^A-Za-z0-9_.-])gh([^A-Za-z0-9_.-]|$)|graphql|github\.com'
# Options, or expansions that may be options, may sit between a group and its
# command (`run -R o/r delete`, `run $F delete`).
opt='((-|\$)[^[:space:]]+[[:space:]]+([^[:space:]-][^[:space:]]*[[:space:]]+)?)*'
about_github+="|(^|[^A-Za-z0-9_])(pr[[:space:]]+${opt}(create|new|review|close|merge|update-branch)|api[[:space:]]|repo[[:space:]]+${opt}sync|alias[[:space:]]+(set|import)|run[[:space:]]+${opt}delete|workflow[[:space:]]+${opt}run|issue[[:space:]]+${opt}close)"
# A push writes remote refs, plan/* among them (ADR 0063 §5): the word `push`, a plumbing push, or a git
# subcommand the shell builds (`git $C origin x`) goes to the adapter, which reads it. So does the binary
# `git-push`, and any brace expansion, since one can spell any letter (`git pu{s,}h`, `g{i,}t pu{s,}h`,
# `{git,push}`, `pu{s..s}h`): the braces of the payload's own JSON hold other braces between them, or no
# comma, so they do not match. The group's length is not capped, since padding past a cap would skip the
# adapter; the match stays linear because a scan from a `{` stops at the next brace of either kind.
about_github+="|(^|[^A-Za-z0-9_.-])(push|send-pack|http-push)([^A-Za-z0-9_.-]|$)|(^|[^A-Za-z0-9_.-])git[[:space:]]+(-[^[:space:]]+[[:space:]]+)*[^[:space:]]*[\$\`]"
about_github+="|git-(push|send-pack|http-push)|\{[^{}]*,[^{}]*\}|\{[^{}]*\.\.[^{}]*\}"
# `trimtab review-round` goes to the adapter, which records the call for the review loop (ADR 0104 §5). A
# literal match only: a call this misses is not recorded, and the loop then decides nothing (fails closed).
about_github+="|review-round"
# The regex's time grows steeply with a long crafted command (over 20 s at 140 KB,
# ADR 0055), and a hook that outlives its timeout fails open. So a long payload
# goes to the adapter, which stops itself and blocks.
if (( ${#payload} <= 32768 )) && [[ "$payload" != *'\u'* && "$payload" != *"\$'"* ]]; then
  shopt -s nocasematch
  if ! [[ "$flat" =~ $about_github ]]; then
    # git beside a word the shell builds (`G=git P=pus; $G ${P}h …`), or a command that assigns variables and
    # expands them (`A=gi B=t; $A$B …`), can spell a push without ever naming it.
    git_word='(^|[^A-Za-z0-9_.-])git([^A-Za-z0-9_.-]|$)'
    assigned='(^|[^A-Za-z0-9_.-])[A-Za-z_][A-Za-z0-9_]*='
    # A command substitution (`$(printf gi)t pu$(echo s)h …`) can spell any word, so any command holding one
    # goes to the adapter, which refuses a command word assembled from a substitution and other characters.
    if [[ "$flat" == *'$('* || "$flat" == *'`'* ]]; then
      :
    else
      [[ "$flat" == *'$'* ]] && [[ "$flat" =~ $git_word || "$flat" =~ $assigned ]] || exit 0
    fi
  fi
  shopt -u nocasematch
fi

command -v python3 >/dev/null 2>&1 || block "python3 is not available, so a command naming GitHub cannot be read"
# -P exists only from 3.11, so the probe is also the version check.
python3 -P -I -S -c '' >/dev/null 2>&1 || block "python3 3.11 or later is not available"

here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
[[ -r "$here/run_module.py" ]] || block "hooks/run_module.py is missing"
# -I -S: no working directory (a trimtab/ there cannot shadow this checkout's
# package), no site-packages of any kind, no PYTHON* variables. run_module.py
# loads the package without putting the root on sys.path, so no file at the
# root can stand in for a module (ADR 0035). -B: write no bytecode beside the
# package.
# A hook that outlives its 10 s timeout fails open, so the adapter stops itself
# at 6 s (and blocks), and `timeout` kills it at 7 s if that did not happen;
# either way the exit is non-zero and blocks below.
deadline=()
command -v timeout >/dev/null 2>&1 && deadline=(timeout -k 1 7)
${deadline[@]+"${deadline[@]}"} python3 -I -S -B -X pycache_prefix=/dev/null/trimtab \
  "$here/run_module.py" "$here/.." trimtab.adapters.guard_github <<<"$payload"
rc=$?
[[ $rc -eq 0 ]] && exit 0
# The adapter printed its reason; any other non-zero is a fault, and blocks.
[[ $rc -eq 2 ]] || echo "guard-github: blocked: the adapter failed (exit $rc)" >&2
exit 2
