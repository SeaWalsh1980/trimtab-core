"""Which lines of a file hold documentation and no code, as far as the file itself can show (ADR 0115).

A plan run may file a HIGH about documentation its change made out of date and go on. The pass says what the finding is
about, and a wrong word there would wave a real fault through, so this reads the line. Every doubt is no: another file
type, a file that does not parse, a blank line, and a comment or docstring line that a tool acts on.

Standard library only. Nothing here runs the file: it is tokenised and parsed.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
import warnings

MAX_CHARS = 1 << 20  # a larger file is not read for this: its lines count as code
# Comments a tool or the interpreter acts on: the shebang, an encoding, and type checkers', linters', formatters',
# coverage's and scanners' directives; and, for those not named, a comment that opens as one would (`word:word`,
# `word[...]`, `word=`).
DIRECTIVE = re.compile(r"coding\s*[:=]|#\s*(!|-\*-|(vim?|ex):|type:|noqa|no\s?qa|pragma|nosec|nosonar|(no)?semgrep|"
                       r"gitleaks|trufflehog|trivy|checkov|snyk|lgtm|skipcq|pylint|mypy|ruff|flake8|isort|black|fmt:|"
                       r"yapf|pyright|pyre|bandit|codespell|doctest|cython|distutils|[\w.-]+(:\S|=|\[))", re.I)
SCRIPT = re.compile(r"#\s*///")  # inline script metadata: an installer reads the comments after it
# Markdown a tool or an agent acts on, by a directory or file name anywhere in its path.
STEERS = frozenset({"agents", "commands", "skills", "rules", "routines", "hooks", "guards", "plans", "prompts",
                    "claude.md", "agents.md", "gemini.md", "harness.md", "skill.md"})
FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)")
RUN = re.compile(r"`{3,}|~{3,}")
INDENTED = re.compile(r" {4}| {0,3}(?:[-*+>]|\d+[.)]) {5}")  # a code block, by itself or in a list item or quote
LAYOUT = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}


def prose_lines(path: str, text: str) -> frozenset[int]:
    """The 1-based lines of `text` that hold documentation only."""
    if len(text) > MAX_CHARS:
        return frozenset()
    if path.endswith(".md"):
        return _markdown(path, text)
    return _python(text) if path.endswith(".py") else frozenset()


def _markdown(path: str, text: str) -> frozenset[int]:
    """The lines of a document people read, without its front matter, code blocks and HTML comments. None of one that
    steers a tool or an agent, or whose front matter or fences cannot be followed."""
    parts = path.lower().split("/")
    if STEERS.intersection(parts) or any(part.startswith(".") for part in parts):
        return frozenset()
    lines = text.split("\n")
    start = 0
    if lines[0].strip() == "---":
        start = next((n for n, line in enumerate(lines[1:], start=2) if line.strip() in ("---", "...")), len(lines))
    hidden = {n for m in re.finditer(r"<!--.*?(?:-->|\Z)", text, re.S)
              for n in range(text.count("\n", 0, m.start()) + 1, text.count("\n", 0, m.end()) + 2)}
    prose, fence = set(), ""
    for n, line in enumerate(lines[start:], start=start + 1):
        if RUN.search(line):
            m = FENCE.match(line)
            if m is None or n in hidden:  # in a list item, a quote, a sentence or a comment: it may open no block
                return frozenset()
            if not fence:
                fence = m[1]
            elif m[1].startswith(fence) and not m[2].strip():
                fence = ""
        elif not fence and n not in hidden and line.strip() and not INDENTED.match(line.expandtabs(4)):
            prose.add(n)
    return frozenset() if fence else frozenset(prose)  # never closed: what the earlier ones held is in doubt too


def _python(text: str) -> frozenset[int]:
    if "\r" in text.replace("\r\n", "\n"):
        return frozenset()  # Python ends a line there and git does not, so the numbers would not agree
    if "\ufffd" in text:
        return frozenset()  # it may stand for bytes that were not UTF-8, which Python would read otherwise
    try:
        if tokenize.detect_encoding(io.BytesIO(text.encode()).readline)[0] not in ("utf-8", "utf-8-sig"):
            return frozenset()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            docstrings = _docstrings(ast.parse(text))
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (SyntaxError, ValueError, tokenize.TokenError, RecursionError, MemoryError):
        return frozenset()
    prose: set[int] = set()
    code: set[int] = set()
    for t in tokens:
        if t.type in LAYOUT:
            continue
        if t.type == tokenize.COMMENT and SCRIPT.match(t.string):
            return frozenset()
        says = (t.type == tokenize.COMMENT and not DIRECTIVE.search(t.string)
                or t.type == tokenize.STRING and any(a <= t.start and t.end <= b for a, b in docstrings))
        (prose if says else code).update(range(t.start[0], t.end[0] + 1))
    lines = text.split("\n")
    return frozenset(n for n in prose - code - _examples(lines, prose) if lines[n - 1].strip())


def _docstrings(tree: ast.Module) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Each docstring's (start, end), in the tokeniser's (line, character) terms. `ast` counts bytes, so a column is
    used only as far as it can be trusted: from the line's start to past its end."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) or not node.body:
            continue
        first = node.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            found.append(((first.lineno, 0), (first.end_lineno, MAX_CHARS)))
    return found


def _examples(lines: list[str], prose: set[int]) -> set[int]:
    """The lines of a docstring that doctest would run, or compare with what it ran: from `>>>` to a blank line."""
    found: set[int] = set()
    inside = False
    for n, line in enumerate(lines, start=1):
        inside = n in prose and bool(line.strip()) and (inside or line.lstrip().startswith(">>>"))
        if inside:
            found.add(n)
    return found
