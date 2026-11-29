"""core/status_layout.py: room for the status message field."""

from __future__ import annotations

from untitled3000.core.status_layout import fit_widths

# the built-in fields of MainFrame + MicroPython (170) + the review inbox (110)
CROWDED = [-1, 120, 120, 100, 120, 50, 100, 230, 160, 170, 0, 0, 0, 110]


def test_enough_room_keeps_the_widths() -> None:
    assert fit_widths(CROWDED, 2000) == CROWDED


def test_crowded_bar_leaves_room_for_messages() -> None:
    out = fit_widths(CROWDED, 1270, min_message=280)
    assert out[0] == -1
    assert 1270 - sum(out[1:]) >= 280
    assert out[10:13] == [0, 0, 0]  # collapsed fields stay collapsed
    # proportional: the wide git field is still wider than the EOL field
    assert out[8] > out[5] >= 40


def test_too_narrow_gets_the_floors() -> None:
    out = fit_widths(CROWDED, 500, min_message=280, floor=40)
    assert out[1:] == [40, 40, 40, 40, 40, 40, 40, 40, 40, 0, 0, 0, 40]


def test_small_fields_below_the_floor_are_untouched() -> None:
    assert fit_widths([-1, 30, 300], 400, min_message=200, floor=40) == [-1, 30, 170]


def test_edge_cases() -> None:
    assert fit_widths([], 800) == []
    assert fit_widths([-1], 800) == [-1]
    assert fit_widths(CROWDED, 0) == CROWDED  # not laid out yet
