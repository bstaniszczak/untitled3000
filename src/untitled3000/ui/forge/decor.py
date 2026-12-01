"""Review threads on an EditorView: a speech-bubble marker in the symbols margin (next to
the diagnostics dots) and the thread itself as a Scintilla **annotation below the line**
(author, time, body, replies, suggestions as a highlighted block). Git blame uses the
*end-of-line* annotations, so both can be shown on the same line.

Numbers (registry: ``ui/editor/styling.py``): marker 23 = a visible thread, marker 24 = an
invisible anchor per mapped thread (Scintilla moves markers with the text, so a thread's
line stays right while the file is edited). Annotation styles are **extended styles**
(``AllocateExtendedStyles`` + ``AnnotationSetStyleOffset``), so they never clash with a
lexer's style numbers; their *look* is per view, the annotation text per document (the
minimap shares the document but keeps annotations hidden).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import lru_cache

import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import MARGIN_SYMBOLS, colour
from untitled3000.ui.forge.model import S_BAR, S_BODY, S_CODE, S_DIM, S_HEAD, S_NOTE
from untitled3000.ui.plugins import decor as plugin_decor

THREAD_MARKER = 23
ANCHOR_MARKER = 24
MARKER_MASK = 1 << THREAD_MARKER
N_STYLES = 16  # extended styles per view (relative 1..6; 7 + 8-15: plugins, ui/plugins/decor.py)
MARGIN_WIDTH = 14
SAMPLES = 4

_DEFAULTS = {
    "review_marker": "#d29922",
    "review_author": "#58a6ff",
}


def _mix(a: str, b: str, t: float) -> str:
    """``a`` blended towards ``b`` by ``t`` (hex colours)."""

    def rgb(c: str) -> tuple[int, int, int]:
        c = c.lstrip("#")
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)

    ra, ga, ba = rgb(a)
    rb, gb, bb = rgb(b)
    r, g, b_ = (round(x + (y - x) * t) for x, y in ((ra, rb), (ga, gb), (ba, bb)))
    return f"#{r:02x}{g:02x}{b_:02x}"


def _bubble(x: float, y: float) -> bool:
    """A speech bubble: rounded box with a tail at the bottom left (unit square)."""
    if -0.86 <= x <= 0.86 and -0.72 <= y <= 0.34:
        cx = min(max(x, -0.62), 0.62)
        cy = min(max(y, -0.48), 0.10)
        return (x - cx) ** 2 + (y - cy) ** 2 <= 0.24**2
    return -0.52 <= x <= -0.08 and 0.30 <= y <= 0.86 and x <= -0.08 - (y - 0.30) * 0.78


@lru_cache(maxsize=16)
def _render(size: int, rgb: tuple[int, int, int], shape: Callable[[float, float], bool]) -> bytes:
    r, g, b = rgb
    out = bytearray()
    step = 2.0 / (size * SAMPLES)
    for py in range(size):
        for px in range(size):
            hits = 0
            for sy in range(SAMPLES):
                y = -1.0 + (py * SAMPLES + sy + 0.5) * step
                for sx in range(SAMPLES):
                    if shape(-1.0 + (px * SAMPLES + sx + 0.5) * step, y):
                        hits += 1
            out += bytes((r, g, b, round(255 * hits / (SAMPLES * SAMPLES))))
    return bytes(out)


def _rgb(c: str) -> tuple[int, int, int]:
    w = colour(c)
    return w.Red(), w.Green(), w.Blue()


def icon_size(ed: stc.StyledTextCtrl) -> int:
    """The bubble's size in pixels for the current font size and zoom."""
    return max(9, min(32, ed.TextHeight(0) - 4))


def margin_width(ed: stc.StyledTextCtrl) -> int:
    """The symbols margin width the bubbles need (``MARGIN_WIDTH`` at the normal zoom)."""
    return max(MARGIN_WIDTH, icon_size(ed) + 1)


def define_marker(ed: stc.StyledTextCtrl, theme: Theme) -> None:
    """The bubble image at the current zoom (Scintilla does not scale marker images)."""
    size = icon_size(ed)
    ed.RGBAImageSetWidth(size)
    ed.RGBAImageSetHeight(size)
    mark = theme.color("review_marker", _DEFAULTS["review_marker"])
    ed.MarkerDefineRGBAImage(THREAD_MARKER, _render(size, _rgb(mark), _bubble))


def define(ed: stc.StyledTextCtrl, theme: Theme) -> None:
    """Marker image, margin mask, annotation styles of ``ed`` (again after theme / font
    changes: ``StyleClearAll`` resets the extended styles; a zoom needs only
    :func:`define_marker`)."""
    bg = theme.color("background")
    fg = theme.color("foreground")
    define_marker(ed, theme)
    mark = theme.color("review_marker", _DEFAULTS["review_marker"])
    ed.MarkerDefine(ANCHOR_MARKER, stc.STC_MARK_EMPTY)
    ed.SetMarginMask(MARGIN_SYMBOLS, ed.GetMarginMask(MARGIN_SYMBOLS) | MARKER_MASK)
    ed.ReleaseAllExtendedStyles()
    base = ed.AllocateExtendedStyles(N_STYLES)
    ed.AnnotationSetStyleOffset(base)
    # tinted with the bubble colour (not a grey close to the code background): a thread
    # must read at a glance as "not code"; the stripe on the left repeats the colour
    box = theme.color("review_background", _mix(bg, mark, 0.16))
    code = theme.color("review_suggestion_background", _mix(box, "#2ea043", 0.18))
    face = ed.StyleGetFaceName(stc.STC_STYLE_DEFAULT)
    size_pt = max(6, ed.StyleGetSize(stc.STC_STYLE_DEFAULT) - 1)
    looks = {
        S_HEAD: (theme.color("review_author", _DEFAULTS["review_author"]), box, True, False),
        S_BODY: (fg, box, False, False),
        S_DIM: (theme.color("review_dim", _mix(fg, bg, 0.45)), box, False, True),
        S_CODE: (fg, code, False, False),
        S_NOTE: (theme.color("review_dim", _mix(fg, bg, 0.45)), box, False, True),
        S_BAR: (mark, box, True, False),
    }
    for rel, (f, b, bold, italic) in looks.items():
        st = base + rel
        ed.StyleSetFaceName(st, face)
        ed.StyleSetSize(st, size_pt)
        ed.StyleSetForeground(st, colour(f))
        ed.StyleSetBackground(st, colour(b))
        ed.StyleSetBold(st, bold)
        ed.StyleSetItalic(st, italic)
    ed.AnnotationSetVisible(stc.STC_ANNOTATION_STANDARD)


def show_margin(ed: stc.StyledTextCtrl, keep: int | None) -> int | None:
    """Make the symbols margin wide enough for the bubbles; returns the width to restore
    later (None: it was wide enough). ``keep`` = the width saved by an earlier call: the
    margin is ours then and follows the zoom both ways."""
    width = ed.GetMarginWidth(MARGIN_SYMBOLS)
    want = margin_width(ed)
    if keep is not None:
        want = max(want, keep)  # never narrower than it was before us
    elif width >= want:
        return None
    if width != want:
        ed.SetMarginWidth(MARGIN_SYMBOLS, want)
    return width if keep is None else keep


def restore_margin(ed: stc.StyledTextCtrl, width: int | None) -> None:
    """Back to the width saved by :func:`show_margin`, unless someone else changed it."""
    if width is not None and ed.GetMarginWidth(MARGIN_SYMBOLS) == max(margin_width(ed), width):
        ed.SetMarginWidth(MARGIN_SYMBOLS, width)


def set_anchors(ed: stc.StyledTextCtrl, lines: Iterable[int]) -> list[int]:
    """Replace the anchors with one per ``lines`` entry (0-based); returns the handles."""
    ed.MarkerDeleteAll(ANCHOR_MARKER)
    last = ed.GetLineCount() - 1
    return [ed.MarkerAdd(max(0, min(ln, last)), ANCHOR_MARKER) for ln in lines]


def anchor_line(ed: stc.StyledTextCtrl, handle: int) -> int:
    """The current line of an anchor (-1: its line was deleted)."""
    return ed.MarkerLineFromHandle(handle)


def paint(ed: stc.StyledTextCtrl, rows: Iterable[tuple[int, str, str]]) -> None:
    """Replace every thread marker and annotation: ``rows`` = (0-based line, annotation
    text, styles string)."""
    ed.MarkerDeleteAll(THREAD_MARKER)
    ed.AnnotationClearAll()
    last = ed.GetLineCount() - 1
    for line, text, styles in rows:
        if not 0 <= line <= last:
            continue
        ed.MarkerAdd(line, THREAD_MARKER)
        if text:
            ed.AnnotationSetText(line, text)
            ed.AnnotationSetStyles(line, styles)
    plugin_decor.reapply(ed)  # plugins' annotations on the other lines


def clear(ed: stc.StyledTextCtrl) -> None:
    ed.MarkerDeleteAll(THREAD_MARKER)
    ed.MarkerDeleteAll(ANCHOR_MARKER)
    ed.AnnotationClearAll()
    plugin_decor.reapply(ed)


def thread_lines(ed: stc.StyledTextCtrl) -> list[int]:
    """Lines with a visible thread marker (tests / navigation)."""
    out: list[int] = []
    line = ed.MarkerNext(0, MARKER_MASK)
    while line != -1:
        out.append(line)
        line = ed.MarkerNext(line + 1, MARKER_MASK)
    return out
