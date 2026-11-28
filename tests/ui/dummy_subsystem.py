"""A subsystem for the extension-point tests (``tests/ui/test_extensions.py``): one pane,
a status field with a menu, a context key, a workspace hook, a menu entry, a command —
exactly what a real subsystem (terminal, Claude Code bridge) registers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.core.plugin_manifest import MenuContribution

CONTEXT_KEYS = {"dummy_active": "true while the dummy subsystem is installed (tests only)"}

COMMANDS = CommandSet(owner="builtin")


@COMMANDS.command("dummy.ping", title="Dummy: Ping")
def ping(ctx: CommandContext) -> None:
    """Record a ping (tests only)."""
    ctx.window.ext.get("dummy").events.append(("ping",))


class Dummy:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.pinned: set[Path | None] = set()
        self.warnings: list[str] = []
        self.pane: wx.Window | None = None


def install(frame: Any) -> None:
    from untitled3000.ui.extensions import StatusField, WorkspaceHook
    from untitled3000.ui.panes import PaneSpec

    ext = frame.ext
    d = Dummy()
    ext.provide("dummy", d)
    d.pane = wx.Panel(frame)
    ext.add_pane(
        PaneSpec("dummy", "Dummy", "bottom", (300, 120), visible=False),
        d.pane,
        on_shown=lambda: d.events.append(("pane_shown",)),
    )
    ext.add_status_field(StatusField("dummy", 90, order=50, menu=lambda: [("Ping", "dummy.ping")]))
    ext.add_context_keys(lambda focus: {"dummy_active": True})
    ext.add_workspace_hook(
        WorkspaceHook(
            shown=lambda root, warm: d.events.append(("shown", root, warm)),
            parked=lambda root: d.events.append(("parked", root)),
            discarded=lambda root: d.events.append(("discarded", root)),
            keep_alive=lambda root: root in d.pinned,
            close_warnings=lambda: list(d.warnings),
        )
    )
    ext.add_menu([MenuContribution("Dummy Menu", "dummy.ping", caption="Ping the Dummy")])
    ext.on_theme(lambda theme: d.events.append(("theme",)))
    ext.on_close(lambda: d.events.append(("close",)))
