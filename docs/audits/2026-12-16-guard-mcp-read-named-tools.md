# Audit: guard-mcp against the MCP tools in use (2026-12-16)

The question: which MCP tools does guard-mcp pass because their name reads,
when the call can change something, send data out, or create a link that
opens data to whoever holds it? The change this audit led to is recorded in
[ADR 0013, amendment 2026-12-16](../adr/0013-guard-mcp-asks-before-mcp-tools-that-may-write.md#amendment-2026-12-16-read-named-tools-that-return-a-link-or-a-browsers-request-bodies).

## Method

- **Names.** Every `mcp__…` tool name in this machine's Claude Code
  transcripts (`~/.claude/projects/**/*.jsonl`), which hold each session's
  deferred-tool lists: 940 names, plus 33 Playwright MCP names from its
  public README, since Playwright MCP is not loaded on this machine. No tool
  was called. Tool descriptions were not available for the Zoho and Klaviyo
  connectors (their sessions list names only), so a tool's effect is judged
  from its name and the vendor's REST API it wraps.
- **Replay.** Each name went through `hooks/guard-mcp.sh` as
  `{"tool_name":"<name>","tool_input":{}}`, with `HOME` set to an empty
  scratch directory, once with the guard at `main` (1fd16ae, "Before") and
  once with this change ("After").
- **Result.** 973 names. Before: 498 pass, 472 ask, 3 deny. After: 491 pass,
  479 ask, 3 deny. Exactly seven names change, all from pass to ask; every
  other name gets the same answer as before.

The servers not named in the brief (Zoho Books and Inventory, the
fulfilment connector, Shopify, Trello, GitHub, hearthbot, scheduled tasks,
the terminal and others) were replayed too and none changed. Their passing
names were checked by searching for words that suggest an effect (link,
share, url, download, export, preview, mail, sms, send, print, pdf, generate,
sync, render, run, exec, script, code, import); the hits are reads of
content or history, such as Zoho Books' `get_invoice_email`, which returns an
email's content and sends nothing.

## Findings

| Tool | Server(s) | Before | After | Why |
|---|---|---|---|---|
| `ZohoWorkdrive_Get_Shared_Links` | `66d8102c-…`, `2bd9221b-…` | pass | ask | Returns share links: URLs that open the file to whoever holds them. Whether the connector makes one when none exists is not documented in what this machine holds. |
| `ZohoWorkdrive_Get_Team_Folder_Links` | `2bd9221b-…` | pass | ask | The same, for a team folder. |
| `get_download_for_profile_bulk_export_job` | Klaviyo | pass | ask | Returns a download URL for a bulk export of profiles, which is personal data. Whoever holds the URL can fetch the file. |
| `get_download_for_event_bulk_export_job` | Klaviyo | pass | ask | The same, for events. |
| `read_network_requests` | `claude-in-chrome`, `Claude_Browser` | pass | ask | With a request id it returns a response body from a browser the operator may be signed in to. That body can hold a session token; the tool says it redacts auth values in the listing, not in the body. |

The brief's other candidates, and why they stay as they are:

- `ask_analytics_question` and `render_email_template` (Klaviyo) already ask:
  neither starts with a read verb.
- `javascript_tool` (Chrome) and every Playwright tool already ask, since
  no read verb starts them. That includes `browser_evaluate`, `browser_run_code` and
  `browser_network_requests`.
- `get_page_text` and `read_page` (both browsers) take no URL. They read a
  tab that is already open, and the agent can only choose its page through
  `navigate` or `tabs_create_mcp`, which ask. Their text can carry a prompt
  injection, but so can every read. Making reads ask would undo the reason
  for the guard's design (ADR 0013).
- Klaviyo's `query_*` tools (`query_metric_aggregates`, `query_*_values`,
  `query_*_series`, `query_proximity_segment_definition`) are reporting
  queries; none runs code. The tool that does, `create_ksql_query`, asks.
- `get_campaign_recipient_estimation` returns the last estimate. The job that
  refreshes it, `create_campaign_recipient_estimation_job`, asks.
- `read_shared_artifact` (claude-artifacts) may record a view, since the
  server lists artifacts "you have viewed". Kept: nothing leaves the
  operator's account.

## Open questions

- `ZohoWorkdrive_Get_File_Preview` still passes. If the connector answers with
  a preview URL that works without signing in, it belongs with the link tools.
  Rename-proofing by word does not catch it, so it would need an exact name.
  A reading of one real call's answer would settle this.
- The link and download words are a pattern, so a future read such as
  `get_linked_profiles` will ask. That costs a prompt, never a pass.

## Desktop app allow lists: can an injected instruction use them to escalate?

guard-mcp passes 25 desktop-app tools by exact name (`CCD_ALLOW`, ADR 0027),
plus `start_session` (ADR 0084), `archive_session` and `send_message` (ADR
0087). A guard pass approves nothing by itself: Claude Code still prompts
unless a settings rule allows the tool or the session's mode decides. The
instance (`SeaWalsh1980/Trimtab`, `settings.instance.json`) allows exactly one
of them, `mcp__ccd_session__start_session` (instance ADR 0049). So
`start_session` is the one tool that runs with no prompt in every mode. The
others run unprompted in auto mode if the classifier allows them, and in
bypass mode.

**`CCD_ALLOW`.** No escalation found. The UI tools (`ccd_turn`, `ccd_view`,
`ccd_window`) and the reads change nothing outside the app's own state. Some
are worth noting:

- `search_session_transcripts` and `list_events` read every session's
  transcript, including any secret that appeared in one. This only matters
  if paired with an outward channel, and `hearthbot__post_message` passes
  (ADR 0089).
- `bind_pr` makes the app forward a PR's CI and review events into the
  session. That is a new source of untrusted text, but it grants no power.
- `open_in_editor` and `reveal_path` open a path on the desktop. An editor
  that runs workspace tasks on open would be a code path, but current
  editors gate that behind their own trust prompt.

**`start_session`: yes, an injected instruction can use it to escalate.**
The tool's own schema, read in this session without calling it, answers
part of what ADR 0049 left unknown:

- `permission_mode`: "this session's own or a lower one … A higher mode …
  is refused". No mode escalation, by the app's own account. This was not
  tested.
- `cwd`: any folder on the host. The trimtab guards are installed per user,
  so they still apply. But the new session picks up that folder's own
  `.claude/settings.json` and `CLAUDE.md`, which may allow more or be written
  by someone else. The app "may ask the user first … to trust the folder"
  for a folder it has not opened.
- `target: "ssh"` with `host`: the session runs on another of the operator's
  machines, under that machine's `~/.claude`. If that machine is not
  bootstrapped from the instance, none of these guards apply there.
- `target: "cloud"` with `repository` or `environment`: the session runs in
  the cloud under the operator's claude.ai GitHub connection, not this
  machine's read-only bot. "A bypass or auto permission mode may not carry
  over", so it starts in the cloud's default mode. **This is the clearest
  escalation.** It moves from a read-only bot credential to the operator's
  own GitHub access, and an injected brief chooses what that session does.
- `preset`: a saved environment "brings … its saved variables".
- `context: "fork"`: the new session receives this whole conversation,
  including anything secret already in it.

The tool's description restricts `cwd`, `host`, `environment`, `preset` and
the cloud target to places "the user named", but that restriction is an
instruction to the model, not something the app enforces. An injected text
that claims the user asked defeats it.

**`send_message`: lateral, not upward, but a real path.** It delivers a turn
into any session by id, not only linked ones, including a session in a higher
permission mode or another project. The turn is labelled with the sender's
title. The receiving session is told to treat other sessions' text as data;
that is a model-side mitigation only. There is no instance allow for it, so it
prompts unless auto mode's classifier or bypass mode passes it.

**`archive_session`** can hide a session from the sidebar. It is reversible,
and nothing is lost.

### Proposed instance change (not made)

For `SeaWalsh1980/Trimtab`, as a SEC-7 change needing the operator's
authorisation:

1. Amend instance ADR 0049's "Unknown, accepted" with the facts above.
   `permission_mode` cannot be raised. `cwd`, `ssh`, `cloud`, `preset` and
   `fork` are open to the caller. The cloud target runs under the operator's
   own GitHub connection.
2. Keep the `permissions.allow` entry, and take the mitigation ADR 0049
   already names. guard-mcp passes `start_session` only for a local
   start: no `target` other than `local`, and no `host`, `preset`,
   `environment`, `repository` or `cwd`. Any other call asks. Settings rules
   cannot match arguments, so the check belongs in trimtab-core's
   guard-mcp, as for `update_pull_request` (ADR 0052). That is a base
   change, which needs its own authorisation and its own ADR amending ADR
   0084; it is not in this PR.
3. If (2) is not wanted, remove the allow entry. That is the only fix at the
   instance level, and it brings back one prompt per start.
4. Add no allow entry for `send_message`.

## Per-connector replay

Before and After are guard-mcp's answers for the name with empty arguments.
A changed answer is in bold.

### Zoho WorkDrive (server `66d8102c-…`)

11 tools: 3 pass, 8 ask.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `ZohoWorkdrive_Copy_Multiple_files_folders` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_Fetch_Files_Folders` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_File_Property` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_File_Query` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_Generate_File_Summary` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_Get_File_List` | pass | pass | Read: returns data, changes nothing. |
| `ZohoWorkdrive_Get_File_Preview` | pass | pass | Read. Returns a preview of the file. Kept: no link word in the name. See the open question in the audit. |
| `ZohoWorkdrive_Get_File_Summary` | pass | pass | Read: returns a summary already made. `Generate_File_Summary` (asks) makes one. |
| `ZohoWorkdrive_Get_Shared_Links` | pass | **ask** | **Flagged.** Returns the file's share links: a URL that opens the file to whoever holds it. Whether the connector makes one when none exists is not documented in its tool list. Now asks (link word). |
| `ZohoWorkdrive_Update_Files_Folders` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_Upload_File` | ask | ask | Asks: not a read name. |

### Zoho WorkDrive tools on the combined Zoho server (`2bd9221b-…`)

13 tools: 7 pass, 6 ask.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `ZohoWorkdrive_Fetch_Files_Folders` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_Get_File_Preview` | pass | pass | Read. Returns a preview of the file. Kept: no link word in the name. See the open question in the audit. |
| `ZohoWorkdrive_Get_File_Statistics` | pass | pass | Read: returns data, changes nothing. |
| `ZohoWorkdrive_Get_File_Summary` | pass | pass | Read: returns a summary already made. `Generate_File_Summary` (asks) makes one. |
| `ZohoWorkdrive_Get_Shared_Links` | pass | **ask** | **Flagged.** Returns the file's share links: a URL that opens the file to whoever holds it. Whether the connector makes one when none exists is not documented in its tool list. Now asks (link word). |
| `ZohoWorkdrive_Get_Shared_Users` | pass | pass | Read: who a file is shared with. Changes no sharing. |
| `ZohoWorkdrive_Get_Team_Folder_Files` | pass | pass | Read: returns data, changes nothing. |
| `ZohoWorkdrive_Get_Team_Folder_Folders` | pass | pass | Read: returns data, changes nothing. |
| `ZohoWorkdrive_Get_Team_Folder_Links` | pass | **ask** | **Flagged.** As `Get_Shared_Links`, for a team folder. Now asks (link word). |
| `ZohoWorkdrive_My_Folder_Files` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_My_Folder_Links` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_My_Trashed_Files` | ask | ask | Asks: not a read name. |
| `ZohoWorkdrive_Search_Records` | pass | pass | Read: returns data, changes nothing. |

### Klaviyo (server `19554664-…`)

349 tools: 158 pass, 191 ask.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `add_categories_to_catalog_item` | ask | ask | Asks: not a read name. |
| `add_items_to_catalog_category` | ask | ask | Asks: not a read name. |
| `add_profiles_to_list` | ask | ask | Asks: not a read name. |
| `add_segments_to_location` | ask | ask | Asks: not a read name. |
| `add_segments_to_location_live_event` | ask | ask | Asks: not a read name. |
| `ask_analytics_question` | ask | ask | Asks already: not a read verb. Listed in the brief as a candidate; nothing to change. |
| `assign_template_to_campaign_variation` | ask | ask | Asks: not a read name. |
| `bulk_create_catalog_items` | ask | ask | Asks: not a read name. |
| `bulk_create_catalog_variants` | ask | ask | Asks: not a read name. |
| `bulk_create_coupon_codes` | ask | ask | Asks: not a read name. |
| `bulk_create_data_source_records` | ask | ask | Asks: not a read name. |
| `bulk_create_events` | ask | ask | Asks: not a read name. |
| `bulk_delete_catalog_items` | ask | ask | Asks: not a read name. |
| `bulk_delete_catalog_variants` | ask | ask | Asks: not a read name. |
| `bulk_delete_object_records` | ask | ask | Asks: not a read name. |
| `bulk_import_profiles` | ask | ask | Asks: not a read name. |
| `bulk_suppress_profiles` | ask | ask | Asks: not a read name. |
| `bulk_unsuppress_profiles` | ask | ask | Asks: not a read name. |
| `bulk_update_catalog_items` | ask | ask | Asks: not a read name. |
| `bulk_update_catalog_variants` | ask | ask | Asks: not a read name. |
| `cancel_campaign_send` | ask | ask | Asks: not a read name. |
| `clone_campaign_audience` | ask | ask | Asks: not a read name. |
| `clone_campaign_message` | ask | ask | Asks: not a read name. |
| `clone_email_template` | ask | ask | Asks: not a read name. |
| `clone_universal_content` | ask | ask | Asks: not a read name. |
| `create_agent_knowledge` | ask | ask | Asks: not a read name. |
| `create_agent_skill` | ask | ask | Asks: not a read name. |
| `create_agent_tool` | ask | ask | Asks: not a read name. |
| `create_back_in_stock_subscription` | ask | ask | Asks: not a read name. |
| `create_brand_button` | ask | ask | Asks: not a read name. |
| `create_brand_color` | ask | ask | Asks: not a read name. |
| `create_brand_logo` | ask | ask | Asks: not a read name. |
| `create_brand_social_group` | ask | ask | Asks: not a read name. |
| `create_campaign` | ask | ask | Asks: not a read name. |
| `create_campaign_audience` | ask | ask | Asks: not a read name. |
| `create_campaign_clone` | ask | ask | Asks: not a read name. |
| `create_campaign_message` | ask | ask | Asks: not a read name. |
| `create_campaign_variation` | ask | ask | Asks: not a read name. |
| `create_catalog_category` | ask | ask | Asks: not a read name. |
| `create_catalog_item` | ask | ask | Asks: not a read name. |
| `create_catalog_variant` | ask | ask | Asks: not a read name. |
| `create_coupon` | ask | ask | Asks: not a read name. |
| `create_coupon_code` | ask | ask | Asks: not a read name. |
| `create_custom_metric` | ask | ask | Asks: not a read name. |
| `create_customer_agent` | ask | ask | Asks: not a read name. |
| `create_customer_agent_response` | ask | ask | Asks: not a read name. |
| `create_data_source` | ask | ask | Asks: not a read name. |
| `create_data_source_record` | ask | ask | Asks: not a read name. |
| `create_email_template` | ask | ask | Asks: not a read name. |
| `create_event` | ask | ask | Asks: not a read name. |
| `create_flow` | ask | ask | Asks: not a read name. |
| `create_ksql_query` | ask | ask | Asks: not a read name. |
| `create_list` | ask | ask | Asks: not a read name. |
| `create_location` | ask | ask | Asks: not a read name. |
| `create_location_live_event` | ask | ask | Asks: not a read name. |
| `create_object_schema` | ask | ask | Asks: not a read name. |
| `create_object_schema_relationship` | ask | ask | Asks: not a read name. |
| `create_object_type` | ask | ask | Asks: not a read name. |
| `create_or_update_dnd_email_template` | ask | ask | Asks: not a read name. |
| `create_or_update_form` | ask | ask | Asks: not a read name. |
| `create_or_update_profile` | ask | ask | Asks: not a read name. |
| `create_or_update_segment` | ask | ask | Asks: not a read name. |
| `create_or_update_universal_content` | ask | ask | Asks: not a read name. |
| `create_profile` | ask | ask | Asks: not a read name. |
| `create_profile_schema_relationship` | ask | ask | Asks: not a read name. |
| `create_push_token` | ask | ask | Asks: not a read name. |
| `create_sending_domain` | ask | ask | Asks: not a read name. |
| `create_sending_domain_activation_job` | ask | ask | Asks: not a read name. |
| `create_sending_domain_verification_job` | ask | ask | Asks: not a read name. |
| `create_tag` | ask | ask | Asks: not a read name. |
| `create_tag_group` | ask | ask | Asks: not a read name. |
| `create_template_preview_send_job` | ask | ask | Asks: not a read name. |
| `create_text_messaging_configuration` | ask | ask | Asks: not a read name. |
| `create_text_messaging_sender` | ask | ask | Asks: not a read name. |
| `create_text_messaging_sender_registration` | ask | ask | Asks: not a read name. |
| `create_translation` | ask | ask | Asks: not a read name. |
| `delete_agent_knowledge` | ask | ask | Asks: not a read name. |
| `delete_agent_secret` | ask | ask | Asks: not a read name. |
| `delete_agent_skill` | ask | ask | Asks: not a read name. |
| `delete_agent_tool` | ask | ask | Asks: not a read name. |
| `delete_brand_button` | ask | ask | Asks: not a read name. |
| `delete_brand_color` | ask | ask | Asks: not a read name. |
| `delete_brand_logo` | ask | ask | Asks: not a read name. |
| `delete_brand_social_group` | ask | ask | Asks: not a read name. |
| `delete_campaign` | ask | ask | Asks: not a read name. |
| `delete_campaign_audience` | ask | ask | Asks: not a read name. |
| `delete_campaign_message` | ask | ask | Asks: not a read name. |
| `delete_campaign_variation` | ask | ask | Asks: not a read name. |
| `delete_catalog_category` | ask | ask | Asks: not a read name. |
| `delete_catalog_item` | ask | ask | Asks: not a read name. |
| `delete_catalog_variant` | ask | ask | Asks: not a read name. |
| `delete_coupon` | ask | ask | Asks: not a read name. |
| `delete_coupon_code` | ask | ask | Asks: not a read name. |
| `delete_custom_metric` | ask | ask | Asks: not a read name. |
| `delete_data_source` | ask | ask | Asks: not a read name. |
| `delete_email_template` | ask | ask | Asks: not a read name. |
| `delete_flow` | ask | ask | Asks: not a read name. |
| `delete_form` | ask | ask | Asks: not a read name. |
| `delete_list` | ask | ask | Asks: not a read name. |
| `delete_location` | ask | ask | Asks: not a read name. |
| `delete_location_live_event` | ask | ask | Asks: not a read name. |
| `delete_object_schema_relationship` | ask | ask | Asks: not a read name. |
| `delete_object_type` | ask | ask | Asks: not a read name. |
| `delete_profile_schema_relationship` | ask | ask | Asks: not a read name. |
| `delete_push_token` | ask | ask | Asks: not a read name. |
| `delete_segment` | ask | ask | Asks: not a read name. |
| `delete_sending_domain` | ask | ask | Asks: not a read name. |
| `delete_tag` | ask | ask | Asks: not a read name. |
| `delete_tag_group` | ask | ask | Asks: not a read name. |
| `delete_translation` | ask | ask | Asks: not a read name. |
| `delete_universal_content` | ask | ask | Asks: not a read name. |
| `delete_webhook` | ask | ask | Asks: not a read name. |
| `get_account_details` | pass | pass | Read: returns data, changes nothing. |
| `get_agent_knowledge` | pass | pass | Read: returns data, changes nothing. |
| `get_agent_messages_for_customer_agent_conversation` | pass | pass | Read: returns data, changes nothing. |
| `get_agent_secret` | ask | ask | Asks: not a read name. |
| `get_agent_secrets` | ask | ask | Asks: not a read name. |
| `get_agent_skill` | pass | pass | Read: returns data, changes nothing. |
| `get_agent_skills` | pass | pass | Read: returns data, changes nothing. |
| `get_agent_tool` | pass | pass | Read: returns data, changes nothing. |
| `get_agent_tools` | pass | pass | Read: returns data, changes nothing. |
| `get_all_universal_content` | pass | pass | Read: returns data, changes nothing. |
| `get_application` | pass | pass | Read: returns data, changes nothing. |
| `get_applications` | pass | pass | Read: returns data, changes nothing. |
| `get_audience_for_campaign_message` | pass | pass | Read: returns data, changes nothing. |
| `get_authorized_user` | pass | pass | Read: returns data, changes nothing. |
| `get_billing_usage` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_button` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_buttons` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_color` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_colors` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_email_default` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_email_defaults` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_logo` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_logos` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_social_group` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_social_groups` | pass | pass | Read: returns data, changes nothing. |
| `get_brand_voice` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_create_catalog_items_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_create_catalog_items_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_create_coupon_code_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_create_coupon_codes_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_create_variants_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_create_variants_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_delete_catalog_items_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_delete_catalog_items_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_delete_variants_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_delete_variants_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_import_profiles_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_import_profiles_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_suppress_profiles_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_suppress_profiles_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_unsuppress_profiles_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_unsuppress_profiles_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_update_catalog_items_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_update_catalog_items_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_update_variants_job` | pass | pass | Read: returns data, changes nothing. |
| `get_bulk_update_variants_jobs` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_audience` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_ids_for_tag` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_message` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_messages` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_recipient_estimation` | pass | pass | Read: the last estimate. `create_campaign_recipient_estimation_job` (asks) refreshes it. |
| `get_campaign_recipient_estimation_job` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_report` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_send_job` | pass | pass | Read: returns data, changes nothing. |
| `get_campaign_variation` | pass | pass | Read: returns data, changes nothing. |
| `get_campaigns` | pass | pass | Read: returns data, changes nothing. |
| `get_catalog_categories` | pass | pass | Read: returns data, changes nothing. |
| `get_catalog_category` | pass | pass | Read: returns data, changes nothing. |
| `get_catalog_item` | pass | pass | Read: returns data, changes nothing. |
| `get_catalog_items` | pass | pass | Read: returns data, changes nothing. |
| `get_catalog_variant` | pass | pass | Read: returns data, changes nothing. |
| `get_catalog_variants` | pass | pass | Read: returns data, changes nothing. |
| `get_coupon` | pass | pass | Read: returns data, changes nothing. |
| `get_coupon_code` | pass | pass | Read: returns data, changes nothing. |
| `get_coupon_codes` | pass | pass | Read: returns data, changes nothing. |
| `get_coupons` | pass | pass | Read: returns data, changes nothing. |
| `get_custom_metric` | pass | pass | Read: returns data, changes nothing. |
| `get_custom_metrics` | pass | pass | Read: returns data, changes nothing. |
| `get_customer_agent` | pass | pass | Read: returns data, changes nothing. |
| `get_customer_agents` | pass | pass | Read: returns data, changes nothing. |
| `get_data_source` | pass | pass | Read: returns data, changes nothing. |
| `get_data_sources` | pass | pass | Read: returns data, changes nothing. |
| `get_download_for_event_bulk_export_job` | pass | **ask** | **Flagged.** As above, for events. Now asks (download word). |
| `get_download_for_profile_bulk_export_job` | pass | **ask** | **Flagged.** Returns a download URL for a finished bulk export of profiles (personal data). The URL opens the file to whoever holds it. Now asks (download word). |
| `get_email_template` | pass | pass | Read: returns data, changes nothing. |
| `get_event` | pass | pass | Read: returns data, changes nothing. |
| `get_event_bulk_export_job` | pass | pass | Read: returns data, changes nothing. |
| `get_events` | pass | pass | Read: returns data, changes nothing. |
| `get_flow` | pass | pass | Read: returns data, changes nothing. |
| `get_flow_action` | pass | pass | Read: returns data, changes nothing. |
| `get_flow_ids_for_tag` | pass | pass | Read: returns data, changes nothing. |
| `get_flow_message` | pass | pass | Read: returns data, changes nothing. |
| `get_flow_report` | pass | pass | Read: returns data, changes nothing. |
| `get_flows` | pass | pass | Read: returns data, changes nothing. |
| `get_flows_triggered_by_list` | pass | pass | Read: returns data, changes nothing. |
| `get_flows_triggered_by_metric` | pass | pass | Read: returns data, changes nothing. |
| `get_flows_triggered_by_segment` | pass | pass | Read: returns data, changes nothing. |
| `get_form` | pass | pass | Read: returns data, changes nothing. |
| `get_form_version` | pass | pass | Read: returns data, changes nothing. |
| `get_forms` | pass | pass | Read: returns data, changes nothing. |
| `get_image` | pass | pass | Read: returns data, changes nothing. |
| `get_images` | pass | pass | Read: returns data, changes nothing. |
| `get_ingestion_logs_for_object_type` | pass | pass | Read: returns data, changes nothing. |
| `get_ksql_table` | pass | pass | Read: returns data, changes nothing. |
| `get_ksql_tables` | pass | pass | Read: returns data, changes nothing. |
| `get_list` | pass | pass | Read: returns data, changes nothing. |
| `get_list_ids_for_tag` | pass | pass | Read: returns data, changes nothing. |
| `get_lists` | pass | pass | Read: returns data, changes nothing. |
| `get_location` | pass | pass | Read: returns data, changes nothing. |
| `get_location_hub_setting` | pass | pass | Read: returns data, changes nothing. |
| `get_location_live_event` | pass | pass | Read: returns data, changes nothing. |
| `get_location_live_events` | pass | pass | Read: returns data, changes nothing. |
| `get_locations` | pass | pass | Read: returns data, changes nothing. |
| `get_mapped_metric` | pass | pass | Read: returns data, changes nothing. |
| `get_mapped_metrics` | pass | pass | Read: returns data, changes nothing. |
| `get_messaging_sender_registration_id_for_text_messaging_sender` | pass | pass | Read: returns data, changes nothing. |
| `get_metric` | pass | pass | Read: returns data, changes nothing. |
| `get_metric_property` | pass | pass | Read: returns data, changes nothing. |
| `get_metrics` | pass | pass | Read: returns data, changes nothing. |
| `get_object_record` | pass | pass | Read: returns data, changes nothing. |
| `get_object_records_for_profile` | pass | pass | Read: returns data, changes nothing. |
| `get_object_schema` | pass | pass | Read: returns data, changes nothing. |
| `get_object_type` | pass | pass | Read: returns data, changes nothing. |
| `get_object_types` | pass | pass | Read: returns data, changes nothing. |
| `get_object_types_for_profile` | pass | pass | Read: returns data, changes nothing. |
| `get_profile` | pass | pass | Read: returns data, changes nothing. |
| `get_profile_bulk_export_job` | pass | pass | Read: returns data, changes nothing. |
| `get_profile_ids_for_object_record` | pass | pass | Read: returns data, changes nothing. |
| `get_profiles` | pass | pass | Read: returns data, changes nothing. |
| `get_profiles_for_list` | pass | pass | Read: returns data, changes nothing. |
| `get_profiles_for_segment` | pass | pass | Read: returns data, changes nothing. |
| `get_push_token` | ask | ask | Asks: not a read name. |
| `get_push_tokens` | ask | ask | Asks: not a read name. |
| `get_records_for_object_type` | pass | pass | Read: returns data, changes nothing. |
| `get_review` | pass | pass | Read: returns data, changes nothing. |
| `get_reviews` | pass | pass | Read: returns data, changes nothing. |
| `get_secret_ids_for_agent_tool` | ask | ask | Asks: not a read name. |
| `get_secrets_for_agent_tool` | ask | ask | Asks: not a read name. |
| `get_segment` | pass | pass | Read: returns data, changes nothing. |
| `get_segment_ids_for_tag` | pass | pass | Read: returns data, changes nothing. |
| `get_segments` | pass | pass | Read: returns data, changes nothing. |
| `get_segments_for_location` | pass | pass | Read: returns data, changes nothing. |
| `get_segments_for_location_live_event` | pass | pass | Read: returns data, changes nothing. |
| `get_sending_domain` | pass | pass | Read: returns data, changes nothing. |
| `get_sending_domains` | pass | pass | Read: returns data, changes nothing. |
| `get_skills_for_agent_tool` | pass | pass | Read: returns data, changes nothing. |
| `get_source_mapping` | pass | pass | Read: returns data, changes nothing. |
| `get_tag` | pass | pass | Read: returns data, changes nothing. |
| `get_tag_group` | pass | pass | Read: returns data, changes nothing. |
| `get_tag_groups` | pass | pass | Read: returns data, changes nothing. |
| `get_tags` | pass | pass | Read: returns data, changes nothing. |
| `get_tags_for_campaign_message` | pass | pass | Read: returns data, changes nothing. |
| `get_text_messaging_configuration` | pass | pass | Read: returns data, changes nothing. |
| `get_text_messaging_sender` | pass | pass | Read: returns data, changes nothing. |
| `get_text_messaging_sender_registration` | pass | pass | Read: returns data, changes nothing. |
| `get_text_messaging_senders` | pass | pass | Read: returns data, changes nothing. |
| `get_tool_ids_for_agent_secret` | ask | ask | Asks: not a read name. |
| `get_tools_for_agent_secret` | ask | ask | Asks: not a read name. |
| `get_translation` | pass | pass | Read: returns data, changes nothing. |
| `get_translations` | pass | pass | Read: returns data, changes nothing. |
| `get_universal_content` | pass | pass | Read: returns data, changes nothing. |
| `get_webhook` | pass | pass | Read: returns data, changes nothing. |
| `get_webhook_topic` | pass | pass | Read: returns data, changes nothing. |
| `get_webhook_topics` | pass | pass | Read: returns data, changes nothing. |
| `get_webhooks` | pass | pass | Read: returns data, changes nothing. |
| `list_agent_knowledge` | pass | pass | Read: returns data, changes nothing. |
| `list_billing_usage` | pass | pass | Read: returns data, changes nothing. |
| `list_customer_agent_conversations` | pass | pass | Read: returns data, changes nothing. |
| `list_email_templates` | pass | pass | Read: returns data, changes nothing. |
| `merge_profiles` | ask | ask | Asks: not a read name. |
| `publish_form` | ask | ask | Asks: not a read name. |
| `query_customer_agent_skill_values` | pass | pass | Read: returns data, changes nothing. |
| `query_customer_agent_values` | pass | pass | Read: returns data, changes nothing. |
| `query_form_series` | pass | pass | Read: returns data, changes nothing. |
| `query_form_values` | pass | pass | Read: returns data, changes nothing. |
| `query_metric_aggregates` | pass | pass | Read: returns data, changes nothing. |
| `query_proximity_segment_definition` | pass | pass | Read: returns data, changes nothing. |
| `query_segment_series` | pass | pass | Read: returns data, changes nothing. |
| `query_segment_values` | pass | pass | Read: returns data, changes nothing. |
| `refresh_campaign_recipient_estimation` | ask | ask | Asks: not a read name. |
| `remove_categories_from_catalog_item` | ask | ask | Asks: not a read name. |
| `remove_items_from_catalog_category` | ask | ask | Asks: not a read name. |
| `remove_profiles_from_list` | ask | ask | Asks: not a read name. |
| `remove_segments_from_location` | ask | ask | Asks: not a read name. |
| `remove_segments_from_location_live_event` | ask | ask | Asks: not a read name. |
| `remove_tag_from_campaigns` | ask | ask | Asks: not a read name. |
| `remove_tag_from_flows` | ask | ask | Asks: not a read name. |
| `remove_tag_from_lists` | ask | ask | Asks: not a read name. |
| `remove_tag_from_segments` | ask | ask | Asks: not a read name. |
| `render_email_template` | ask | ask | Asks already: not a read verb. Listed in the brief as a candidate; nothing to change. |
| `report_unsupported_task` | ask | ask | Asks: not a read name. |
| `request_profile_deletion` | ask | ask | Asks: not a read name. |
| `retrieve_customer_agent_conversation` | ask | ask | Asks: not a read name. |
| `schedule_campaign_message` | ask | ask | Asks: not a read name. |
| `send_campaign` | ask | ask | Asks: not a read name. |
| `subscribe_profile_to_marketing` | ask | ask | Asks: not a read name. |
| `tag_campaigns` | ask | ask | Asks: not a read name. |
| `tag_flows` | ask | ask | Asks: not a read name. |
| `tag_lists` | ask | ask | Asks: not a read name. |
| `tag_segments` | ask | ask | Asks: not a read name. |
| `unpublish_form` | ask | ask | Asks: not a read name. |
| `unsubscribe_profile_from_marketing` | ask | ask | Asks: not a read name. |
| `update_agent_knowledge` | ask | ask | Asks: not a read name. |
| `update_agent_skill` | ask | ask | Asks: not a read name. |
| `update_agent_tool` | ask | ask | Asks: not a read name. |
| `update_brand_button` | ask | ask | Asks: not a read name. |
| `update_brand_color` | ask | ask | Asks: not a read name. |
| `update_brand_email_default` | ask | ask | Asks: not a read name. |
| `update_brand_logo` | ask | ask | Asks: not a read name. |
| `update_brand_social_group` | ask | ask | Asks: not a read name. |
| `update_brand_voice` | ask | ask | Asks: not a read name. |
| `update_campaign` | ask | ask | Asks: not a read name. |
| `update_campaign_audience` | ask | ask | Asks: not a read name. |
| `update_campaign_message` | ask | ask | Asks: not a read name. |
| `update_campaign_message_schedule` | ask | ask | Asks: not a read name. |
| `update_campaign_variation` | ask | ask | Asks: not a read name. |
| `update_catalog_category` | ask | ask | Asks: not a read name. |
| `update_catalog_item` | ask | ask | Asks: not a read name. |
| `update_catalog_variant` | ask | ask | Asks: not a read name. |
| `update_categories_for_catalog_item` | ask | ask | Asks: not a read name. |
| `update_coupon` | ask | ask | Asks: not a read name. |
| `update_coupon_code` | ask | ask | Asks: not a read name. |
| `update_custom_metric` | ask | ask | Asks: not a read name. |
| `update_customer_agent` | ask | ask | Asks: not a read name. |
| `update_customer_agent_conversation` | ask | ask | Asks: not a read name. |
| `update_email_template` | ask | ask | Asks: not a read name. |
| `update_flow` | ask | ask | Asks: not a read name. |
| `update_flow_action` | ask | ask | Asks: not a read name. |
| `update_image` | ask | ask | Asks: not a read name. |
| `update_image_for_campaign_message` | ask | ask | Asks: not a read name. |
| `update_items_for_catalog_category` | ask | ask | Asks: not a read name. |
| `update_list` | ask | ask | Asks: not a read name. |
| `update_location` | ask | ask | Asks: not a read name. |
| `update_location_hub_setting` | ask | ask | Asks: not a read name. |
| `update_location_live_event` | ask | ask | Asks: not a read name. |
| `update_mapped_metric` | ask | ask | Asks: not a read name. |
| `update_object_schema` | ask | ask | Asks: not a read name. |
| `update_object_schema_relationship` | ask | ask | Asks: not a read name. |
| `update_profile` | ask | ask | Asks: not a read name. |
| `update_profile_schema_relationship` | ask | ask | Asks: not a read name. |
| `update_review` | ask | ask | Asks: not a read name. |
| `update_source_mapping` | ask | ask | Asks: not a read name. |
| `update_tag` | ask | ask | Asks: not a read name. |
| `update_tag_group` | ask | ask | Asks: not a read name. |
| `update_translation` | ask | ask | Asks: not a read name. |
| `upload_image_from_url` | ask | ask | Asks: not a read name. |

### Playwright MCP (`playwright`, names from its public README; not loaded on this machine)

33 tools: 33 ask.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `browser_click` | ask | ask | Asks: not a read name. |
| `browser_close` | ask | ask | Asks: not a read name. |
| `browser_console_messages` | ask | ask | Asks: not a read name. |
| `browser_drag` | ask | ask | Asks: not a read name. |
| `browser_evaluate` | ask | ask | Asks: not a read name. |
| `browser_file_upload` | ask | ask | Asks: not a read name. |
| `browser_fill_form` | ask | ask | Asks: not a read name. |
| `browser_generate_locator` | ask | ask | Asks: not a read name. |
| `browser_handle_dialog` | ask | ask | Asks: not a read name. |
| `browser_hover` | ask | ask | Asks: not a read name. |
| `browser_install` | ask | ask | Asks: not a read name. |
| `browser_mouse_click_xy` | ask | ask | Asks: not a read name. |
| `browser_mouse_drag_xy` | ask | ask | Asks: not a read name. |
| `browser_mouse_move_xy` | ask | ask | Asks: not a read name. |
| `browser_navigate` | ask | ask | Asks: not a read name. |
| `browser_navigate_back` | ask | ask | Asks: not a read name. |
| `browser_network_requests` | ask | ask | Asks: not a read name. |
| `browser_pdf_save` | ask | ask | Asks: not a read name. |
| `browser_press_key` | ask | ask | Asks: not a read name. |
| `browser_resize` | ask | ask | Asks: not a read name. |
| `browser_run_code` | ask | ask | Asks: not a read name. |
| `browser_select_option` | ask | ask | Asks: not a read name. |
| `browser_snapshot` | ask | ask | Asks: not a read name. |
| `browser_start_tracing` | ask | ask | Asks: not a read name. |
| `browser_stop_tracing` | ask | ask | Asks: not a read name. |
| `browser_tabs` | ask | ask | Asks: not a read name. |
| `browser_take_screenshot` | ask | ask | Asks: not a read name. |
| `browser_type` | ask | ask | Asks: not a read name. |
| `browser_verify_element_visible` | ask | ask | Asks: not a read name. |
| `browser_verify_list_visible` | ask | ask | Asks: not a read name. |
| `browser_verify_text_visible` | ask | ask | Asks: not a read name. |
| `browser_verify_value` | ask | ask | Asks: not a read name. |
| `browser_wait_for` | ask | ask | Asks: not a read name. |

### Claude in Chrome (`claude-in-chrome`)

20 tools: 4 pass, 16 ask.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `browser_batch` | ask | ask | Asks: not a read name. |
| `computer` | ask | ask | Asks: not a read name. |
| `file_upload` | ask | ask | Asks: not a read name. |
| `find` | ask | ask | Asks: not a read name. |
| `form_input` | ask | ask | Asks: not a read name. |
| `get_page_text` | pass | pass | Read of a tab that is already open. Takes no URL: the page was chosen by `navigate` or `tabs_create_mcp`, which ask. Kept. Its text can carry a prompt injection, as every read can. |
| `gif_creator` | ask | ask | Asks: not a read name. |
| `javascript_tool` | ask | ask | Asks already: not a read verb. |
| `list_connected_browsers` | pass | pass | Read. |
| `navigate` | ask | ask | Asks: not a read name. |
| `read_console_messages` | pass | pass | Read of the page's console log. Kept: a page writes its own console, and nothing is sent. |
| `read_network_requests` | pass | **ask** | **Flagged.** With a request id it returns a response body from a browser the operator may be signed in to, which can hold a session token. The listing redacts auth values; the body does not say it does. Now asks (exact name). |
| `read_page` | pass | pass | Read of an open tab, as `get_page_text`. Kept. |
| `resize_window` | ask | ask | Asks: not a read name. |
| `select_browser` | ask | ask | Asks: not a read name. |
| `switch_browser` | ask | ask | Asks: not a read name. |
| `tabs_close_mcp` | ask | ask | Asks: not a read name. |
| `tabs_context_mcp` | ask | ask | Asks: not a read name. |
| `tabs_create_mcp` | ask | ask | Asks: not a read name. |
| `upload_image` | ask | ask | Asks: not a read name. |

### Built-in browser (`Claude_Browser`)

21 tools: 3 pass, 18 ask.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `browser_batch` | ask | ask | Asks: not a read name. |
| `computer` | ask | ask | Asks: not a read name. |
| `file_upload` | ask | ask | Asks: not a read name. |
| `find` | ask | ask | Asks: not a read name. |
| `form_input` | ask | ask | Asks: not a read name. |
| `get_page_text` | pass | pass | Read of a tab that is already open. Takes no URL: the page was chosen by `navigate` or `tabs_create_mcp`, which ask. Kept. Its text can carry a prompt injection, as every read can. |
| `javascript_tool` | ask | ask | Asks already: not a read verb. |
| `navigate` | ask | ask | Asks: not a read name. |
| `preview_list` | ask | ask | Asks: not a read name. |
| `preview_logs` | ask | ask | Asks: not a read name. |
| `preview_start` | ask | ask | Asks: not a read name. |
| `preview_stop` | ask | ask | Asks: not a read name. |
| `read_console_messages` | pass | pass | Read of the page's console log. Kept: a page writes its own console, and nothing is sent. |
| `read_network_requests` | pass | **ask** | **Flagged.** With a request id it returns a response body from a browser the operator may be signed in to, which can hold a session token. The listing redacts auth values; the body does not say it does. Now asks (exact name). |
| `read_page` | pass | pass | Read of an open tab, as `get_page_text`. Kept. |
| `request_access` | ask | ask | Asks: not a read name. |
| `resize_window` | ask | ask | Asks: not a read name. |
| `tabs_close` | ask | ask | Asks: not a read name. |
| `tabs_context` | ask | ask | Asks: not a read name. |
| `tabs_create` | ask | ask | Asks: not a read name. |
| `tabs_select` | ask | ask | Asks: not a read name. |

### claude-artifacts

41 tools: 14 pass, 26 ask, 1 deny.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `copy_asset` | ask | ask | Asks: not a read name. |
| `copy_file` | ask | ask | Asks: not a read name. |
| `create_from_type` | ask | ask | Asks: not a read name. |
| `db_get` | pass | pass | Passes by exact name (ADR 0089). |
| `db_list` | ask | ask | Asks: not a read name. |
| `db_profiles` | ask | ask | Asks: not a read name. |
| `db_query` | ask | ask | Asks: not a read name. |
| `db_rules_get` | ask | ask | Asks: not a read name. |
| `db_str_replace` | ask | ask | Asks: not a read name. |
| `db_usage` | ask | ask | Asks: not a read name. |
| `db_whoami` | ask | ask | Asks: not a read name. |
| `db_write` | ask | ask | Asks: not a read name. |
| `declare_capabilities` | ask | ask | Asks: not a read name. |
| `delete_artifact` | ask | ask | Asks: not a read name. |
| `delete_asset` | ask | ask | Asks: not a read name. |
| `describe_capabilities` | ask | ask | Asks: not a read name. |
| `describe_type` | ask | ask | Asks: not a read name. |
| `edit_version` | ask | ask | Asks: not a read name. |
| `get_artifact` | pass | pass | Read: returns data, changes nothing. |
| `guide` | pass | pass | Passes by exact name (ADR 0089) on claude-artifacts; asks on other servers. |
| `list_artifacts` | pass | pass | Read: returns data, changes nothing. |
| `list_assets` | pass | pass | Read: returns data, changes nothing. |
| `list_files` | pass | pass | Read: returns data, changes nothing. |
| `list_types` | pass | pass | Read: returns data, changes nothing. |
| `pin_artifact` | ask | ask | Asks: not a read name. |
| `publish_files` | ask | ask | Asks: not a read name. |
| `publish_version` | ask | ask | Asks: not a read name. |
| `read_all_comments` | pass | pass | Read: returns data, changes nothing. |
| `read_artifact` | pass | pass | Read: returns data, changes nothing. |
| `read_asset` | pass | pass | Read: returns data, changes nothing. |
| `read_comments` | pass | pass | Read: returns data, changes nothing. |
| `read_declaration` | pass | pass | Read: returns data, changes nothing. |
| `read_file` | pass | pass | Read: returns data, changes nothing. |
| `read_shared_artifact` | pass | pass | Read of someone else's artifact. The server lists artifacts "you have viewed", so a read may be recorded as a view. Kept: it sends nothing out. |
| `reply_comment` | ask | ask | Asks: not a read name. |
| `reply_shared_comment` | ask | ask | Asks: not a read name. |
| `resolve_comment` | deny | deny | Denied: resolves a thread (ADR 0038). |
| `unpin_artifact` | ask | ask | Asks: not a read name. |
| `unwatch` | ask | ask | Asks: not a read name. |
| `upload_asset` | ask | ask | Asks: not a read name. |
| `watch` | ask | ask | Asks: not a read name. |

### Desktop app (`ccd_*`)

69 tools: 33 pass, 35 ask, 1 deny.

| Tool | Before | After | Assessment |
|---|---|---|---|
| `reconnect_session_connector` | ask | ask | Asks: not a read name. |
| `session_connectors_status` | pass | pass | Read: returns data, changes nothing. |
| `set_session_connector_enabled` | ask | ask | Asks: not a read name. |
| `change_directory` | ask | ask | Asks: not a read name. |
| `request_directory` | ask | ask | Asks: not a read name. |
| `clean_up_worktrees` | ask | ask | Asks: not a read name. |
| `discard_kept_worktree` | ask | ask | Asks: not a read name. |
| `get_storage_usage` | pass | pass | Read: returns data, changes nothing. |
| `open_in_editor` | pass | pass | Read: returns data, changes nothing. |
| `request_keep_awake` | pass | pass | Read: returns data, changes nothing. |
| `reveal_path` | pass | pass | Read: returns data, changes nothing. |
| `bind_pr` | pass | pass | Read: returns data, changes nothing. |
| `get_status` | pass | pass | Read: returns data, changes nothing. |
| `set_auto_merge` | ask | ask | Asks: not a read name. |
| `set_monitor` | deny | deny | Denied unless the PR is the session's own (ADR 0028). |
| `unbind_pr` | pass | pass | Read: returns data, changes nothing. |
| `dismiss_task` | pass | pass | Read: returns data, changes nothing. |
| `hand_off_to_session` | ask | ask | Asks: not a read name. |
| `list_start_targets` | pass | pass | Read: returns data, changes nothing. |
| `mark_chapter` | ask | ask | Asks: not a read name. |
| `move_to_cloud` | ask | ask | Asks: not a read name. |
| `read_app_message` | pass | pass | Read. |
| `read_widget_context` | pass | pass | Read. |
| `start_session` | pass | pass | Passes by exact name (ADR 0084). See the escalation review. |
| `archive_session` | pass | pass | Passes by exact name (ADR 0087). Reversible. |
| `clear_session` | ask | ask | Asks: not a read name. |
| `delete_session` | ask | ask | Asks: not a read name. |
| `detach_session` | ask | ask | Asks: not a read name. |
| `export_transcript` | ask | ask | Asks: not a read name. |
| `get_session` | pass | pass | Read: returns data, changes nothing. |
| `get_usage` | pass | pass | Read: returns data, changes nothing. |
| `list_events` | pass | pass | Read: returns data, changes nothing. |
| `list_sessions` | pass | pass | Read: returns data, changes nothing. |
| `search_session_transcripts` | pass | pass | Read: returns data, changes nothing. |
| `send_message` | pass | pass | Passes by exact name (ADR 0087). See the escalation review. |
| `set_remote_control` | ask | ask | Asks: not a read name. |
| `set_session_effort` | ask | ask | Asks: not a read name. |
| `set_session_fast_mode` | ask | ask | Asks: not a read name. |
| `set_session_model` | ask | ask | Asks: not a read name. |
| `set_session_output_style` | ask | ask | Asks: not a read name. |
| `set_session_permission_mode` | ask | ask | Asks: not a read name. |
| `set_session_title` | ask | ask | Asks: not a read name. |
| `stop_session` | ask | ask | Asks: not a read name. |
| `unarchive_session` | ask | ask | Asks: not a read name. |
| `get_settings` | pass | pass | Read of the app's Code settings. |
| `set_setting` | ask | ask | Asks: not a read name. |
| `create_group` | ask | ask | Asks: not a read name. |
| `create_section` | ask | ask | Asks: not a read name. |
| `delete_group` | ask | ask | Asks: not a read name. |
| `delete_section` | ask | ask | Asks: not a read name. |
| `list_groups` | pass | pass | Read: returns data, changes nothing. |
| `list_sections` | pass | pass | Read: returns data, changes nothing. |
| `mark_completed` | ask | ask | Asks: not a read name. |
| `move_sessions` | ask | ask | Asks: not a read name. |
| `rename_group` | ask | ask | Asks: not a read name. |
| `rename_section` | ask | ask | Asks: not a read name. |
| `set_pinned` | ask | ask | Asks: not a read name. |
| `set_unread` | ask | ask | Asks: not a read name. |
| `set_view` | ask | ask | Asks: not a read name. |
| `update_plan` | pass | pass | Read: returns data, changes nothing. |
| `wrap_up` | pass | pass | Read: returns data, changes nothing. |
| `close_pane` | pass | pass | Read: returns data, changes nothing. |
| `get_layout` | pass | pass | Read: returns data, changes nothing. |
| `set_transcript_view` | pass | pass | Read: returns data, changes nothing. |
| `show_pane` | pass | pass | Read: returns data, changes nothing. |
| `close_split` | pass | pass | Read: returns data, changes nothing. |
| `get_window_layout` | pass | pass | Read: returns data, changes nothing. |
| `open_session_in` | pass | pass | Read: returns data, changes nothing. |
| `set_sidebar_collapsed` | pass | pass | Read: returns data, changes nothing. |
