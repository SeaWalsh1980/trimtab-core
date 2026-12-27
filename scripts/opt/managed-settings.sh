#!/usr/bin/env bash
# Put the trimtab hooks into Claude Code's managed settings, so a session
# cannot run without them by pointing Claude Code somewhere else. Run as
# yourself, after lock.sh; it calls sudo for each write:
#
#   scripts/opt/managed-settings.sh            generate, then install if changed
#   scripts/opt/managed-settings.sh --check    generate and compare; write nothing
#   scripts/opt/managed-settings.sh --print    print both files; write nothing
#   scripts/opt/managed-settings.sh --remove   delete both files (rollback)
#
# It writes two files, root's and mode 0644, in /etc/claude-code (the Linux
# path Claude Code reads whatever CLAUDE_CONFIG_DIR says):
#
#   managed-settings.json  the hooks from the live settings.json, with every
#                          "$HOME/.claude/hooks/" rewritten to the physical,
#                          root-owned hooks directory under /opt/trimtab; the
#                          guards' onFailure set to "block"; the TRIMTAB_* env
#                          keys; allowManagedHooksOnly, allowManagedMcpServersOnly
#                          and disableSideloadFlags set to true; and the few
#                          policy keys the instance may add (below).
#   managed-mcp.json       the instance's managed-mcp.instance.json, else
#                          {"mcpServers": {}}: no MCP server from ~/.claude.json,
#                          a project's .mcp.json or a plugin loads.
#
# Sources, all root's once locked: the generated settings.json in the config
# directory (bootstrap has already merged and checked the base, instance and
# machine layers), the hooks link, and two optional instance files,
# managed.instance.json (only the keys in POLICY_KEYS below) and
# managed-mcp.instance.json. The base names no deployment: everything
# deployment-specific comes from the instance.
#
# It refuses, and writes nothing, when the install is not locked (the hooks
# directory and every directory above it must be root's, or the managed file
# would point root's trust at files you can change), when a hook command still
# names the config directory after the rewrite, when a hook script it names is
# missing, and when any layer would set a HOOK_ALLOW_* key or a policy key the
# instance does not own. See docs/adr/0098-the-hooks-move-into-managed-settings.md.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=scripts/opt/lib.sh
. "$here/lib.sh"

mode=install
case "${1:-}" in
  '') ;;
  --check) mode=check ;;
  --print) mode=print ;;
  --remove) mode=remove ;;
  *) die "usage: $0 [--check|--print|--remove]" ;;
esac

MS=$MANAGED_DIR/managed-settings.json
MM=$MANAGED_DIR/managed-mcp.json
echo "trimtab managed settings: $MANAGED_DIR from $CLAUDE_HOME and $OPT"

if [[ $mode == remove ]]; then
  for f in "$MS" "$MM"; do
    [[ -e "$f" || -L "$f" ]] || { ok "${f##*/} absent"; continue; }
    priv rm -f -- "$f"
    ok "removed ${f##*/}"
  done
  ok "removed. New sessions read the hooks from $CLAUDE_HOME/settings.json again"
  exit 0
fi

# ---- the sources must be root's ---------------------------------------
S=$CLAUDE_HOME/settings.json
[[ -f "$S" && ! -L "$S" ]] || die "$S is missing or a link"
owner_trusted "$(stat -c %u -- "$S")" || die "$S is not root's: run lock.sh first"
[[ -L "$CLAUDE_HOME/hooks" ]] || die "$CLAUDE_HOME/hooks is not a link"
under_opt "$CLAUDE_HOME/hooks" || die "$CLAUDE_HOME/hooks does not resolve under $OPT"
chain_safe "$CLAUDE_HOME/hooks" || die "not generating: the hooks directory is not root's all the way up (run lock.sh)"
HOOKS=$(readlink -f -- "$CLAUDE_HOME/hooks")
INST=$OPT/instance
for f in managed.instance.json managed-mcp.instance.json; do
  [[ -e "$INST/$f" ]] || continue
  owner_trusted "$(stat -c %u -- "$INST/$f")" || die "$INST/$f is not root's: run lock.sh first"
done

# ---- generate ------------------------------------------------------------
gen=$(python3 -I - "$S" "$HOOKS" "$INST" <<'PY'
import json, os, sys

settings_path, hooks_dir, inst = sys.argv[1], sys.argv[2], sys.argv[3]
def refuse(why):
    print(f"REFUSED: {why}. Nothing was written.", file=sys.stderr)
    sys.exit(3)
def load(path, default):
    try:
        with open(path) as f:
            v = json.load(f)
    except FileNotFoundError:
        return default
    except ValueError as e:
        refuse(f"{path} is not valid JSON ({e})")
    if not isinstance(v, dict):
        refuse(f"{path} is not a JSON object")
    return v

live = load(settings_path, None)
if live is None:
    refuse(f"{settings_path} is missing")
hooks = live.get("hooks")
if not isinstance(hooks, dict) or not hooks:
    refuse("settings.json registers no hooks")

# The guards fail closed (ADR 0001) on their own; onFailure makes Claude Code
# do the same when one cannot start, times out or crashes. The other hooks
# record, warn or classify, and their failure must not stop the session.
GUARDS = ("guard-paths.sh", "guard-bash.sh", "guard-security.sh",
          "guard-mcp.sh", "guard-github.sh")
OLD = "$HOME/.claude/hooks/"
NEW = hooks_dir.rstrip("/") + "/"
out_hooks = {}
for event, groups in hooks.items():
    if not isinstance(groups, list):
        refuse(f"hooks.{event} is not a list")
    out_groups = []
    for g in groups:
        g = json.loads(json.dumps(g))
        for h in g.get("hooks", []):
            cmd = h.get("command")
            if not isinstance(cmd, str):
                continue
            cmd = cmd.replace(OLD, NEW)
            if ".claude/hooks" in cmd or "CLAUDE_CONFIG_DIR" in cmd:
                refuse(f"a {event} hook still names the config directory after the rewrite: {cmd[:80]}")
            # A command that starts with a quoted path runs that script: it must
            # exist now, under the root-owned directory.
            if cmd.startswith('"' + NEW):
                script = cmd[1:].split('"', 1)[0]
                if not (os.path.isfile(script) and os.access(script, os.X_OK)):
                    refuse(f"{script} (a {event} hook) is missing or not executable")
                if os.path.basename(script) in GUARDS and event == "PreToolUse":
                    h["onFailure"] = "block"
            h["command"] = cmd
        out_groups.append(g)
    out_hooks[event] = out_groups

if "HOOK_ALLOW_" in json.dumps(live):
    refuse("settings.json names a HOOK_ALLOW_* key")
env = {k: v for k, v in (live.get("env") or {}).items() if k.startswith("TRIMTAB_")}

# What the instance may add. Everything here only narrows what a session can
# load, or names which plugins and servers it may load; nothing turns a hook off.
POLICY_KEYS = ("allowedMcpServers", "deniedMcpServers", "allowAllClaudeAiMcps",
               "enabledPlugins", "strictKnownMarketplaces", "blockedMarketplaces")
policy = load(os.path.join(inst, "managed.instance.json"), {})
policy.pop("_comment", None)
extra = sorted(set(policy) - set(POLICY_KEYS))
if extra:
    refuse(f"managed.instance.json sets {', '.join(extra)}; it may set only {', '.join(POLICY_KEYS)}")

managed = {
    "allowManagedHooksOnly": True,
    "allowManagedMcpServersOnly": True,
    "disableSideloadFlags": True,
    "hooks": out_hooks,
}
if env:
    managed["env"] = env
managed.update(policy)

mcp = load(os.path.join(inst, "managed-mcp.instance.json"), {"mcpServers": {}})
mcp.pop("_comment", None)
if set(mcp) != {"mcpServers"} or not isinstance(mcp["mcpServers"], dict):
    refuse('managed-mcp.instance.json must be {"mcpServers": {...}} and nothing else')
if "HOOK_ALLOW_" in json.dumps(managed) + json.dumps(mcp):
    refuse("a managed file would name a HOOK_ALLOW_* key")

# Two documents, split by a form feed on a line of its own.
print(json.dumps(managed, indent=2))
print("\f")
print(json.dumps(mcp, indent=2))
PY
) || die "generation refused (see above); nothing was written"
gen_ms=${gen%%$'\n\f'*}
gen_mm=${gen#*$'\f\n'}

# Claude Code refuses to start on a managed file that does not parse: check
# again, separately, what will be written.
for doc in "$gen_ms" "$gen_mm"; do
  python3 -I -c 'import json,sys; d=json.load(sys.stdin); assert isinstance(d, dict)' <<<"$doc" \
    || die "generated a managed file that does not parse; nothing was written"
done

if [[ $mode == print ]]; then
  printf -- '--- %s\n%s\n--- %s\n%s\n' "$MS" "$gen_ms" "$MM" "$gen_mm"
  exit 0
fi

same() { [[ -f "$1" ]] && [[ "$(cat -- "$1")" == "$2" ]]; }
if [[ $mode == check ]]; then
  rc=0
  same "$MS" "$gen_ms" && ok "managed-settings.json up to date" || { bad "managed-settings.json would change"; rc=1; }
  same "$MM" "$gen_mm" && ok "managed-mcp.json up to date" || { bad "managed-mcp.json would change"; rc=1; }
  exit $rc
fi

# ---- install -----------------------------------------------------------
if [[ ! -d "$MANAGED_DIR" ]]; then
  priv mkdir -p -m 0755 -- "$MANAGED_DIR"
  priv chown -- "$ROOT_OWNER" "$MANAGED_DIR"
fi
[[ ! -L "$MANAGED_DIR" ]] || die "$MANAGED_DIR is a link"
chain_safe "$MANAGED_DIR" || die "$MANAGED_DIR is not root's all the way up"

tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
put() { # put <dest> <content>: write via a temporary in the same directory, then rename
  local dest=$1 name=${1##*/}
  if same "$dest" "$2"; then ok "$name up to date"; return; fi
  printf '%s\n' "$2" > "$tmp/$name"
  # Mode 0644: a managed file only root can read is skipped, and the session
  # starts without it.
  priv install -m 0644 -o "${ROOT_OWNER%%:*}" -g "${ROOT_OWNER##*:}" -- "$tmp/$name" "$dest.new"
  priv mv -f -- "$dest.new" "$dest"
  ok "wrote $name"
}
# The MCP file first: a managed-settings.json that allows only managed servers
# is harmless before it, and the reverse order would briefly load none at all.
put "$MM" "$gen_mm"
put "$MS" "$gen_ms"

# ---- read back -----------------------------------------------------------
rc=0
for f in "$MS" "$MM"; do
  chain_safe "$f" || rc=1
  [[ "$(stat -c %a -- "$f")" == 644 ]] || { bad "$f is not mode 0644"; rc=1; }
done
[[ $rc -eq 0 ]] || die "written, but the read-back found a weak link (see above)"
ok "installed. Start a new session and run /hooks: every trimtab hook should show as managed, under $HOOKS"
