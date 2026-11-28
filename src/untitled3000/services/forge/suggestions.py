"""Suggested changes in review comments (pure).

GitHub and GitLab both write them as fenced code blocks in the comment's Markdown:

* GitHub: ````` ```suggestion ````` — replaces the commented line (or the commented range
  ``start_line..line`` of a multi-line comment);
* GitLab: ````` ```suggestion:-2+1 ````` — replaces the commented line plus 2 lines above
  and 1 below (``-0+0`` is the default and may be omitted).

The fence may be longer than three backticks (so a suggestion can contain ```````` ``` ````
lines) or use tildes; the closing fence is the same character, at least as long.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from untitled3000.services.forge.models import LineEdit, Suggestion

_OPEN_RE = re.compile(
    r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})[ \t]*suggestion"
    r"(?::-(?P<above>\d+)\+(?P<below>\d+))?[ \t]*$"
)


def parse_suggestions(body: str) -> tuple[Suggestion, ...]:
    """The suggestion blocks of a comment body, in order."""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[Suggestion] = []
    i, n = 0, len(lines)
    while i < n:
        m = _OPEN_RE.match(lines[i])
        if m is None:
            i += 1
            continue
        fence = m.group("fence")
        close = re.compile(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        j = i + 1
        content: list[str] = []
        while j < n and not close.match(lines[j]):
            content.append(lines[j])
            j += 1
        if j >= n:  # unterminated: not a suggestion block (GitHub renders it as text)
            break
        out.append(
            Suggestion(
                "\n".join(content),
                int(m.group("above") or 0),
                int(m.group("below") or 0),
            )
        )
        i = j + 1
    return tuple(out)


def suggestion_lines(s: Suggestion) -> tuple[str, ...]:
    """The replacement lines (``()`` for an empty suggestion = delete the lines)."""
    if s.text == "":
        return ()
    return tuple(s.text.split("\n"))


def suggestion_range(s: Suggestion, start_line: int | None, line: int) -> tuple[int, int]:
    """The 1-based inclusive line range a suggestion replaces, given the comment's range."""
    first = start_line if start_line is not None and start_line <= line else line
    return max(1, first - s.lines_above), line + s.lines_below


def suggestion_edit(
    path: str,
    s: Suggestion,
    start_line: int | None,
    line: int,
    *,
    exact: bool = True,
    line_count: int | None = None,
) -> LineEdit:
    """The :class:`LineEdit` applying ``s`` to the comment's range (current lines)."""
    a, b = suggestion_range(s, start_line, line)
    if line_count is not None:
        b = min(b, max(line_count, a))
    return LineEdit(path, a, b, suggestion_lines(s), exact)


def apply_line_edit(lines: Sequence[str], edit: LineEdit) -> list[str]:
    """``lines`` (without terminators) with ``edit`` applied — for tests / previews."""
    return [*lines[: edit.start - 1], *edit.lines, *lines[edit.end :]]
