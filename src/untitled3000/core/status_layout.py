"""Status bar field widths that always leave room for the message field. Pure, no wx.

The first field (status messages: "-- Waiting for second key", errors, plugin notices) is
variable (``-1``) and gets what the fixed fields leave. With every built-in and contributed
field shown, the fixed fields add up to about the width of a 1280 px window, so the message
field shrank to nothing and messages were invisible. :func:`fit_widths` shrinks the fixed
fields (proportionally, not below ``floor``) until the message field has ``min_message``
pixels; a window too narrow even for that gets the floors.

The native status bar spends space that is not in the widths: a gap / border around every
field and the size grip (about 150 px with 13 fields on Windows, less on macOS).
:func:`measure_overhead` reads it from the laid-out bar (the fields' rectangles against its
client width) and :func:`fit_widths` takes it as ``overhead``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

MIN_MESSAGE = 280  # px kept for the message field while the fixed fields can give way
FIELD_FLOOR = 40  # px a fixed field never shrinks below (collapsed fields stay 0)


def fit_widths(
    widths: Sequence[int],
    available: int,
    *,
    overhead: int = 0,
    min_message: int = MIN_MESSAGE,
    floor: int = FIELD_FLOOR,
) -> list[int]:
    """``widths``: the message field first (``-1``), then fixed pixel widths (0 = collapsed).
    ``overhead``: what the bar spends besides the widths (field gaps, size grip).
    Returns widths for ``SetStatusWidths``: unchanged when the message field already has
    ``min_message`` pixels of ``available``, else the fixed fields scaled down."""
    out = list(widths)
    if not out or available <= 0:
        return out
    fixed = [i for i, w in enumerate(out) if i > 0 and w > 0]
    total = sum(out[i] for i in fixed)
    budget = available - max(overhead, 0) - min_message
    if total <= budget or not fixed:
        return out
    floors = sum(min(out[i], floor) for i in fixed)
    if budget <= floors:
        for i in fixed:
            out[i] = min(out[i], floor)
        return out
    # shrink only the part above each field's floor, by the same factor
    above = total - floors
    factor = (budget - floors) / above
    for i in fixed:
        base = min(out[i], floor)
        out[i] = base + int((out[i] - base) * factor)
    return out


def measure_overhead(client_width: int, rect_widths: Sequence[int]) -> int:
    """What a laid-out status bar spends besides its fields' widths: ``client_width`` minus
    the fields' rectangle widths (``GetFieldRect(i).width``; a field squeezed to nothing or
    collapsed has a negative one, which counts its border too). Never negative. It depends
    on the number of fields, not on their widths. Exact once the fields fit the bar; while
    the fixed fields overflow it, it comes out too small by the overflow — fit again with
    the new measurement (:func:`fit_bar` does)."""
    return max(0, client_width - sum(rect_widths))


def fit_bar(
    requested: Sequence[int],
    available: int,
    rects: Callable[[], Sequence[int]],
    apply: Callable[[list[int]], None],
    current: Sequence[int],
) -> list[int]:
    """Fit ``requested`` into a bar ``available`` px wide and ``apply`` the result when it
    differs from ``current`` (what the bar has now). ``rects()`` reads the laid-out fields'
    rectangle widths for :func:`measure_overhead`; a measurement taken while the fields
    overflowed is too small, so a changed result is fitted once more with a new
    measurement (two passes converge; the third is a safety net). Returns what the bar has."""
    have = list(current)
    for _ in range(3):
        fitted = fit_widths(requested, available, overhead=measure_overhead(available, rects()))
        if fitted == have:
            break
        apply(fitted)
        have = fitted
    return have
