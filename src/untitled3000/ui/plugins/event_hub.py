"""The plugins' events (``ctx.events.on``) on the host's side (``host.event_hub``): the
handlers by event name, the editor's bus events turned into plugin events (opened / saved /
closed / activated files, changed settings), ``text_changed`` / ``caret_moved`` /
``text_edited`` from ``ui/plugins/view_events.py``, ``trust_changed`` (API 1.4.0) — and the
activation of ``on_syntax:<name>`` plugins when a file of that syntax is opened or activated."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from untitled3000.core.disposable import Disposable
from untitled3000.core.events import (
    ActiveViewChanged,
    BufferClosed,
    BufferOpened,
    BufferSaved,
    SettingsChanged,
)
from untitled3000.ui.plugins.view_events import VIEW_EVENTS

if TYPE_CHECKING:
    from untitled3000 import api
    from untitled3000.core.events import EventBus
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.plugins.host import PluginHost
    from untitled3000.ui.plugins.wx_runtime import PluginRuntime


class PluginEvents:
    """The event handlers of every plugin (one per host)."""

    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self._handlers: dict[str, list[tuple[PluginRuntime, Callable[[api.Event], None]]]] = {}

    def subscribe(self, bus: EventBus) -> list[Disposable]:
        """Listen to the editor's events (the host disposes the result at shutdown)."""
        return [
            bus.on(BufferOpened, self._on_opened, owner="plugins"),
            bus.on(BufferSaved, self._on_saved, owner="plugins"),
            bus.on(BufferClosed, self._on_closed, owner="plugins"),
            bus.on(ActiveViewChanged, self._on_activated, owner="plugins"),
            bus.on(SettingsChanged, self._on_settings, owner="plugins"),
        ]

    def add_handler(
        self, rt: PluginRuntime, name: str, handler: Callable[[api.Event], None]
    ) -> Disposable:
        entry = (rt, handler)
        self._handlers.setdefault(name, []).append(entry)
        # the view events: the editors are hooked only while someone listens
        listening = (
            self.host.ui.view_events.listen(name)  # type: ignore[arg-type]
            if name in VIEW_EVENTS
            else None
        )

        def remove() -> None:
            lst = self._handlers.get(name, [])
            if entry in lst:
                lst.remove(entry)
            if listening is not None:
                listening.dispose()

        return Disposable(remove)

    def emit(
        self,
        name: str,
        ed: EditorView | None = None,
        path: Path | None = None,
        keys: frozenset[str] = frozenset(),
        pos: int | None = None,
        edit: api.TextEdit | None = None,
    ) -> None:
        handlers = list(self._handlers.get(name, []))
        if not handlers:
            return
        from untitled3000.api import Event

        for rt, handler in handlers:
            view = rt.view(ed) if ed is not None and ed else None
            rt.guard(f"{name} handler", handler, Event(name, view, path, keys, pos, edit))

    def emit_view_event(self, name: str, ed: EditorView) -> None:
        """``text_changed`` / ``caret_moved`` of ``ed`` (from ``ui/plugins/view_events.py``,
        debounced / throttled there); ``caret_moved`` carries the caret's character offset."""
        if not ed or not self._handlers.get(name):
            return  # nobody listens: do not count characters to the caret
        pos = None
        if name == "caret_moved":
            from untitled3000.ui.plugins.wx_positions import to_char

            pos = to_char(ed, ed.GetCurrentPos())
        self.emit(name, ed, ed.buffer.path, pos=pos)

    def emit_edit_event(self, ed: EditorView, edit: api.TextEdit) -> None:
        """``text_edited`` of ``ed`` (from ``ui/plugins/view_events.py``, one per edit)."""
        if ed and self._handlers.get("text_edited"):
            self.emit("text_edited", ed, ed.buffer.path, edit=edit)

    def emit_trust_changed(self) -> None:
        """The ``trust_changed`` event (API 1.4.0): a folder was trusted / untrusted."""
        self.emit("trust_changed")

    def find_view(self, buffer_id: int | None) -> EditorView | None:
        if buffer_id is None:
            return None
        for w in self.host.app.windows:
            if not w:
                continue
            for v in w.views():
                if v.buffer.id == buffer_id:
                    return v
        return None

    def activate_syntax(self, syntax: str) -> None:
        """Start the inactive plugins that activate on ``on_syntax:<syntax>``."""
        host = self.host
        for rec in list(host.records.values()):
            if (
                rec.state == "inactive"
                and rec.manifest is not None
                and rec.manifest.activates_on("on_syntax", syntax)
            ):
                host.activate(rec.name, f"on_syntax:{syntax}")

    # == the editor's bus ========================================================================
    def _on_opened(self, ev: BufferOpened) -> None:
        ed = self.find_view(ev.buffer_id)
        if ed is not None:
            self.activate_syntax(ed.buffer.syntax)
        self.emit("file_opened", ed, Path(ev.path) if ev.path else None)

    def _on_saved(self, ev: BufferSaved) -> None:
        self.emit("file_saved", self.find_view(ev.buffer_id), Path(ev.path))

    def _on_closed(self, ev: BufferClosed) -> None:
        self.host.ui.view_closed(ev.buffer_id)
        self.emit("file_closed", None, Path(ev.path) if ev.path else None)

    def _on_activated(self, ev: ActiveViewChanged) -> None:
        ed = self.find_view(ev.buffer_id)
        if ed is not None:
            self.activate_syntax(ed.buffer.syntax)
        self._check_project_envs()
        self.emit("view_activated", ed, ed.buffer.path if ed is not None else None)

    def _check_project_envs(self) -> None:
        """``env: "project"`` plugins that run: check the active window's project (once per
        plugin and project)."""
        host = self.host
        envs = host._envs
        if envs is None:
            return
        frame = host.app.active_window()
        root = frame.project_root if frame is not None else None
        if root is None:
            return
        for rec in host.records.values():
            spec = rec.env_spec
            if rec.state == "active" and spec is not None and spec.env == "project":
                envs.check_project(rec.name, root)

    def _on_settings(self, ev: SettingsChanged) -> None:
        self.emit("settings_changed", keys=ev.keys)
