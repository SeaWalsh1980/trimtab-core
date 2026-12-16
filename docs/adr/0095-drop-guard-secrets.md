# 0095. Drop guard-secrets

## Status

Accepted on merge. The operator authorised it in chat as "T7 guard-secrets",
one item in a cut of the guards. This record supersedes ADR 0031, which
registered guard-secrets for NotebookEdit. It amends ADR 0008: the signature
packs and `TRIMTAB_SECRET_PACKS` go, and the private pattern file stays.
ADR 0001 (fail closed) still binds every remaining guard.

## Context

`hooks/guard-secrets.sh` ran before every Write, Edit, MultiEdit and
NotebookEdit. It refused content shaped like a credential, in two tiers:

1. Fixed signatures: PEM private keys, GCP service-account JSON, AWS keys,
   GitHub tokens, Telegram bot tokens, `sk-` keys and JWTs. On top of these
   came the vendor packs in `hooks/secrets.d/` (Zoho, Shopify, Google),
   which `TRIMTAB_SECRET_PACKS` switched on or off, and the instance's
   private patterns in `TRIMTAB_SECRET_PATTERNS`. This tier also applied
   under `tests/`.
2. Heuristics: a long literal on a secret-named variable, or a connection
   string with an inline password. These were relaxed under test and
   fixture paths and for localhost.

It also refused writes to credential paths (`.env`, key files, `secrets/`).
guard-paths refuses the same paths for reads and writes, so that part was a
duplicate.

The threat model has changed:

- **There is nothing on the machines for it to catch.** The machines that
  run the guards hold no API keys and no `.env` files. This was checked on
  both dev machines. The remaining credentials live in OS keyrings, or in
  files guard-paths refuses to read. A session that cannot read a secret
  cannot write it into a file.
- **The server already scans.** GitGuardian scans every commit of every PR.
  A secret that reached a commit by some other route would be flagged there
  before merge.
- **The operator's real threats are elsewhere.** They are prompt injection
  and MCP tools: text that steers a session, and tools that act outside the
  machine. guard-secrets judged neither. A steered session sends data out
  through a tool call or a command, which guard-mcp, guard-bash and
  guard-github judge, not by writing a file.
- **It cost friction.** Fixtures, docs and tests that needed a
  secret-shaped string had to be assembled at run time, carry a
  `hook:allow-secret` marker, or wait for a `HOOK_ALLOW_SECRETS=1`
  relaunch. Each refusal of a harmless string trains the operator to lift
  guards without reading.

## Decision

- `hooks/guard-secrets.sh` and `hooks/secrets.d/` (the pack and probe
  files) are deleted.
- `settings.base.json` no longer registers it, and the SessionStart liveness
  check no longer lists it.
- `bootstrap.sh` no longer probes it: the PEM probe, the per-pack probes and
  the check that the private pattern file parses with the guard's parser
  are gone.
- `TRIMTAB_SECRET_PACKS` is retired. Bootstrap no longer writes it. A
  settings layer that still sets it has it removed, with a note.
- `guards.secrets_packs` in `instance.json` is **accepted and ignored**,
  whatever its value. The base package and the shim both still know the
  key, so an instance that lists it loads and installs unchanged. Nothing
  reads the value. Rejecting the key would break the bootstrap of every
  instance that lists it, for no protection.
- `TRIMTAB_SECRET_PATTERNS` and `guards.secrets_patterns` stay.
  `trimtab scrub` reads the private pattern file to check what goes to the
  public base, and guard-paths protects the file from edits. Bootstrap still
  writes the variable and still flags a relative value under `--check`.
- `tests/guard-tests.sh` drops the guard-secrets cases. It now checks that
  no hook registers guard-secrets, and that a Write holding a fake `ghp_`
  token passes every hook registered for Write. The token is built with
  `printf`, so no literal token is in the repository.

## Options considered

- **Keep guard-secrets as it is.** Rejected. Its friction is real and paid
  on every session, and its benefit is close to none on machines that hold
  no secrets. GitGuardian already covers the commit route on the server.
- **Keep only the Tier 1 signatures.** Drop the heuristics, which caused
  most false positives, and keep the fixed signatures and packs. Rejected.
  Tier 1 is the part GitGuardian duplicates most exactly. It still blocks
  harmless fixtures and docs, and it still needs the pack plumbing, the
  bootstrap probes and the liveness entry to stay correct. A smaller guard
  against the same absent threat is still a guard against an absent threat.
- **Reject `guards.secrets_packs` in `instance.json`.** Rejected for now.
  The instance repository still lists the key, and a refusal would stop its
  bootstrap. The key can become an error after the instances drop it.

## Consequences

- A session can write a file that holds a real credential, and no hook stops
  it. That needs the credential to be in the session first, which guard-paths
  and the empty machines make unlikely. GitGuardian is the backstop for
  anything that reaches a PR commit. A secret written to a file that is never
  committed, or pushed outside a PR, is not caught.
- If a machine starts holding keys or `.env` files again, this record's main
  premise fails. Revisit it then.
- `HOOK_ALLOW_SECRETS` no longer does anything.
- After merge, run `bootstrap.sh` again: the installed settings stop
  registering the hook, and the liveness check stops expecting it. Until
  then, an install linked to a snapshot keeps the old hook. An install
  linked to a checkout that has pulled this change loses the script while
  the old `settings.json` still registers it, so the liveness check reports
  GUARDS OFF for `hooks/guard-secrets.sh` until bootstrap runs.
- CI's base-expectations step runs main's tests against this change's hooks.
  It goes red on the cases this record removes on purpose.
