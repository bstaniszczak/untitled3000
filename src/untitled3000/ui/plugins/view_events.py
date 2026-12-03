"""The editor events plugins hear while typing (Plugin API 1.2.0): ``text_changed`` (per tab,
debounced) and ``caret_moved`` (per tab, throttled).

**No cost without listeners**: nothing is bound to Scintilla until some plugin subscribes to
one of them (:meth:`ViewEvents.listen`); then every editor of every window (parked projects
too, and editors created later: :meth:`ViewEvents.view_added` from ``MainFrame._add_view``)
gets an extra ``EVT_STC_MODIFIED`` / ``EVT_STC_UPDATEUI`` handler that only notes the tab
(and skips the event on to the editor's own handler). The last listener gone unbinds them.

* ``text_changed`` — :data:`plugins.text_changed_delay_ms` (default 300 ms) after the last
  edit of a tab: one event per pause in typing. One dispatcher timer serves every tab.
* ``caret_moved`` — at most one per :data:`CARET_INTERVAL` per tab (the first at once, the
  last move of a burst after the interval: the handler always sees where the caret ended);
  a selection change counts, an update that changed nothing (same carets and anchors) does
  not.

Plugin code never runs inside the Scintilla notification: the events go through the
dispatcher (``emit`` is the host's). The wx binding is injected (:func:`bind_editor`), so the
bookkeeping is tested without windows (``tests/ui/test_plugin_view_events.py``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any, Literal

from untitled3000.core.async_bridge import Cancellable, Dispatcher
from untitled3000.core.disposable import Disposable

type ViewEvent = Literal["text_changed", "caret_moved"]
VIEW_EVENTS: tuple[ViewEvent, ...] = ("text_changed", "caret_moved")
CARET_INTERVAL = 0.05  # seconds between two caret_moved events of one tab
DEFAULT_DELAY = 0.3

type Bind = Callable[[Any, ViewEvent, Callable[[Any], None]], Callable[[], None]]


def bind_editor(ed: Any, kind: ViewEvent, noted: Callable[[Any], None]) -> Callable[[], None]:
    """Bind an extra Scintilla handler to editor ``ed`` that calls ``noted(ed)`` (and lets the
    editor's own handler run); returns the unbind function."""
    import wx.stc as stc

    if kind == "text_changed":
        event = stc.EVT_STC_MODIFIED
        mask = stc.STC_MOD_INSERTTEXT | stc.STC_MOD_DELETETEXT

        def handler(evt: Any) -> None:
            evt.Skip()
            if evt.GetModificationType() & mask:
                noted(ed)

    else:
        event = stc.EVT_STC_UPDATEUI

        def handler(evt: Any) -> None:
            evt.Skip()
            if evt.GetUpdated() & stc.STC_UPDATE_SELECTION:
                noted(ed)

    ed.Bind(event, handler)

    def unbind() -> None:
        if ed:
            ed.Unbind(event, handler=handler)

    return unbind


def _selection(ed: Any) -> tuple[int, ...]:
    """Every caret and anchor of ``ed`` (what makes a caret_moved event different)."""
    n = ed.GetSelections()
    out = [n, ed.GetMainSelection()]
    for i in range(n):
        out += (ed.GetSelectionNCaret(i), ed.GetSelectionNAnchor(i))
    return tuple(out)


class ViewEvents:
    def __init__(
        self,
        *,
        dispatcher: Dispatcher,
        emit: Callable[[ViewEvent, Any], None],
        views: Callable[[], Iterable[Any]],
        delay: Callable[[], float] = lambda: DEFAULT_DELAY,
        clock: Callable[[], float] = time.monotonic,
        bind: Bind = bind_editor,
    ) -> None:
        self._dispatcher = dispatcher
        self._emit = emit
        self._views = views
        self._delay = delay
        self._clock = clock
        self._bind = bind
        self.listeners: dict[ViewEvent, int] = dict.fromkeys(VIEW_EVENTS, 0)
        self._hooks: dict[tuple[ViewEvent, int], tuple[Any, Callable[[], None]]] = {}
        # text_changed: id(editor) -> (editor, when it is due); one timer for all of them
        self._due: dict[int, tuple[Any, float]] = {}
        self._timer: Cancellable | None = None
        # caret_moved: id(editor) -> editor while an event is on its way; the last one sent
        self._caret_waiting: dict[int, Any] = {}
        self._caret_sent: dict[int, tuple[Any, float, tuple[int, ...]]] = {}

    # -- listeners ----------------------------------------------------------------------------
    def listen(self, kind: ViewEvent) -> Disposable:
        """One more listener of ``kind`` (a plugin's ``events.on``); the first one hooks every
        editor. Dispose of the handle when the listener goes."""
        self.listeners[kind] += 1
        if self.listeners[kind] == 1:
            for ed in list(self._views()):
                self._hook(ed, kind)
        done = False

        def stop() -> None:
            nonlocal done
            if done:
                return
            done = True
            self.listeners[kind] -= 1
            if self.listeners[kind] == 0:
                self._unhook_all(kind)

        return Disposable(stop)

    def view_added(self, ed: Any) -> None:
        """A new editor (``MainFrame._add_view``): hooked when someone listens."""
        for kind, n in self.listeners.items():
            if n:
                self._hook(ed, kind)

    def view_moved(self, old: Any, new: Any) -> None:
        """``old``'s tab moved to another window as ``new``, an editor of the same document
        (``ui/editor/move.py``): the old one is unhooked, the new one hooked when someone
        listens, and an event still on its way is delivered for the new one."""
        for kind in VIEW_EVENTS:
            entry = self._hooks.pop((kind, id(old)), None)
            if entry is not None and old:
                entry[1]()  # unbind
        due = self._due.pop(id(old), None)
        waiting = self._caret_waiting.pop(id(old), None)  # its timer then finds nothing
        sent = self._caret_sent.pop(id(old), None)
        self.view_added(new)
        if due is not None and self.listeners["text_changed"]:
            self._due[id(new)] = (new, due[1])
            if self._timer is None:
                self._timer = self._dispatcher.call_later(
                    max(due[1] - self._clock(), 0.001), self._flush
                )
        if sent is not None:
            self._caret_sent[id(new)] = (new, sent[1], sent[2])
        if waiting is not None and self.listeners["caret_moved"]:
            self._caret(new)

    def hooked(self, kind: ViewEvent) -> int:
        """How many editors have a ``kind`` handler (for tests)."""
        return sum(1 for k, _i in self._hooks if k == kind)

    def _hook(self, ed: Any, kind: ViewEvent) -> None:
        key = (kind, id(ed))
        if key in self._hooks or not ed:
            return
        self._prune()
        noted = self._edited if kind == "text_changed" else self._caret
        self._hooks[key] = (ed, self._bind(ed, kind, noted))

    def _prune(self) -> None:
        """Forget editors that were destroyed (their handlers went with them)."""
        for key, (ed, _u) in list(self._hooks.items()):
            if not ed:
                del self._hooks[key]
        for k, (ed, _t, _s) in list(self._caret_sent.items()):
            if not ed:
                del self._caret_sent[k]

    def _unhook_all(self, kind: ViewEvent) -> None:
        for key, (_ed, unbind) in list(self._hooks.items()):
            if key[0] == kind:
                del self._hooks[key]
                unbind()
        if kind == "text_changed":
            self._due.clear()
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        else:
            self._caret_waiting.clear()
            self._caret_sent.clear()

    # -- text_changed: debounced ------------------------------------------------------------
    def _edited(self, ed: Any) -> None:
        delay = max(0.0, self._delay())
        self._due[id(ed)] = (ed, self._clock() + delay)
        if self._timer is None:
            self._timer = self._dispatcher.call_later(delay, self._flush)

    def _flush(self) -> None:
        self._timer = None
        now = self._clock()
        ready = [ed for ed, due in self._due.values() if due <= now + 0.001]
        for ed in ready:
            del self._due[id(ed)]
        if self._due:  # typed meanwhile: wait for the earliest one still due
            wait = min(due for _ed, due in self._due.values()) - now
            self._timer = self._dispatcher.call_later(max(wait, 0.001), self._flush)
        for ed in ready:
            if ed and self.listeners["text_changed"]:
                self._emit("text_changed", ed)

    # -- caret_moved: throttled -------------------------------------------------------------
    def _caret(self, ed: Any) -> None:
        key = id(ed)
        if key in self._caret_waiting:
            return  # an event is on its way; it reads where the caret is then
        self._caret_waiting[key] = ed
        sent = self._caret_sent.get(key)
        wait = sent[1] + CARET_INTERVAL - self._clock() if sent is not None else 0.0
        if wait > 0:
            self._dispatcher.call_later(wait, lambda: self._caret_fire(key))
        else:
            self._dispatcher.post(lambda: self._caret_fire(key))

    def _caret_fire(self, key: int) -> None:
        ed = self._caret_waiting.pop(key, None)
        if ed is None or not ed or not self.listeners["caret_moved"]:
            return
        sel = _selection(ed)
        sent = self._caret_sent.get(key)
        if sent is not None and sent[2] == sel:
            return  # nothing moved after all
        self._caret_sent[key] = (ed, self._clock(), sel)
        self._emit("caret_moved", ed)
