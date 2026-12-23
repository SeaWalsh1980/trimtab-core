# 0109. guard-paths also checks the words the shell would build

## Status

Accepted when the pull request that carries it merges. It tightens a security
control and relaxes nothing. It closes the `${IFS}` and brace-list gap ADR 0108
listed as not covered.

## Context

guard-paths scans a Bash command split at blanks. With synthetic input,
`cat <protected file>` was refused while these were allowed: `${IFS}` or
`$IFS$9` between words; a brace list as the command or inside a path; split
quoting (`.e""nv`), a backslash in a name, a `$'...'` escape or a continued
line; and the brace forms inside `"$(...)"`, a `-c` string, or after a comment
holding a quote.

## Decision

1. `gp_shell_words`, Python embedded in guard-paths, works out the words the shell would build and prints
   the path-shaped ones the command text does not already hold. guard-paths
   puts them through the same checks as the command's own words.
2. The pass only adds refusals. The scan of the text as written is unchanged.
3. Braces expand only unquoted, so a `jq` or `awk` program is left alone.
4. It reads the whole command and each line, so a quote left open in a comment
   or heredoc does not hide the next line.
5. A command it cannot finish (no `python3`, too broad a brace list, past its
   deadline) is refused. Commands with no quote, backslash, `$` or `{` never
   reach it.

## Consequences

- A host with `jq` and no `python3` now refuses commands holding those
  characters.
- A heredoc or quoted text whose line names a protected file through such a
  spelling is refused.
- Not covered: anything known only at run time (a variable, command output, a
  changed `IFS`), and a script file that names the path. guard-paths reads
  commands, not what they do (ADR 0035).
- Not covered: the other Bash guards read the command as written.
