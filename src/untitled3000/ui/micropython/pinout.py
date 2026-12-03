"""The Pinout pane (dockable AUI pane ``pinout``): the GPIO table of the board of the active
MicroPython file with the pins the file uses (docs/dev/micropython.md, "Pinout pane").

The data is built by the wx-free :func:`untitled3000.core.mpy_pinout.build_pinout`; the page
(``data/webview/pinout/``) renders it and filters client-side. This module connects it to the
window:

* **Lazy and free while hidden.** The web view is created on first show. Only while the pane
  is shown a 0.25 s timer compares a cheap stamp (active view, its ``change_counter``, the
  ``micropython.board`` setting, the connected board); a change re-resolves the board and
  asks the analysis source for a new analysis. Hidden: no timer, no analysis, no page update.
* **The analysis comes from an** :class:`AnalysisSource` - two methods, ``analysis_for(view)``
  and ``on_analysis_changed(cb)``. Normally it is the shared pin-diagnostics controller
  (``frame.micropython.pins``: a file is analysed once for the squiggles and the pane). With
  ``micropython.pin_checks`` off that controller produces nothing, so the pane falls back to
  its own :class:`LocalAnalysisSource` (debounced, ``analyze_pins`` on a worker thread, latest
  wins) - the pane works whatever the setting.
* Page messages are validated (``mpy_pinout.parse_command``) and handled after the web view's
  callback returns: ``jump`` selects the use in the editor, ``board`` writes the setting.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

import wx

from untitled3000.core import webview as rules
from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.core.disposable import Disposable
from untitled3000.core.events import ActiveViewChanged
from untitled3000.core.mpy_board_resolve import Resolution
from untitled3000.core.paths import package_data_dir
from untitled3000.core.textpos import Pos

if TYPE_CHECKING:
    from untitled3000.core.mpy_pins import PinAnalysis
    from untitled3000.core.theme import Theme
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.micropython.bridge import DeviceBridge

log = logging.getLogger(__name__)

PANE = "pinout"
POLL_S = 0.25  # the stamp check while the pane is shown
DEBOUNCE_S = 0.4  # quiet time after an edit before the analysis starts
MAX_CACHED = 8  # views whose last analysis is kept (shown at once when a tab is selected)


class AnalysisSource(Protocol):
    """Where the pane gets its :class:`~untitled3000.core.mpy_pins.PinAnalysis` from."""

    def analysis_for(self, view: EditorView) -> PinAnalysis | None:
        """The newest analysis of ``view`` (None: none yet)."""
        ...

    def on_analysis_changed(
        self, callback: Callable[[EditorView, PinAnalysis | None], None]
    ) -> Disposable:
        """``callback(view, analysis)`` (GUI thread) whenever a new analysis is ready
        (``None``: the view's analysis was dropped)."""
        ...


class LocalAnalysisSource:
    """The pane's own :class:`AnalysisSource`: :meth:`request` (called by the pane, only
    while it is visible) starts an analysis after :data:`DEBOUNCE_S`: the text is read on the
    GUI thread, ``analyze_pins`` runs on a worker thread (``AsyncRuntime``), the result comes
    back through the dispatcher; the latest request wins."""

    def __init__(self, frame: MainFrame) -> None:
        self.frame = frame
        self._cache: dict[int, PinAnalysis] = {}
        self._listeners: list[Callable[[EditorView, PinAnalysis | None], None]] = []
        self._timer: Cancellable | None = None
        self._gen = 0
        self.runs = 0  # analyses started (tests)

    def analysis_for(self, view: EditorView) -> PinAnalysis | None:
        return self._cache.get(id(view))

    def on_analysis_changed(
        self, callback: Callable[[EditorView, PinAnalysis | None], None]
    ) -> Disposable:
        self._listeners.append(callback)

        def remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return Disposable(remove)

    def request(self, view: EditorView, board_id: str, *, delay: float = DEBOUNCE_S) -> None:
        """Analyse ``view`` against ``board_id`` soon (restarts the debounce)."""
        self.cancel()
        self._gen += 1
        gen = self._gen
        app = self.frame.app

        def start() -> None:
            self._timer = None
            if gen != self._gen or not view or not self.frame:
                return
            from untitled3000.core.mpy_boards import BOARDS
            from untitled3000.core.mpy_pins import analyze_pins

            board = BOARDS.get(board_id)
            if board is None:
                return
            text = view.get_text()  # GUI thread: a snapshot
            previous = self._cache.get(id(view))
            self.runs += 1

            def done(result: PinAnalysis) -> None:
                if gen != self._gen or not self.frame:
                    return  # a newer request is on its way
                if len(self._cache) >= MAX_CACHED and id(view) not in self._cache:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[id(view)] = result
                for cb in list(self._listeners):
                    try:
                        cb(view, result)
                    except Exception:
                        log.exception("pinout analysis listener failed")

            def failed(exc: BaseException) -> None:
                log.warning("pinout: pin analysis failed: %s", exc)

            async def work() -> PinAnalysis:
                return await asyncio.to_thread(analyze_pins, text, board, previous)

            run_async(app.runtime, app.dispatcher, work(), on_done=done, on_error=failed)

        if delay <= 0:
            start()
        else:
            self._timer = app.dispatcher.call_later(delay, start)

    def cancel(self) -> None:
        """Drop a pending request (the pane was hidden); a running analysis is ignored."""
        t, self._timer = self._timer, None
        if t is not None:
            t.cancel()
        self._gen += 1

    def close(self) -> None:
        self.cancel()
        self._listeners.clear()
        self._cache.clear()


class PinoutPane(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        from untitled3000.ui.webview.page import WebPage

        self.frame = frame
        self.app = frame.app
        self.local = LocalAnalysisSource(frame)  # the fallback while pin_checks is off
        self.page = WebPage(
            self,
            root=package_data_dir() / "webview" / "pinout",
            entry="index.html",
            label="pinout",
            boot=self._boot,
            on_event=self._on_event,
            what="The pinout pane",
            key_frame=lambda: frame if frame else None,
        )
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self.page, 1, wx.EXPAND)
        self.SetSizer(sizer)
        self.active = False  # shown: timer, subscriptions
        self.last_model: dict[str, Any] | None = None  # the model last sent (tests)
        self.sent = 0  # models sent to the page (tests)
        self._last_text = ""
        self._view: EditorView | None = None  # the view of the model on the page
        self._analysis: PinAnalysis | None = None  # whose uses the page's chips index
        self._stamp: tuple[Any, ...] | None = None
        self._timer: Cancellable | None = None
        self._subs: list[Disposable] = []
        self._theme = frame.ext.on_theme(self.apply_theme)

    @property
    def bridge(self) -> DeviceBridge:
        return self.frame.micropython

    @property
    def source(self) -> AnalysisSource:
        """The shared pin-checks controller while it is on, else the pane's own analysis.
        Resolved on every use: the pane is created before the bridge and its controller."""
        pins = self.bridge.pins
        if pins is not None and pins.enabled():
            return pins
        return self.local

    # -- showing / hiding -------------------------------------------------------------------
    def layout_changed(self) -> None:
        """After every layout change (``ext.on_layout_change``): start when shown, stop when
        hidden."""
        if not self:
            return
        if self.frame.panes.is_shown(PANE):
            self.activate()
        elif self.active:
            self.deactivate()

    def activate(self) -> None:
        if self.active:
            return
        self.active = True
        self.page.ensure_built()
        self._subs = [
            self.app.bus.on(ActiveViewChanged, self._on_view, owner="window"),
            self.local.on_analysis_changed(self._on_analysis),
        ]
        pins = self.bridge.pins
        if pins is not None:
            # always subscribed: it also tells when a drop (checks switched off) empties a view
            self._subs.append(pins.on_analysis_changed(self._on_analysis))
        self._stamp = None
        self.refresh()
        self._arm()

    def deactivate(self) -> None:
        self.active = False
        t, self._timer = self._timer, None
        if t is not None:
            t.cancel()
        for s in self._subs:
            s.dispose()
        self._subs = []
        self.local.cancel()

    def close(self) -> None:
        self.deactivate()
        self.local.close()
        self._theme.dispose()

    def _arm(self) -> None:
        if self._timer is None and self.active:
            self._timer = self.app.dispatcher.call_later(POLL_S, self._tick)

    def _tick(self) -> None:
        self._timer = None
        if not self.active or not self:
            return
        if not self.frame.panes.is_shown(PANE):  # closed with its own button
            self.deactivate()
            return
        if self._current_stamp() != self._stamp:
            self.refresh()
        self._arm()

    def _on_view(self, _ev: Any) -> None:
        if self.active and self:
            self.refresh()

    def _on_analysis(self, view: EditorView, _analysis: PinAnalysis | None) -> None:
        if self.active and self and view is self.frame.active_view():
            self._push()

    # -- the model --------------------------------------------------------------------------
    def _python_view(self) -> EditorView | None:
        view = self.frame.active_view()
        if view is not None and view.buffer.syntax == "python":
            return view
        return None

    def _current_stamp(self) -> tuple[Any, ...]:
        view = self.frame.active_view()
        b = self.bridge
        machine = b.info.machine if b.connected and b.info is not None else ""
        counter = view.change_counter if view is not None else 0
        return (id(view), counter, b.board_setting(), machine, self.source is self.local)

    def _resolution(self, view: EditorView | None) -> Resolution:
        from untitled3000.core.mpy_board_resolve import resolve_board

        if view is not None:
            return self.bridge.board_for(view)
        b = self.bridge
        machine = b.info.machine if b.connected and b.info is not None else ""
        return resolve_board(setting=b.board_setting(), machine=machine)

    def refresh(self) -> None:
        """The active view, its text, the board or the setting changed: new analysis, new
        model. Only while the pane is active."""
        if not self.active or not self:
            return
        self._stamp = self._current_stamp()
        view = self._python_view()
        res = self._resolution(view)
        if view is not None and self.source is self.local:  # the shared one analyses by itself
            self.local.request(view, res.board)
        self._push(view, res)

    def _push(self, view: Any = False, res: Resolution | None = None) -> None:
        from untitled3000.core.mpy_boards import BOARDS
        from untitled3000.core.mpy_pinout import build_pinout

        if not self.active or not self:
            return
        if view is False:  # called without arguments: from an analysis result
            view = self._python_view()
        if res is None:
            res = self._resolution(view)
        board = BOARDS[res.board]
        analysis = self.source.analysis_for(view) if view is not None else None
        if analysis is not None and analysis.board_id != res.board:
            analysis = None  # the new analysis for this board is on its way
        model = build_pinout(
            board, analysis, res, setting=self.bridge.board_setting(), file_active=view is not None
        )
        self._view, self._analysis = view, analysis
        self.last_model = model
        self._send(model)

    # -- page ---------------------------------------------------------------------------------
    def _boot(self) -> dict[str, Any]:
        from untitled3000.ui.plugins.web import theme_payload

        return {"data": None, "state": None, "theme": theme_payload(self.app), "dialog": False}

    def apply_theme(self, _theme: Theme | None = None) -> None:
        if not self or not self.page.built:
            return
        from untitled3000.ui.plugins.web import theme_payload

        self.page.apply_theme(
            rules.encode_json(theme_payload(self.app), max_bytes=rules.MAX_POST_BYTES)
        )

    def _send(self, model: dict[str, Any], *, force: bool = False) -> None:
        if not self.page.built:
            return
        try:
            text = rules.encode_json(model, max_bytes=rules.MAX_POST_BYTES, what="pinout")
        except (TypeError, ValueError) as e:
            log.warning("pinout: model not sent: %s", e)
            return
        if text == self._last_text and not force:
            return  # nothing changed
        self._last_text = text
        self.sent += 1
        self.page.send(text)

    def _on_event(self, msg: rules.PageMessage) -> None:
        if msg.type == "ready":
            if self.last_model is not None:
                self._send(self.last_model, force=True)
        elif msg.type == "message":
            data = msg.data
            self.app.dispatcher.post(lambda: self._on_command(data) if self else None)
        elif msg.type == "error":
            log.warning("pinout page: %s", msg.data)

    def _on_command(self, data: Any) -> None:
        from untitled3000.core.mpy_pinout import parse_command

        cmd = parse_command(data)
        if cmd is None:
            log.warning("pinout: message from the page refused: %r", data)
            return
        kind, value = cmd
        if kind == "board":
            self.bridge.set_board_setting(str(value))
        elif kind == "jump":
            self.jump(int(value))

    def jump(self, index: int) -> None:
        """Select the pin expression of use ``index`` of the shown analysis in its editor and
        give the editor the focus. A tab that is no longer the active one is ignored (the page
        has been, or is about to be, updated)."""
        view, analysis = self._view, self._analysis
        if view is None or analysis is None or not view or view is not self.frame.active_view():
            return
        if not 0 <= index < len(analysis.uses):
            return
        span = analysis.uses[index].range
        a = view.offset_of(Pos(*span.start))
        b = view.offset_of(Pos(*span.end))
        view.EnsureVisibleEnforcePolicy(view.LineFromPosition(a))
        view.set_selections([(a, b)])
        view.VerticalCentreCaret()
        view.SetFocus()
