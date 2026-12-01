"""Find in Files: results pane (a read-only "Find Results" buffer) and the search runner.

Results stream in from ``services.search.find_in_files`` (rg or the Python fallback) on the
async runtime; batches are appended on the GUI thread. Each result line remembers its target
(file, line, column) — Enter / double-click opens it, F4 / Shift+F4 step through results.
"""

from __future__ import annotations

import concurrent.futures
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import wx
import wx.stc as stc

from untitled3000.core.async_bridge import run_async
from untitled3000.core.file_index import resolve_rg
from untitled3000.core.theme import Theme
from untitled3000.services.search import (
    LineMatch,
    SearchError,
    SearchQuery,
    SearchScope,
    SearchSummary,
    find_in_files,
)
from untitled3000.ui.editor import styling

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

MATCH_INDICATOR = 9
_FILE_STYLE = 1
_LINENO_STYLE = 2
_INFO_STYLE = 3


@dataclass(frozen=True)
class Target:
    path: Path
    line: int  # 1-based
    col: int  # 0-based byte column (Scintilla)
    length: int  # bytes


def parse_where(where: str, default_root: Path | None) -> tuple[list[Path], list[str], list[str]]:
    """``"src, *.py, -tests/"`` → (roots, include globs, exclude globs).

    Absolute existing folders are search roots; ``-glob`` excludes; anything else is an
    include glob relative to the roots. No roots → the project root.
    """
    roots: list[Path] = []
    include: list[str] = []
    exclude: list[str] = []
    for raw in where.split(","):
        tok = raw.strip()
        if not tok:
            continue
        if tok.startswith("-"):
            exclude.append(tok[1:].strip())
        elif os.path.isabs(tok) and os.path.isdir(tok):
            roots.append(Path(tok))
        else:
            include.append(tok)
    if not roots and default_root is not None:
        roots.append(default_root)
    return roots, include, exclude


class FindResults(stc.StyledTextCtrl):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        self.frame = frame
        self.targets: dict[int, Target] = {}  # results line (0-based) → target
        self._last_file: str | None = None
        self._future: concurrent.futures.Future[SearchSummary] | None = None
        self._generation = 0  # one per search: late results of an older one are dropped
        self._current = -1
        self.SetMarginWidth(1, 0)
        self.SetMarginWidth(0, 0)
        self.SetWrapMode(stc.STC_WRAP_NONE)
        self.SetCaretLineVisible(True)
        self.UsePopUp(stc.STC_POPUP_TEXT)
        self.Bind(wx.EVT_LEFT_DCLICK, lambda e: self.open_at_line(self.GetCurrentLine()))
        self.Bind(wx.EVT_KEY_DOWN, self._on_key)

    # -- appearance ---------------------------------------------------------------------------
    def apply_theme(self, theme: Theme, face: str, size: int) -> None:
        styling.apply_base_style(self, theme, face, size)
        self.SetLexer(stc.STC_LEX_CONTAINER)
        fg = theme.color("foreground")
        self.StyleSetForeground(_FILE_STYLE, styling.colour(theme.scope("heading").fg or fg))
        self.StyleSetBold(_FILE_STYLE, True)
        self.StyleSetForeground(_LINENO_STYLE, styling.colour(theme.color("gutter_foreground", fg)))
        self.StyleSetForeground(_INFO_STYLE, styling.colour(theme.color("palette_hint", fg)))
        self.StyleSetItalic(_INFO_STYLE, True)
        from untitled3000.ui.find_panel import define_find_indicator

        define_find_indicator(self, theme)

    # -- running --------------------------------------------------------------------------
    def start(self, query: SearchQuery, roots: list[Path], *, title: str) -> None:
        if self._future is not None:
            self._future.cancel()  # rg is killed, nothing more is produced
        # batches (and the summary) of the old search may already wait in the dispatcher's
        # queue: only the current generation's are shown
        self._generation += 1
        gen = self._generation
        self._clear()
        self._append(f"Searching {', '.join(str(r) for r in roots)} for {title}\n", _INFO_STYLE)
        app = self.frame.app
        pidx = self.frame.project_index
        scopes = []
        for r in roots:
            if pidx is not None and Path(pidx.root) == r:
                scopes.append(SearchScope(str(r), pidx.rules))
            else:
                scopes.append(SearchScope.for_root(r))
        rg = resolve_rg(str(app.settings.get("search.rg_path", "") or "") or None)
        dispatcher = app.dispatcher

        def current() -> bool:
            return bool(self) and self._generation == gen

        def on_batch(batch: list[LineMatch]) -> None:  # async loop thread
            dispatcher.post(lambda: self._add_batch(batch) if current() else None)

        def on_done(summary: SearchSummary) -> None:
            if current():
                self._finished(summary)

        def on_error(exc: BaseException) -> None:
            if current():
                self._failed(exc)

        coro = find_in_files(query, scopes, rg_path=rg, on_batch=on_batch)
        self._future = run_async(app.runtime, dispatcher, coro, on_done=on_done, on_error=on_error)

    def _clear(self) -> None:
        self.SetReadOnly(False)
        self.ClearAll()
        self.SetReadOnly(True)
        self.targets.clear()
        self._last_file = None
        self._current = -1

    def _append(
        self, text: str, style: int = 0, marks: list[tuple[int, int]] | None = None
    ) -> None:
        self.SetReadOnly(False)
        start = self.GetLength()
        self.AppendText(text)
        n = len(text.encode("utf-8"))
        self.StartStyling(start)
        self.SetStyling(n, style)
        if marks:
            self.SetIndicatorCurrent(MATCH_INDICATOR)
            for s, length in marks:
                self.IndicatorFillRange(start + s, length)
        self.SetReadOnly(True)

    def _add_batch(self, batch: list[LineMatch]) -> None:
        """Append a batch as one text (a call per line and match was 15-25 ms a batch)."""
        parts: list[str] = []
        styles: list[tuple[int, int]] = []  # (bytes, style) runs from the batch's start
        marks: list[tuple[int, int]] = []  # (byte offset in the batch, bytes)
        targets: list[tuple[int, Target]] = []  # (byte offset of the results line, target)
        at = 0
        for lm in batch:
            path = lm.path
            if path != self._last_file:
                self._last_file = path
                header = f"\n{path}:\n"
                parts.append(header)
                n = len(header.encode("utf-8"))
                styles.append((n, _FILE_STYLE))
                at += n
            prefix = f"  {lm.line:>6}{' ' if lm.is_context else ':'} "
            body = lm.text + "\n"
            pre_b = len(prefix.encode("utf-8"))
            body_b = len(body.encode("utf-8"))
            parts += (prefix, body)
            styles += ((pre_b, _LINENO_STYLE), (body_b, 0))
            shown = body_b - 1
            skip = _byte_offset(lm)
            for sm in lm.submatches:
                s = sm.byte_start - skip
                e = min(sm.byte_end - skip, shown)
                if 0 <= s < e:  # a long line shows a window of itself
                    marks.append((at + pre_b + s, e - s))
            if lm.submatches:
                first = lm.submatches[0]
                targets.append(
                    (
                        at,
                        Target(
                            Path(path), lm.line, first.byte_start, first.byte_end - first.byte_start
                        ),
                    )
                )
            at += pre_b + body_b
        if not parts:
            return
        self.SetReadOnly(False)
        start = self.GetLength()
        self.AppendText("".join(parts))
        self.StartStyling(start)
        for n, style in styles:
            self.SetStyling(n, style)
        self.SetIndicatorCurrent(MATCH_INDICATOR)
        for s, n in marks:
            self.IndicatorFillRange(start + s, n)
        self.SetReadOnly(True)
        for offset, target in targets:
            self.targets[self.LineFromPosition(start + offset)] = target

    def _finished(self, summary: SearchSummary) -> None:
        if not self:
            return
        files = summary.files_matched
        parts = [
            f"\n{summary.submatches} matches in {summary.lines_matched} lines across "
            f"{files} file{'s' if files != 1 else ''} ({summary.elapsed * 1000:.0f} ms, "
            f"{summary.backend})"
        ]
        if summary.truncated:
            parts.append(" — stopped at the result limit")
        if summary.errors:
            parts.append(f" — {len(summary.errors)} error(s): {summary.errors[0]}")
        self._append("".join(parts) + "\n", _INFO_STYLE)
        self.frame.set_status_message(f"Find in Files: {summary.submatches} matches")

    def _failed(self, exc: BaseException) -> None:
        if not self:
            return
        msg = str(exc) if isinstance(exc, SearchError) else f"{type(exc).__name__}: {exc}"
        self._append(f"\nSearch failed: {msg}\n", _INFO_STYLE)
        self.frame.show_error(f"Find in Files: {msg}")

    # -- navigation -------------------------------------------------------------------------
    def open_at_line(self, results_line: int) -> bool:
        t = self.targets.get(results_line)
        if t is None:
            return False
        self._current = results_line
        self.GotoLine(results_line)

        def arrive(view) -> None:
            line = max(0, min(view.GetLineCount() - 1, t.line - 1))
            start = view.PositionFromLine(line) + t.col
            view.EnsureVisibleEnforcePolicy(line)
            view.set_selections([(start, start + t.length)])
            view.VerticalCentreCaret()
            view.SetFocus()

        self.frame.open_file(t.path, then=arrive)
        return True

    def step(self, delta: int) -> None:
        lines = sorted(self.targets)
        if not lines:
            return
        if self._current < 0:
            nxt = lines[0] if delta > 0 else lines[-1]
        elif delta > 0:
            nxt = next((n for n in lines if n > self._current), lines[0])
        else:
            nxt = next((n for n in reversed(lines) if n < self._current), lines[-1])
        self.open_at_line(nxt)

    def _on_key(self, evt: wx.KeyEvent) -> None:
        if evt.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self.open_at_line(self.GetCurrentLine())
        else:
            evt.Skip()


def _byte_offset(lm: LineMatch) -> int:
    """Byte offset of ``lm.text[0]`` inside the full line (long lines are windowed)."""
    if not lm.text_offset:
        return 0
    # submatch byte offsets are relative to the full line; text starts text_offset chars in
    first = lm.submatches[0] if lm.submatches else None
    if first is None:
        return 0
    char_in_text = first.start - lm.text_offset
    return first.byte_start - len(lm.text[: max(0, char_in_text)].encode("utf-8"))
