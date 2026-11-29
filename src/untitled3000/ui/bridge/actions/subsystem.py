"""Claude actions as a window subsystem (``ui/subsystems.py``): the *Claude* submenu of the
editor's right-click menu, the prompt box, the ``claude_available`` context key.

The per-window :class:`~untitled3000.ui.bridge.actions.actions.ClaudeActions` is provided
as ``frame.ext.get("claude_actions")``; the commands live in ``commands.py``. The Claude
Code processes, the prompt injection and the at-mentions come from other subsystems
(``claude_targets``, ``terminal``, ``claude_bridge``), looked up when an action runs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000.ui.bridge.actions.commands import commands

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

CONTEXT_KEYS: dict[str, str] = {
    "claude_available": "true when Claude Code is running in a terminal of the current "
    "project (a target for the Claude actions exists)",
}

COMMANDS = commands


def install(frame: MainFrame) -> None:
    from untitled3000.ui.bridge.actions.actions import ClaudeActions

    ext = frame.ext
    actions = ClaudeActions(frame)
    ext.provide("claude_actions", actions)

    def keys(focus: Any) -> dict[str, Any]:
        return {"claude_available": actions.available()}

    ext.add_context_keys(keys)
    ext.add_editor_menu(actions.menu_group)
    ext.on_theme(actions.bar.apply_theme)
    from untitled3000.ui.bridge.actions.actions import STATUS_FIELD
    from untitled3000.ui.extensions import StatusField, WorkspaceHook

    # "1 prompt waiting for Claude Code — click to cancel" / "→ Claude Code in t2"
    ext.add_status_field(
        StatusField(
            STATUS_FIELD,
            300,
            order=41,
            collapse_when_empty=True,
            on_click=lambda pos: actions.status_clicked(),
        )
    )
    ext.add_workspace_hook(WorkspaceHook(shown=lambda root, warm: actions.update_status()))
    ext.on_close(actions.close)
    frame.app.dispatcher.post(actions.hook)  # after the terminal / bridge subsystems
