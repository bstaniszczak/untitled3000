"""The agent changes review as a window subsystem (``ui/subsystems.py``): the Claude Code
hooks (``hooks.py``) that take checkpoints and feed the store. The store itself is one per
application (``Application.agent_changes``, created on first use)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

SERVICE = "agent_changes"


def install(frame: MainFrame) -> None:
    from untitled3000.ui.agent_changes.hooks import AgentHooks
    from untitled3000.ui.extensions import WorkspaceHook

    ext = frame.ext
    hooks = AgentHooks(frame, lambda root, new: None)
    ext.provide("agent_hooks", hooks)
    ext.add_workspace_hook(
        WorkspaceHook(shown=lambda root, warm: hooks.watch(root) if root is not None else None)
    )
    ext.on_close(hooks.close)
    frame.app.dispatcher.post(lambda: hooks.hook() if frame else None)  # after the others
