"""Sublime Text colour values → ``#rrggbb``.

Accepted (what Sublime's colour schemes use in practice):

* ``#rgb``, ``#rgba``, ``#rrggbb``, ``#rrggbbaa``
* ``rgb(r, g, b)``, ``rgba(r, g, b, a)``, ``hsl(h, s%, l%)``, ``hsla(h, s%, l%, a)``
  (commas or spaces, ``/ a`` alpha, percentages for rgb channels)
* CSS colour names (the common ones, :data:`NAMED`) and ``transparent``
* ``var(name)`` — a scheme variable (variables may refer to each other)
* ``color(<colour> <adjuster>…)`` with ``alpha(x)`` / ``a(x)``, ``blend(<colour> p%)``,
  ``blenda(<colour> p%)``, ``lightness(±x%)`` / ``l()``, ``saturation(±x%)`` / ``s()``.
  ``min-contrast()`` and unknown adjusters are skipped with a warning.

Our themes have no transparency, so :func:`to_hex` flattens the alpha channel over a
background colour (what Sublime shows on screen).
"""

from __future__ import annotations

import colorsys
import re
from collections.abc import Mapping
from dataclasses import dataclass


class ColorError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Color:
    r: float  # 0..255
    g: float
    b: float
    a: float = 1.0  # 0..1

    def with_alpha(self, a: float) -> Color:
        return Color(self.r, self.g, self.b, _clamp(a, 0.0, 1.0))

    def over(self, bg: Color) -> Color:
        """This colour composited over an opaque ``bg``."""
        a = self.a
        return Color(
            self.r * a + bg.r * (1 - a),
            self.g * a + bg.g * (1 - a),
            self.b * a + bg.b * (1 - a),
        )

    def hex(self) -> str:
        return "#" + "".join(f"{round(_clamp(c, 0, 255)):02x}" for c in (self.r, self.g, self.b))

    def luminance(self) -> float:
        """Relative luminance 0..1 (sRGB, WCAG)."""

        def lin(c: float) -> float:
            c = c / 255
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

        return 0.2126 * lin(self.r) + 0.7152 * lin(self.g) + 0.0722 * lin(self.b)


BLACK = Color(0, 0, 0)
WHITE = Color(255, 255, 255)

NAMED: dict[str, str] = {
    "black": "#000000",
    "white": "#ffffff",
    "red": "#ff0000",
    "lime": "#00ff00",
    "green": "#008000",
    "blue": "#0000ff",
    "yellow": "#ffff00",
    "cyan": "#00ffff",
    "aqua": "#00ffff",
    "magenta": "#ff00ff",
    "fuchsia": "#ff00ff",
    "gray": "#808080",
    "grey": "#808080",
    "silver": "#c0c0c0",
    "maroon": "#800000",
    "olive": "#808000",
    "navy": "#000080",
    "purple": "#800080",
    "teal": "#008080",
    "orange": "#ffa500",
    "pink": "#ffc0cb",
    "brown": "#a52a2a",
    "gold": "#ffd700",
    "violet": "#ee82ee",
    "indigo": "#4b0082",
    "coral": "#ff7f50",
    "salmon": "#fa8072",
    "khaki": "#f0e68c",
    "crimson": "#dc143c",
    "tomato": "#ff6347",
    "turquoise": "#40e0d0",
    "orchid": "#da70d6",
    "plum": "#dda0dd",
    "tan": "#d2b48c",
    "beige": "#f5f5dc",
    "ivory": "#fffff0",
    "lavender": "#e6e6fa",
    "darkgray": "#a9a9a9",
    "darkgrey": "#a9a9a9",
    "lightgray": "#d3d3d3",
    "lightgrey": "#d3d3d3",
    "dimgray": "#696969",
    "dimgrey": "#696969",
}

_FUNC = re.compile(r"^([a-z-]+)\((.*)\)$", re.DOTALL)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def mix(a: Color, b: Color, weight: float) -> Color:
    """``weight`` of ``a`` plus ``1 - weight`` of ``b`` (alpha mixed too)."""
    w = _clamp(weight, 0.0, 1.0)
    return Color(
        a.r * w + b.r * (1 - w),
        a.g * w + b.g * (1 - w),
        a.b * w + b.b * (1 - w),
        a.a * w + b.a * (1 - w),
    )


def _hex(s: str) -> Color:
    h = s[1:]
    if not re.fullmatch(r"[0-9a-fA-F]+", h) or len(h) not in (3, 4, 6, 8):
        raise ColorError(f"bad hex colour {s!r}")
    if len(h) in (3, 4):
        h = "".join(c * 2 for c in h)
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return Color(r, g, b, a)


def _number(tok: str, *, scale: float = 1.0) -> float:
    """A plain number as is; a percentage maps onto ``scale`` (``100%`` = ``scale``)."""
    try:
        if tok.endswith("%"):
            return float(tok[:-1]) / 100 * scale
        return float(tok)
    except ValueError:
        raise ColorError(f"bad number {tok!r}") from None


def _args(inner: str) -> list[str]:
    return [t for t in re.split(r"[\s,/]+", inner.strip()) if t]


def _rgb(inner: str) -> Color:
    parts = _args(inner)
    if len(parts) not in (3, 4):
        raise ColorError(f"rgb() needs 3 or 4 values: {inner!r}")
    r, g, b = (_number(p, scale=255) for p in parts[:3])
    a = _number(parts[3]) if len(parts) == 4 else 1.0
    return Color(r, g, b, _clamp(a, 0, 1))


def _hsl(inner: str) -> Color:
    parts = _args(inner)
    if len(parts) not in (3, 4):
        raise ColorError(f"hsl() needs 3 or 4 values: {inner!r}")
    h = _number(parts[0].removesuffix("deg")) % 360 / 360
    s = _clamp(_number(parts[1]) if parts[1].endswith("%") else float(parts[1]), 0, 1)
    lightness = _clamp(_number(parts[2]) if parts[2].endswith("%") else float(parts[2]), 0, 1)
    a = _number(parts[3]) if len(parts) == 4 else 1.0
    r, g, b = colorsys.hls_to_rgb(h, lightness, s)
    return Color(r * 255, g * 255, b * 255, _clamp(a, 0, 1))


def _split_top(s: str) -> list[str]:
    """Split on whitespace outside parentheses: ``var(a) blend(#fff 50%)`` → 2 parts."""
    out: list[str] = []
    depth = 0
    cur: list[str] = []
    for c in s:
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c.isspace() and depth == 0:
            if cur:
                out.append("".join(cur))
                cur = []
            continue
        cur.append(c)
    if cur:
        out.append("".join(cur))
    return out


class ColorParser:
    """Resolves colours of one scheme (its ``variables``); collects warnings."""

    def __init__(self, variables: Mapping[str, str] | None = None) -> None:
        self.variables = dict(variables or {})
        self.warnings: list[str] = []

    def parse(self, value: str, _depth: int = 0) -> Color:
        if _depth > 20:
            raise ColorError(f"variables refer to each other in a loop: {value!r}")
        s = value.strip()
        low = s.lower()
        if s.startswith("#"):
            return _hex(s)
        if low == "transparent":
            return Color(0, 0, 0, 0)
        if low in NAMED:
            return _hex(NAMED[low])
        m = _FUNC.match(s)
        if not m:
            raise ColorError(f"unsupported colour {value!r}")
        fn, inner = m.group(1).lower(), m.group(2)
        if fn == "var":
            name = inner.strip()
            if name.startswith("--"):
                name = name[2:]
            if name not in self.variables:
                raise ColorError(f"unknown variable {name!r}")
            return self.parse(self.variables[name], _depth + 1)
        if fn in ("rgb", "rgba"):
            return _rgb(inner)
        if fn in ("hsl", "hsla"):
            return _hsl(inner)
        if fn == "color":
            return self._color_mod(inner, value, _depth)
        raise ColorError(f"unsupported colour function {fn}() in {value!r}")

    def _color_mod(self, inner: str, whole: str, depth: int) -> Color:
        parts = _split_top(inner)
        if not parts:
            raise ColorError(f"empty color(): {whole!r}")
        base = self.parse(parts[0], depth + 1)
        for adj in parts[1:]:
            m = _FUNC.match(adj)
            if not m:
                self.warnings.append(f"ignored colour adjuster {adj!r} in {whole!r}")
                continue
            name, args = m.group(1).lower(), m.group(2).strip()
            try:
                base = self._adjust(base, name, args, depth)
            except ColorError as e:
                self.warnings.append(f"ignored {adj!r} in {whole!r}: {e}")
        return base

    def _adjust(self, c: Color, name: str, args: str, depth: int) -> Color:
        if name in ("alpha", "a"):
            return c.with_alpha(_relative(c.a, args, scale=1.0))
        if name in ("blend", "blenda"):
            parts = _split_top(args)
            if len(parts) < 2:
                raise ColorError("needs a colour and a percentage")
            other = self.parse(parts[0], depth + 1)
            # Sublime: the percentage is how much of the *base* colour is kept
            keep = _number(parts[1]) if parts[1].endswith("%") else float(parts[1])
            out = mix(c, other, keep)
            return out if name == "blenda" else out.with_alpha(c.a)
        if name in ("lightness", "l", "saturation", "s"):
            h, lightness, s = colorsys.rgb_to_hls(c.r / 255, c.g / 255, c.b / 255)
            if name in ("lightness", "l"):
                lightness = _clamp(_relative(lightness, args, scale=1.0), 0, 1)
            else:
                s = _clamp(_relative(s, args, scale=1.0), 0, 1)
            r, g, b = colorsys.hls_to_rgb(h, lightness, s)
            return Color(r * 255, g * 255, b * 255, c.a)
        if name == "min-contrast":
            self.warnings.append("min-contrast() is not supported (colour kept as is)")
            return c
        raise ColorError(f"unknown adjuster {name}()")

    def hex(self, value: str, over: Color) -> str:
        """``value`` as ``#rrggbb``, its alpha flattened over ``over``."""
        return self.parse(value).over(over).hex()


def _relative(current: float, arg: str, *, scale: float) -> float:
    """``+10%`` / ``-10%`` / ``*1.2`` / ``50%`` / ``0.5`` relative to ``current``."""
    a = arg.strip().replace(" ", "")
    if not a:
        raise ColorError("missing value")
    if a[0] == "*":
        return current * _number(a[1:])
    if a[0] in "+-":
        delta = _number(a[1:], scale=scale)
        return current + delta if a[0] == "+" else current - delta
    return _number(a, scale=scale)
