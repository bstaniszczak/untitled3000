"""Plugin margin markers and region markers on an EditorView (Plugin API 1.3.0):
``View.set_margin_markers`` / ``View.set_region_markers``.

* **The column** is the text margin ``MARGIN_PLUGIN`` (``ui/editor/styling.py``, between
  the line numbers and the diagnostics' dots), right-aligned. It is as wide as its widest
  line and has no width while no plugin has a marker or a bar in the tab. A line's text is
  the markers of every ``(plugin, key)`` (``core/plugin_marks.margin_cells``) in one style
  — the first marker's colour — on the band's colour when a ``"band"`` / ``"box"`` region
  covers the line. Margin text lives in the document; its style numbers are absolute
  (210-239, an app-wide table of ``(foreground, background)`` pairs — the same pair has
  the same number in every view).
* **Rules** of ``"separator"`` / ``"box"`` regions are annotation rows (``decor.set_rules``).
* **Edits**: an ``EVT_STC_MODIFIED`` handler (bound while the view has plugin markers,
  regions or notes) moves the lines of the model the way Scintilla moves its margin text
  and annotations (``core/plugin_marks.shift_lines`` / ``shift_regions``), then a repaint
  is posted (regions grow, rules move).
* **Mouse**: a click on the column runs the nearest marker's command with ``line``
  (``source="gutter"``; the tab becomes the active one first); while the mouse is over the
  column the cell's tooltips show (wx tooltip).
* :func:`reconfigured` paints again after a theme / font change (``StyleClearAll`` resets
  the styles) — ``MainFrame._on_view_configured``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

import wx
import wx.stc as stc

from untitled3000.core.document import live_view
from untitled3000.core.plugin_marks import (
    Cell,
    LineEdit,
    MarginMark,
    RegionMark,
    margin_cells,
    separator_rows,
    shift_lines,
    shift_regions,
)
from untitled3000.ui.editor.styling import MARGIN_PLUGIN, colour
from untitled3000.ui.plugins import decor

if TYPE_CHECKING:
    from untitled3000.ui.app import Application

STYLE_BASE = 210  # margin text styles 210 .. 210 + N_STYLES - 1 (registry: styling.py)
N_STYLES = 30
PAD = 6  # px around the column's text
BAND_WIDTH = 6  # px: the column's width with bars only
DEFAULT_ACCENT = "#4fa6ff"
_ATTR = "_u3k_plugin_margins"

type Owner = tuple[str, str]  # (plugin, key)

_styles: dict[tuple[str, str], int] = {}  # app-wide (fg, bg) → style number


def _style_for(fg: str, bg: str) -> int:
    pair = (fg, bg)
    st = _styles.get(pair)
    if st is None:
        if len(_styles) >= N_STYLES:
            return STYLE_BASE  # out of styles: the first pair's look
        st = _styles[pair] = STYLE_BASE + len(_styles)
    return st


class Marks:
    """One view's plugin markers and regions, the cells shown and the event handlers."""

    __slots__ = (
        "app",
        "cells",
        "hooked",
        "marks",
        "order",
        "painted",
        "regions",
        "styles_defined",
        "tip",
        "widths",
    )

    def __init__(self, app: Application) -> None:
        self.app = app
        self.marks: dict[Owner, dict[int, MarginMark]] = {}
        self.regions: dict[Owner, list[RegionMark]] = {}
        self.order: dict[Owner, int] = {}  # owner → when it first set something
        self.cells: dict[int, Cell] = {}
        self.hooked = False
        self.tip = ""
        self.painted: dict[int, tuple[str, int]] = {}  # line → (text, style) on the screen
        self.styles_defined = 0  # how many of the app-wide styles this view has
        self.widths: dict[tuple[int, str], int] = {}  # (style, text) → pixel width

    def owners(self) -> list[Owner]:
        """Plugins by name, each plugin's keys in the order they were first set."""
        return sorted(self.order, key=lambda o: (o[0], self.order[o]))

    def empty(self) -> bool:
        return not self.marks and not self.regions


def state(ed: Any) -> Marks | None:
    return getattr(ed, _ATTR, None)


def _ensure(ed: Any, app: Application) -> Marks:
    st = state(ed)
    if st is None:
        st = Marks(app)
        setattr(ed, _ATTR, st)
    track(ed, app)
    return st


def _note_owner(st: Marks, owner: Owner) -> None:
    if owner not in st.order:
        st.order[owner] = len(st.order)


# -- the model ------------------------------------------------------------------------------------
def set_marks(ed: Any, app: Application, owner: Owner, marks: Mapping[int, MarginMark]) -> None:
    st = _ensure(ed, app)
    if marks:
        _note_owner(st, owner)
        st.marks[owner] = dict(marks)
    else:
        st.marks.pop(owner, None)
    paint(ed)


def set_regions(ed: Any, app: Application, owner: Owner, regions: Sequence[RegionMark]) -> None:
    st = _ensure(ed, app)
    if regions:
        _note_owner(st, owner)
        st.regions[owner] = list(regions)
    else:
        st.regions.pop(owner, None)
    paint(ed)


def clear(
    ed: Any, plugin: str, key: str | None = None, *, marks: bool = True, regions: bool = True
) -> None:
    """Remove ``plugin``'s markers / regions of ``key`` (None: all of its keys)."""
    st = state(ed)
    if st is None or not ed:
        return

    def mine(o: Owner) -> bool:
        return o[0] == plugin and (key is None or o[1] == key)

    changed = False
    if marks:
        for o in [o for o in st.marks if mine(o)]:
            del st.marks[o]
            changed = True
    if regions:
        for o in [o for o in st.regions if mine(o)]:
            del st.regions[o]
            changed = True
    if changed:
        paint(ed)


# -- painting -------------------------------------------------------------------------------------
def _accent(app: Application) -> str:
    return app.theme.color("palette_match", DEFAULT_ACCENT)


def paint(ed: Any, *, full: bool = False) -> None:
    """Show the view's markers, bars and rules (again). Only the lines whose text or style
    changed are written (Scintilla moves the margin text with its lines on an edit); ``full``
    (theme / font / zoom: the styles changed) redefines the styles and writes every line."""
    st = state(ed)
    if st is None or not ed:
        return
    if full:
        st.painted.clear()
        st.widths.clear()
        st.styles_defined = 0
    order = st.owners()
    accent = _accent(st.app)
    if st.regions or decor.has_annotations(ed):
        decor.set_rules(ed, separator_rows(st.regions, order=order), accent)
    cells = margin_cells(st.marks, st.regions, order=order, last_line=ed.GetLineCount() - 1)
    st.cells = cells
    if not cells:
        ed.MarginTextClearAll()
        st.painted.clear()
        if ed.GetMarginWidth(MARGIN_PLUGIN):
            ed.SetMarginWidth(MARGIN_PLUGIN, 0)
        _set_tip(ed, st, "")
        return
    theme = st.app.theme
    fg = theme.color("gutter_foreground", theme.color("foreground"))
    bg = theme.color("gutter_background", theme.color("background"))
    last = ed.GetLineCount() - 1
    wanted: dict[int, tuple[str, int]] = {}
    for line, cell in cells.items():
        if line > last:
            continue
        back = bg if cell.band is None else (cell.band or accent)
        fore = (cell.marks[0].color or fg) if cell.marks else fg
        wanted[line] = (cell.text or " ", _style_for(fore, back))
    if st.styles_defined != len(_styles):
        _define_styles(ed)
        st.styles_defined = len(_styles)
        ed.MarginTextClearAll()
        st.painted.clear()
        st.widths.clear()
    if any(line not in wanted for line in st.painted):
        ed.MarginTextClearAll()  # a line lost its text: start over
        st.painted.clear()
    widest = 0
    for line, (text, style) in wanted.items():
        if st.painted.get(line) != (text, style):
            ed.MarginSetText(line, text)
            ed.MarginSetStyle(line, style)
        if text.strip():
            key = (style, text)
            w = st.widths.get(key)
            if w is None:
                w = st.widths[key] = ed.TextWidth(style, text)
            widest = max(widest, w)
    st.painted = wanted
    width = widest + PAD if widest else BAND_WIDTH
    if ed.GetMarginWidth(MARGIN_PLUGIN) != width:
        ed.SetMarginWidth(MARGIN_PLUGIN, width)
    ed.SetMarginSensitive(MARGIN_PLUGIN, True)
    ed.SetMarginCursor(MARGIN_PLUGIN, stc.STC_CURSORARROW)


def _define_styles(ed: Any) -> None:
    """Every style of the app-wide table, in this view (styles are per view)."""
    face = ed.StyleGetFaceName(stc.STC_STYLE_LINENUMBER)
    size = ed.StyleGetSize(stc.STC_STYLE_LINENUMBER)
    for (fore, back), st in _styles.items():
        ed.StyleSetFaceName(st, face)
        ed.StyleSetSize(st, size)
        ed.StyleSetForeground(st, colour(fore))
        ed.StyleSetBackground(st, colour(back))
        ed.StyleSetBold(st, False)
        ed.StyleSetItalic(st, False)


def reconfigured(ed: Any) -> None:
    """After a theme / font change: the styles are gone, paint again."""
    if state(ed) is not None:
        paint(ed, full=True)
    elif decor.has_annotations(ed):
        decor.reapply(ed)


def view_moved(old: Any, new: Any) -> None:
    """``old``'s tab moved to another window as ``new``, a view of the same document
    (``ui/editor/move.py``): the plugins' markers and regions follow; the new view gets its
    own handlers, styles and margin width (all per view) and paints everything again."""
    st = state(old)
    if st is None:
        return
    setattr(old, _ATTR, None)  # its handlers find nothing from now on
    st.hooked = False
    setattr(new, _ATTR, st)
    track(new, st.app)
    paint(new, full=True)


# -- edits and the mouse --------------------------------------------------------------------------
def track(ed: Any, app: Application) -> None:
    """Bind the view's handlers (once): edits move the plugins' lines, the mouse uses the
    column. Also for views with plugin notes only (``View.annotate``)."""
    st = state(ed)
    if st is None:
        st = Marks(app)
        setattr(ed, _ATTR, st)
    if st.hooked:
        return
    st.hooked = True
    ed.Bind(stc.EVT_STC_MODIFIED, lambda evt: _on_modified(ed, evt))
    ed.Bind(stc.EVT_STC_MARGINCLICK, lambda evt: _on_click(ed, evt))
    ed.Bind(stc.EVT_STC_ZOOM, lambda evt: _on_zoom(ed, evt))
    ed.Bind(wx.EVT_MOTION, lambda evt: _on_motion(ed, evt))
    ed.Bind(wx.EVT_LEAVE_WINDOW, lambda evt: _on_leave(ed, evt))


def edit_of(ed: Any, evt: Any) -> LineEdit | None:
    """The :class:`LineEdit` of a modification that added or removed lines."""
    added = evt.GetLinesAdded()
    if not added:
        return None
    mt = evt.GetModificationType()
    pos = evt.GetPosition()
    line = ed.LineFromPosition(pos)  # the text before pos is unchanged
    col = pos - ed.PositionFromLine(line)
    if mt & stc.STC_MOD_INSERTTEXT:
        return LineEdit("insert", line, col, added)
    if mt & stc.STC_MOD_DELETETEXT:
        return LineEdit("delete", line, col, -added)
    return None


def _on_modified(ed: Any, evt: Any) -> None:
    evt.Skip()
    edit = edit_of(ed, evt)
    if edit is None:
        return
    st = state(ed)
    decor.shift(ed, edit)
    if st is None or st.empty():
        return
    st.marks = {o: shift_lines(m, edit) for o, m in st.marks.items()}
    st.regions = {o: shift_regions(r, edit) for o, r in st.regions.items()}
    st.cells = shift_lines(st.cells, edit)
    st.painted = shift_lines(st.painted, edit)
    # a tab moved meanwhile (ui/editor/move.py): paint its new view, never the retired one
    st.app.dispatcher.post_latest(("plugin-margins", id(st)), lambda: paint(live_view(ed) or ed))


def _on_zoom(ed: Any, evt: Any) -> None:
    evt.Skip()
    st = state(ed)
    if st is not None and st.cells:
        st.app.dispatcher.post_latest(
            ("plugin-margins", id(st)), lambda: paint(live_view(ed) or ed, full=True)
        )


def _column(ed: Any) -> tuple[int, int]:
    """The column's x range in the view (left, right)."""
    left = sum(ed.GetMarginWidth(m) for m in range(MARGIN_PLUGIN))
    return left, left + ed.GetMarginWidth(MARGIN_PLUGIN)


def _parts(ed: Any, line: int, cell: Cell) -> list[tuple[int, int, MarginMark]]:
    """The markers of ``cell`` with their x ranges (right-aligned text)."""
    _left, right = _column(ed)
    style = ed.MarginGetStyle(line)
    space = ed.TextWidth(style, " ")
    x = right - PAD // 2
    out: list[tuple[int, int, MarginMark]] = []
    for mark in reversed(cell.marks):
        w = ed.TextWidth(style, mark.text)
        out.append((x - w, x, mark))
        x -= w + space
    out.reverse()
    return out


def _hit(ed: Any, x: int, y: int) -> tuple[int, Cell] | None:
    st = state(ed)
    if st is None or not st.cells:
        return None
    left, right = _column(ed)
    if not left <= x < right:
        return None
    line = ed.LineFromPosition(ed.PositionFromPoint(wx.Point(right, y)))
    cell = st.cells.get(line)
    return (line, cell) if cell is not None else None


def _nearest(parts: list[tuple[int, int, MarginMark]], x: int) -> MarginMark | None:
    best: tuple[int, MarginMark] | None = None
    for a, b, mark in parts:
        d = 0 if a <= x < b else min(abs(x - a), abs(x - b))
        if mark.command and (best is None or d < best[0]):
            best = (d, mark)
    return best[1] if best is not None else None


def _on_click(ed: Any, evt: Any) -> None:
    if evt.GetMargin() != MARGIN_PLUGIN:
        evt.Skip()
        return
    st = state(ed)
    if st is None:
        return
    line = ed.LineFromPosition(evt.GetPosition())
    cell = st.cells.get(line)
    if cell is None:
        return
    x = ed.ScreenToClient(wx.GetMousePosition()).x
    mark = _nearest(_parts(ed, line, cell), x)
    if mark is not None:

        def run() -> None:
            run_marker(ed, mark, line)

        st.app.dispatcher.post(run)


def run_marker(ed: Any, mark: MarginMark, line: int) -> bool:
    """Run ``mark``'s command for ``line`` in the view's window (the tab first becomes the
    active one); True if it ran."""
    if not ed or not mark.command:
        return False
    page = getattr(ed, "page", None) or ed.GetParent()
    frame = getattr(page, "frame", None)
    if frame is None or not frame:
        return False
    if frame.active_view() is not ed:
        frame.focus_view(ed)
    args = {**(mark.args or {}), "line": line}
    return bool(frame.run_command(mark.command, args, "gutter"))


def tooltip_at(ed: Any, x: int, y: int) -> str:
    """The tooltip of the column at ``(x, y)`` (client coordinates; "" = none)."""
    hit = _hit(ed, x, y)
    if hit is None:
        return ""
    line, cell = hit
    for a, b, mark in _parts(ed, line, cell):
        if a <= x < b and mark.tooltip:
            return mark.tooltip
    return cell.tooltip


def _set_tip(ed: Any, st: Marks, tip: str) -> None:
    if tip == st.tip:
        return
    st.tip = tip
    if tip:
        ed.SetToolTip(tip)
    else:
        ed.UnsetToolTip()


def _on_motion(ed: Any, evt: Any) -> None:
    evt.Skip()
    st = state(ed)
    if st is None or (not st.cells and not st.tip):
        return
    _set_tip(ed, st, tooltip_at(ed, evt.GetX(), evt.GetY()))


def _on_leave(ed: Any, evt: Any) -> None:
    evt.Skip()
    st = state(ed)
    if st is not None and st.tip:
        _set_tip(ed, st, "")
