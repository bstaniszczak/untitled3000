"""The plugins' part of every editor window (Plugin API 1.1.0): context keys set with
``ctx.set_context``, status bar fields made with ``ctx.status_field`` and the typed-text
hooks of ``ctx.on_text_input``; since 1.2.0 the web panes of ``ctx.web_pane``
(:attr:`PluginUI.web`, ``ui/plugins/web.py``) and their saved states, and the editors'
``text_changed`` / ``caret_moved`` events (:attr:`PluginUI.view_events`); since 1.3.0 the
tree views of ``ctx.tree_view`` (:attr:`PluginUI.trees`, ``ui/plugins/trees.py``) and their
per-window states.

One :class:`PluginUI` per :class:`~.host.PluginHost` (``host.ui``). Each window gets it
through the subsystem ``ui/plugins/subsystem.py`` (``install(frame)``, also for windows
opened later); ``main_frame.py`` only passes typed text on (``MainFrame._add_view``).

* **Context keys** — :class:`~untitled3000.core.plugin_context.ContextStore` (pure): global
  keys plus keys per view; a window's context provider returns them for the focused
  editor (else the window's active tab). No plugin code runs on a key press.
* **Status fields** — the plugins' fields (``wx_fields._StatusField``, one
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
    from untitled3000.core.tree_view import TreeState
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost
    from untitled3000.ui.plugins.trees import TreeViews
    from untitled3000.ui.plugins.view_events import ViewEvents
    from untitled3000.ui.plugins.web import WebPanes


class WindowField(Protocol):
    """A plugin's status field as kept here (``wx_fields._StatusField``)."""

    key: str

    def attach(self, frame: MainFrame) -> None: ...


class TextHook(Protocol):
    """A plugin's text input hook as kept here (``wx_fields._TextInputHook``)."""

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
        # tree views (API 1.3.0, ui/plugins/trees.py): made on first use; the states of
        # views not shown in a window (plugin not running) per window: id(frame) -> key ->
        # TreeState JSON, from / for the window's session ("misc.tree_views")
        self._trees: TreeViews | None = None
        self.tree_states: dict[int, dict[str, Any]] = {}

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
        if self._trees is not None:
            self._trees.install(frame)
        frame.ext.on_close(lambda: self._forget_window(frame))

    def _forget_window(self, frame: MainFrame) -> None:
        self.tree_states.pop(id(frame), None)

    def _workspace_shown(self, frame: MainFrame, warm: bool) -> None:
        """A layout was loaded (startup, a project opened): declared panes it shows bring
        their plugins up — a moment later, after the window is painted."""
        if warm or not self.host.declared_panes():
            return

        def later() -> None:
            if frame:
                self.host.contributions.restore_declared_panes(frame)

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

    # -- panes of either kind (web panes, tree views) --------------------------------------
    def toggle_pane(self, frame: MainFrame, key: str) -> bool:
        """Show / hide pane ``<plugin>.<id>`` (a web pane or a tree view) in ``frame``,
        starting its plugin when it is not running; False when there is no such pane."""
        if self._toggle(frame, key):
            return True
        plugin = key.partition(".")[0]
        if not plugin or not self.host.activate(plugin, f"on_pane:{key}"):
            return False
        return self._toggle(frame, key)

    def _toggle(self, frame: MainFrame, key: str) -> bool:
        if self._web is not None and key in self._web.panes:
            self._web.panes[key].toggle(frame)
            return True
        return self._trees is not None and self._trees.toggle(frame, key)

    def pane_titles(self) -> list[tuple[str, str]]:
        """``(key, title)`` of every plugin pane and tree view, the declared ones of plugins
        that are not running included."""
        out = dict(self.web.titles())
        if self._trees is not None:
            out.update(self._trees.titles())
        return sorted(out.items())

    def web_pane_keys(self) -> set[str]:
        return set(self._web.panes) if self._web is not None else set()

    def has_tree_view(self, key: str) -> bool:
        return self._trees is not None and key in self._trees.views

    # -- tree views ------------------------------------------------------------------------
    @property
    def trees(self) -> TreeViews:
        if self._trees is None:
            from untitled3000.ui.plugins.trees import TreeViews

            self._trees = TreeViews(self.host, self)
        return self._trees

    def tree_state(self, frame: MainFrame, key: str) -> TreeState:
        """The state view ``key`` had in ``frame`` (its session, or before its plugin
        stopped)."""
        from untitled3000.core.tree_view import TreeState

        return TreeState.from_json(self.tree_states.get(id(frame), {}).get(key))

    def keep_tree_state(self, frame: MainFrame, key: str, state: dict[str, Any]) -> None:
        self.tree_states.setdefault(id(frame), {})[key] = state

    def tree_session(self, frame: MainFrame) -> dict[str, Any]:
        """The tree views' states in ``frame`` for its session (``misc.tree_views``)."""
        out = dict(self.tree_states.get(id(frame), {}))
        if self._trees is not None:
            out.update(self._trees.states_of(frame))
        return out

    def restore_tree_session(self, frame: MainFrame, raw: object) -> None:
        """``frame`` shows a session: its tree views' states (the live views take them
        at once)."""
        states = (
            {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}
            if isinstance(raw, dict)
            else {}
        )
        self.tree_states[id(frame)] = states
        if self._trees is not None:
            self._trees.restore(frame, states)

    # -- editor events ---------------------------------------------------------------------
    @property
    def view_events(self) -> ViewEvents:
        if self._view_events is None:
            from untitled3000.ui.plugins.view_events import ViewEvents

            self._view_events = ViewEvents(
                dispatcher=self.host.app.dispatcher,
                emit=self.host.event_hub.emit_view_event,
                emit_edit=self.host.event_hub.emit_edit_event,
                views=self._all_views,
                delay=self._text_changed_delay,
            )
        return self._view_events

    def view_added(self, ed: EditorView) -> None:
        """A new editor in some window (``MainFrame._add_view``): hooked when a plugin
        listens to ``text_changed`` / ``caret_moved``; nothing otherwise."""
        if self._view_events is not None:
            self._view_events.view_added(ed)

    def view_moved(self, old: EditorView, new: EditorView) -> None:
        """``old``'s tab moved to another window as ``new``, an editor of the same document
        (``ui/editor/move.py``): view events, margin markers, notes and every running
        plugin's highlights follow it."""
        from untitled3000.ui.plugins import decor, margins

        if self._view_events is not None:
            self._view_events.view_moved(old, new)
        margins.view_moved(old, new)
        decor.view_moved(old, new)
        for rec in list(self.host.records.values()):
            if rec.runtime is not None:
                rec.runtime.decorations.view_moved(old, new)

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
