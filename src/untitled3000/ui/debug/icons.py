"""Gutter icons of the debugger as RGBA pixels (pure; Scintilla ``MarkerDefineRGBAImage``).

Shapes are drawn in a unit square (-1 … 1) with 4x4 supersampling for smooth edges, at the
pixel size the editor's line height asks for, so they stay crisp at every zoom level / DPI.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

type Shape = Callable[[float, float], bool]
SAMPLES = 4


def _circle(r: float) -> Shape:
    return lambda x, y: x * x + y * y <= r * r


def _ring(outer: float, inner: float) -> Shape:
    return lambda x, y: inner * inner <= x * x + y * y <= outer * outer


def _conditional(x: float, y: float) -> bool:
    """Circle with an "=" cut out (VS Code's conditional breakpoint)."""
    if x * x + y * y > 0.72 * 0.72:
        return False
    in_bar = abs(x) <= 0.42 and (abs(y - 0.2) <= 0.09 or abs(y + 0.2) <= 0.09)
    return not in_bar


def _letter_b(x: float, y: float) -> bool:
    """A bold capital B in the unit square (stem + two bowls), about 1.1 units tall."""
    if -0.42 <= x <= -0.12 and -0.58 <= y <= 0.58:  # stem
        return True
    if x < -0.14:
        return False
    for cy, rx, ry in ((-0.28, 0.36, 0.28), (0.27, 0.42, 0.29)):  # upper, lower bowl
        dx, dy = (x + 0.14) / rx, (y - cy) / ry
        if dx < 0:
            dx = 0.0  # the bowl starts straight at the stem
        d = dx * dx + dy * dy
        if 0.22 <= d <= 1.0:
            return True
    return False


def _b_dot(x: float, y: float) -> bool:
    """Breakpoint: a dot with the letter B cut out — never mistaken for the error dot of the
    diagnostics gutter (found in a click test)."""
    return x * x + y * y <= 0.86 * 0.86 and not _letter_b(x, y)


def _b_dot_conditional(x: float, y: float) -> bool:
    """Conditional breakpoint: the B dot with a small "=" sign at the bottom right."""
    if 0.42 <= x <= 0.98 and (0.56 <= y <= 0.68 or 0.80 <= y <= 0.92):
        return True
    return _b_dot(x * 1.08 + 0.08, y * 1.08 + 0.08)


def _diamond(x: float, y: float) -> bool:
    return abs(x) + abs(y) <= 0.8


def _arrow(x: float, y: float) -> bool:
    """Arrow pointing right: a body and a triangular head."""
    if -0.85 <= x <= 0.1 and abs(y) <= 0.38:
        return True
    return 0.1 <= x <= 0.9 and abs(y) <= 0.85 * (0.9 - x) / 0.8


def _small_arrow(x: float, y: float) -> bool:
    """A smaller arrow, drawn over a breakpoint circle (its rim stays visible)."""
    return _arrow(x / 0.62, y / 0.62)


SHAPES: dict[str, Shape] = {
    "circle": _circle(0.72),
    "ring": _ring(0.72, 0.42),
    "conditional": _conditional,
    "b_dot": _b_dot,
    "b_dot_conditional": _b_dot_conditional,
    "diamond": _diamond,
    "arrow": _arrow,
    "small_arrow": _small_arrow,
}


@lru_cache(maxsize=64)
def render(shape: str, size: int, rgb: tuple[int, int, int]) -> bytes:
    """``size`` x ``size`` RGBA pixels (row-major, top-left first) of ``shape`` in ``rgb``."""
    inside = SHAPES[shape]
    r, g, b = rgb
    out = bytearray()
    step = 2.0 / (size * SAMPLES)
    for py in range(size):
        for px in range(size):
            hits = 0
            for sy in range(SAMPLES):
                y = -1.0 + (py * SAMPLES + sy + 0.5) * step
                for sx in range(SAMPLES):
                    x = -1.0 + (px * SAMPLES + sx + 0.5) * step
                    if inside(x, y):
                        hits += 1
            alpha = round(255 * hits / (SAMPLES * SAMPLES))
            out += bytes((r, g, b, alpha))
    return bytes(out)


def hex_rgb(colour: str) -> tuple[int, int, int]:
    """``#rrggbb`` (or ``#rgb``) → (r, g, b)."""
    c = colour.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
