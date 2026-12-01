"""Syntax colours of the diff page: the editor's own lexers and theme (no second highlighter).

One hidden ``wx.stc.StyledTextCtrl`` per window (:func:`styler_of`) is configured like an
editor view of the file's syntax — ``ui.editor.styling.apply_base_style`` +
``apply_syntax``, the code path ``EditorView.configure`` uses — and colours each side of the
diff: ``SetText``, ``Colourise`` in slices of at most :data:`SLICE` seconds (each slice
yields to the event loop through the Dispatcher), then ``GetStyledText`` once. The per-byte
styles become per-line UTF-16 runs off the GUI thread
(``core.diffview.style_runs_by_line``). The page's style table lists the styles in use
(``fg``, ``bg`` when it is not the default background, ``bold``, ``italic``,
``underline``); styles that look like plain text get no runs.

Jobs run one after the other (the control holds one text at a time). A syntax without a
lexer (plain text) and a *container* lexer (``STC_LEX_CONTAINER``: styled by its owner in
``EVT_STC_STYLENEEDED``, which only an editor view answers) give no runs — the page shows
the text uncoloured.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import wx
import wx.stc as stc

from untitled3000.core import diffview as rules
from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.ui.diffview.controller import StyleResult

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

SLICE = 0.008  # s of Colourise per event-loop turn
STEP = 32 * 1024  # bytes per Colourise call inside a slice


class _Job:
    def __init__(
        self,
        syntax: str,
        texts: list[str | None],
        done: Callable[[StyleResult | None], None],
    ) -> None:
        self.syntax = syntax
        self.texts = texts
        self.done = done
        self.cancelled = False
        self.index = 0  # the text being coloured
        self.pos = 0
        self.length = 0
        self.styled: list[bytes | None] = []
        self.timer: Cancellable | None = None

    def cancel(self) -> None:
        # The pending slice (``timer``) stays scheduled: when this job is the Styler's
        # current one, that ``_step`` sees ``cancelled`` and releases the control for the
        # next job. Cancelling the timer here would leave the job current for ever.
        self.cancelled = True


class Styler:
    """The window's styling control and its job queue."""

    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self.app = frame.app
        self._ctrl: stc.StyledTextCtrl | None = None
        self._queue: deque[_Job] = deque()
        self._current: _Job | None = None

    def ctrl(self) -> stc.StyledTextCtrl:
        if self._ctrl is None or not self._ctrl:
            c = stc.StyledTextCtrl(self.frame, size=(1, 1))
            c.Hide()
            c.SetUndoCollection(False)
            c.SetIdleStyling(stc.STC_IDLESTYLING_NONE)
            self._ctrl = c
        return self._ctrl

    def style(
        self,
        syntax: str,
        old: str | None,
        new: str | None,
        done: Callable[[StyleResult | None], None],
    ) -> Cancellable:
        job = _Job(syntax, [old, new], done)
        self._queue.append(job)
        if self._current is None:
            self._next()
        return job

    def _next(self) -> None:
        # ``_current`` set: a job's done callback started the next one already
        while self._current is None and self._queue:
            job = self._queue.popleft()
            if job.cancelled:
                continue
            self._current = job
            if not self._configure(job):
                self._current = None
                job.done(None)
                continue
            self._load(job)
            self._step(job)
            return

    def _configure(self, job: _Job) -> bool:
        from untitled3000.ui.editor import styling
        from untitled3000.ui.fonts import mono_face

        if not self.frame:
            return False
        c = self.ctrl()
        settings = self.app.settings
        face = mono_face(str(settings.get("editor.font_face", "Consolas")))
        size = int(settings.get("editor.font_size", 11) or 11)
        theme = self.app.theme
        styling.apply_base_style(c, theme, face, max(4, size))
        styling.apply_syntax(c, theme, job.syntax)
        lexer = c.GetLexer()
        return lexer not in (stc.STC_LEX_NULL, stc.STC_LEX_CONTAINER)

    def _load(self, job: _Job) -> None:
        c = self.ctrl()
        text = job.texts[job.index]
        c.SetText(text or "")
        job.pos = 0
        job.length = c.GetLength()

    def _step(self, job: _Job) -> None:
        job.timer = None
        if job.cancelled or not self.frame:
            self._finish(job, None)
            return
        c = self.ctrl()
        start = time.perf_counter()
        try:
            while True:
                if job.pos >= job.length:
                    text = job.texts[job.index]
                    data = bytes(c.GetStyledText(0, job.length)) if text else b""
                    job.styled.append(data[1::2] if text is not None else None)
                    job.index += 1
                    if job.index >= len(job.texts):
                        self._convert(job)
                        return
                    self._load(job)
                    continue
                end = min(job.pos + STEP, job.length)
                c.Colourise(job.pos, end)
                job.pos = end
                if time.perf_counter() - start >= SLICE:
                    break
        except Exception:
            log.exception("diff view: styling failed")
            self._finish(job, None)
            return
        job.timer = self.app.dispatcher.call_later(0, lambda: self._step(job))

    def _table(self, used: set[int]) -> tuple[list[dict[str, Any]], dict[int, int | None]]:
        """The page's style table for the Scintilla styles ``used``; plain ones map to None."""
        c = self.ctrl()
        dflt = stc.STC_STYLE_DEFAULT
        dfg = c.StyleGetForeground(dflt).GetAsString(wx.C2S_HTML_SYNTAX).lower()
        dbg = c.StyleGetBackground(dflt).GetAsString(wx.C2S_HTML_SYNTAX).lower()
        table: list[dict[str, Any]] = []
        mapping: dict[int, int | None] = {}
        for n in sorted(used):
            fg = c.StyleGetForeground(n).GetAsString(wx.C2S_HTML_SYNTAX).lower()
            bg = c.StyleGetBackground(n).GetAsString(wx.C2S_HTML_SYNTAX).lower()
            bold, italic, underline = (
                c.StyleGetBold(n),
                c.StyleGetItalic(n),
                c.StyleGetUnderline(n),
            )
            if fg == dfg and bg == dbg and not (bold or italic or underline):
                mapping[n] = None
                continue
            entry: dict[str, Any] = {"fg": fg}
            if bg != dbg:
                entry["bg"] = bg
            if bold:
                entry["bold"] = True
            if italic:
                entry["italic"] = True
            if underline:
                entry["underline"] = True
            mapping[n] = len(table)
            table.append(entry)
        return table, mapping

    def _convert(self, job: _Job) -> None:
        """Style table on the GUI thread, the runs of every line in the background."""
        used: set[int] = set()
        for data in job.styled:
            if data:
                used.update(set(data))
        table, mapping = self._table(used)
        self.ctrl().SetText("")
        texts, styled = list(job.texts), list(job.styled)
        self._current = None
        self._next()  # the control is free for the next job

        def convert() -> StyleResult:
            out: list[Any] = []
            for text, data in zip(texts, styled, strict=True):
                if text is None or data is None:
                    out.append(None)
                else:
                    out.append(rules.style_runs_by_line(text, data, mapping))
            return StyleResult(table, out[0], out[1])

        async def work() -> StyleResult:
            return await asyncio.to_thread(convert)

        def done(res: StyleResult) -> None:
            if not job.cancelled:
                job.done(res)

        def failed(exc: BaseException) -> None:
            log.warning("diff view: style runs failed: %s", exc)
            if not job.cancelled:
                job.done(None)

        run_async(self.app.runtime, self.app.dispatcher, work(), on_done=done, on_error=failed)

    def _finish(self, job: _Job, res: StyleResult | None) -> None:
        if self._current is job:
            self._current = None
        if not job.cancelled:
            job.done(res)
        self._next()


def styler_of(frame: MainFrame) -> Styler:
    """The window's :class:`Styler` (made on first use)."""
    s: Styler | None = getattr(frame, "_diff_styler", None)
    if s is None:
        s = Styler(frame)
        frame._diff_styler = s  # pyright: ignore[reportAttributeAccessIssue]
    return s
