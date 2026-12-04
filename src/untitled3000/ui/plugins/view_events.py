"""The editor events plugins hear while typing (Plugin API 1.2.0): ``text_changed`` (per tab,
debounced) and ``caret_moved`` (per tab, throttled); since 1.7.0 ``text_edited`` (every edit).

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
* ``text_edited`` (API 1.7.0) — one event per edit (insert / delete), in order, delivered on
  the next turn of the event loop after the edit. Per key the notification only reads
  what Scintilla hands over, converts the byte offset to a character offset incrementally
  (``core/edit_offsets.py``: typing, backspace and each caret of a multi-caret edit count
  nothing; the first edit after listening starts or after a load, a jump to a new far place
  and more than 8 carets count the distance once per edit) and queues the edit; at most
  :data:`MAX_PENDING_EDITS` edits per tab wait for one delivery (a burst beyond that is
  dropped: only the first ones are delivered and the last of them carries
  ``TextEdit.dropped``, the number left out). Not delivered for what the editor does to a
  whole document while loading it
  (file load / reload / hot-exit restore / undo-history replay: ``journal_paused``); a
  plugin's own edits and the editor's commands are delivered. Large files are no exception
  (like the other two events). A handler that raises is isolated by the host's guard.

Plugin code never runs inside the Scintilla notification: the events go through the
dispatcher (``emit`` is the host's). The wx binding is injected (:func:`bind_editor`), so the
bookkeeping is tested without windows (``tests/ui/test_plugin_view_events.py``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any, Literal, NamedTuple

from untitled3000 import api
from untitled3000.core.async_bridge import Cancellable, Dispatcher
from untitled3000.core.disposable import Disposable
from untitled3000.core.edit_offsets import EditOffsets
from untitled3000.core.undo_journal import utf8_len

type ViewEvent = Literal["text_changed", "caret_moved", "text_edited"]
VIEW_EVENTS: tuple[ViewEvent, ...] = ("text_changed", "caret_moved", "text_edited")
MAX_PENDING_EDITS = 256  # text_edited events of one tab waiting for delivery
CARET_INTERVAL = 0.05  # seconds between two caret_moved events of one tab
DEFAULT_DELAY = 0.3

type Bind = Callable[[Any, ViewEvent, Callable[..., None]], Callable[[], None]]


class RawEdit(NamedTuple):
    """One Scintilla modification as the ``text_edited`` handler reads it (byte offsets)."""

    insert: bool
    byte: int
    nbytes: int
    nchars: int | None  # None: not known (a delete whose text is not valid UTF-8)
    lines: int  # line breaks in the text (>= 0)
    origin: api.EditOrigin


class _Edits:
    """The ``text_edited`` state of one editor."""

    __slots__ = ("dropped", "ed", "offsets", "pending", "scheduled")

    def __init__(self, ed: Any) -> None:
        self.ed = ed
        self.offsets = EditOffsets()
        self.pending: list[api.TextEdit] = []
        self.dropped = 0  # edits beyond MAX_PENDING_EDITS since the last delivery
        self.scheduled = False


def bind_editor(ed: Any, kind: ViewEvent, noted: Callable[..., None]) -> Callable[[], None]:
    """Bind an extra Scintilla handler to editor ``ed`` that calls ``noted(ed)`` (and lets the
    editor's own handler run); returns the unbind function. ``text_edited``: ``noted(ed,
    raw)`` with a :class:`RawEdit` (``None``: the editor loads a document, forget offsets)."""
    import wx.stc as stc

    if kind == "text_edited":
        event = stc.EVT_STC_MODIFIED
        mask = stc.STC_MOD_INSERTTEXT | stc.STC_MOD_DELETETEXT

        def handler(evt: Any) -> None:
            evt.Skip()
            mt = evt.GetModificationType()
            nbytes = evt.GetLength()
            if not mt & mask or nbytes <= 0:
                return
            owner = getattr(ed, "owner", None)
            if owner is not None and not owner.records(ed):
                return  # another view of the document reports its edits (once, like the journal)
            if owner is not None and owner.journal_paused:
                noted(ed, None)  # loading / replaying: not an edit of the user's
                return
            insert = bool(mt & stc.STC_MOD_INSERTTEXT)
            byte = evt.GetPosition()
            nchars: int | None
            if insert:
                nchars = ed.CountCharacters(byte, byte + nbytes)
            else:
                text = evt.GetString()
                nchars = len(text) if utf8_len(text) == nbytes else None
            origin: api.EditOrigin = (
                "undo"
                if mt & stc.STC_PERFORMED_UNDO
                else "redo"
                if mt & stc.STC_PERFORMED_REDO
                else "user"
            )
            noted(ed, RawEdit(insert, byte, nbytes, nchars, abs(evt.GetLinesAdded()), origin))

    elif kind == "text_changed":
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
        emit_edit: Callable[[Any, api.TextEdit], None] | None = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._emit = emit
        self._views = views
        self._delay = delay
        self._clock = clock
        self._bind = bind
        self._emit_edit = emit_edit
        self.listeners: dict[ViewEvent, int] = dict.fromkeys(VIEW_EVENTS, 0)
        self._hooks: dict[tuple[ViewEvent, int], tuple[Any, Callable[[], None]]] = {}
        # text_changed: id(editor) -> (editor, when it is due); one timer for all of them
        self._due: dict[int, tuple[Any, float]] = {}
        self._timer: Cancellable | None = None
        # caret_moved: id(editor) -> editor while an event is on its way; the last one sent
        self._caret_waiting: dict[int, Any] = {}
        self._caret_sent: dict[int, tuple[Any, float, tuple[int, ...]]] = {}
        # text_edited: id(editor) -> its offsets and the edits waiting for delivery
        self._edits: dict[int, _Edits] = {}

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
        edits = self._edits.pop(id(old), None)
        self.view_added(new)
        if edits is not None and (edits.pending or edits.dropped) and self.listeners["text_edited"]:
            moved = self._edits_of(new)  # offsets restart: the new editor counts again
            room = MAX_PENDING_EDITS - len(edits.pending)
            kept = moved.pending[: max(room, 0)]  # edits the new editor already queued: after
            moved.dropped += edits.dropped + len(moved.pending) - len(kept)
            moved.pending = edits.pending + kept
            self._schedule_edits(moved)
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
        noted = {
            "text_changed": self._edited,
            "caret_moved": self._caret,
            "text_edited": self._edit_noted,
        }[kind]
        self._hooks[key] = (ed, self._bind(ed, kind, noted))

    def _prune(self) -> None:
        """Forget editors that were destroyed (their handlers went with them)."""
        for key, (ed, _u) in list(self._hooks.items()):
            if not ed:
                del self._hooks[key]
        for k, (ed, _t, _s) in list(self._caret_sent.items()):
            if not ed:
                del self._caret_sent[k]
        for k, st in list(self._edits.items()):
            if not st.ed:
                del self._edits[k]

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
        elif kind == "text_edited":
            self._edits.clear()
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

    # -- text_edited: one event per edit ----------------------------------------------------
    def _edits_of(self, ed: Any) -> _Edits:
        st = self._edits.get(id(ed))
        if st is None:
            st = self._edits[id(ed)] = _Edits(ed)
        return st

    def _edit_noted(self, ed: Any, raw: RawEdit | None) -> None:
        """Inside Scintilla's notification: O(1) bookkeeping, nothing of the plugins runs."""
        st = self._edits_of(ed)
        if raw is None:
            st.offsets.reset()
            return
        count = ed.CountCharacters
        if raw.insert:
            pos = st.offsets.insert(count, raw.byte, raw.nbytes, raw.nchars or 0)
        else:
            pos = st.offsets.delete(count, raw.byte, raw.nbytes, raw.nchars)
        if len(st.pending) < MAX_PENDING_EDITS:
            length = raw.nchars if raw.nchars is not None else raw.nbytes
            st.pending.append(
                api.TextEdit(
                    "insert" if raw.insert else "delete", pos, length, raw.lines, raw.origin
                )
            )
            self._schedule_edits(st)
        else:
            st.dropped += 1

    def _schedule_edits(self, st: _Edits) -> None:
        if not st.scheduled:
            st.scheduled = True
            self._dispatcher.post(lambda: self._edits_fire(st))

    def _edits_fire(self, st: _Edits) -> None:
        st.scheduled = False
        edits, st.pending = st.pending, []
        dropped, st.dropped = st.dropped, 0
        if dropped and edits:  # tell the plugin that the stream has a hole after this edit
            edits[-1] = replace(edits[-1], dropped=dropped)
        for edit in edits:
            if (
                self._emit_edit is None
                or not st.ed
                # unhooked / moved meanwhile (a handler may unload the only listener and load
                # another one): the rest belongs to nobody who asked for it
                or self._edits.get(id(st.ed)) is not st
            ):
                return
            self._emit_edit(st.ed, edit)
