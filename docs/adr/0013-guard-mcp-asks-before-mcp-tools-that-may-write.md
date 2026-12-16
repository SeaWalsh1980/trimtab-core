# 0013. guard-mcp asks before MCP tools that may write

## Status

Accepted. Amended 2026-10-05: read verbs match in any case, and one Zoho
product namespace is stripped before the verb check. See
[Amendment (2026-10-05)](#amendment-2026-10-05). Amended 2026-10-16 by
[ADR 0027](0027-guard-mcp-passes-desktop-app-tools-by-exact-name.md): the
desktop app's UI, read-only and PR-monitoring tools pass by exact full
name. Amended 2026-10-16: four verb-last GitHub reads pass by exact tool
name. See [Amendment (2026-10-16): verb-last reads](#amendment-2026-10-16-verb-last-reads).
Amended 2026-10-17 by
[ADR 0028](0028-guard-mcp-passes-set-monitor-only-for-prs-the-session-opened.md)
(proposed): for `mcp__ccd_pr__set_monitor` only, guard-mcp reads the call's
arguments and denies rather than asks. Amended 2026-10-17 by
[ADR 0034](0034-guard-mcp-passes-pr-workflow-writes-by-exact-name.md): a
PR-activity subscription and a sibling-session message pass by exact full
name. `mcp__github__update_pull_request` does not pass by name: guard-mcp
reads its arguments, passes an edit of only the title, body or reviewers,
and asks on anything else. Amended by
[ADR 0038](0038-guard-mcp-denies-the-pull-request-writes-the-operator-owns.md):
a merge, a pull request opened without `draft` true, an approving review and
resolving a review thread are denied, on any server, before any pass. Amended by
[ADR 0052](0052-guard-mcp-passes-draft-creates-and-comments-by-exact-name.md):
a draft create, a comment, a reply and the ready toggle pass by exact full name
and their arguments.
Amended 2026-12-16 (proposed): a read by name asks when its tool part names a
link or a download, and `read_network_requests` asks by exact tool name. See
[Amendment (2026-12-16)](#amendment-2026-12-16-read-named-tools-that-return-a-link-or-a-browsers-request-bodies).

## Context

MCP servers connected to a session expose tools that act on outside systems:
a store's catalogue, a mailing platform's campaigns, a tag manager's live
container. Before this record no guard matched them. Every guard's matcher
names built-in tools (`Bash`, `Read`, `Edit`, `Write` and the like), so an MCP
call ran under the permission rules alone, and the base ships no permission
rule for any MCP tool.

The operator wants each MCP call that may write to wait for their approval,
one call at a time, while reads run without friction.

The constraints:

- Claude Code names an MCP tool `mcp__<server>__<tool>`. The server part is
  set per deployment, often a generated ID, so the base cannot name servers.
  New servers and new tools appear without any change to this repository.
- Claude Code treats a hook that errors, times out or prints invalid JSON as
  making no decision. The guard must fail closed (ADR 0001) and finish well
  inside its 10 s timeout.
- When several hooks answer, the most restrictive answer wins: deny, then
  defer, then ask, then allow. A hook's `ask` shows the permission prompt even
  where an allow rule would have let the call through.
- Some servers put several verbs behind one tool. The tag manager's tools
  (`gtm_tag`, `gtm_version`, `gtm_workspace` and the rest) each take a
  required `action` argument (`get`, `list`, `create`, `update`, `remove`,
  `publish` and so on), so the tool's name cannot tell a read from a write.

The docs do not say what a hook's `ask` does outside an interactive session
in the default mode, so it was measured. A scratch hook answered `ask` for one
`echo` command that a settings allow rule explicitly permitted, so the hook
was the only thing that could stop it. Each run used Claude Code 2.1.289 on
2026-10-04, with `claude -p --output-format stream-json`:

| Mode | Result |
| --- | --- |
| `default` | Not run: the tool result was the hook's reason, flagged as an error, and the call was listed in the run's permission denials |
| `acceptEdits` | Not run, as above |
| `auto` | Not run, as above |
| `dontAsk` | Not run, as above |
| `bypassPermissions` | Not run, as above |
| `bypassPermissions`, interactive (`--dangerously-skip-permissions`) | The permission prompt appeared; declining it stopped the call |

Two pitfalls were found in measuring:

- Run with the Haiku model, `--permission-mode auto` silently started in
  `default`. The hook's log showed the mode it was given, and the `auto` row
  above is from a rerun with the default model, which did start in `auto`.
- The model's one-line summary twice said the command ran when the tool
  result showed it had not. A test of this guard checks its output, never a
  model's account of it.

Not measured: an interactive session in `auto`, `acceptEdits` or `dontAsk`.

## Decision

Add `hooks/guard-mcp.sh`, a PreToolUse hook on `mcp__.*`, registered in
`settings.base.json` and included in the session-start liveness check
(ADR 0004) and the bootstrap self-probe.

- **It classifies by tool name only.** It parses `tool_name` and splits off
  the tool after `mcp__<server>__`. It never reads the call's arguments or the
  server's description of a tool.
- **A tool whose name starts with a read verb passes:** `get_`, `list_`,
  `search_`, `query_` or `read_`, or the same verbs with a hyphen. Matching is
  case-sensitive. Passing means exiting 0 with no output, which is no decision:
  the session's own permission rules still apply.
- **Every `gtm_*` tool asks, reads included**, because its verb is in an
  argument, not its name.
- **Everything else asks**, answering
  `permissionDecision: "ask"` with a reason that names the tool and nothing
  from its arguments. That includes an unknown verb, a name that is not of the
  `mcp__<server>__<tool>` shape or that splits ambiguously, a non-MCP name, an
  empty or unparseable payload, and a missing parser (neither `jq` nor
  `python3`, ADR 0001).
- **It is lifted only by the operator**, by exporting `HOOK_ALLOW_MCP=1`
  before launching Claude Code. That is the route for a reviewed unattended
  job that needs MCP writes.

Every failure answers `ask`, not a block, because `ask` already satisfies
ADR 0001: no call proceeds without a person approving it, and in every
unattended mode measured an `ask` ends as a denial.

## Options considered

- **Permission ask rules per tool in settings.** Rejected. A rule names one
  tool, so a new tool or server is uncovered until someone adds one, which
  fails open. The server part of the name differs per deployment, so the base
  could not ship the rules at all.
- **Read the tag manager's `action` argument against a list of read actions**
  (`get`, `list`, `live`, `getStatus`), asking for anything else. Rejected by
  the operator. It would spare a prompt on every tag manager read, at the cost
  of parsing arguments and of a list that could be wrong for a server. The
  operator accepted the prompts instead.
- **Block writes outright (exit 2).** Rejected. The operator wants to approve
  a write call by call, not to lose the tools.
- **Ask on every MCP call.** Rejected. Prompts on every read train the
  operator to approve without reading, which weakens the prompt that matters.
- **A data file of read verbs, in the manner of the `hooks/secrets.d` packs
  (ADR 0008).** Rejected. Those packs only ever add blocks. A verb file only
  ever adds passes, so an instance could widen the control with data and no
  change to the guard.

## Consequences

- Every tag manager call prompts in an interactive session, reads included.
- An unattended run (`claude -p`, a routine) cannot use any tag manager tool
  or any MCP tool outside the read verbs, because an `ask` ends as a denial
  there, unless the operator exports `HOOK_ALLOW_MCP=1` for that run.
- Accepted residual: classification trusts the server's naming. A tool with a
  side effect behind a read-verb name passes this guard, and only the
  session's permission rules stand between it and a call.
- A server name containing `__` makes the split ambiguous. Such a call asks.
- The liveness check and the bootstrap self-probe now cover five guards.
  ADR 0004 records four; it is not rewritten.
- The CI step that runs the base branch's guard tests against a pull request
  fails on the pull request that adds this guard, because the base's liveness
  fixture stubs four guards. That step is meant to go red on a legitimate
  change to the base's expectations, for a person to merge over.

## Amendment (2026-10-05)

### Status

Accepted. Amends the Decision's read-verb clause ("Matching is
case-sensitive"); the rest of the Decision stands.

### Context

The Zoho connector names its tools with a product namespace and mixed case:
`ZohoBooks_list_invoices`, `ZohoBooks_get_bill`, `ZohoInventory_list_items`,
`ZohoWorkdrive_Get_File_Preview`, `ZohoWorkdrive_Search_Records`. The guard
passed a tool only if its name started with a lower-case read verb, so every
Zoho read asked. Confirmed against the guard as pinned on 2026-10-05. That is
the outcome the Options above rejected for "ask on every MCP call": prompts on
every read train the operator to approve without reading.

### Decision

- **The `gtm_*` check runs first, unchanged.** Every `gtm_*` tool still asks.
- **One namespace is stripped, once.** If the tool name starts with exactly
  `ZohoBooks_`, `ZohoInventory_` or `ZohoWorkdrive_` (case-sensitive), that
  one segment is removed. Nothing else is stripped, and a second namespace is
  not.
- **Read verbs match in any case.** What remains passes if it starts with
  `get`, `list`, `search`, `query` or `read` in any case, followed by `_` or
  `-`. The case-insensitivity is written as bracket patterns
  (`[Gg][Ee][Tt][_-]*`), the idiom `guard-bash.sh` already uses, not with
  `shopt -s nocasematch` (which would apply to the rest of the script) or
  `${x,,}` (which kills the hook on bash 3 with no output, and no output
  fails open).
- **Everything else asks, as before.** Every fail-closed path is unchanged.

The three namespaces are the connector's public product names. They are
mechanism, not instance data, on the same footing as `gtm_`.

### Options considered

- **Skip any CamelCase prefix before the verb.** Rejected. It lets
  `Delete_List_Items` and `BulkDelete_list_x` through: the skipped segment can
  itself be the write verb.
- **An instance-side file of namespaces to strip.** Rejected for the reason
  the verb data file was rejected above: a file that only ever adds passes
  lets an instance widen the control with data and no change to the guard.
- **Add `fetch` to the read verbs.** Rejected. `fetch_url`-style tools make
  outbound requests on arguments the guard never reads, which makes them an
  exfiltration channel, not a read.

### Consequences

- Zoho Books, Inventory and WorkDrive reads named with a read verb pass
  without a prompt.
- The case widening applies to every server, not only Zoho: `Get_item`,
  `GET_item` or `Read-x` on any server now passes. `GETAWAY` and `getaway`
  still ask, because no `_` or `-` follows the verb.
- Accepted residual: `ZohoWorkdrive_Fetch_Files_Folders`,
  `ZohoWorkdrive_My_Folder_Files`, `ZohoWorkdrive_My_Folder_Links` and
  `ZohoWorkdrive_My_Trashed_Files` keep asking. They are reads, but their
  names carry no read verb, or carry `fetch`.
- The residual of the original Decision still holds, now over more names: a
  tool with a side effect behind a read-verb name passes this guard.
- A new namespace from this or any other connector needs a change to the
  guard, its tests and this record. It does not get a data file.
- Both CI steps that run the base branch's guard matrix against the pull
  request's hooks, with jq and with the python3 fallback, fail on the pull
  request that makes this change. The base's matrix expects `Get_item` to
  ask. Those steps are meant to go red on a legitimate change to the base's
  expectations, for a person to merge over.

### Addendum (2026-10-06)

**Status.** Accepted. Narrows the read pass above; the rest of the amendment
stands.

**Context.** The amendment let Zoho reads pass, and with them
`ZohoBooks_get_bank_statement_import_encryption_key`, which asked before it.
A read by name that returns secret material now ran without a prompt.

**Decision.** A tool that would pass as a read still asks when its tool part
(everything after `mcp__<server>__`, before any namespace is stripped)
contains `key`, `token`, `secret`, `password` or `credential`, in any case and
anywhere. The match is written as bracket patterns, for the reasons the
amendment gives. The server part is not checked: it is set per deployment, and
a server named for a key store would make all its reads ask. Every other rule
and every fail-closed path is unchanged.

**Options considered.**

- **Leave it.** Rejected. The guard's scope was writes, so a read returning a
  secret was arguably outside it, but the amendment itself removed a prompt
  that was guarding exactly that tool. Restoring it is cheaper than arguing
  the scope.
- **More words** (`passwd`, `pwd`, `auth`, `cookie`, `cert`, `private`,
  `otp`). Rejected for now. Each catches ordinary reads (`get_authors`,
  `read_private_note`), and prompts on ordinary reads are what the amendment
  set out to remove.

**Consequences.**

- `ZohoBooks_get_bank_statement_import_encryption_key`, `get_api_token` and
  the like ask again. `ZohoBooks_list_invoices` and `get_item` still pass.
- Accepted residual: a read that returns secret material under a name carrying
  none of the five words still passes, including names using the words listed
  as rejected above.
- Accepted false positive: a substring match asks on reads such as
  `get_keyword_report` or `list_monkeys`.

## Amendment (2026-10-16): verb-last reads

### Status

Accepted, by the operator. Adds one pass before the read-verb check; the
rest of the Decision and the earlier amendment stand.

### Context

The GitHub MCP server names some read-only tools with the verb last:
`pull_request_read`, `issue_read`, `actions_get`, `actions_list`. Each takes
a `method` argument, and every method each one accepts reads. The read-verb
rule matches a leading verb only, so these ask on every call, among the most
frequent calls in a session that watches a PR. That is the rubber-stamp
prompt "Ask on every MCP call" was rejected for.

### Decision

guard-mcp passes a call whose `<tool>` part equals a name on `TOOL_READ_ALLOW`
in the guard, after the name has split into one server and one tool and
before the `gtm_` check. The comparison is literal string equality and case
sensitive. It is never a suffix, prefix or glob. The server part is not
checked, because it is set per deployment (`github`, or a plugin's
`plugin_github_github`), for the reason the Decision gives for not naming
servers.

The list: `pull_request_read`, `issue_read`, `actions_get`, `actions_list`.
`actions_run_trigger` stays off the list and asks.

### Options considered

- **A suffix rule** (`*_read`, `*_get`, `*_list`). Rejected:
  `mark_all_notifications_read` ends in `_read` and writes.
- **Full names, server included, as ADR 0027 does.** Rejected. The server
  name varies by deployment, so the base could not name it. ADR 0027 could,
  because the desktop app fixes its server names.
- **Read the `method` argument.** Rejected for the reason the tag manager
  option above was: guard-mcp classifies by name only.
- **A data file of names.** Rejected for the reason the verb file above was.
- **Leave it.** Rejected by the operator.

### Consequences

- The four GitHub tools pass on any server name.
- Accepted residual: a tool on another server with one of these four tool
  names passes, whatever it does. That is the same trust in a server's naming
  that the read-verb rule already accepts.
- Accepted residual: these pass whatever their `method`, so a GitHub release
  that added a writing method to one of them would pass. A renamed tool falls
  back to the classification and asks, which fails closed.
- The secret-word check does not apply to these names, and none of them
  carries a secret word. A test reads the list from the guard and fails on a
  name that does, so a later addition cannot skip that check unnoticed.
- The tests pin the list against the guard, as for `CCD_ALLOW`. Two negative
  controls were run on a copy of the hooks on 2026-10-16:
  - adding `mark_all_notifications_read` to the list failed the
    list-equality case and the not-a-suffix case;
  - replacing the exact comparison with a `*_read|*_get|*_list` glob failed
    the not-a-suffix case and the prefix case.

## Amendment (2026-11-30): GraphQL verb-last reads

### Status

Accepted, by the operator. Adds two names to `TOOL_READ_ALLOW`; the
2026-10-16 amendment's mechanism and the rest of the Decision stand.

### Context

The claude.ai Shopify connector names its reads `graphql_query` and
`graphql_schema`, verb last, so guard-mcp asks on every call. A guard ask
beats a settings allow rule, so no instance rule can stop the prompt.

The server's own descriptions say `graphql_query` is "read-only" and
validated against a pinned schema, and that `graphql_schema` "never executes
an operation". These are the vendor's claims, untested here.

### Decision

Add `graphql_query` and `graphql_schema` to `TOOL_READ_ALLOW`, compared by
exact string equality as for the four GitHub names. `graphql_mutation` stays
off the list and asks.

### Options considered

- **A settings-only fix.** Rejected: the guard's ask still wins.
- **An allow rule with a glob in the server part.** Rejected: Claude Code
  skips it (permissions docs).
- **A hook that returns allow.** Rejected: it is a new auto-approve path, and
  it still loses to this guard's ask.
- **A local Shopify MCP server.** Rejected: new infrastructure and
  credentials (ENG-5).
- **Leave it.** Rejected: every read prompts.

### Consequences

- Passing the guard approves nothing: Claude Code still prompts unless a
  settings allow rule covers that connector.
- Accepted residual: a same-named tool on any server passes the guard. Where
  a server-wide `mcp__x__*` allow exists, it would run unprompted.
- `graphql_mutation` still asks. A renamed tool asks.
- Negative control, run on a copy of the hooks on 2026-11-30: removing
  `graphql_schema` from `TOOL_READ_ALLOW` in the guard failed the `pin_list`
  case ("TOOL_READ_ALLOW differs from the tested names") and both
  `graphql_schema` pass cases. The copy also failed unrelated cases that need
  the stub-PATH and hooks-directory copies, which a copy outside `hooks/`
  cannot make; they are not evidence about this change.

## Amendment (2026-12-02): Shopify analytics read

### Status

Accepted, by the operator in an interactive session (2026-12-02). Adds one
name to `TOOL_READ_ALLOW`; the rest of the Decision and the earlier
amendments stand. Not in force until the operator merges it.

### Context

The Shopify connector's `run-analytics-query` runs an analytics (ShopifyQL)
report. Its name starts with `run`, not a read verb, so guard-mcp asks on
every call, and a guard ask beats any settings allow rule. The connector
appears under more than one server name (`mcp__claude_ai_Shopify` and
`mcp__f6bba17b-9f62-44f4-81d0-480c7c379b5d` were both seen), so a full-name
list would miss one of them.

The operator treats the tool as read-only on Shopify's description. That is
the vendor's claim, untested here.

### Decision

Add `run-analytics-query` to `TOOL_READ_ALLOW`, compared by exact string
equality on the `<tool>` part, on any server, as for `graphql_query`. The
list's comment now says "no read verb starts" rather than "verb last".

### Options considered

- **A full-name list (as ADR 0034).** Rejected: the connector's server name
  differs between sessions, so one name would keep asking.
- **A settings-only allow rule.** Rejected: the guard's ask still wins.
- **Add `run` to the read verbs.** Rejected: `run` usually executes
  something; it would pass every `run_*` tool on every server.
- **Export `HOOK_ALLOW_MCP=1`.** Rejected: it lifts the whole MCP guard,
  denies included, to remove one prompt.
- **Leave it.** Rejected: every analytics question prompts.

### Consequences

- No guard-mcp prompt for `run-analytics-query`, on either server name.
- Accepted residual: a same-named tool on any server passes the guard. If a
  vendor ships a `run-analytics-query` that writes, it would not be asked.
- Other Shopify tools, `graphql_mutation` and `run-analytics-mutation`
  included, still ask. A renamed tool asks.
- The tests pin the list and check that a suffix, an underscore spelling and
  a case change still ask.

### Measurements

None. The behaviour is by name and is covered by `tests/guard-tests.sh`.

## Amendment (2026-12-16): read-named tools that return a link or a browser's request bodies

### Status

Proposed (2026-12-16), under the operator's chat authorisation for "M1
guard-mcp". Narrows the read pass; the rest of the Decision and the earlier
amendments stand. Not in force until the operator merges it.

### Context

The machines hold no API keys, and the GitHub and GCP credentials belong to
a read-only bot. The operator ranks MCP tools and prompt injection as the
largest remaining risk. guard-mcp passes a tool whose name starts with a read
verb, so the gap is a tool that reads by name but acts.

An audit replayed 973 tool names in use on this machine through the guard
(`docs/audits/2026-12-16-guard-mcp-read-named-tools.md`). Five tools pass by
name although their answer is more than a read. Two of them are on two server
ids, so seven names in all:

- `ZohoWorkdrive_Get_Shared_Links` and `ZohoWorkdrive_Get_Team_Folder_Links`
  return share links. A share link opens the file to whoever holds it, and
  whether the connector creates one when none exists is not documented here.
- Klaviyo's `get_download_for_profile_bulk_export_job` and
  `get_download_for_event_bulk_export_job` return a download URL for a bulk
  export of personal data.
- `read_network_requests`, in Claude in Chrome and in the built-in browser,
  returns a response body from a browser the operator may be signed in to.
  Such a body can hold a session token that no name check sees.

A link or a token in the context is one outward call from leaving the
machine. Some outward tools pass this guard (`hearthbot__post_message`, ADR
0089) or start work elsewhere (`start_session`, ADR 0084).

### Decision

- Inside the read-verb pass, after the secret-word check, a `<tool>` part
  that contains `link` or `download`, in any case, asks. This works like the
  secret words: a substring match on the tool part, never on the server part.
- A new exact-name list, `READ_NAMED_ASK`, holds `read_network_requests`. It
  asks on any server and is checked before `TOOL_READ_ALLOW`, so listing a
  name there too cannot make it pass.
- `TOOL_READ_ALLOW` must not hold a name with a link or download word,
  because its pass skips the word checks. The tests refuse one, as they
  already refuse a secret word.

The read verbs and the namespace strip are unchanged.

### Options considered

- **Exact names only, for the four link tools.** Rejected. A renamed or new
  link tool would pass. The words have no false positives among the 491
  names that still pass, and a future false positive costs a prompt, never
  a pass.
- **A `share` word.** Rejected. It would make `ZohoWorkdrive_Get_Shared_Users`
  ask, which only lists who has access. The link tools are already caught by
  `link`.
- **A `url` word.** Rejected. No name in use carries it, and as a substring
  it would also match words such as "curl". Left for a real case.
- **Make `get_page_text` and `read_page` ask.** Rejected. They take no URL;
  the page is chosen by `navigate`, which asks. Every read can carry an
  injection, and making reads ask undoes this ADR's Decision.
- **Make `read_console_messages` ask.** Rejected. A page writes its own
  console, and nothing it holds is the operator's credential by design.
- **Deny instead of ask.** Rejected. A share link or an export is sometimes
  what the operator wants, and an ask lets them say so per call.

### Consequences

- Seven names that passed now ask; every other name in use gets the same
  answer as before (replay in the audit).
- In auto mode the ask still prompts, and unattended it ends as a denial. An
  unattended run that needs a share link or an export download stops there.
- `ZohoWorkdrive_Get_File_Preview` still passes. Whether its answer is a
  link that works without signing in is not known here (audit, open
  questions).
- `start_session` and `send_message` are not changed here. The audit finds
  that `start_session` can be aimed at an SSH host, a folder, a saved
  environment or the cloud under the operator's own GitHub connection. It
  proposes an argument check as a separate change.

### Measurements

- Replay: 973 names, before 498 pass / 472 ask / 3 deny, after 491 / 479 / 3
  (audit, Method).
- `tests/guard-tests.sh` covers both directions: the seven real names ask,
  `get_profiles`, `ZohoWorkdrive_Get_File_List` and the other plain reads
  still pass, and the words' edges (case, inside a longer word, in the
  server part) are tested.
