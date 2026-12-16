#!/bin/bash
# PreToolUse hook, matcher: mcp__.*
#
# MCP write policy: an MCP tool call that may write waits for the operator to
# approve it, one call at a time. Reads by name pass. The reasons, the
# measurements and the rejected options are in
# docs/adr/0013-guard-mcp-asks-before-mcp-tools-that-may-write.md.
#
# Answers, always with exit 0:
#   no output                      no decision; the session's permission rules apply
#   permissionDecision "ask"       the operator is prompted for this call
#   permissionDecision "deny"      refused, with a reason the model reads; for
#                                  mcp__ccd_pr__set_monitor (ADR 0028) and the
#                                  pull-request writes the operator owns
#                                  (ADR 0038)
# Unlike the other guards this one never exits 2: the operator wants to approve
# a write, not lose the tool. Outside an interactive session an ask ends as a
# denial (measured, ADR 0013).
#
# Checks run in this order, and the first that answers wins. Every check is by
# name only except those marked [args], which also read the call's
# arguments.
#
#   the last __ part, on any server (ADR 0038):
#     names a review thread, review, comment or
#     conversation and says resolve (unresolve
#     removed first, any case)                      -> deny
#     merge_pull_request                            -> deny
#     [args] create_pull_request                    -> deny unless draft is true
#     [args] pull_request_review_write,
#     create_pull_request_review,
#     create_and_submit_pull_request_review,
#     submit_pending_pull_request_review            -> deny an APPROVE event, a
#                                                      resolving method, or one
#                                                      it cannot read
#     anything they do not deny falls through to the checks below
#   [args] mcp__ccd_pr__set_monitor (CCD_OWN_PR)    -> pass when its url is a PR
#                                                      this session created, or
#                                                      it is the auto-archive
#                                                      switch alone; deny
#                                                      otherwise, never ask
#                                                      (ADR 0028)
#   a full name on the desktop app's exact-name list
#   (CCD_ALLOW below, ADR 0027)                     -> pass
#   mcp__ccd_session__start_session, by exact full
#   name (SESSION_START_ALLOW below, ADR 0084)      -> pass
#   mcp__ccd_session_mgmt__archive_session, by exact
#   full name (SESSION_ARCHIVE_ALLOW below, ADR 0087) -> pass
#   mcp__ccd_session_mgmt__send_message, by exact
#   full name (SESSION_MESSAGE_ALLOW below, ADR 0087) -> pass
#   mcp__claude-artifacts__db_get and __guide, by exact
#   full name (ARTIFACTS_READ_ALLOW below, ADR 0089) -> pass
#   mcp__hearthbot__no_reply_needed, __post_message,
#   __update_progress_checklist and
#   __message_coordinator, by exact full name
#   (HEARTHBOT_ALLOW below, ADR 0089, 0090, 0091)   -> pass
#   [args] mcp__github__update_pull_request
#   (PR_EDIT below, ADR 0034, ADR 0052)             -> pass when it sets only
#                                                      title, body, reviewers or
#                                                      the draft flag; ask
#                                                      otherwise
#   [args] mcp__github__create_pull_request
#   (PR_CREATE below, ADR 0052)                     -> a draft, the denies above
#                                                      having refused any other:
#                                                      pass when every argument
#                                                      is on its list; ask
#                                                      otherwise
#   [args] mcp__github__add_issue_comment,
#   mcp__github__add_reply_to_pull_request_comment
#   (PR_COMMENT, PR_REPLY below, ADR 0052)          -> pass when every argument
#                                                      is on its list; ask
#                                                      otherwise
#   [args] mcp__github__issue_write
#   (ISSUE_WRITE below, ADR 0052)                   -> pass when its method is
#                                                      create or update and every
#                                                      argument is on its list;
#                                                      ask otherwise
#   a full name on the PR-workflow exact-name list
#   (PR_WORKFLOW_ALLOW below, ADR 0034)             -> pass
#   a <tool> part on the exact-name list of reads
#   that ask, on any server (READ_NAMED_ASK below,
#   ADR 0013 amendment 2026-12-16)                  -> ask
#   a <tool> part on the exact-name read list, on any
#   server (TOOL_READ_ALLOW below, ADR 0013)        -> pass
#   <tool> starting gtm_                           -> ask: its verb is in an
#                                                      argument, not its name
#   mcp__<server>__<tool> whose <tool>, after at most one namespace from
#   ZohoBooks_, ZohoInventory_ or ZohoWorkdrive_ (exact case, stripped once),
#   starts with a read verb (get, list, search, query, read, in any case,
#   then _ or -)                                    -> pass, unless
#   <tool> contains key, token, secret, password or credential, in any
#   case                                            -> ask
#   <tool> contains link or download, in any case
#   (a URL that opens data to whoever holds it)     -> ask
#   anything else                                   -> ask
#
# Fails CLOSED by asking: an empty or unparseable payload, a missing parser
# (neither jq nor python3, ADR 0001), and a name that is not of the
# mcp__<server>__<tool> shape all ask.
#
# Session override: export HOOK_ALLOW_MCP=1
#   (must be exported before launching claude — an inline prefix on a Bash
#    command never reaches this process). The operator's decision only.

# Before any command: tools are named bare, and the inherited PATH starts with
# a user-writable directory (docs/adr/0067-hooks-reset-path-first.md).
export PATH=/usr/bin:/bin
set -uo pipefail   # deliberately not -e: an unexpected non-zero must not
                   # short-circuit into a silent pass

[[ "${HOOK_ALLOW_MCP:-0}" == "1" ]] && exit 0

# The reason is printed inside a JSON string, so it carries fixed text and, at
# most, a name already checked against [A-Za-z0-9_-]. Never the arguments: they
# can hold anything, secrets included.
ask() { # ask <reason>
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"guard-mcp: %s"}}\n' "$1"
  exit 0
}
# The same contract for a deny: fixed text, never the arguments.
deny() { # deny <reason>
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"guard-mcp: %s"}}\n' "$1"
  exit 0
}

payload=$(cat)

# jq reports empty stdin as a successful parse of nothing; see ADR 0001.
[[ -z "$payload" ]] && ask "empty hook payload, so the call cannot be classified. Approve it only if you intended it."

# Emits tool_name when the payload is one JSON object whose tool_name is a
# string, and nothing otherwise. A parse error or a second value of any kind
# fails: jq reads every value at once (-s) and accepts exactly one object, as
# python3's json.load does, so the two parsers agree.
if command -v jq >/dev/null 2>&1; then
  name=$(printf '%s' "$payload" | jq -rs 'if length == 1 and (.[0] | type) == "object" then (.[0].tool_name | strings) else empty end' 2>/dev/null)
  rc=$?
elif command -v python3 >/dev/null 2>&1; then
  # -I: isolated, so a json.py in the working directory (the repository under
  # work) or a PYTHON* variable cannot stand in for the standard library.
  name=$(printf '%s' "$payload" | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
n = d.get("tool_name") if isinstance(d, dict) else None
sys.stdout.write(n if isinstance(n, str) else "")
' 2>/dev/null)
  rc=$?
else
  ask "neither jq nor python3 is available to read the call, so it cannot be classified (fail closed, ADR 0001). Approve it only if you intended it."
fi
[[ $rc -eq 0 ]] || ask "the hook payload could not be parsed, so the call cannot be classified. Approve it only if you intended it."

# The name must be one line of the characters Claude Code uses in MCP names.
# This check is also what makes $name safe to print inside the JSON reason.
[[ "$name" =~ ^mcp__[A-Za-z0-9_-]+$ ]] \
  || ask "the call is not named as an MCP tool (mcp__<server>__<tool>), so it cannot be classified. Approve it only if you intended it."

# The pull-request writes the operator owns are denied before any pass below
# can answer (ADR 0038): a merge, a pull request opened as anything but a
# draft, an approving review, and resolving a review thread. A deny, not an
# ask: approving the prompt would be the agent's own approval of the act the
# rule reserves for a person. Matched on the last __ part of the name, on any
# server, since a server's name is set per deployment; denying the same tool
# name on another server costs a refusal, never a pass.
gh_tool="${name##*__}"
# Resolving, in any case, with every "unresolve" removed first: reopening a
# thread is not resolving it. Builtins only, so no missing tr or awk can make
# the match come up empty.
resolve_word() { # resolve_word <text>  — true when it says "resolve"
  local t="${1//[Uu][Nn][Rr][Ee][Ss][Oo][Ll][Vv][Ee]/}"
  [[ "$t" == *[Rr][Ee][Ss][Oo][Ll][Vv][Ee]* ]]
}
case "$gh_tool" in
  *[Tt][Hh][Rr][Ee][Aa][Dd]*|*[Rr][Ee][Vv][Ii][Ee][Ww]*|*[Cc][Oo][Mm][Mm][Ee][Nn][Tt]*|*[Cc][Oo][Nn][Vv][Ee][Rr][Ss][Aa][Tt][Ii][Oo][Nn]*)
    resolve_word "$gh_tool" \
      && deny "$name resolves a review thread. Only the thread's author resolves it, so it is denied (ADR 0038). Reply to the thread instead and leave it open." ;;
esac
GH_MERGE=(
  merge_pull_request
)
GH_CREATE=(
  create_pull_request
)
GH_REVIEW=(
  pull_request_review_write create_pull_request_review
  create_and_submit_pull_request_review submit_pending_pull_request_review
)
# gh_args <mode>  — the verdict of the argument check for create or review,
# read inside the parser so no argument reaches this script or a reason.
# create: draft (draft is the JSON true) or not-draft. issue: listed (method is
# exactly create or update) or unlisted. review: approve (event
# APPROVE, in any case or spacing), resolve (a method that resolves), unreadable
# (an event or method that is not a string) or other. Either mode: no-object.
# Anything else, an empty answer included, means the parser did not finish.
# No regular expressions: a jq built without regex support fails on gsub,
# which would deny every review. White space is the six ASCII characters
# (tab, newline, vertical tab, form feed, carriage return, space) in both
# parsers, so the two agree.
gh_args() {
  local mode="$1" v rc
  if command -v jq >/dev/null 2>&1; then
    v=$(printf '%s' "$payload" | jq -r --arg mode "$mode" '
      .tool_input as $a
      | if ($a | type) != "object" then "no-object"
        elif $mode == "create" then (if $a.draft == true then "draft" else "not-draft" end)
        elif $mode == "issue" then (if $a.method == "create" or $a.method == "update" then "listed" else "unlisted" end)
        elif ($a | has("event")) and ($a.event | type) != "string" then "unreadable"
        elif ($a | has("event")) and ($a.event | ascii_upcase | explode | map(select(. != 32 and (. < 9 or . > 13))) | implode) == "APPROVE" then "approve"
        elif ($a | has("method")) and ($a.method | type) != "string" then "unreadable"
        elif ($a | has("method")) and ($a.method | ascii_downcase | split("unresolve") | join("") | contains("resolve")) then "resolve"
        else "other" end' 2>/dev/null)
    rc=$?
  else
    v=$(printf '%s' "$payload" | python3 -I -c '
import json, sys
mode, a = sys.argv[1], json.load(sys.stdin).get("tool_input")
def upper(s):  # ASCII only, as jq ascii_upcase
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)
def lower(s):  # ASCII only, as jq ascii_downcase
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)
if not isinstance(a, dict):
    v = "no-object"
elif mode == "create":
    v = "draft" if a.get("draft") is True else "not-draft"
elif mode == "issue":
    v = "listed" if a.get("method") in ("create", "update") and isinstance(a.get("method"), str) else "unlisted"
elif "event" in a and not isinstance(a["event"], str):
    v = "unreadable"
elif "event" in a and "".join(c for c in upper(a["event"]) if c not in " \t\n\v\f\r") == "APPROVE":
    v = "approve"
elif "method" in a and not isinstance(a["method"], str):
    v = "unreadable"
elif "method" in a and "resolve" in lower(a["method"]).replace("unresolve", ""):
    v = "resolve"
else:
    v = "other"
sys.stdout.write(v)
' "$mode" 2>/dev/null)
    rc=$?
  fi
  # A verdict counts only from a parser that finished.
  [[ $rc -eq 0 ]] || v="(failed)"
  printf '%s' "$v"
}
for t in "${GH_MERGE[@]}"; do
  [[ "$gh_tool" == "$t" ]] \
    && deny "$name merges a pull request. A merge is not made through an MCP tool: it goes through the project's own merge route and its gates, so it is denied (ADR 0038). Report it to the operator."
done
for t in "${GH_CREATE[@]}"; do
  [[ "$gh_tool" == "$t" ]] || continue
  case "$(gh_args create)" in
    draft) ;;
    not-draft)
      deny "$name opens a pull request that is not a draft. A pull request opens as a draft (draft set to true), so it is denied (ADR 0038). Call it again with draft true." ;;
    no-object)
      deny "$name carries no argument object, so its draft flag cannot be read and it is denied (fail closed, ADR 0038)." ;;
    *)
      deny "$name could not have its arguments read, so it is denied (fail closed, ADR 0038). This says nothing about the call." ;;
  esac
done
for t in "${GH_REVIEW[@]}"; do
  [[ "$gh_tool" == "$t" ]] || continue
  case "$(gh_args review)" in
    other) ;;
    approve)
      deny "$name approves a pull request. Approval is the code owner's, never the agent's, so it is denied (ADR 0038). A comment review is allowed." ;;
    resolve)
      deny "$name resolves a review thread. Only the thread's author resolves it, so it is denied (ADR 0038). Reply to the thread instead and leave it open." ;;
    unreadable)
      deny "$name carries an event or method that is not text, so whether it approves or resolves cannot be read and it is denied (fail closed, ADR 0038)." ;;
    no-object)
      deny "$name carries no argument object, so its event cannot be read and it is denied (fail closed, ADR 0038)." ;;
    *)
      deny "$name could not have its arguments read, so it is denied (fail closed, ADR 0038). This says nothing about the call." ;;
  esac
done

# Auto-fix on a PR, by exact full name (ADR 0028). It passes only for a PR this
# session created, as recorded by hooks/pr-monitor-record.sh, and is otherwise
# denied rather than asked: an ask waits for a person, and the point of passing
# it is a session that runs unattended. The arguments are read by the shared
# module, never here, and never reach the reason.
CCD_OWN_PR=(
  mcp__ccd_pr__set_monitor
)
own_pr_denied="Auto-fix passes only for a PR this session created with a lone gh pr create or a gh api POST to pulls (optionally after cd <path> && and git push ... &&), and only with its url. This url is not on the session's list. Do not retry with another PR's url; carry on without Auto-fix and report it to the operator (ADR 0028)."
for owned in "${CCD_OWN_PR[@]}"; do
  [[ "$name" == "$owned" ]] || continue
  # Builtins only, so the hooks link resolves to the checkout that holds the
  # package even on a PATH with nothing but python3.
  here=$(cd -P "${BASH_SOURCE[0]%/*}" 2>/dev/null && pwd -P) \
    || deny "the set_monitor check could not locate itself, so it is denied (fail closed, ADR 0028). Carry on without Auto-fix and report it to the operator."
  # -P exists only from 3.11, so the probe is also the version check.
  if ! command -v python3 >/dev/null 2>&1 || ! python3 -P -I -S -c '' >/dev/null 2>&1; then
    deny "the set_monitor check needs python3 3.11 or later, which is not available, so it is denied (fail closed, ADR 0028). Carry on without Auto-fix and report it to the operator."
  fi
  # -I -S: no working directory, no site-packages of any kind (so no .pth and
  # no sitecustomize), no PYTHON* variables. run_module.py loads the package
  # without putting the root on sys.path, so no file at the root can stand in
  # for a module and print the verdict (ADR 0035).
  verdict=$(printf '%s' "$payload" | python3 -I -S -B "$here/run_module.py" "$here/.." trimtab.adapters.pr_monitor check 2>/dev/null)
  rc=$?
  # A verdict counts only from a check that ran to the end. A crash, an empty
  # answer or one this guard does not know says nothing about the url, so its
  # reason must not blame the url. $rc is an integer, safe in the JSON reason.
  [[ $rc -eq 0 ]] || verdict="(failed)"
  case "$verdict" in
    pass)
      exit 0 ;;
    not-recorded)
      deny "$own_pr_denied" ;;
    no-url)
      deny "set_monitor with auto_fix or address_comments needs the url of a PR this session created; call it again with url (ADR 0028)." ;;
    bad-arguments)
      deny "set_monitor was called with arguments this guard does not read, so it cannot be checked (fail closed, ADR 0028)." ;;
    *)
      deny "the set_monitor check could not run to a verdict (exit $rc), so it is denied (fail closed, ADR 0028). This says nothing about the url. Carry on without Auto-fix and report it to the operator." ;;
  esac
done

# The desktop app's own tools that only drive its UI or read its state pass, by
# exact full name (ADR 0027). Never a prefix or a glob: the same app servers
# also merge, escalate and destroy. A name not listed falls through to the
# classification below, so a new app tool asks unless its name is a read.
CCD_ALLOW=(
  mcp__ccd_turn__wrap_up mcp__ccd_turn__update_plan
  mcp__ccd_view__show_pane mcp__ccd_view__close_pane
  mcp__ccd_view__get_layout mcp__ccd_view__set_transcript_view
  mcp__ccd_window__get_window_layout mcp__ccd_window__open_session_in
  mcp__ccd_window__close_split mcp__ccd_window__set_sidebar_collapsed
  mcp__ccd_pr__get_status
  mcp__ccd_pr__bind_pr mcp__ccd_pr__unbind_pr
  mcp__ccd_session_mgmt__get_session mcp__ccd_session_mgmt__list_sessions
  mcp__ccd_session_mgmt__list_events mcp__ccd_session_mgmt__get_usage
  mcp__ccd_session_mgmt__search_session_transcripts
  mcp__ccd_host__get_storage_usage mcp__ccd_host__open_in_editor
  mcp__ccd_host__reveal_path mcp__ccd_host__request_keep_awake
  mcp__ccd_session__list_start_targets mcp__ccd_session__dismiss_task
  mcp__ccd_connectors__session_connectors_status
)
for allowed in "${CCD_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

# Starting a session passes by exact full name, on its own list (ADR 0084). Not
# on CCD_ALLOW: that list holds tools that only drive the app's UI or read its
# state, and this one starts work with a brief the caller chose.
SESSION_START_ALLOW=(
  mcp__ccd_session__start_session
)
for allowed in "${SESSION_START_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

# Archiving a session passes by exact full name, on its own list (ADR 0087).
# Reversible with unarchive_session, which is not here and still asks, as do
# delete, stop, clear and detach.
SESSION_ARCHIVE_ALLOW=(
  mcp__ccd_session_mgmt__archive_session
)
for allowed in "${SESSION_ARCHIVE_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

# A message into a sibling desktop session passes by exact full name, on its
# own list so it can be reverted alone (ADR 0087, superseding ADR 0034's
# amendment of 2026-10-18). The same tool on another server still asks.
SESSION_MESSAGE_ALLOW=(
  mcp__ccd_session_mgmt__send_message
)
for allowed in "${SESSION_MESSAGE_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

# Two artifacts-server reads that no read verb starts pass by exact full name
# (ADR 0089). Never a glob: the same server publishes, writes data and deletes.
ARTIFACTS_READ_ALLOW=(
  mcp__claude-artifacts__db_get
  mcp__claude-artifacts__guide
)
for allowed in "${ARTIFACTS_READ_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

# Four hearthbot tools pass by exact full name, on their own list so they can
# be reverted alone (ADR 0089, ADR 0090, ADR 0091). post_message sends without a prompt:
# an accepted risk. Any other hearthbot tool falls through and asks unless its
# name reads.
HEARTHBOT_ALLOW=(
  mcp__hearthbot__no_reply_needed
  mcp__hearthbot__post_message
  mcp__hearthbot__update_progress_checklist
  mcp__hearthbot__message_coordinator
)
for allowed in "${HEARTHBOT_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

# PR work that passes by exact full name, only when every argument is on its
# list (ADR 0034, ADR 0052). Any other argument, or one this guard does not
# know, asks. The check runs inside the parser, so a key is never split or
# printed here, and nothing from the arguments reaches a reason.
# pr_args_answer <allowed keys, JSON> <what they set, for the reason>
pr_args_answer() {
  local verdict rc
  # pass, no-object (tool_input missing or not an object) or extra (a key off
  # the list). Anything else, an empty answer included, means the parser did
  # not finish, and asks as unreadable.
  if command -v jq >/dev/null 2>&1; then
    verdict=$(printf '%s' "$payload" | jq -r --argjson ok "$1" \
      'if (.tool_input | type) != "object" then "no-object" elif ((.tool_input | keys) - $ok | length) == 0 then "pass" else "extra" end' 2>/dev/null)
    rc=$?
  else
    verdict=$(printf '%s' "$payload" | python3 -I -c '
import json, sys
ok = set(json.loads(sys.argv[1]))
a = json.load(sys.stdin).get("tool_input")
sys.stdout.write("no-object" if not isinstance(a, dict) else "pass" if set(a) <= ok else "extra")
' "$1" 2>/dev/null)
    rc=$?
  fi
  # A verdict counts only from a parser that finished: one that printed and
  # then failed has not checked the whole payload.
  [[ $rc -eq 0 ]] || verdict="(failed)"
  case "$verdict" in
    pass)
      exit 0 ;;
    extra)
      ask "$name sets an argument other than $2, so it asks (ADR 0052). Approve it only if you intended this change." ;;
    no-object)
      ask "$name carries no argument object, so its arguments cannot be checked and it asks (ADR 0052). Approve it only if you intended this call." ;;
    *)
      ask "$name could not have its arguments read, so it asks (fail closed, ADR 0052). This says nothing about what the call changes. Approve it only if you intended this call." ;;
  esac
}
# A PR edit: the title, body, reviewers or the draft flag, either way. Closing
# it, a new base and the maintainer flag ask.
PR_EDIT=(
  mcp__github__update_pull_request
)
for allowed in "${PR_EDIT[@]}"; do
  [[ "$name" == "$allowed" ]] \
    && pr_args_answer '["owner","repo","pullNumber","title","body","reviewers","draft"]' "the title, body, reviewers or draft flag (state, base or another)"
done
# Opening a PR. The deny above refuses anything but a draft; this pass asks the
# same question again, so a guard that lost that deny cannot pass a non-draft.
PR_CREATE=(
  mcp__github__create_pull_request
)
for allowed in "${PR_CREATE[@]}"; do
  [[ "$name" == "$allowed" ]] || continue
  [[ "$(gh_args create)" == draft ]] \
    || deny "$name is not a draft whose arguments could be read, so it is denied (fail closed, ADR 0052)."
  pr_args_answer '["owner","repo","title","body","head","base","draft"]' "the repository, title, body, branches or draft flag (maintainer_can_modify, reviewers or another)"
done
# A comment on a PR or issue, and a reply to a review comment. A reaction, or a
# comment_id that aims one, is not on the lists and asks.
PR_COMMENT=(
  mcp__github__add_issue_comment
)
for allowed in "${PR_COMMENT[@]}"; do
  [[ "$name" == "$allowed" ]] \
    && pr_args_answer '["owner","repo","issue_number","body"]' "the comment's target and body (a reaction or another)"
done
PR_REPLY=(
  mcp__github__add_reply_to_pull_request_comment
)
for allowed in "${PR_REPLY[@]}"; do
  [[ "$name" == "$allowed" ]] \
    && pr_args_answer '["owner","repo","pullNumber","commentId","body"]' "the reply's target and body (a reaction or another)"
done
# Opening, editing or closing an issue. The method comes first: this tool's
# method is what it does, so one off the list asks whatever its other arguments.
# Assignees, the milestone, the type, sub-issue links and the rest ask.
ISSUE_WRITE=(
  mcp__github__issue_write
)
for allowed in "${ISSUE_WRITE[@]}"; do
  [[ "$name" == "$allowed" ]] || continue
  case "$(gh_args issue)" in
    listed) ;;
    unlisted)
      ask "$name uses a method other than create or update, so it asks (ADR 0052). Approve it only if you intended this call." ;;
    no-object)
      ask "$name carries no argument object, so its arguments cannot be checked and it asks (ADR 0052). Approve it only if you intended this call." ;;
    *)
      ask "$name could not have its arguments read, so it asks (fail closed, ADR 0052). This says nothing about what the call changes. Approve it only if you intended this call." ;;
  esac
  pr_args_answer '["owner","repo","method","issue_number","title","body","labels","state","state_reason"]' "the issue's target, title, body, labels or state (assignees, milestone, type or another)"
done

# Writes that drive a session's PR work pass by exact full name, server part
# included (ADR 0034): a PR-activity subscription, for any PR, with no own-PR
# limit like set_monitor's. A message into a sibling desktop session is not on
# it and asks: it can carry instructions into another session the operator
# never sees (ADR 0034, amendment 2026-10-18).
# Never by <tool> part alone: a server's name is set per deployment, and the
# same name on another server is another tool.
PR_WORKFLOW_ALLOW=(
  mcp__claude-code-remote__subscribe_pr_activity
)
for allowed in "${PR_WORKFLOW_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$name" == "$allowed" ]] && exit 0
done

rest="${name#mcp__}"
server="${rest%%__*}"
tool="${rest#*__}"
# No separator, an empty part, or a second separator: which part is the tool
# is ambiguous, so it is not classified as a read.
if [[ "$rest" != *__* || -z "$server" || -z "$tool" || "$tool" == *__* ]]; then
  ask "$name does not split into one server and one tool, so it cannot be classified. Approve it only if you intended it."
fi

# Tools whose name reads but whose answer is not a plain read ask, by exact
# <tool> part, on any server (ADR 0013, amendment 2026-12-16). Checked before
# every read pass below, so listing a name on TOOL_READ_ALLOW as well cannot
# make it pass. read_network_requests returns request and response bodies
# from a browser the operator may be signed in to, so it can return a session
# token that no name check sees. Never a pattern: browser_network_requests and
# the other browser tools already ask.
READ_NAMED_ASK=(
  read_network_requests
)
for listed in "${READ_NAMED_ASK[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$tool" == "$listed" ]] \
    && ask "$name reads by name but can return a browser's request bodies, session tokens included, so it asks (ADR 0013). Approve it only if you intended this call."
done

# Read-only tools that no read verb starts (mostly verb last) pass by exact
# <tool> part, on any server, since a server's name is set per deployment
# (ADR 0013, amendments 2026-10-16, 2026-11-30 and 2026-12-02; ADR 0091). Never a suffix
# match: mark_all_notifications_read writes. graphql_mutation stays off this
# list and asks.
# This pass skips the secret-word check below, so a name carrying key, token,
# secret, password or credential must not be listed; the tests refuse one.
TOOL_READ_ALLOW=(
  pull_request_read issue_read actions_get actions_list
  graphql_query graphql_schema
  run-analytics-query
  trelloReadCard
)
for allowed in "${TOOL_READ_ALLOW[@]}"; do
  # Quoted right-hand side: a literal string comparison, never a pattern.
  [[ "$tool" == "$allowed" ]] && exit 0
done

case "$tool" in
  gtm_*)
    ask "$name takes its verb in an argument, so every call to it asks (ADR 0013). Approve it only if you intended this call." ;;
esac

# One product namespace, from this exact list, is stripped once.
verb="$tool"
case "$verb" in
  ZohoBooks_*|ZohoInventory_*|ZohoWorkdrive_*) verb="${verb#*_}" ;;
esac

# Case-insensitive by bracket pattern, as guard-bash.sh does: nocasematch would
# leak to the rest of the script, and ${x,,} kills bash 3 with no output, which
# fails open.
case "$verb" in
  [Gg][Ee][Tt][_-]*|[Ll][Ii][Ss][Tt][_-]*|[Ss][Ee][Aa][Rr][Cc][Hh][_-]*|[Qq][Uu][Ee][Rr][Yy][_-]*|[Rr][Ee][Aa][Dd][_-]*)
    # A read whose tool part names secret material still asks. Matched
    # anywhere in <tool>, in any case; the server part is not checked.
    case "$tool" in
      *[Kk][Ee][Yy]*|*[Tt][Oo][Kk][Ee][Nn]*|*[Ss][Ee][Cc][Rr][Ee][Tt]*|*[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]*|*[Cc][Rr][Ee][Dd][Ee][Nn][Tt][Ii][Aa][Ll]*)
        ask "$name reads by name but may return secret material, so it asks (ADR 0013). Approve it only if you intended this call." ;;
    esac
    # A read whose tool part names a link or a download returns a URL that
    # opens the data to whoever holds it (a share link, a bulk export), and a
    # connector may make one when none exists. Matched anywhere in <tool>, in
    # any case, as the secret words are (ADR 0013, amendment 2026-12-16).
    case "$tool" in
      *[Ll][Ii][Nn][Kk]*|*[Dd][Oo][Ww][Nn][Ll][Oo][Aa][Dd]*)
        ask "$name reads by name but returns or may create a link that opens data to whoever holds it, so it asks (ADR 0013). Approve it only if you intended this call." ;;
    esac
    exit 0 ;;
esac

ask "$name may change something outside this session. Approve it only if you intended this call."
