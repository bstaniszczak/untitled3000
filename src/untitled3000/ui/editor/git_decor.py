"""Git decorations on an EditorView: change bars in a narrow gutter next to the text, the
current line's blame as an end-of-line annotation (Scintilla 5 EOL annotations) and the line
backgrounds of merge conflict blocks (ours / base / theirs / marker lines).

Data comes from the git service (``core`` line changes of the *buffer* vs the index, blame
of the buffer text); this module only paints.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import MARGIN_GIT, MARGIN_SYMBOLS, colour

if TYPE_CHECKING:
    from untitled3000.core.conflicts import Conflict

ADDED, MODIFIED, DELETED = "added", "modified", "deleted"
MARKERS = {ADDED: 14, MODIFIED: 15, DELETED: 16}  # registry: ui/editor/styling.py
MARKER_MASK = sum(1 << m for m in MARKERS.values())
BLAME_STYLE = 200  # a style number no lexer uses (for the EOL annotation text)

_DEFAULTS = {ADDED: "#2ea043", MODIFIED: "#1f6feb", DELETED: "#f85149"}
_THEME_KEYS = {ADDED: "git_added", MODIFIED: "git_modified", DELETED: "git_deleted"}

# Merge conflict blocks: line background markers (registry: ui/editor/styling.py)
OURS, BASE, THEIRS, MARKER_LINE = "ours", "base", "theirs", "marker"
CONFLICT_MARKERS = {OURS: 17, BASE: 18, THEIRS: 19, MARKER_LINE: 21}
CONFLICT_MASK = sum(1 << m for m in CONFLICT_MARKERS.values())
_CONFLICT_DEFAULTS = {OURS: "#1f3d2b", BASE: "#33313b", THEIRS: "#1b3150", MARKER_LINE: "#3c3f45"}

# (kind, first line (0-based), line count) — a deletion has count 0 and marks the line after
Change = tuple[str, int, int]


def conflict_colour(theme: Theme, part: str) -> str:
    """Line background of a merge-conflict block part (``ours`` / ``base`` / ``theirs`` /
    ``marker``) — the editor and the minimap use the same colours."""
    return theme.color(f"git_conflict_{part}", _CONFLICT_DEFAULTS[part])


def define(ed: stc.StyledTextCtrl, theme: Theme) -> None:
    bg = colour(theme.color("gutter_background", theme.color("background")))
    ed.SetMarginType(MARGIN_GIT, stc.STC_MARGIN_SYMBOL)
    ed.SetMarginMask(MARGIN_GIT, MARKER_MASK)
    ed.SetMarginBackground(MARGIN_GIT, bg)
    for kind, marker in MARKERS.items():
        c = colour(theme.color(_THEME_KEYS[kind], _DEFAULTS[kind]))
        ed.MarkerDefine(marker, stc.STC_MARK_LEFTRECT if kind != DELETED else stc.STC_MARK_ARROW)
        ed.MarkerSetForeground(marker, c)
        ed.MarkerSetBackground(marker, c)
    ed.StyleSetForeground(BLAME_STYLE, colour(theme.color("git_blame", "#7f838c")))
    ed.StyleSetBackground(BLAME_STYLE, colour(theme.color("background")))
    ed.StyleSetItalic(BLAME_STYLE, True)
    ed.EOLAnnotationSetVisible(stc.STC_EOLANNOTATION_STANDARD)
    for part, marker in CONFLICT_MARKERS.items():
        c = colour(conflict_colour(theme, part))
        ed.MarkerDefine(marker, stc.STC_MARK_BACKGROUND)
        ed.MarkerSetBackground(marker, c)
        ed.MarkerSetForeground(marker, c)
    # Scintilla's symbol margin shows every non-fold marker by default: keep the change bars
    # in their own margin, and background markers only paint lines outside visible margins.
    ed.SetMarginMask(
        MARGIN_SYMBOLS, ed.GetMarginMask(MARGIN_SYMBOLS) & ~(MARKER_MASK | CONFLICT_MASK)
    )


def show_gutter(ed: stc.StyledTextCtrl, changes: Iterable[Change], *, visible: bool = True) -> None:
    for marker in MARKERS.values():
        ed.MarkerDeleteAll(marker)
    ed.SetMarginWidth(MARGIN_GIT, 4 if visible else 0)
    if not visible:
        return
    last = ed.GetLineCount() - 1
    for kind, line, count in changes:
        marker = MARKERS.get(kind)
        if marker is None:
            continue
        if kind == DELETED:
            ed.MarkerAdd(max(0, min(line, last)), marker)
            continue
        for ln in range(max(0, line), min(last, line + max(count, 1) - 1) + 1):
            ed.MarkerAdd(ln, marker)


def clear_gutter(ed: stc.StyledTextCtrl) -> None:
    show_gutter(ed, (), visible=False)


def set_blame_line(ed: stc.StyledTextCtrl, line: int, text: str) -> None:
    """Set (or clear, with ``""``) the annotation of one line — cheap, unlike
    :func:`show_blame`, which clears every line (one notification per line)."""
    if 0 <= line < ed.GetLineCount():
        ed.EOLAnnotationSetText(line, text)
        if text:
            ed.EOLAnnotationSetStyle(line, BLAME_STYLE)


def show_blame(ed: stc.StyledTextCtrl, line: int | None, text: str = "") -> None:
    """One annotation at the end of ``line`` (None / empty text: remove all of them)."""
    ed.EOLAnnotationClearAll()
    if line is None or not text or line >= ed.GetLineCount():
        return
    ed.EOLAnnotationSetText(line, text)
    ed.EOLAnnotationSetStyle(line, BLAME_STYLE)


def show_conflicts(ed: stc.StyledTextCtrl, conflicts: Iterable[Conflict]) -> None:
    """Colour the lines of each conflict block (replaces the previous marks)."""
    for marker in CONFLICT_MARKERS.values():
        ed.MarkerDeleteAll(marker)
    m = CONFLICT_MARKERS
    for c in conflicts:
        for ln in (c.start, c.separator, c.end, c.base_marker):
            if ln is not None:
                ed.MarkerAdd(ln, m[MARKER_LINE])
        for part, rng in ((OURS, c.ours), (BASE, c.base), (THEIRS, c.theirs)):
            if rng is not None:
                for ln in range(rng.start, rng.end):
                    ed.MarkerAdd(ln, m[part])
