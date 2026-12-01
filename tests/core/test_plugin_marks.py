"""Plugin diagnostics, margin markers and region markers: the pure rules
(``core/plugin_marks.py``; most cases are vectors in ``tests/vectors/plugin_marks``)."""

from __future__ import annotations

import pytest

from untitled3000.core import plugin_marks as pm


def test_errors_name_what_is_wrong() -> None:
    with pytest.raises(ValueError, match="one of error, warning, info, hint"):
        pm.check_diagnostic("m", "fatal", line=0)
    with pytest.raises(ValueError, match="a region or a line"):
        pm.check_diagnostic("m", "error")
    with pytest.raises(ValueError, match="unknown icon 'skull'"):
        pm.check_margin_marker(icon="skull")
    with pytest.raises(ValueError, match="1 to 3 characters"):
        pm.check_margin_marker(text="1234")
    with pytest.raises(ValueError, match="end_line 1 is before start_line 2"):
        pm.check_region_marker(2, 1)
    with pytest.raises(TypeError, match="must be an int"):
        pm.check_line("3")
    with pytest.raises(ValueError, match="empty"):
        pm.check_key("")


def test_every_icon_is_one_character() -> None:
    from untitled3000.api.markers import MARGIN_ICONS

    assert tuple(pm.MARGIN_ICONS) == MARGIN_ICONS  # the API lists the same names
    assert all(len(c) == 1 for c in pm.MARGIN_ICONS.values())


def test_margin_marker_args_are_copied() -> None:
    args = {"cell": 1}
    mark = pm.check_margin_marker(text="1", command="x.run", args=args)
    args["cell"] = 2
    assert mark.args == {"cell": 1}


def test_shift_lines_keeps_values_and_drops_deleted() -> None:
    marks = {1: "a", 2: "b", 3: "c"}
    assert pm.shift_lines(marks, pm.LineEdit("delete", 1, 0, 1)) == {1: "b", 2: "c"}
    assert pm.shift_lines(marks, pm.LineEdit("insert", 0, 0, 2)) == {3: "a", 4: "b", 5: "c"}


def test_shift_regions_keeps_unmoved_records() -> None:
    a = pm.RegionMark(0, 1, "band", "#112233", "A")
    b = pm.RegionMark(4, 6, "box")
    out = pm.shift_regions([a, b], pm.LineEdit("insert", 3, 0, 1))
    assert out[0] is a
    assert out[1] == pm.RegionMark(5, 7, "box")
    assert pm.shift_regions([b], pm.LineEdit("delete", 4, 0, 3)) == []


def test_cells_default_order_and_tooltip() -> None:
    cells = pm.margin_cells(
        {("b", "k"): {0: pm.MarginMark("2", tooltip="two")}, ("a", "k"): {0: pm.MarginMark("1")}},
        {("a", "r"): [pm.RegionMark(0, 0, "band", None, "Cell")]},
        last_line=5,
    )
    assert cells[0].text == "1 2"  # owners sorted when no order is given
    assert cells[0].tooltip == "two\nCell"
    assert cells[0].band == ""


def test_cells_cut_regions_to_the_document() -> None:
    cells = pm.margin_cells({}, {("a", "r"): [pm.RegionMark(-5, 10**12, "band")]}, last_line=3)
    assert sorted(cells) == [0, 1, 2, 3]


def test_cells_marks_beyond_last_line_are_dropped() -> None:
    cells = pm.margin_cells(
        {("a", "k"): {1: pm.MarginMark("x"), 99: pm.MarginMark("y")}}, {}, last_line=5
    )
    assert sorted(cells) == [1]


def test_shift_lines_before_the_edit_is_untouched() -> None:
    marks = {1: "a", 2: "b"}
    assert pm.shift_lines(marks, pm.LineEdit("insert", 5, 0, 1)) == marks
    assert pm.shift_lines(marks, pm.LineEdit("insert", 2, 0, 1)) == {1: "a", 3: "b"}
