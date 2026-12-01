"""Subsystem: the plugins' part of each window (``ui/plugins/plugin_ui.py``) — context keys
plugins set with ``ctx.set_context`` and their status bar fields (Plugin API 1.1.0). The
typed-text hooks (``ctx.on_text_input``) are wired per editor in ``MainFrame._add_view``.

Plugin-defined keys are not listed in :data:`CONTEXT_KEYS`: they exist only while a plugin
sets them, always in its own namespace ``<plugin name>.*``; the generated key reference
explains them in one row (``ui/context_keys.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

CONTEXT_KEYS: dict[str, str] = {}


def install(frame: MainFrame) -> None:
    host = getattr(frame.app, "plugins", None)
    if host is not None:
        host.ui.install(frame)
        host.attach_window(frame)  # the plugins' diagnostics (API 1.3.0)
