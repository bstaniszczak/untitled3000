"""Claude actions as a window subsystem (``ui/subsystems.py``): the *Claude* submenu of the
editor's right-click menu, the prompt box, the ``claude_available`` context key — and whether
the window shows the Claude integration at all (``claude.enabled``, the installation check:
``ui/bridge/presence.py``, the ``claude_enabled`` context key).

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
    "claude_enabled": "true when the window shows the Claude integration: the setting "
    'claude.enabled is true, or "auto" and Claude Code was not found missing for the '
    "current project (or the check has not answered yet), or Claude Code is running in it",
}

COMMANDS = commands


def install(frame: MainFrame) -> None:
    from untitled3000.ui.bridge.actions.actions import ClaudeActions
    from untitled3000.ui.bridge.presence import SERVICE, ClaudePresence, claude_shown

    ext = frame.ext
    presence = ClaudePresence(frame)
    ext.provide(SERVICE, presence)
    actions = ClaudeActions(frame)
    ext.provide("claude_actions", actions)

    def keys(focus: Any) -> dict[str, Any]:
        return {"claude_available": actions.available(), "claude_enabled": presence.visible()}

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
    ext.add_workspace_hook(WorkspaceHook(shown=lambda root, warm: presence.workspace_shown()))

    def refresh_fields() -> None:  # the status fields follow the visibility
        actions.update_status()
        bridge = ext.get("claude_bridge") if ext.has("claude_bridge") else None
        update: Any = getattr(bridge, "update_status", None)
        if update is not None:
            update()

    presence.on_change(refresh_fields)
    # the menu bar's *Claude* menu goes with the rest of the integration (claude.enabled);
    # rebuilt only when the visibility flips (a check answered, the setting, a Claude Code
    # terminal connecting or ending)
    ext.hide_menu_when("Claude", lambda: not claude_shown(frame))
    menu_shown = [claude_shown(frame)]
    menu_subs: list[Any] = []

    def sync_menu() -> None:
        now = claude_shown(frame)
        if now != menu_shown[0]:
            menu_shown[0] = now
            ext.refresh_menus()

    menu_subs.append(presence.on_change(sync_menu))

    def hook_menu() -> None:
        if ext.has("claude_targets"):
            menu_subs.append(ext.get("claude_targets").on_change(lambda old, new: sync_menu()))

    def unhook_menu() -> None:
        for sub in menu_subs:
            sub.dispose()
        menu_subs.clear()

    ext.on_close(unhook_menu)
    ext.on_close(actions.close)
    ext.on_close(presence.close)
    frame.app.dispatcher.post(actions.hook)  # after the terminal / bridge subsystems
    frame.app.dispatcher.post(hook_menu)
