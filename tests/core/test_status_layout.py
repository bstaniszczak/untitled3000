"""core/status_layout.py: room for the status message field."""

from __future__ import annotations

import pytest

from untitled3000.core.status_layout import MIN_MESSAGE, fit_bar, fit_widths, measure_overhead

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


def test_overhead_is_taken_off_the_available_width() -> None:
    out = fit_widths(CROWDED, 1270, overhead=150, min_message=280)
    assert 1270 - 150 - sum(out[1:]) >= 280


def test_measure_overhead() -> None:
    # every rectangle is its width minus a 4 px border; a collapsed / squeezed one is -4
    assert measure_overhead(1000, [600 - 4, 300 - 4, -4]) == 1000 - 600 - 300 + 12
    assert measure_overhead(100, [200]) == 0  # never negative


class FakeBar:
    """A native status bar as wx lays it out: a fixed field gets its width, the variable
    one what is left after the fixed fields and the size grip (never less than 0); each
    field's rectangle is that minus its border."""

    def __init__(self, client: int, border: int, grip: int, widths: list[int]) -> None:
        self.client, self.border, self.grip = client, border, grip
        self.widths = list(widths)
        self.applied = 0

    def allotted(self) -> list[int]:
        fixed = [max(w, 0) for w in self.widths[1:]]
        return [max(0, self.client - self.grip - sum(fixed)), *fixed]

    def rects(self) -> list[int]:
        return [a - self.border for a in self.allotted()]

    def apply(self, widths: list[int]) -> None:
        self.widths = list(widths)
        self.applied += 1


@pytest.mark.parametrize(
    ("border", "grip"),
    [(10, 20), (4, 0)],  # Windows 11: ~150 px with 14 fields; macOS: 4 px per field
)
def test_fit_bar_leaves_the_message_field_its_room(border: int, grip: int) -> None:
    bar = FakeBar(1270, border, grip, CROWDED)  # starts overflowing: the old behaviour
    have = fit_bar(CROWDED, bar.client, bar.rects, bar.apply, CROWDED)
    assert have == bar.widths
    assert bar.rects()[0] >= MIN_MESSAGE  # the message field's drawn width
    assert bar.applied <= 2
    # nothing changes on the next size event
    assert fit_bar(CROWDED, bar.client, bar.rects, bar.apply, have) == have
    assert bar.applied <= 2


def test_fit_bar_wide_window_keeps_the_widths() -> None:
    bar = FakeBar(2400, 10, 20, CROWDED)
    assert fit_bar(CROWDED, bar.client, bar.rects, bar.apply, CROWDED) == CROWDED
    assert bar.applied == 0
