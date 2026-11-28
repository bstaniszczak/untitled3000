"""Goto Anything (Ctrl+P): fuzzy file search over the project index, ``:line`` / ``file:line``,
live preview while moving through the results (Esc restores where you were).

``@symbol`` (Ctrl+R) lists the symbols of the current tab (``ui/symbol_source.py``: language
server or the Python outline); ``#symbol`` (Ctrl+Shift+R) asks the language servers for
workspace symbols (``MainFrame.workspace_symbols``, provided by the LSP bridge).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.async_bridge import Cancellable
from untitled3000.core.fuzzy import Match, fuzzy_filter
from untitled3000.core.goto import GotoKind, GotoQuery, parse_goto_query
from untitled3000.core.symbols import SymbolMatcher, flatten
from untitled3000.ui.palette import QuickItem

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame

PREVIEW_DELAY = 0.08  # s — don't load every file while the user arrows quickly


class GotoAnything:
    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self._origin: tuple[EditorView, list[tuple[int, int]], int] | None = None
        self._timer: Cancellable | None = None
        self._generation = 0
        self._session = 0  # one per show(): late symbol results refresh only their own

    # -- entry point ------------------------------------------------------------------------
    def show(self, initial: str = "") -> None:
        self._session += 1
        features = getattr(self.frame.lsp, "_features", None)
        if features is not None:
            features.reset_workspace_symbols()
        frame = self.frame
        view = frame.active_view()
        self._origin = (
            (view, view.selections(), view.GetFirstVisibleLine()) if view is not None else None
        )
        frame.quick_panel().show(
            [],
            self._select,
            placeholder="Goto Anything — file name, :line, file:line, @symbol, #symbol",
            initial=initial,
            filter_fn=self._filter,
            on_highlight=self._highlight,
            on_cancel=self._cancel,
        )

    # -- results ----------------------------------------------------------------------------
    def _filter(self, raw: str) -> list[tuple[QuickItem, Match | None]]:
        q = parse_goto_query(raw)
        if q.kind == GotoKind.LINE:
            if q.line is None:
                return [(QuickItem("Type a line number", "", None), None)]
            return [
                (
                    QuickItem(
                        f"Go to line {q.line}", "current file", ("line", None, q.line, q.col)
                    ),
                    None,
                )
            ]
        if q.kind == GotoKind.SYMBOL:
            return self._symbols(q)
        if q.kind == GotoKind.WORKSPACE_SYMBOL:
            return self._workspace_symbols(q)
        frame = self.frame
        out: list[tuple[QuickItem, Match | None]] = []
        seen: set[Path] = set()
        pidx = frame.project_index
        recent = self._recent_paths()
        if pidx is not None:
            matcher = pidx.matcher_for(recent)
            for it in matcher.match(q.file):
                path = pidx.index.abspath(it.path)
                seen.add(path)
                hint = "recent" if it.mru else ""
                out.append(
                    (
                        QuickItem(it.path, hint, ("file", path, q.line, q.col)),
                        Match(it.score, it.positions),
                    )
                )
        # open files outside the project (or no project at all)
        extra = [p for p in recent if p not in seen]
        if extra:
            if q.file:
                matched = fuzzy_filter(q.file, extra, key=str, path=True, limit=20)
                out.extend(
                    (QuickItem(str(p), "open", ("file", p, q.line, q.col)), m) for p, m in matched
                )
            else:
                out.extend(
                    (QuickItem(str(p), "open", ("file", p, q.line, q.col)), None)
                    for p in extra[:20]
                )
        if not out and pidx is not None and pidx.building:
            out.append((QuickItem("Indexing…", "", None), None))
        return out

    def _symbols(self, q: GotoQuery) -> list[tuple[QuickItem, Match | None]]:
        view = self._origin[0] if self._origin else None
        if q.file:
            return [(QuickItem("file@symbol: open the file, then type @", "", None), None)]
        if view is None:
            return [(QuickItem("No active tab", "", None), None)]
        source = self.frame.symbols
        if not source.supports(view):
            return [(QuickItem("No symbols for this syntax", "", None), None)]
        symbols = source.cached(view)
        if symbols is None:
            session = self._session
            source.request(view, lambda v, s: self._symbols_arrived(session))
            symbols = source.latest(view)
            if not symbols:
                return [(QuickItem("Collecting symbols…", "", None), None)]
        matcher = SymbolMatcher(flatten(symbols), limit=200)
        out: list[tuple[QuickItem, Match | None]] = []
        for m in matcher.match(q.symbol or ""):
            flat = m.item
            text = flat.qualified
            if m.positions:
                shift = len(text) - len(flat.name)
                positions = [shift + i for i in m.positions]
            else:
                positions = list(m.qualified_positions)
            out.append(
                (
                    QuickItem(text, flat.symbol.kind_label, ("symbol", view, flat.symbol)),
                    Match(m.score, tuple(positions)),
                )
            )
        return out or [(QuickItem("No matching symbol", "", None), None)]

    def _symbols_arrived(self, session: int) -> None:
        if session == self._session:
            self.frame.quick_panel().refresh()

    def _workspace_symbols(self, q: GotoQuery) -> list[tuple[QuickItem, Match | None]]:
        provider = getattr(self.frame, "workspace_symbols", None)
        if provider is None:
            return [(QuickItem("Workspace symbols need a language server", "", None), None)]
        return provider(q.symbol or "", self.frame.quick_panel().refresh)

    def _recent_paths(self) -> list[Path]:
        frame = self.frame
        paths: list[Path] = []
        active = frame.active_view()
        for v in ([active] if active else []) + frame.views():
            if v is not None and v.buffer.path is not None and v.buffer.path not in paths:
                paths.append(v.buffer.path)
        for p in frame.lazy.paths():  # restored tabs not shown yet are open files too
            if p not in paths:
                paths.append(p)
        for p in reversed(frame.closed_paths):
            if p not in paths:
                paths.append(p)
        return paths

    # -- preview ----------------------------------------------------------------------------
    def _highlight(self, item: QuickItem | None) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._generation += 1
        gen = self._generation
        self._timer = self.frame.app.dispatcher.call_later(
            PREVIEW_DELAY, lambda: self._preview(item, gen)
        )

    def _preview(self, item: QuickItem | None, gen: int) -> None:
        if gen != self._generation or item is None or item.payload is None:
            return
        if item.payload[0] == "symbol":
            _goto_symbol(item.payload[1], item.payload[2], focus=False)
            return
        if item.payload[0] == "pos":  # (kind, path, start Pos, end Pos): workspace symbols
            _, path, a, b = item.payload
            self.frame.open_preview(path, then=lambda v: _select_span(v, a, b, focus=False))
            return
        kind, path, line, col = item.payload
        frame = self.frame
        if kind == "line":
            view = self._origin[0] if self._origin else None
            if view:
                _goto(view, line, col, focus=False)
            return

        def arrived(v: EditorView) -> None:
            if gen == self._generation and line is not None:
                _goto(v, line, col, focus=False)

        frame.open_preview(path, then=arrived)

    def _cancel(self) -> None:
        self._generation += 1
        frame = self.frame
        frame.close_preview()
        if self._origin is not None:
            view, sels, top = self._origin
            if view:
                frame.focus_view(view)
                view.set_selections(sels)
                view.SetFirstVisibleLine(top)

    # -- accept -----------------------------------------------------------------------------
    def _select(self, item: QuickItem) -> None:
        self._generation += 1
        if item.payload is None:
            self._cancel()
            return
        if item.payload[0] == "symbol":
            _goto_symbol(item.payload[1], item.payload[2], focus=True)
            return
        if item.payload[0] == "pos":
            _, path, a, b = item.payload
            self.frame.commit_preview(path, then=lambda v: _select_span(v, a, b, focus=True))
            return
        kind, path, line, col = item.payload
        frame = self.frame
        if kind == "line":
            view = self._origin[0] if self._origin else frame.active_view()
            if view:
                _goto(view, line, col, focus=True)
            return

        def arrive(v: EditorView) -> None:
            if line is not None:
                _goto(v, line, col, focus=True)
            else:
                v.SetFocus()

        frame.commit_preview(path, then=arrive)


def _select_span(view: Any, a: Any, b: Any, *, focus: bool) -> None:
    start, end = view.offset_of(a), view.offset_of(b)
    view.EnsureVisibleEnforcePolicy(view.LineFromPosition(start))
    view.set_selections([(start, end)])
    view.VerticalCentreCaret()
    if focus:
        view.SetFocus()


def _goto_symbol(view: Any, symbol: Any, *, focus: bool) -> None:
    if not view:
        return
    start = view.offset_of(symbol.selection_range.start)
    end = view.offset_of(symbol.selection_range.end)
    view.EnsureVisibleEnforcePolicy(view.LineFromPosition(start))
    view.set_selections([(start, end)])
    view.VerticalCentreCaret()
    if focus:
        view.SetFocus()


def _goto(view: Any, line: int, col: int | None, *, focus: bool) -> bool:
    target = max(0, min(view.GetLineCount() - 1, line - 1))
    view.EnsureVisibleEnforcePolicy(target)
    pos = view.PositionFromLine(target)
    if col:
        pos = min(view.FindColumn(target, col - 1), view.GetLineEndPosition(target))
    view.set_selections([(pos, pos)])
    view.VerticalCentreCaret()
    if focus:
        view.SetFocus()
    return True
