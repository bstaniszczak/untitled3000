"""Status bar field widths that always leave room for the message field. Pure, no wx.

The first field (status messages: "-- Waiting for second key", errors, plugin notices) is
variable (``-1``) and gets what the fixed fields leave. With every built-in and contributed
field shown, the fixed fields add up to about the width of a 1280 px window, so the message
field shrank to nothing and messages were invisible. :func:`fit_widths` shrinks the fixed
fields (proportionally, not below ``floor``) until the message field has ``min_message``
pixels; a window too narrow even for that gets the floors.
"""

from __future__ import annotations

from collections.abc import Sequence

MIN_MESSAGE = 280  # px kept for the message field while the fixed fields can give way
FIELD_FLOOR = 40  # px a fixed field never shrinks below (collapsed fields stay 0)


def fit_widths(
    widths: Sequence[int],
    available: int,
    *,
    min_message: int = MIN_MESSAGE,
    floor: int = FIELD_FLOOR,
) -> list[int]:
    """``widths``: the message field first (``-1``), then fixed pixel widths (0 = collapsed).
    Returns widths for ``SetStatusWidths``: unchanged when the message field already has
    ``min_message`` pixels of ``available``, else the fixed fields scaled down."""
    out = list(widths)
    if not out or available <= 0:
        return out
    fixed = [i for i, w in enumerate(out) if i > 0 and w > 0]
    total = sum(out[i] for i in fixed)
    budget = available - min_message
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
