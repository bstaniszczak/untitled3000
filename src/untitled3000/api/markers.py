"""Margin markers and region markers of a plugin (Plugin API 1.3.0) — re-exported by
``untitled3000.api``; see :meth:`untitled3000.api.View.set_margin_markers` and
:meth:`untitled3000.api.View.set_region_markers`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

__all__ = ["MARGIN_ICONS", "MarginIcon", "MarginMarker", "RegionMarker", "RegionStyle"]

type MarginIcon = Literal[
    "dot",
    "circle",
    "square",
    "diamond",
    "play",
    "check",
    "cross",
    "warning",
    "info",
    "star",
    "arrow",
    "refresh",
]
type RegionStyle = Literal["band", "box", "separator"]

MARGIN_ICONS: tuple[str, ...] = (
    "dot",  # ●
    "circle",  # ○
    "square",  # ■
    "diamond",  # ◆
    "play",  # ▶
    "check",  # ✓
    "cross",  # ✕
    "warning",  # ⚠
    "info",  # U+2139 information source
    "star",  # ★
    "arrow",  # →
    "refresh",  # ↻
)
"""The icons a :class:`MarginMarker` can show (drawn as these characters)."""


@dataclass(frozen=True, slots=True)
class MarginMarker:
    """One line's entry in the **plugin gutter column** (between the line numbers and the
    diagnostics' dots): a short ``text`` (1 to 3 characters, e.g. an execution counter
    ``"12"``) or an ``icon`` (a name of :data:`MARGIN_ICONS`) — one of them — in ``color``
    (``"#rrggbb"``; default: the line numbers' colour). ``tooltip``: shown while the mouse
    rests on it. ``command``: run when it is clicked (``ctx.source == "gutter"``), with
    ``args`` plus ``line`` (its current line, 0-based); the tab becomes the active one
    first. Checked when you pass it to :meth:`View.set_margin_markers`. Added in API
    1.3.0."""

    text: str | None = None
    icon: MarginIcon | None = None
    color: str | None = None
    tooltip: str | None = None
    command: str | None = None
    args: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RegionMarker:
    """A range of whole lines, ``start_line`` … ``end_line`` (0-based, inclusive) — e.g. a
    ``# %%`` cell. ``style``:

    * ``"band"`` — a bar in ``color`` along the lines in the plugin gutter column (like the
      current cell's bar of a notebook);
    * ``"separator"`` — a full-width rule above the first line (a thin row with ``label``
      in it; none above line 0);
    * ``"box"`` — both rules (above the first line with ``label``, below the last) and the
      bar.

    ``color``: ``"#rrggbb"`` (default: the theme's accent); ``label`` (one line) is also
    the tooltip of the bar. Checked when you pass it to :meth:`View.set_region_markers`.
    Added in API 1.3.0."""

    start_line: int
    end_line: int
    style: RegionStyle = "band"
    color: str | None = None
    label: str | None = None
