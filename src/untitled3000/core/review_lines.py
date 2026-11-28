"""Line mapping between two versions of a file, for review comments (pure, no I/O).

A review comment is anchored to a line of some version of a file (the pull request head,
an older commit, the base). The editor shows another version (the working tree, an unsaved
buffer). :class:`LineMap` maps **1-based** line numbers between two versions A → B and back:

* a line outside every changed block moves by the size changes before it (``exact``);
* a line inside a changed block (modified / removed in B) maps to the corresponding line of
  the replacement block, or — when the block was only removed — to the line that now
  follows the removed range (``exact=False``; clamped to the last line).

Blocks come from :func:`core.line_changes.diff_blocks` (two texts) or from the hunks of a
unified diff (:func:`blocks_from_hunks`, ``core.gitdiff.Hunk`` with git's 1-based numbers).

:func:`find_diff_line` locates a line in a diff's hunks (which sides it exists on), what a
host needs to accept a comment on it; :func:`old_line_outside_hunks` gives the old-side
number of an unchanged line between hunks (GitLab comments on expanded context).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from untitled3000.core.gitdiff import DiffLine, Hunk
from untitled3000.core.line_changes import diff_blocks, split_lines

type Block = tuple[int, int, int, int]  # 0-based a[a1:a2] → b[b1:b2] (like diff_blocks)


@dataclass(frozen=True, slots=True)
class MappedLine:
    line: int  # 1-based line in the target version
    exact: bool  # False: the source line was changed / removed (nearest line)


def blocks_from_hunks(hunks: Iterable[Hunk]) -> list[Block]:
    """Changed blocks (0-based, old → new) of a unified diff's hunks."""
    out: list[Block] = []
    for h in hunks:
        o = h.old_start - 1 if h.old_count else h.old_start
        n = h.new_start - 1 if h.new_count else h.new_start
        run: list[int] | None = None  # [o1, o2, n1, n2]
        for ln in h.lines:
            if ln.kind == " ":
                if run is not None:
                    out.append((run[0], run[1], run[2], run[3]))
                    run = None
                o += 1
                n += 1
                continue
            if run is None:
                run = [o, o, n, n]
            if ln.kind == "-":
                o += 1
                run[1] = o
            else:
                n += 1
                run[3] = n
        if run is not None:
            out.append((run[0], run[1], run[2], run[3]))
    return out


@dataclass(frozen=True, slots=True)
class LineMap:
    """Maps lines of version A to version B (:meth:`forward`) and back (:meth:`backward`)."""

    blocks: tuple[Block, ...]
    a_count: int | None = None  # number of lines of A / B (for clamping; None = unknown)
    b_count: int | None = None

    @classmethod
    def from_texts(cls, a: str, b: str) -> LineMap:
        la, _ = split_lines(a)
        lb, _ = split_lines(b)
        return cls(tuple(diff_blocks(la, lb)), len(la), len(lb))

    @classmethod
    def from_hunks(
        cls, hunks: Iterable[Hunk], a_count: int | None = None, b_count: int | None = None
    ) -> LineMap:
        return cls(tuple(blocks_from_hunks(hunks)), a_count, b_count)

    @classmethod
    def identity(cls) -> LineMap:
        return cls(())

    def reversed(self) -> LineMap:
        return LineMap(
            tuple((b1, b2, a1, a2) for a1, a2, b1, b2 in self.blocks), self.b_count, self.a_count
        )

    def forward(self, line: int) -> MappedLine:
        """Line ``line`` (1-based) of A in B."""
        return _map(self.blocks, line, self.b_count)

    def backward(self, line: int) -> MappedLine:
        """Line ``line`` (1-based) of B in A."""
        return self.reversed().forward(line)

    def changed_in_b(self, line: int) -> bool:
        """True if line ``line`` of B is part of a changed block (not in A as it is)."""
        idx = line - 1
        return any(b1 <= idx < b2 for _a1, _a2, b1, b2 in self.blocks)


def _map(blocks: Sequence[Block], line: int, b_count: int | None) -> MappedLine:
    idx = max(0, line - 1)
    offset = 0
    for a1, a2, b1, b2 in blocks:
        if idx < a1:
            break
        if idx < a2:  # inside a changed block
            # replaced: same offset in the replacement; removed: the line that follows
            target = b1 + min(idx - a1, b2 - b1 - 1) if b2 > b1 else b1
            return MappedLine(_clamp(target + 1, b_count), False)
        offset = b2 - a2
    return MappedLine(_clamp(idx + offset + 1, b_count), True)


def _clamp(line: int, count: int | None) -> int:
    if count is not None and count > 0:
        line = min(line, count)
    return max(1, line)


type DiffSide = Literal["old", "new"]


@dataclass(frozen=True, slots=True)
class DiffLineRef:
    hunk: int  # index of the hunk
    index: int  # index of the line in ``hunk.lines``
    line: DiffLine


def find_diff_line(hunks: Sequence[Hunk], line: int, side: DiffSide) -> DiffLineRef | None:
    """The diff line showing ``line`` of the ``side`` version (``"new"``: context or added
    lines; ``"old"``: context or removed lines). None when the line is outside the hunks."""
    for hi, h in enumerate(hunks):
        for li, ln in enumerate(h.lines):
            no = ln.new_lineno if side == "new" else ln.old_lineno
            if no == line:
                return DiffLineRef(hi, li, ln)
    return None


def old_line_outside_hunks(hunks: Sequence[Hunk], new_line: int) -> int:
    """Old-side number of an unchanged new-side line that lies between / around hunks."""
    return LineMap.from_hunks(hunks).backward(new_line).line


def gitlab_positions(hunk: Hunk) -> list[tuple[int, int]]:
    """GitLab's ``(old_pos, new_pos)`` for each line of ``hunk`` — the numbers its
    ``line_code`` (``<sha1(path)>_<old_pos>_<new_pos>``) is made of. GitLab's diff parser
    starts both counters at the ``@@ -o +n @@`` values and advances them per line, so an
    added line carries the old counter as it stands (the next old line) and a removed line
    the new one."""
    o = hunk.old_start
    n = hunk.new_start
    out: list[tuple[int, int]] = []
    for ln in hunk.lines:
        out.append((o, n))
        if ln.kind == "+":
            n += 1
        elif ln.kind == "-":
            o += 1
        else:
            o += 1
            n += 1
    return out
