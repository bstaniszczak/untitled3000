"""Picking a tab group by direction (``core/group_nav.py``) on rectangles the editor area
really computes (``core/tab_layout.compute``). The rules as data: ``tests/vectors/group_nav``."""

from __future__ import annotations

import pytest

from untitled3000.core import tab_layout
from untitled3000.core.group_nav import DIRECTIONS, pick_group


def _rects(root: tab_layout.Node) -> list[tab_layout.Rect]:
    rects, _sashes = tab_layout.compute(root, (0, 0, 800, 600), 4)
    return [rects[gid] for gid in tab_layout.leaves(root)]


def test_vim_moves_in_a_three_group_layout() -> None:
    # [0 | 1 over 2]: group 0 on the left, the right column split into two rows
    root = tab_layout.insert_beside(0, 0, 1, "right")
    root = tab_layout.insert_beside(root, 1, 2, "bottom")
    assert tab_layout.leaves(root) == [0, 1, 2]
    rects = _rects(root)
    assert pick_group(rects, 0, "right", ref=(10, 500)) == 2
    assert pick_group(rects, 0, "right", ref=(10, 10)) == 1
    assert pick_group(rects, 1, "down") == 2
    assert pick_group(rects, 2, "left") == 0
    assert pick_group(rects, 1, "right") is None
    assert pick_group(rects, 2, "next") == 0
    assert pick_group(rects, 2, "previous", recent=[1, 0, 2]) == 0


def test_every_direction_is_known() -> None:
    rects = _rects(tab_layout.insert_beside(0, 0, 1, "right"))
    for d in DIRECTIONS:
        pick_group(rects, 0, d)
    with pytest.raises(ValueError):
        pick_group(rects, 0, "back")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        pick_group(rects, 3, "next")
