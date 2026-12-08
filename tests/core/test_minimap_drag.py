from __future__ import annotations

import pytest

from untitled3000.core.minimap_drag import MinimapGeometry

LH = 4


def geo(total: int, mm_rows: int = 200, ed_rows: int = 40, ed_total: int | None = None):
    return MinimapGeometry(total, mm_rows, total if ed_total is None else ed_total, ed_rows, LH)


def test_first_and_last_line_reachable_long_file() -> None:
    g = geo(100_000)
    assert g.drag(-50, 10) == (0, 0)
    ed_first, mm_first = g.drag(10_000, 10)  # far below the control: clamps
    assert ed_first == 100_000 - 40
    assert mm_first == 100_000 - 200


def test_long_file_one_pixel_moves_proportionally_not_by_dozens_of_lines_of_feedback() -> None:
    g = geo(100_000)
    a, _ = g.drag(100, 0)
    b, _ = g.drag(101, 0)
    # track = 200*4-160 = 640 px -> ~156 editor lines per px, a constant (no feedback)
    assert b - a == pytest.approx((100_000 - 40) / 640, abs=1)


def test_still_mouse_is_a_fixed_point() -> None:
    g = geo(5000)
    y, grab = 123.0, 30.0
    ed_first, mm_first = g.drag(y, grab)
    # the minimap and editor are now repositioned; the same y gives the same answer
    assert g.drag(y, grab) == (ed_first, mm_first)
    f = g.fraction_for_editor(ed_first)
    assert g.minimap_first(f) == mm_first


def test_sync_and_drag_agree_on_highlight_position() -> None:
    g = geo(5000)
    grab = 25.0
    for y in (30, 200, 400, 640):
        ed_first, _ = g.drag(y, grab)
        f = g.fraction_for_editor(ed_first)
        # the highlight is within half an editor line step of the mouse minus the grab point
        want = min(max(y - grab, 0), g.track_px)
        assert abs(g.viewport_top_px(f) - want) <= g.track_px / g.editor_span + 1e-6


def test_short_file_shorter_than_minimap_uses_text_height() -> None:
    g = geo(100, mm_rows=200, ed_rows=40)
    assert g.shown_rows == 100
    assert g.track_px == 100 * LH - 40 * LH
    assert g.minimap_first(0.7) == 0
    assert g.drag(10_000, 0) == (60, 0)  # last line reachable: scroll range 100-40
    assert g.drag(-5, 0) == (0, 0)


def test_file_that_fits_the_editor_cannot_scroll() -> None:
    g = geo(30, ed_rows=40)
    assert g.editor_span == 0
    assert g.drag(50, 0) == (0, 0)
    assert g.fraction_for_editor(5) == 0.0


def test_press_inside_viewport_keeps_grab_point() -> None:
    g = geo(5000)
    f = g.fraction_for_editor(2000)
    top = g.viewport_top_px(f)
    y = top + 50
    assert g.inside_viewport(y, f)
    grab = g.grab_offset(y, f)
    assert grab == pytest.approx(50)
    # pressing without moving keeps the editor where it was (up to rounding)
    assert abs(g.drag(y, grab)[0] - 2000) <= 1


def test_press_outside_viewport_centres_it_under_the_mouse() -> None:
    g = geo(5000)
    f = g.fraction_for_editor(0)
    y = 400.0
    assert not g.inside_viewport(y, f)
    grab = g.grab_offset(y, f)
    assert grab == g.viewport_height_px / 2
    ed_first, _ = g.drag(y, grab)
    top = g.viewport_top_px(g.fraction_for_editor(ed_first))
    assert top + grab == pytest.approx(y, abs=g.track_px / g.editor_span + 1)


def test_folded_editor_uses_visible_line_counts() -> None:
    g = geo(10_000, ed_total=1_000)  # most lines folded away
    ed_first, mm_first = g.drag(10_000, 0)
    assert ed_first == 1_000 - 40
    assert mm_first == 10_000 - 200


@pytest.mark.parametrize(
    "g",
    [
        MinimapGeometry(0, 0, 0, 0, 0),
        MinimapGeometry(1, 1, 1, 1, 1),
        MinimapGeometry(10, 0, 10, 50, 0),
        MinimapGeometry(1000, 5, 1000, 5, 3),  # highlight as tall as the control
    ],
)
def test_degenerate_sizes_do_not_divide_by_zero(g: MinimapGeometry) -> None:
    for y in (-10, 0, 3, 1000):
        ed_first, mm_first = g.drag(y, 1)
        assert ed_first >= 0
        assert mm_first >= 0
    assert 0.0 <= g.fraction_for_editor(7) <= 1.0
    g.grab_offset(2, 0.5)
