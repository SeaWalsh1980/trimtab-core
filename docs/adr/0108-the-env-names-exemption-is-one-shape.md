# 0108. The `env-names.sh` exemption is one shape, and the inspector refuses what it cannot parse

## Status

Accepted when the pull request that carries it merges. It tightens a security
control. It narrows the exception ADR 0018 names, and changes nothing else in
ADR 0094 or ADR 0097.

## Context

guard-paths exempted a command that mentioned `env-names.sh`, held none of
``; | & > < ` $(`` and whose first space-delimited word ended in
`env-names.sh`. Synthetic input showed each of these allowed, with no other
guard stopping or asking:

- a second line (LF or CR) after the inspector call;
- `X=/env-names.sh cat <file>`, and words joined by tabs or `${IFS}` whose
  last one ends in `env-names.sh`;
- the inspector pointed at a private key.

Separately, the inspector read line by line, so a line of a multi-line value
holding `=` (the padding of a key's last line) was printed as a NAME.

## Decision

1. The exemption applies only to: a single line; a first word, cut at a space,
   that is a literal path to `env-names.sh` (optionally under `~`, `$HOME` or
   `${HOME}`); and arguments that are `--compare` or literal paths to env files
   (`.env`, `.env.*`, `*.env`, `*.env.*`) or templates (`*.example`,
   `*.sample`, `*.template`). Everything else is scanned like any command.
2. A private key or credential file is therefore not inspectable: it is not an
   env file, and has no variable names to report.
3. The inspector consumes quoted values, PEM blocks and backslash
   continuations. A file with any line it cannot place is refused whole, naming
   the line number only. So is an assignment that looks like the padded end of
   an encoded value: a value of only `=`, or an empty value under a name with
   upper case, lower case and a digit and no `_`.

## Consequences

- An env file under another name is inspected only if the deny lists allow the
  path. A quoted path with a space in it is no longer exempt.
- An env file holding shell code, or a broken value, now exits 1.
- Not covered: a broken value's line with one `=` whose text lacks one of
  those three character classes still prints as a name.
- Not covered: the Bash token scan does not split on `${IFS}` or brace lists,
  so `cat${IFS}<protected file>${IFS}x` passes it whether or not the inspector
  is named. This predates the decision and needs its own.
- Not covered: the exemption matches the file name `env-names.sh`, not the
  installed file, and the inspector still runs `python3 -` (ADR 0035).
