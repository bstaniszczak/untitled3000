"""Workspace symbols for Goto Anything ``#``: the language server's ``workspace/symbol``,
asked after a short pause and shown through the quick panel's refresh hook."""

from __future__ import annotations

import concurrent.futures
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from untitled3000.core.async_bridge import Cancellable
from untitled3000.core.fuzzy import Match, match_prepared, prepare
from untitled3000.core.symbols import from_workspace_symbols
from untitled3000.core.textpos import Pos, Span
from untitled3000.services.lsp.uris import uri_to_path
from untitled3000.ui.palette import QuickItem

if TYPE_CHECKING:
    from pathlib import Path

    from untitled3000.ui.lsp.bridge import LspBridge
    from untitled3000.ui.lsp.hub import ProjectLsp
    from untitled3000.ui.main_frame import MainFrame

WS_SYMBOL_DELAY = 0.15


class WorkspaceSymbols:
    def __init__(
        self,
        frame: MainFrame,
        bridge: LspBridge,
        when_done: Callable[..., None],
        rel: Callable[[Path], str],
    ) -> None:
        self.frame = frame
        self.bridge = bridge
        self._when_done = when_done
        self._rel = rel
        self._ws_query: str | None = None
        self._ws_rows: list[tuple[QuickItem, Match | None]] = []
        self._ws_timer: Cancellable | None = None
        self._ws_future: concurrent.futures.Future[Any] | None = None

    def workspace_symbol_items(
        self, query: str, refresh: Callable[[], None]
    ) -> list[tuple[QuickItem, Match | None]]:
        proj = self.bridge.active_project()
        if proj is None or not proj.docs:
            return [(QuickItem("Workspace symbols need a language server", "", None), None)]
        if query != self._ws_query:
            self._ws_query = query
            if self._ws_timer is not None:
                self._ws_timer.cancel()
            self._ws_timer = self.frame.app.dispatcher.call_later(
                WS_SYMBOL_DELAY, lambda: self._request_ws(proj, query, refresh)
            )
            if not self._ws_rows:
                return [(QuickItem("Searching symbols…", "", None), None)]
        return self._ws_rows or [(QuickItem("No matching symbol", "", None), None)]

    def _request_ws(self, proj: ProjectLsp, query: str, refresh: Callable[[], None]) -> None:
        self._ws_timer = None
        if self._ws_future is not None:
            self._ws_future.cancel()
        fut = proj.manager.workspace_symbols(query)
        self._ws_future = fut

        def arrived(result: Any) -> None:
            if query != self._ws_query:
                return
            rows: list[tuple[QuickItem, Match | None]] = []
            for r in from_workspace_symbols(result)[:300]:
                path = uri_to_path(r.uri)
                if path is None:
                    continue
                span = r.range or Span(Pos(0, 0), Pos(0, 0))
                m = match_prepared(query, prepare(r.name), query.lower()) if query else None
                hint = f"{r.kind_label} · {self._rel(path)}:{span.start.line + 1}"
                rows.append((QuickItem(r.qualified, hint, ("pos", path, span.start, span.end)), m))
            if query:
                rows.sort(key=lambda it: -(it[1].score if it[1] else -1000))
            self._ws_rows = rows
            refresh()

        self._when_done(fut, arrived, "Workspace symbols", quiet=True)

    def reset_workspace_symbols(self) -> None:
        self._ws_query = None
        self._ws_rows = []
