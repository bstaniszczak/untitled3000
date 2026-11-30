"""The plugins' part of every editor window (Plugin API 1.1.0): context keys set with
``ctx.set_context``.

One :class:`PluginUI` per :class:`~.host.PluginHost` (``host.ui``). Each window gets it
through the subsystem ``ui/plugins/subsystem.py`` (``install(frame)``, also for windows
opened later); ``main_frame.py`` knows nothing about plugins here.

* **Context keys** — :class:`~untitled3000.core.plugin_context.ContextStore` (pure): global
  keys plus keys per view; a window's context provider returns them for the focused
  editor (else the window's active tab). No plugin code runs on a key press.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import wx

from untitled3000.core.plugin_context import ContextStore

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost


class PluginUI:
    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self.context = ContextStore()

    # -- windows ---------------------------------------------------------------------------
    def install(self, frame: MainFrame) -> None:
        """Called once per window while it is built (``ui/plugins/subsystem.py``)."""
        frame.ext.add_context_keys(lambda focus: self.context_keys(frame, focus))

    # -- context keys ----------------------------------------------------------------------
    def context_keys(self, frame: MainFrame, focus: wx.Window | None) -> dict[str, Any]:
        """The plugins' keys for ``when`` clauses in ``frame``: global ones overlaid by the
        focused editor's (or, focus elsewhere, the active tab's)."""
        if not self.context:
            return {}
        from untitled3000.ui.editor.view import EditorView

        view = focus if isinstance(focus, EditorView) else frame.active_view()
        return self.context.keys(view.buffer.id if view is not None else None)

    # -- lifecycle -------------------------------------------------------------------------
    def view_closed(self, buffer_id: int) -> None:
        self.context.drop_view(buffer_id)

    def plugin_stopped(self, plugin: str) -> None:
        """Everything of ``plugin`` kept here goes (its runtime is disposed)."""
        self.context.drop_plugin(plugin)
