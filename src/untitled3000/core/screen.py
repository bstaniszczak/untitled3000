"""Pure geometry for restoring windows on the monitors that are connected *now*.

A floating pane saved on a monitor that is gone (unplugged, other resolution / DPI) must
not come back off-screen. Rectangles are ``(x, y, width, height)`` in screen pixels.
"""

from __future__ import annotations

from collections.abc import Sequence

Rect = tuple[int, int, int, int]

GRIP_HEIGHT = 30  # the title bar area that must be reachable to drag a window back
MIN_VISIBLE = 80  # px of that area that must be on some monitor
MARGIN = 40


def _overlap(a: Rect, b: Rect) -> tuple[int, int]:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    w = min(ax + aw, bx + bw) - max(ax, bx)
    h = min(ay + ah, by + bh) - max(ay, by)
    return max(0, w), max(0, h)


def reachable(rect: Rect, areas: Sequence[Rect]) -> bool:
    """True when enough of the window's title bar is on one of ``areas`` to grab it."""
    x, y, w, _ = rect
    grip = (x, y, w, GRIP_HEIGHT)
    for area in areas:
        ow, oh = _overlap(grip, area)
        if ow >= min(MIN_VISIBLE, w) and oh >= min(GRIP_HEIGHT // 2, GRIP_HEIGHT):
            return True
    return False


def fit_on_screen(rect: Rect, areas: Sequence[Rect], primary: int = 0) -> Rect:
    """``rect`` unchanged if reachable, else moved (and shrunk if needed) onto
    ``areas[primary]`` — the client area of the primary display."""
    if not areas or reachable(rect, areas):
        return rect
    px, py, pw, ph = areas[max(0, min(primary, len(areas) - 1))]
    _, _, w, h = rect
    w = max(1, min(w, pw - 2 * MARGIN))
    h = max(1, min(h, ph - 2 * MARGIN))
    return (px + MARGIN, py + MARGIN, w, h)
