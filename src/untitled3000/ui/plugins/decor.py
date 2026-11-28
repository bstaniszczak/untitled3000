"""Plugin decorations on an EditorView: highlights, line marks, annotations (api.View).

Scintilla numbers are a shared, scarce resource (registry: ``ui/editor/styling.py``), so
plugins never pick their own:

* **highlights / line marks** use indicators **16-23** (container range), handed out per
  ``(plugin, key)`` from one pool and returned when the plugin stops. Indicator *values*
  live in the document, their *look* per view — each view gets the style when used.
* **annotations** are Scintilla's below-the-line annotations, which review threads of a
  pull request (``ui/forge/decor.py``) use too: a plugin's text is shown only on lines
  without a review thread, and ``forge.decor.paint`` / ``clear`` call :func:`reapply` after
  they clear every annotation. Style: extended style ``offset + 7`` (forge uses 1-6).

All marker numbers (0-31) are taken already, so a plugin "marker" is a line mark drawn
with an indicator (a box over the line), not a gutter symbol.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import wx
import wx.stc as stc

from untitled3000.ui.editor.styling import colour

INDICATOR_POOL = tuple(range(16, 24))
ANNOTATION_STYLE = 7  # relative to the annotation style offset (forge: 1-6)
_N_EXTENDED = 8  # the same allocation ui/forge/decor.py makes
_STYLES = {
    "box": stc.STC_INDIC_ROUNDBOX,
    "underline": stc.STC_INDIC_PLAIN,
    "squiggle": stc.STC_INDIC_SQUIGGLEPIXMAP,
    "fill": stc.STC_INDIC_FULLBOX,
    "text": stc.STC_INDIC_TEXTFORE,
    "line": stc.STC_INDIC_FULLBOX,
}

_free = list(INDICATOR_POOL)


class PoolExhausted(RuntimeError):
    pass


def allocate() -> int:
    if not _free:
        raise PoolExhausted(
            f"all {len(INDICATOR_POOL)} plugin highlight slots are in use; reuse a key "
            "or clear_decorations() first"
        )
    return _free.pop(0)


def release(number: int) -> None:
    if number in INDICATOR_POOL and number not in _free:
        _free.append(number)
        _free.sort()


def define_indicator(ed: stc.StyledTextCtrl, number: int, style: str, color: str) -> None:
    ed.IndicatorSetStyle(number, _STYLES.get(style, stc.STC_INDIC_ROUNDBOX))
    ed.IndicatorSetForeground(number, colour(color))
    ed.IndicatorSetUnder(number, style != "text")
    if style in ("box", "fill", "line"):
        ed.IndicatorSetAlpha(number, 60 if style != "box" else 50)
        ed.IndicatorSetOutlineAlpha(number, 140 if style == "box" else 60)


def fill(ed: stc.StyledTextCtrl, number: int, ranges: Iterable[tuple[int, int]]) -> None:
    """Replace indicator ``number``'s ranges (UTF-8 byte offsets) on ``ed``'s document."""
    ed.SetIndicatorCurrent(number)
    ed.IndicatorClearRange(0, ed.GetLength())
    length = ed.GetLength()
    for start, end in ranges:
        start, end = max(0, min(start, length)), max(0, min(end, length))
        if end > start:
            ed.IndicatorFillRange(start, end - start)


def clear_indicator(ed: stc.StyledTextCtrl, number: int) -> None:
    ed.SetIndicatorCurrent(number)
    ed.IndicatorClearRange(0, ed.GetLength())


# -- annotations ----------------------------------------------------------------------------
# per view: {(plugin, key): {line: text}} and {line: text we wrote}
def _state(ed: Any) -> tuple[dict[tuple[str, str], dict[int, str]], dict[int, str]]:
    st = getattr(ed, "_u3k_plugin_annotations", None)
    if st is None:
        st = ({}, {})
        ed._u3k_plugin_annotations = st
    return st


def set_annotation(
    ed: stc.StyledTextCtrl, owner: tuple[str, str], line: int, text: str | None
) -> None:
    wanted, _ = _state(ed)
    lines = wanted.setdefault(owner, {})
    if text:
        lines[line] = text
    else:
        lines.pop(line, None)
    if not lines:
        wanted.pop(owner, None)
    reapply(ed)


def clear_annotations(ed: stc.StyledTextCtrl, plugin: str, key: str | None = None) -> None:
    wanted, _ = _state(ed)
    for owner in [o for o in wanted if o[0] == plugin and (key is None or o[1] == key)]:
        del wanted[owner]
    reapply(ed)


def _ensure_style(ed: stc.StyledTextCtrl) -> None:
    if ed.AnnotationGetStyleOffset() == 0:
        ed.AnnotationSetStyleOffset(ed.AllocateExtendedStyles(_N_EXTENDED))
    st = ed.AnnotationGetStyleOffset() + ANNOTATION_STYLE
    fg = ed.StyleGetForeground(stc.STC_STYLE_DEFAULT)
    bg = ed.StyleGetBackground(stc.STC_STYLE_DEFAULT)
    # a slightly lifted background so the note reads as "not code"
    lift = 18 if (bg.Red() + bg.Green() + bg.Blue()) < 384 else -14
    ed.StyleSetBackground(
        st,
        wx.Colour(*(max(0, min(255, c + lift)) for c in (bg.Red(), bg.Green(), bg.Blue()))),
    )
    ed.StyleSetForeground(st, fg)
    ed.StyleSetFaceName(st, ed.StyleGetFaceName(stc.STC_STYLE_DEFAULT))
    ed.StyleSetSize(st, max(6, ed.StyleGetSize(stc.STC_STYLE_DEFAULT) - 1))
    ed.StyleSetItalic(st, True)


def reapply(ed: stc.StyledTextCtrl) -> None:
    """Show the plugins' annotations again (after a change, or after forge cleared all)."""
    if not ed:
        return
    wanted, written = _state(ed)
    combined: dict[int, list[str]] = {}
    for owner in sorted(wanted):
        for line, text in wanted[owner].items():
            combined.setdefault(line, []).append(text)
    last = ed.GetLineCount() - 1
    # remove what we wrote and no longer want (only where it is still our text)
    for line, text in list(written.items()):
        if line not in combined and ed.AnnotationGetText(line) == text:
            ed.AnnotationSetText(line, "")
        if line not in combined:
            del written[line]
    if not combined:
        return
    _ensure_style(ed)
    for line, texts in combined.items():
        if not 0 <= line <= last:
            continue
        text = "\n".join(texts)
        current = ed.AnnotationGetText(line)
        if current and current != written.get(line):
            written.pop(line, None)
            continue  # a review thread is shown there
        if current != text:
            ed.AnnotationSetText(line, text)
        ed.AnnotationSetStyle(line, ANNOTATION_STYLE)
        written[line] = text
    if ed.AnnotationGetVisible() == stc.STC_ANNOTATION_HIDDEN:
        ed.AnnotationSetVisible(stc.STC_ANNOTATION_STANDARD)


def annotation_lines(ed: stc.StyledTextCtrl) -> dict[int, str]:
    """Lines with a plugin annotation shown (tests)."""
    return dict(_state(ed)[1])
