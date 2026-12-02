"""Call tips (hover text, signature help, diagnostic messages) in the editor's theme.

Scintilla's call tip is plain text with one highlighted range; ``core.markup`` turns LSP
markdown into that. Highlight offsets are given as ``str`` indices and converted to the
UTF-8 bytes Scintilla expects.
"""

from __future__ import annotations

import logging

import wx
import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.fonts import ui_face

TIP_SIZE = 9

log = logging.getLogger(__name__)


def define(ed: stc.StyledTextCtrl, theme: Theme) -> None:
    bg = colour(theme.color("popup_background", theme.color("background")))
    fg = colour(theme.color("popup_foreground", theme.color("foreground")))
    ed.StyleSetBackground(stc.STC_STYLE_CALLTIP, bg)
    ed.StyleSetForeground(stc.STC_STYLE_CALLTIP, fg)
    ed.StyleSetFaceName(stc.STC_STYLE_CALLTIP, ui_face())
    ed.StyleSetSize(stc.STC_STYLE_CALLTIP, TIP_SIZE)
    ed.CallTipUseStyle(32)  # use STC_STYLE_CALLTIP (font + colours); tab width in pixels
    ed.CallTipSetBackground(bg)
    ed.CallTipSetForeground(fg)
    ed.CallTipSetForegroundHighlight(
        colour(theme.color("popup_highlight", theme.color("foreground")))
    )
    ed.CallTipSetPosition(False)  # below the line (above when there is no room)


def show(
    ed: stc.StyledTextCtrl,
    pos: int,
    text: str,
    highlight: tuple[int, int] | None = None,
) -> None:
    """Show ``text`` at byte position ``pos``; ``highlight`` = (start, end) ``str`` indices."""
    if not text:
        hide(ed)
        return
    log.debug("tip at %s: %r", pos, text[:300])
    if ed.CallTipActive():
        # Scintilla (seen on Windows) keeps drawing the open tip's old text when a new one
        # is shown in its place: the language server's hover hid the debugger's value
        # that replaced it a moment later. Close the open tip first.
        ed.CallTipCancel()
    ed.CallTipShow(pos, text)
    if highlight is not None:
        start, end = highlight
        b0 = len(text[: max(0, start)].encode("utf-8"))
        b1 = len(text[: max(start, end)].encode("utf-8"))
        ed.CallTipSetHighlight(b0, b1)


def hide(ed: stc.StyledTextCtrl) -> None:
    if ed.CallTipActive():
        log.debug("tip hidden")
        ed.CallTipCancel()


def at_mouse(ed: stc.StyledTextCtrl, x: int, y: int) -> int:
    """Byte position under a client point, or -1 when it isn't over text."""
    return ed.PositionFromPointClose(x, y)


__all__ = ["at_mouse", "define", "hide", "show", "wx"]
