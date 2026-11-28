"""Diagnostic squiggles and gutter markers on an EditorView (data comes from the LSP layer).

Indicators 10-13 (container range, 8+) underline error / warning / info / hint ranges;
markers 10-13 in the symbols margin show the worst severity per line. Both are document-
level in Scintilla: the *data* (which ranges / lines carry them) lives in the shared
document and is seen by every view of it — split views and the minimap — but the *look* is
per view. A view that never defines indicator 10 draws those ranges with Scintilla's default
indicator style (a flat light underline), so the minimap defines its own look for every
number explicitly (``ui/minimap.define_shared_decorations``: errors / warnings as a thin bar
in the severity colour, the rest hidden).
"""

from __future__ import annotations

from collections.abc import Iterable

import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import MARGIN_SYMBOLS, colour

ERROR, WARNING, INFO, HINT = 1, 2, 3, 4  # LSP DiagnosticSeverity
SEVERITIES = (ERROR, WARNING, INFO, HINT)
INDICATORS = {ERROR: 10, WARNING: 11, INFO: 12, HINT: 13}
MARKERS = {ERROR: 10, WARNING: 11, INFO: 12, HINT: 13}  # 20 = minimap viewport!
MARKER_MASK = sum(1 << m for m in MARKERS.values())
UNNECESSARY_INDICATOR = 14  # LSP tag "unnecessary": faded text

_DEFAULT_COLOURS = {
    ERROR: "#f14c4c",
    WARNING: "#cca700",
    INFO: "#3794ff",
    HINT: "#8b949e",
}
_THEME_KEYS = {
    ERROR: "diagnostic_error",
    WARNING: "diagnostic_warning",
    INFO: "diagnostic_info",
    HINT: "diagnostic_hint",
}

# (start_byte, end_byte, severity, unnecessary)
Mark = tuple[int, int, int, bool]


def severity_colour(theme: Theme, severity: int) -> str:
    return theme.color(_THEME_KEYS.get(severity, "diagnostic_error"), _DEFAULT_COLOURS[ERROR])


def define(ed: stc.StyledTextCtrl, theme: Theme, *, gutter: bool = True) -> None:
    """Indicator + marker styles; call from ``configure`` (theme changes)."""
    for sev, ind in INDICATORS.items():
        ed.IndicatorSetStyle(
            ind, stc.STC_INDIC_SQUIGGLEPIXMAP if sev <= WARNING else stc.STC_INDIC_DOTS
        )
        ed.IndicatorSetForeground(ind, colour(severity_colour(theme, sev)))
        ed.IndicatorSetUnder(ind, True)
    ed.IndicatorSetStyle(UNNECESSARY_INDICATOR, stc.STC_INDIC_TEXTFORE)
    ed.IndicatorSetForeground(
        UNNECESSARY_INDICATOR, colour(theme.color("diagnostic_unnecessary", "#7f838c"))
    )
    bg = colour(theme.color("gutter_background", theme.color("background")))
    for sev, marker in MARKERS.items():
        c = colour(severity_colour(theme, sev))
        ed.MarkerDefine(marker, stc.STC_MARK_CIRCLE if sev <= WARNING else stc.STC_MARK_SMALLRECT)
        ed.MarkerSetForeground(marker, c)
        ed.MarkerSetBackground(marker, c)
    ed.SetMarginBackground(MARGIN_SYMBOLS, bg)
    ed.SetMarginMask(MARGIN_SYMBOLS, ed.GetMarginMask(MARGIN_SYMBOLS) | MARKER_MASK)
    if gutter:
        ed.SetMarginWidth(MARGIN_SYMBOLS, max(ed.GetMarginWidth(MARGIN_SYMBOLS), 12))


def clear(ed: stc.StyledTextCtrl) -> None:
    length = ed.GetLength()
    for ind in (*INDICATORS.values(), UNNECESSARY_INDICATOR):
        ed.SetIndicatorCurrent(ind)
        ed.IndicatorClearRange(0, length)
    for marker in MARKERS.values():
        ed.MarkerDeleteAll(marker)


def show(ed: stc.StyledTextCtrl, marks: Iterable[Mark]) -> None:
    """Replace all diagnostic decorations with ``marks`` (absolute UTF-8 byte offsets).

    Empty ranges are widened to one character (or the previous one at a line end) so they
    stay visible. The gutter gets one marker per line: the worst severity on it.
    """
    clear(ed)
    length = ed.GetLength()
    worst: dict[int, int] = {}
    for start, end, sev, unnecessary in marks:
        sev = sev if sev in INDICATORS else ERROR
        start = max(0, min(start, length))
        end = max(start, min(end, length))
        if end == start:
            if start < length and ed.GetCharAt(start) not in (10, 13):
                end = ed.PositionAfter(start)
            elif start > 0:
                start = ed.PositionBefore(start)
        line = ed.LineFromPosition(start)
        if sev < worst.get(line, HINT + 1):
            worst[line] = sev
        if end <= start:
            continue
        ed.SetIndicatorCurrent(INDICATORS[sev])
        ed.IndicatorFillRange(start, end - start)
        if unnecessary:
            ed.SetIndicatorCurrent(UNNECESSARY_INDICATOR)
            ed.IndicatorFillRange(start, end - start)
    for line, sev in worst.items():
        if sev != HINT:  # hints are too noisy for the gutter
            ed.MarkerAdd(line, MARKERS[sev])
