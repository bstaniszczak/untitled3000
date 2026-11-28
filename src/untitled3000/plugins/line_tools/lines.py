"""Pure line operations and the line blocks a set of selections covers (no editor code)."""

from __future__ import annotations

from collections.abc import Callable, Sequence


def _key(case_sensitive: bool) -> Callable[[str], str]:
    return (lambda s: s) if case_sensitive else str.casefold


def sort_lines(
    lines: Sequence[str], *, case_sensitive: bool = True, reverse: bool = False
) -> list[str]:
    """Stable sort; case-insensitive keeps the original order of lines equal but for case."""
    return sorted(lines, key=_key(case_sensitive), reverse=reverse)


def reverse_lines(lines: Sequence[str]) -> list[str]:
    return list(reversed(lines))


def unique_lines(lines: Sequence[str], *, case_sensitive: bool = True) -> list[str]:
    """The first of every group of equal lines, in their order."""
    key = _key(case_sensitive)
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        k = key(line)
        if k not in seen:
            seen.add(k)
            out.append(line)
    return out


def line_blocks(
    selections: Sequence[tuple[int, int, int, bool]], line_count: int
) -> list[tuple[int, int]]:
    """Merged ``(first_line, last_line)`` blocks for selections given as
    ``(first_line, last_line, column of the end, empty)``. One empty selection means the
    whole file; a selection ending at column 0 of a later line leaves that line out."""
    if len(selections) == 1 and selections[0][3]:
        return [(0, max(0, line_count - 1))]
    blocks: list[tuple[int, int]] = []
    for first, last, end_col, empty in selections:
        if not empty and end_col == 0 and last > first:
            last -= 1
        blocks.append((first, last))
    blocks.sort()
    merged: list[tuple[int, int]] = []
    for first, last in blocks:
        if merged and first <= merged[-1][1]:  # overlapping (several carets on one line)
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return merged


def split_eol(text: str) -> tuple[list[str], str]:
    """Lines of ``text`` and the line break used (``\\r\\n`` if any, else ``\\n``)."""
    eol = "\r\n" if "\r\n" in text else "\n"
    return text.split(eol), eol
