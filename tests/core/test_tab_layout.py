"""core/tab_layout.py: the tab group tree, its geometry and the tab strip (no wx)."""

from __future__ import annotations

import pytest

from untitled3000.core import tab_layout as tl
from untitled3000.core.tab_layout import Split


def test_insert_beside_a_single_group_makes_a_split() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    assert isinstance(root, Split)
    assert root.orientation == "horizontal"
    assert tl.leaves(root) == [0, 1]
    assert root.ratios == [0.5, 0.5]
    assert tl.leaves(tl.insert_beside(0, 0, 1, "left")) == [1, 0]
    below = tl.insert_beside(0, 0, 1, "bottom")
    assert isinstance(below, Split) and below.orientation == "vertical"


def test_insert_beside_joins_a_split_of_the_same_orientation() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    root = tl.insert_beside(root, 0, 2, "right")  # between 0 and 1, sharing 0's half
    assert isinstance(root, Split)
    assert tl.leaves(root) == [0, 2, 1]
    assert root.ratios == pytest.approx([0.25, 0.25, 0.5])


def test_insert_beside_nests_the_other_orientation() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    root = tl.insert_beside(root, 1, 2, "bottom")
    assert isinstance(root, Split) and root.orientation == "horizontal"
    right = root.children[1]
    assert isinstance(right, Split) and right.orientation == "vertical"
    assert tl.leaves(root) == [0, 1, 2]


def test_remove_gives_the_space_back_and_collapses() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    root = tl.insert_beside(root, 1, 2, "bottom")
    root = tl.remove(root, 2)
    assert isinstance(root, Split) and tl.leaves(root) == [0, 1]
    assert all(isinstance(c, int) for c in root.children)  # no single-child split left
    assert tl.remove(tl.remove(root, 1) or 0, 0) is None  # the last group can't go


def test_normalise_merges_nested_splits_of_the_same_orientation() -> None:
    inner = Split("horizontal", [1, 2], [0.5, 0.5])
    root = tl.normalise(Split("horizontal", [0, inner], [0.5, 0.5]))
    assert isinstance(root, Split)
    assert root.children == [0, 1, 2]
    assert root.ratios == pytest.approx([0.5, 0.25, 0.25])


def test_neighbour_in_each_direction() -> None:
    # 0 | (1 over 2)
    root = tl.insert_beside(0, 0, 1, "right")
    root = tl.insert_beside(root, 1, 2, "bottom")
    assert tl.neighbour(root, 0, "right") == 1
    assert tl.neighbour(root, 2, "left") == 0
    assert tl.neighbour(root, 1, "bottom") == 2
    assert tl.neighbour(root, 2, "top") == 1
    assert tl.neighbour(root, 0, "left") is None
    assert tl.neighbour(root, 1, "right") is None


def test_compute_rects_and_sashes() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    rects, sashes = tl.compute(root, (0, 0, 204, 100), 4)
    assert rects == {0: (0, 0, 100, 100), 1: (104, 0, 100, 100)}
    assert len(sashes) == 1 and sashes[0].rect == (100, 0, 4, 100)


def test_drag_sash_respects_the_minimum() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    _rects, sashes = tl.compute(root, (0, 0, 404, 100), 4)
    tl.drag_sash(sashes[0], 100, 50)
    assert isinstance(root, Split)
    assert root.ratios == pytest.approx([0.75, 0.25])
    tl.drag_sash(sashes[0], 1000, 50)
    assert root.ratios[1] * 400 == pytest.approx(50)


def test_drop_zone() -> None:
    assert tl.drop_zone(100, 100, 50, 50) is None
    assert tl.drop_zone(100, 100, 5, 50) == "left"
    assert tl.drop_zone(100, 100, 95, 50) == "right"
    assert tl.drop_zone(100, 100, 50, 3) == "top"
    assert tl.drop_zone(100, 100, 50, 97) == "bottom"
    assert tl.side_rect((0, 0, 100, 60), "right") == (50, 0, 50, 60)
    assert tl.side_rect((0, 0, 100, 60), None) == (0, 0, 100, 60)


@pytest.mark.parametrize("bad", [1e999, float("inf"), float("nan"), -float("inf")])
def test_from_json_non_finite_ratio_is_invalid(bad: float) -> None:
    data = {"orientation": "horizontal", "ratios": [bad, 1], "children": [0, 1]}
    assert tl.from_json(data, 2) is None


def test_from_json_huge_ratio_is_invalid_not_an_exception() -> None:
    data = {"orientation": "horizontal", "ratios": [10**400, 1], "children": [0, 1]}
    assert tl.from_json(data, 2) is None


def test_json_round_trip_and_validation() -> None:
    root = tl.insert_beside(7, 7, 9, "right")
    root = tl.insert_beside(root, 9, 8, "bottom")
    data = tl.to_json(root, {7: 0, 9: 1, 8: 2})
    back = tl.from_json(data, 3)
    assert back is not None and tl.leaves(back) == [0, 1, 2]
    assert tl.leaves(tl.relabel(back, [7, 9, 8])) == [7, 9, 8]
    assert tl.from_json(data, 4) is None  # a group missing
    assert tl.from_json({"orientation": "x", "children": [0, 1]}, 2) is None
    assert tl.from_json({"orientation": "vertical", "children": [0, 0]}, 2) is None
    assert tl.from_json("nonsense", 1) is None
    flat = tl.flat("vertical", [1.0, 3.0], 2)
    assert isinstance(flat, Split) and flat.ratios == pytest.approx([0.25, 0.75])


def test_restrict_keeps_the_live_tree() -> None:
    root = tl.insert_beside(0, 0, 1, "right")
    root = tl.insert_beside(root, 1, 2, "right")
    only = tl.restrict(root, [0, 2])
    assert only is not None and tl.leaves(only) == [0, 2]
    assert tl.leaves(root) == [0, 1, 2]  # unchanged


def test_strip_fits_or_overflows() -> None:
    s = tl.strip([50, 50, 50], 200, 40, 2, 0)
    assert not s.overflow and [i for i, _ in s.xs] == [0, 1, 2]
    assert [x for _, x in s.xs] == [0, 52, 104]
    s = tl.strip([50] * 10, 200, 40, 2, 3)
    assert s.overflow and s.first == 3 and [i for i, _ in s.xs] == [3, 4, 5]
    s = tl.strip([50] * 10, 200, 40, 2, 9)  # no empty space at the end: pulled back
    assert s.first == 7 and [i for i, _ in s.xs] == [7, 8, 9]


def test_scroll_to_reveals_a_tab() -> None:
    widths = [50] * 10
    assert tl.scroll_to(widths, 200, 40, 2, 0, 1) == 0
    first = tl.scroll_to(widths, 200, 40, 2, 0, 8)
    assert 8 in [i for i, _ in tl.strip(widths, 200, 40, 2, first).xs]
    assert tl.scroll_to(widths, 200, 40, 2, 6, 2) == 2


def test_insert_index() -> None:
    spans = [(0, 0, 50), (1, 52, 50), (2, 104, 50)]
    assert tl.insert_index(spans, 10, 3) == 0
    assert tl.insert_index(spans, 30, 3) == 1
    assert tl.insert_index(spans, 140, 3) == 3
    assert tl.insert_index([], 5, 0) == 0
