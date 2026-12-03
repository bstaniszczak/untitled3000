"""Small helpers of the editor-side LSP features: LSP positions / ranges, the caret line,
the problem glyphs and selecting a location row's target (``ui/lsp/features.py``)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000.core.textpos import Pos

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView

_SEVERITY_GLYPH = {1: "✕", 2: "⚠", 3: "i", 4: "·"}


def _pos(p: Pos) -> dict[str, int]:
    return {"line": p.line, "character": p.col}


def _range(a: Pos, b: Pos) -> dict[str, dict[str, int]]:
    return {"start": _pos(a), "end": _pos(b)}


def line_text(view: EditorView, line: int) -> str:
    return view.GetLine(line).rstrip("\r\n")


def _diagnostic_line(d: Any) -> str:
    text = f"{_SEVERITY_GLYPH.get(int(d.severity), '?')} {d.message}"
    if d.source:
        code = f"({d.code_text})" if d.code_text else ""
        text += f"  [{d.source}{code}]"
    return text


def _select(view: EditorView, a: Pos, b: Pos) -> None:
    start, end = view.offset_of(a), view.offset_of(b)
    view.EnsureVisibleEnforcePolicy(view.LineFromPosition(start))
    view.set_selections([(start, end)])
    view.VerticalCentreCaret()


def _char_offset(view: EditorView, line: int, column: int) -> int:
    """Byte offset of 0-based ``line`` / character ``column`` (clamped to the text and to
    the line's end)."""
    line = max(0, min(line, view.GetLineCount() - 1))
    start, end = view.PositionFromLine(line), view.GetLineEndPosition(line)
    pos = view.PositionRelative(start, column) if column > 0 else start
    return end if pos < 0 or pos > end or (pos == 0 and column > 0) else pos


def _select_payload(view: EditorView, payload: tuple[Any, ...]) -> None:
    """Select a location row's target (see ``LspFeatures._jump``)."""
    if payload[0] == "pos":
        _select(view, payload[2], payload[3])
        return
    pos = _char_offset(view, payload[2], payload[3])
    view.EnsureVisibleEnforcePolicy(view.LineFromPosition(pos))
    view.set_selections([(pos, pos)])
    view.VerticalCentreCaret()
