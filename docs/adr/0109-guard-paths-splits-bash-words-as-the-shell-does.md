# 0109. guard-paths splits a Bash command into words as the shell does

## Status

Accepted when the pull request that carries it merges. It tightens a security
control. It closes the `${IFS}` and brace-list gap ADR 0108 left open.

## Context

guard-paths checks each word of a Bash command against the deny lists. It cut
the command at whitespace only, and compared the last path component of each
piece. A protected path that touches its neighbour without whitespace was part
of a longer word and matched nothing: one followed by `;`, `|` or `>`, one
inside `$( )`, backticks or a call in `python3 -c`, one separated by `${IFS}`,
one in a brace list. The first of these is ordinary typing, not evasion.

## Decision

1. The scan also cuts at `;`, `|`, `&`, `<`, `>`, `(`, `)`, backticks and every
   spelling of `$IFS`, and drops quotes inside a word.
2. Brace lists are expanded, nested ones included, and each result is checked,
   against the guard-disabling paths too. A sequence (`{a..c}`) is checked as
   the glob `*`.
3. Expansion is bounded per command, because a hook killed at its timeout does
   not block. A word past the bound is refused if a brace group in it touches
   other text, quotes dropped, since a name can be split across the group.
   Otherwise, as in compact JSON, no name is split, so the word is cut at its
   punctuation and the pieces are checked.
4. Quoting is not tracked. It would need a shell parser, and a wrong guess
   would hide a path. Ignoring it can only add words to check.

## Consequences

- A protected name inside a quoted pattern or program is now refused where
  punctuation hid it before: `grep -E 'foo|.env'`, `f(x.key)`. A spaced
  `.env` or `.key` already was.
- Not covered: a name built any other way (a variable, a backslash inside the
  name, an encoded string), and a path given as `--option=<path>`, since words
  starting with `-` are skipped as before.
- A command with very many brace groups that touch text, such as a large
  script passed inline, can be refused for its size.
