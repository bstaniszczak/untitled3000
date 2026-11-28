"""Debugger decorations on an EditorView: the breakpoint margin (left of the line numbers,
like VS Code) with breakpoint icons, the current execution line (arrow + line background)
and the selected stack frame's line.

Marker numbers (registry: ``ui/editor/styling.py``): 0-4 breakpoints, 5-6 execution line,
7-8 selected frame, 9 / 22 the smaller arrows drawn over a breakpoint icon. Markers live in
the shared document; their *look* is per view, so :func:`define` runs for every editor view
(and again after zoom / font changes: the icon size follows the line height).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.debug import icons
from untitled3000.ui.editor.styling import MARGIN_DEBUG, colour

if TYPE_CHECKING:
    from untitled3000.core.breakpoints import Breakpoint

ENABLED, DISABLED, CONDITIONAL, LOGPOINT, UNVERIFIED = 0, 1, 2, 3, 4
EXEC_ARROW, EXEC_LINE, FRAME_ARROW, FRAME_LINE = 5, 6, 7, 8
EXEC_ARROW_SMALL, FRAME_ARROW_SMALL = 9, 22  # over a breakpoint icon (it stays visible)
BREAKPOINT_MARKERS = (ENABLED, DISABLED, CONDITIONAL, LOGPOINT, UNVERIFIED)
ALL_MARKERS = (
    *BREAKPOINT_MARKERS,
    EXEC_ARROW,
    EXEC_LINE,
    FRAME_ARROW,
    FRAME_LINE,
    EXEC_ARROW_SMALL,
    FRAME_ARROW_SMALL,
)
# Every marker is in the margin's mask, the line backgrounds too: Scintilla 5 draws a
# *translucent* background marker in the text only when some margin's mask contains it (it
# draws nothing for it in the margin itself).
MARGIN_MASK = sum(1 << m for m in ALL_MARKERS)
LINE_ALPHA = 60  # translucent line backgrounds: drawn over the caret line highlight

_DEFAULTS = {
    "debug_breakpoint": "#e51400",
    "debug_breakpoint_disabled": "#848484",
    "debug_breakpoint_unverified": "#848484",
    "debug_current_line": "#ffcc00",
    "debug_frame_line": "#4caf50",
}
_ICONS = {
    ENABLED: ("b_dot", "debug_breakpoint"),
    DISABLED: ("b_dot", "debug_breakpoint_disabled"),
    CONDITIONAL: ("b_dot_conditional", "debug_breakpoint"),
    LOGPOINT: ("diamond", "debug_breakpoint"),
    UNVERIFIED: ("ring", "debug_breakpoint_unverified"),
    EXEC_ARROW: ("arrow", "debug_current_line"),
    FRAME_ARROW: ("arrow", "debug_frame_line"),
    EXEC_ARROW_SMALL: ("small_arrow", "debug_current_line"),
    FRAME_ARROW_SMALL: ("small_arrow", "debug_frame_line"),
}


def _c(theme: Theme, key: str) -> str:
    return theme.color(key, _DEFAULTS[key])


def icon_size(ed: stc.StyledTextCtrl) -> int:
    return max(9, min(40, ed.TextHeight(0) - 2))


def margin_width(ed: stc.StyledTextCtrl) -> int:
    return icon_size(ed) + 4


def define(ed: stc.StyledTextCtrl, theme: Theme) -> None:
    """Margin setup + marker images for ``ed`` (theme / zoom changes: call again)."""
    ed.SetMarginType(MARGIN_DEBUG, stc.STC_MARGIN_SYMBOL)
    ed.SetMarginMask(MARGIN_DEBUG, MARGIN_MASK)
    ed.SetMarginSensitive(MARGIN_DEBUG, True)
    ed.SetMarginBackground(
        MARGIN_DEBUG, colour(theme.color("gutter_background", theme.color("background")))
    )
    ed.SetMarginCursor(MARGIN_DEBUG, stc.STC_CURSORARROW)
    size = icon_size(ed)
    for marker, (shape, key) in _ICONS.items():
        ed.RGBAImageSetWidth(size)
        ed.RGBAImageSetHeight(size)
        ed.MarkerDefineRGBAImage(marker, icons.render(shape, size, icons.hex_rgb(_c(theme, key))))
    for marker, key in ((EXEC_LINE, "debug_current_line"), (FRAME_LINE, "debug_frame_line")):
        c = colour(_c(theme, key))
        ed.MarkerDefine(marker, stc.STC_MARK_BACKGROUND, c, c)
        ed.MarkerSetAlpha(marker, LINE_ALPHA)


def show_margin(ed: stc.StyledTextCtrl, visible: bool) -> None:
    width = margin_width(ed) if visible else 0
    if ed.GetMarginWidth(MARGIN_DEBUG) != width:
        ed.SetMarginWidth(MARGIN_DEBUG, width)


def marker_for(bp: Breakpoint, session_alive: bool) -> int:
    """The icon of a breakpoint: hollow while a session has not verified it."""
    if not bp.enabled:
        return DISABLED
    if session_alive and not bp.verified:
        return UNVERIFIED
    if bp.log_message:
        return LOGPOINT
    if bp.condition or bp.hit_condition:
        return CONDITIONAL
    return ENABLED


def paint(
    ed: stc.StyledTextCtrl,
    breakpoints: Iterable[Breakpoint],
    *,
    session_alive: bool = False,
    exec_line: int | None = None,
    frame_line: int | None = None,
) -> None:
    """Replace every debugger marker of ``ed``'s document."""
    for m in ALL_MARKERS:
        ed.MarkerDeleteAll(m)
    last = ed.GetLineCount() - 1
    bp_lines: set[int] = set()
    for bp in breakpoints:
        line = bp.display_line
        if 0 <= line <= last:
            ed.MarkerAdd(line, marker_for(bp, session_alive))
            bp_lines.add(line)
    if exec_line is not None and 0 <= exec_line <= last:
        ed.MarkerAdd(exec_line, EXEC_ARROW_SMALL if exec_line in bp_lines else EXEC_ARROW)
        ed.MarkerAdd(exec_line, EXEC_LINE)
    if frame_line is not None and 0 <= frame_line <= last and frame_line != exec_line:
        ed.MarkerAdd(frame_line, FRAME_ARROW_SMALL if frame_line in bp_lines else FRAME_ARROW)
        ed.MarkerAdd(frame_line, FRAME_LINE)


def clear(ed: stc.StyledTextCtrl) -> None:
    for m in ALL_MARKERS:
        ed.MarkerDeleteAll(m)
    show_margin(ed, False)


def markers_on(ed: stc.StyledTextCtrl, line: int) -> set[int]:
    """Debugger markers on ``line`` (tests)."""
    bits = ed.MarkerGet(line)
    return {m for m in ALL_MARKERS if bits & (1 << m)}
