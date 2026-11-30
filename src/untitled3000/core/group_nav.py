"""Which tab group a "move to the group on the left / below / next …" goes to. No wx.

The editor area's tab groups (``ui/tabs.py``) are rectangles that tile it; the plugin API's
``Window.focus_group`` (API 1.2.0, a modal editor's ``Ctrl-W h j k l w p``) picks the target
here from their real geometry (``tests/vectors/group_nav``):

* ``left`` / ``right`` / ``up`` / ``down`` — the groups on that side of the current one
  (entirely beyond its edge) that overlap it across (vertically for left / right); of those
  the nearest; when several are equally near (a column split into rows), the one at the
  reference point's height (``ref``, e.g. the caret; default the current group's middle),
  else the one closest to it, else the first in display order. None when there is no group
  on that side (it does not wrap around).
* ``next`` — the next group in display order, wrapping around (Vim's ``Ctrl-W w``).
* ``previous`` — the group that was active before the current one (Vim's ``Ctrl-W p``):
  the newest entry of ``recent`` (oldest first) that is another existing group.

Indexes are positions in the display order (left to right, top to bottom); rectangles are
``(x, y, width, height)`` in any one coordinate system.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

type Rect = tuple[int, int, int, int]
type Direction = Literal["left", "right", "up", "down", "next", "previous"]
DIRECTIONS: tuple[Direction, ...] = ("left", "right", "up", "down", "next", "previous")


def _overlap(a0: int, a1: int, b0: int, b1: int) -> int:
    return min(a1, b1) - max(a0, b0)


def _gap(lo: int, hi: int, v: int) -> int:
    """How far ``v`` is from the range ``[lo, hi)`` (0 inside)."""
    return lo - v if v < lo else (v - hi + 1 if v >= hi else 0)


def pick_group(
    rects: Sequence[Rect],
    current: int,
    target: Direction,
    *,
    ref: tuple[int, int] | None = None,
    recent: Sequence[int] = (),
) -> int | None:
    """The index of the group ``target`` names, seen from group ``current`` (None: there is
    none). ``ValueError`` for an unknown ``target`` or a ``current`` out of range."""
    if target not in DIRECTIONS:
        raise ValueError(f"unknown direction {target!r}")
    n = len(rects)
    if not 0 <= current < n:
        raise ValueError(f"no group {current}")
    if target == "next":
        return (current + 1) % n if n > 1 else None
    if target == "previous":
        for i in reversed(recent):
            if i != current and 0 <= i < n:
                return i
        return None
    cx, cy, cw, ch = rects[current]
    horizontal = target in ("left", "right")
    # across: the coordinate on the other axis where ref picks among equally near groups
    # (kept inside the current group)
    if ref is None:
        ref = (cx + cw // 2, cy + ch // 2)
    if horizontal:
        across = min(max(ref[1], cy), cy + max(ch, 1) - 1)
    else:
        across = min(max(ref[0], cx), cx + max(cw, 1) - 1)
    found: list[tuple[int, int, int]] = []  # (distance, gap to ref, index)
    for i, (x, y, w, h) in enumerate(rects):
        if i == current:
            continue
        if target == "left":
            dist = cx - (x + w)
        elif target == "right":
            dist = x - (cx + cw)
        elif target == "up":
            dist = cy - (y + h)
        else:
            dist = y - (cy + ch)
        if dist < 0:
            continue
        lo, hi = (y, y + h) if horizontal else (x, x + w)
        clo, chi = (cy, cy + ch) if horizontal else (cx, cx + cw)
        if _overlap(lo, hi, clo, chi) <= 0:
            continue
        found.append((dist, _gap(lo, hi, across), i))
    if not found:
        return None
    nearest = min(d for d, _g, _i in found)
    return min((g, i) for d, g, i in found if d == nearest)[1]
