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
* **rule rows** of region markers (API 1.3.0, ``ui/plugins/margins.py``) are annotation
  rows too, after the notes of their line: a tinted row with the region's label, extended
  styles ``offset + 8`` … ``+ 15`` — one per colour, from an app-wide table of 8 colours
  (style numbers live in the shared document, so a colour has the same number in every
  view). Notes and rules follow edits (:func:`shift`, with the rules of Scintilla's own
  per-line data: ``core/plugin_marks.shift_lines``).

All marker numbers (0-31) are taken already, so a plugin "marker" is a line mark drawn
with an indicator (a box over the line), or an entry of the plugin gutter column (a text
margin, ``ui/plugins/margins.py``) — not a gutter symbol.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import wx
import wx.stc as stc

from untitled3000.core.plugin_marks import LineEdit, RuleRow, shift_lines
from untitled3000.ui.editor.styling import colour

INDICATOR_POOL = tuple(range(16, 24))
ANNOTATION_STYLE = 7  # relative to the annotation style offset (forge: 1-6)
RULE_STYLE = 8  # rule rows: RULE_STYLE .. RULE_STYLE + RULE_COLOURS - 1
RULE_COLOURS = 8
_N_EXTENDED = 16  # the same allocation ui/forge/decor.py makes
DEFAULT_RULE = "#4fa6ff"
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
            f"all {len(INDICATOR_POOL)} highlight slots (shared by all plugins) are in use; "
            "reuse a key, or clear a key in every tab with clear_decorations(key) to free "
            "its slot"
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


def has_ranges(ed: stc.StyledTextCtrl, number: int) -> bool:
    """Whether indicator ``number`` is set anywhere in ``ed``'s document."""
    length = ed.GetLength()
    if length <= 0:
        return False
    if ed.IndicatorValueAt(number, 0) != 0:
        return True
    # the end of the run at 0: 0 when the indicator has no ranges at all (Scintilla keeps no
    # decoration for it), the length when the whole text is one unset run
    return 0 < ed.IndicatorEnd(number, 0) < length


# -- annotations ----------------------------------------------------------------------------
class _Annotations:
    """A view's plugin annotations: the notes per ``(plugin, key)`` (line → text), the rule
    rows (line → rows below it) and what was written (line → text)."""

    __slots__ = ("rule_default", "rules", "wanted", "written")

    def __init__(self) -> None:
        self.wanted: dict[tuple[str, str], dict[int, str]] = {}
        self.rules: dict[int, list[RuleRow]] = {}
        self.rule_default = DEFAULT_RULE
        self.written: dict[int, str] = {}


def _state(ed: Any) -> _Annotations:
    st = getattr(ed, "_u3k_plugin_annotations", None)
    if st is None:
        st = _Annotations()
        ed._u3k_plugin_annotations = st
    return st


def view_moved(old: Any, new: Any) -> None:
    """``old``'s tab moved to another window as ``new``, a view of the same document: the
    plugins' notes and rules (the annotations are document data) belong to the new view
    now, which defines their styles (styles are per view)."""
    st = getattr(old, "_u3k_plugin_annotations", None)
    if st is None:
        return
    old._u3k_plugin_annotations = None
    new._u3k_plugin_annotations = st
    reapply(new)


def has_annotations(ed: Any) -> bool:
    """The view shows (or wants) plugin notes or rules."""
    st = getattr(ed, "_u3k_plugin_annotations", None)
    return st is not None and bool(st.wanted or st.rules or st.written)


def set_annotation(
    ed: stc.StyledTextCtrl, owner: tuple[str, str], line: int, text: str | None
) -> None:
    wanted = _state(ed).wanted
    lines = wanted.setdefault(owner, {})
    if text:
        lines[line] = text
    else:
        lines.pop(line, None)
    if not lines:
        wanted.pop(owner, None)
    reapply(ed)


def clear_annotations(ed: stc.StyledTextCtrl, plugin: str, key: str | None = None) -> None:
    wanted = _state(ed).wanted
    for owner in [o for o in wanted if o[0] == plugin and (key is None or o[1] == key)]:
        del wanted[owner]
    reapply(ed)


def set_rules(ed: stc.StyledTextCtrl, rows: Mapping[int, Sequence[RuleRow]], default: str) -> None:
    """Replace the rule rows (line → rows below it, ``core/plugin_marks.separator_rows``);
    ``default``: the colour of rows without one."""
    st = _state(ed)
    st.rules = {line: list(r) for line, r in rows.items() if r}
    st.rule_default = default
    reapply(ed)


def shift(ed: Any, edit: LineEdit) -> None:
    """Notes and rules after an edit that added or removed lines — what Scintilla did with
    the annotations themselves, so the model and the screen agree."""
    st = getattr(ed, "_u3k_plugin_annotations", None)
    if st is None:
        return
    st.wanted = {o: shift_lines(lines, edit) for o, lines in st.wanted.items()}
    st.rules = shift_lines(st.rules, edit)
    st.written = shift_lines(st.written, edit)


_rule_colours: list[str] = []  # app-wide: slot i = style RULE_STYLE + i in every view


def _rule_slot(color: str) -> int:
    if color not in _rule_colours:
        if len(_rule_colours) >= RULE_COLOURS:
            return 0  # out of slots: the first colour
        _rule_colours.append(color)
    return _rule_colours.index(color)


def _rgb(c: wx.Colour) -> tuple[int, int, int]:
    return c.Red(), c.Green(), c.Blue()


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> wx.Colour:
    return wx.Colour(*(round(x + (y - x) * t) for x, y in zip(a, b, strict=True)))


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


def _ensure_rule_styles(ed: stc.StyledTextCtrl) -> None:
    base = ed.AnnotationGetStyleOffset() + RULE_STYLE
    bg = _rgb(ed.StyleGetBackground(stc.STC_STYLE_DEFAULT))
    face = ed.StyleGetFaceName(stc.STC_STYLE_DEFAULT)
    size = max(6, ed.StyleGetSize(stc.STC_STYLE_DEFAULT) - 1)
    for i, c in enumerate(_rule_colours):
        tint = _rgb(colour(c))
        st = base + i
        ed.StyleSetBackground(st, _mix(bg, tint, 0.22))  # a subtle band in the colour
        ed.StyleSetForeground(st, _mix(bg, tint, 0.9))
        ed.StyleSetFaceName(st, face)
        ed.StyleSetSize(st, size)
        ed.StyleSetBold(st, True)
        ed.StyleSetItalic(st, False)


def _rows(st: _Annotations) -> dict[int, list[tuple[str, int]]]:
    """line → [(text, relative style)]: the notes (plugin order), then the rules."""
    combined: dict[int, list[tuple[str, int]]] = {}
    for owner in sorted(st.wanted):
        for line, text in st.wanted[owner].items():
            combined.setdefault(line, []).append((text, ANNOTATION_STYLE))
    for line, rows in st.rules.items():
        for row in rows:
            slot = _rule_slot(row.color or st.rule_default)
            text = f"  {row.label}" if row.label else " "
            combined.setdefault(line, []).append((text, RULE_STYLE + slot))
    return combined


def _styles(rows: Sequence[tuple[str, int]]) -> str:
    """One style per byte of the rows' text (a line break between rows takes the style of
    the row after it); style numbers are below 128, so each is one byte."""
    return "".join(
        chr(s) * (len(t.encode("utf-8")) + (1 if i else 0)) for i, (t, s) in enumerate(rows)
    )


def reapply(ed: stc.StyledTextCtrl) -> None:
    """Show the plugins' annotations again (after a change, or after forge cleared all)."""
    if not ed:
        return
    st = _state(ed)
    written = st.written
    combined = _rows(st)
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
    if st.rules:
        _ensure_rule_styles(ed)
    for line, rows in combined.items():
        if not 0 <= line <= last:
            continue
        text = "\n".join(t for t, _ in rows)
        current = ed.AnnotationGetText(line)
        if current and current != written.get(line):
            written.pop(line, None)
            continue  # a review thread is shown there
        if current != text:
            ed.AnnotationSetText(line, text)
        # one style: Scintilla fills the rows' whole width with it; with a style per byte
        # only the text gets its background — so rules alone take the first one's colour
        if len({s for _, s in rows}) == 1 or all(s >= RULE_STYLE for _, s in rows):
            ed.AnnotationSetStyle(line, rows[0][1])
        else:
            ed.AnnotationSetStyles(line, _styles(rows))
        written[line] = text
    if ed.AnnotationGetVisible() == stc.STC_ANNOTATION_HIDDEN:
        ed.AnnotationSetVisible(stc.STC_ANNOTATION_STANDARD)


def annotation_lines(ed: stc.StyledTextCtrl) -> dict[int, str]:
    """Lines with a plugin annotation shown (tests)."""
    return dict(_state(ed).written)
