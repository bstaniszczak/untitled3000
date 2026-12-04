"""Minimap geometry: editor scroll position <-> minimap scroll position <-> mouse (wx-free).

The minimap shows the whole document at ~3-4 px per line. Its *viewport highlight* (the part
the editor shows) travels along a track whose length is the shown text height minus the
highlight height. Both directions use one fraction ``f`` in 0..1:

* editor scroll ``first_visible / (visible_total - editor_rows)`` -> ``f`` -> the minimap's
  own first line (:meth:`MinimapGeometry.minimap_first`), used by ``Minimap.sync``;
* mouse ``(y - grab_offset) / track`` -> ``f`` -> the editor's first visible line
  (:meth:`MinimapGeometry.editor_first`), used while dragging.

The drag never asks "which line is under the mouse" (that line moves as the minimap itself
scrolls — a feedback loop), so a still mouse is a fixed point. The editor scrolls in *visible*
(display) lines (folds, wrapping), the minimap in document lines; ``f`` joins the two.
"""

from __future__ import annotations

from dataclasses import dataclass


def _clamp01(value: float) -> float:
    return 0.0 if value <= 0.0 else 1.0 if value >= 1.0 else value


@dataclass(frozen=True)
class MinimapGeometry:
    """Sizes in lines (``total_lines`` of the document, ``mm_rows`` the minimap shows,
    ``ed_total`` / ``ed_rows`` visible lines of the editor and on its screen) and
    ``line_h`` px per minimap line. Zero / negative values are treated as 1 (0 for totals)."""

    total_lines: int
    mm_rows: int
    ed_total: int
    ed_rows: int
    line_h: int

    @property
    def _total(self) -> int:
        return max(0, self.total_lines)

    @property
    def _rows(self) -> int:
        return max(1, self.mm_rows)

    @property
    def _lh(self) -> int:
        return max(1, self.line_h)

    @property
    def editor_span(self) -> int:
        """Largest first visible line of the editor (its scroll range)."""
        return max(0, self.ed_total - max(1, self.ed_rows))

    @property
    def shown_rows(self) -> int:
        """Minimap lines actually filled: the text's height when the file is short."""
        return min(self._rows, self._total)

    @property
    def viewport_height_px(self) -> int:
        return max(1, self.ed_rows) * self._lh

    @property
    def track_px(self) -> int:
        """How far the viewport highlight can travel (>= 0)."""
        return max(0, self.shown_rows * self._lh - self.viewport_height_px)

    # -- editor -> minimap (what ``sync`` does) ------------------------------------------------
    def fraction_for_editor(self, ed_first: int) -> float:
        span = self.editor_span
        return 0.0 if span <= 0 else _clamp01(ed_first / span)

    def minimap_first(self, fraction: float) -> int:
        """The minimap's own first line for scroll fraction ``fraction``."""
        if self._total <= self._rows:
            return 0
        return round(_clamp01(fraction) * (self._total - self._rows))

    def viewport_top_px(self, fraction: float) -> float:
        """Top of the highlight inside the control, in px."""
        return _clamp01(fraction) * self.track_px

    # -- mouse -> editor (what the drag does) --------------------------------------------------
    def grab_offset(self, y: float, fraction: float) -> float:
        """Grab offset for a press at ``y`` while the editor is at ``fraction``: inside the
        highlight where it was pressed, outside its centre goes under the mouse."""
        offset = y - self.viewport_top_px(fraction)
        if 0 <= offset <= self.viewport_height_px:
            return offset
        return self.viewport_height_px / 2

    def inside_viewport(self, y: float, fraction: float) -> bool:
        return 0 <= y - self.viewport_top_px(fraction) <= self.viewport_height_px

    def fraction_for_mouse(self, y: float, grab_offset: float) -> float:
        track = self.track_px
        if track <= 0:  # the highlight fills the text: map the whole text height instead
            full = self.shown_rows * self._lh
            return 0.0 if full <= 0 else _clamp01(y / full)
        return _clamp01((y - grab_offset) / track)

    def editor_first(self, fraction: float) -> int:
        """The editor's first visible line for ``fraction`` (0 .. scroll range)."""
        return round(_clamp01(fraction) * self.editor_span)

    def drag(self, y: float, grab_offset: float) -> tuple[int, int]:
        """``(editor first visible line, minimap first line)`` for the mouse at ``y``."""
        f = self.fraction_for_mouse(y, grab_offset)
        return self.editor_first(f), self.minimap_first(f)
