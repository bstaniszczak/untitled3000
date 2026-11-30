"""The plugins' part of every editor window (Plugin API 1.1.0): context keys set with
``ctx.set_context``, status bar fields made with ``ctx.status_field`` and the typed-text
hooks of ``ctx.on_text_input``; since 1.2.0 the web panes of ``ctx.web_pane``
(:attr:`PluginUI.web`, ``ui/plugins/web.py``) and their saved states, and the editors'
``text_changed`` / ``caret_moved`` events (:attr:`PluginUI.view_events`).

One :class:`PluginUI` per :class:`~.host.PluginHost` (``host.ui``). Each window gets it
through the subsystem ``ui/plugins/subsystem.py`` (``install(frame)``, also for windows
opened later); ``main_frame.py`` only passes typed text on (``MainFrame._add_view``).

* **Context keys** — :class:`~untitled3000.core.plugin_context.ContextStore` (pure): global
  keys plus keys per view; a window's context provider returns them for the focused
  editor (else the window's active tab). No plugin code runs on a key press.
* **Status fields** — the plugins' fields (``wx_api._StatusField``, one
  ``ui/extensions.StatusField`` per window); :meth:`install` adds the existing ones to a
  new window.
* **Typed text** — ``EditorView._on_char`` (EVT_CHAR: a character no key binding took,
  before Scintilla inserts it) → the frame → :meth:`text_input`: the hooks in
  registration order, each behind its ``when`` clause; the first that returns True
  consumes the character.

This module stays light (the host imports it at startup): the API and its implementation
are imported only once a plugin runs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

import wx

from untitled3000.core.disposable import Disposable
from untitled3000.core.plugin_context import ContextStore
from untitled3000.ui.extensions import WorkspaceHook

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost
    from untitled3000.ui.plugins.view_events import ViewEvents
    from untitled3000.ui.plugins.web import WebPanes


class WindowField(Protocol):
    """A plugin's status field as kept here (``wx_api._StatusField``)."""

    key: str

    def attach(self, frame: MainFrame) -> None: ...


class TextHook(Protocol):
    """A plugin's text input hook as kept here (``wx_api._TextInputHook``)."""

    when: Callable[[Mapping[str, Any]], bool] | None

    def __call__(self, ed: EditorView, text: str) -> bool: ...


class PluginUI:
    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self.context = ContextStore()
        self.fields: dict[str, WindowField] = {}  # "plugin:<plugin>.<name>" -> field
        self.text_hooks: list[TextHook] = []
        # web panes (API 1.2.0, ui/plugins/web.py): made on first use; their states
        # ("<plugin>.<pane id>" -> JSON value) are saved with every window's session
        self._web: WebPanes | None = None
        self.web_states: dict[str, Any] = {}
        # text_changed / caret_moved (API 1.2.0, ui/plugins/view_events.py): made with the
        # first listener; until then no editor is hooked
        self._view_events: ViewEvents | None = None

    # -- windows ---------------------------------------------------------------------------
    def install(self, frame: MainFrame) -> None:
        """Called once per window while it is built (``ui/plugins/subsystem.py``)."""
        frame.ext.add_context_keys(lambda focus: self.context_keys(frame, focus))
        frame.ext.add_workspace_hook(
            WorkspaceHook(shown=lambda _root, warm: self._workspace_shown(frame, warm))
        )
        for field in list(self.fields.values()):
            field.attach(frame)
        if self._web is not None:
            self._web.install(frame)

    def _workspace_shown(self, frame: MainFrame, warm: bool) -> None:
        """A layout was loaded (startup, a project opened): declared panes it shows bring
        their plugins up — a moment later, after the window is painted."""
        if warm or not self.host.declared_panes():
            return

        def later() -> None:
            if frame:
                self.host.restore_declared_panes(frame)

        self.host.app.dispatcher.call_later(0.3, later)

    # -- web panes -------------------------------------------------------------------------
    @property
    def web(self) -> WebPanes:
        if self._web is None:
            from untitled3000.ui.plugins.web import WebPanes

            self._web = WebPanes(self.host, self.web_states)
        return self._web

    def web_session(self) -> dict[str, Any]:
        """The panes' states for a window's session (``misc.web_panes``)."""
        return dict(self.web_states)

    def restore_web_session(self, raw: object) -> None:
        """States from a session; a pane that exists keeps its own."""
        if not isinstance(raw, dict):
            return
        live = self._web.panes if self._web is not None else {}
        for key, value in raw.items():
            if isinstance(key, str) and key not in live:
                self.web_states[key] = value

    # -- editor events ---------------------------------------------------------------------
    @property
    def view_events(self) -> ViewEvents:
        if self._view_events is None:
            from untitled3000.ui.plugins.view_events import ViewEvents

            self._view_events = ViewEvents(
                dispatcher=self.host.app.dispatcher,
                emit=self.host.emit_view_event,
                views=self._all_views,
                delay=self._text_changed_delay,
            )
        return self._view_events

    def view_added(self, ed: EditorView) -> None:
        """A new editor in some window (``MainFrame._add_view``): hooked when a plugin
        listens to ``text_changed`` / ``caret_moved``; nothing otherwise."""
        if self._view_events is not None:
            self._view_events.view_added(ed)

    def _all_views(self) -> list[EditorView]:
        out: list[EditorView] = []
        for frame in list(self.host.app.windows):
            if frame:
                out.extend(frame.all_views())
        return out

    def _text_changed_delay(self) -> float:
        ms = self.host.app.settings.get("plugins.text_changed_delay_ms", 300)
        ok = isinstance(ms, int | float) and not isinstance(ms, bool) and ms >= 0
        return float(ms) / 1000 if ok else 0.3

    # -- context keys ----------------------------------------------------------------------
    def context_keys(self, frame: MainFrame, focus: wx.Window | None) -> dict[str, Any]:
        """The plugins' keys for ``when`` clauses in ``frame``: global ones overlaid by the
        focused editor's (or, focus elsewhere, the active tab's)."""
        if not self.context:
            return {}
        from untitled3000.ui.editor.view import EditorView

        view = focus if isinstance(focus, EditorView) else frame.active_view()
        return self.context.keys(view.buffer.id if view is not None else None)

    # -- status fields ---------------------------------------------------------------------
    def add_field(self, field: WindowField) -> None:
        if field.key in self.fields:
            name = field.key.partition(".")[2]
            raise ValueError(f"status field {name!r} exists already")
        self.fields[field.key] = field

    def remove_field(self, field: WindowField) -> None:
        if self.fields.get(field.key) is field:
            del self.fields[field.key]

    # -- typed text ------------------------------------------------------------------------
    def add_text_hook(self, hook: TextHook) -> Disposable:
        self.text_hooks.append(hook)

        def remove() -> None:
            if hook in self.text_hooks:
                self.text_hooks.remove(hook)

        return Disposable(remove)

    def text_input(self, frame: MainFrame, ed: EditorView, text: str) -> bool:
        """A character typed into ``ed`` (no key binding took it): True when a plugin
        consumed it. Cheap without hooks; the window's context keys are read only for a
        hook with a ``when`` clause."""
        if not self.text_hooks:
            return False
        keys: dict[str, Any] | None = None
        for hook in list(self.text_hooks):
            if hook.when is not None:
                if keys is None:
                    keys = frame.context_keys()
                if not hook.when(keys):
                    continue
            if hook(ed, text):
                return True
        return False

    # -- lifecycle -------------------------------------------------------------------------
    def view_closed(self, buffer_id: int) -> None:
        self.context.drop_view(buffer_id)

    def plugin_stopped(self, plugin: str) -> None:
        """Everything of ``plugin`` kept here goes (its runtime is disposed)."""
        self.context.drop_plugin(plugin)
