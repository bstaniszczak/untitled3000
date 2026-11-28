"""The Claude Code IDE bridge as a window subsystem (``ui/subsystems.py``).

Registers the window's :class:`~untitled3000.core.claude_target.TargetRegistry` (as
``frame.ext.get("claude_targets")``, unless the terminal subsystem registered it first),
the bridge service (``frame.ext.get("claude_bridge")`` —
:class:`~untitled3000.ui.bridge.service.ClaudeBridgeService`), its context keys, the
``Claude`` menu, the theme and close hooks. Nothing of the bridge server is imported until
the first Claude Code target appears (``docs/dev/claude-bridge.md``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000.ui.bridge.commands import commands as COMMANDS

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

__all__ = ["COMMANDS", "CONTEXT_KEYS", "install"]

CONTEXT_KEYS: dict[str, str] = {
    "claude_connected": "true while a Claude Code session is connected to the bridge of the "
    "project shown in this window",
    "claude_diff_focus": "true while the active tab is a Claude Code diff (proposed changes "
    "waiting for Accept / Reject)",
}

TARGETS_SERVICE = "claude_targets"
BRIDGE_SERVICE = "claude_bridge"


def install(frame: MainFrame) -> None:
    from untitled3000.core.claude_target import TargetRegistry
    from untitled3000.core.plugin_manifest import MenuContribution
    from untitled3000.ui.bridge.service import ClaudeBridgeService

    ext = frame.ext
    if not ext.has(TARGETS_SERVICE):
        ext.provide(TARGETS_SERVICE, TargetRegistry())
    service = ClaudeBridgeService(frame, ext.get(TARGETS_SERVICE))
    ext.provide(BRIDGE_SERVICE, service)

    def keys(focus: Any) -> dict[str, Any]:
        return {
            "claude_connected": service.connected_here(),
            "claude_diff_focus": service.active_diff() is not None,
        }

    ext.add_context_keys(keys)
    ext.add_menu(
        [
            MenuContribution(
                "Claude", "claude.mention_selection", caption="Add Selection to Context"
            ),
            MenuContribution("Claude", "claude.accept_diff", caption="Accept Proposed Changes"),
            MenuContribution("Claude", "claude.reject_diff", caption="Reject Proposed Changes"),
            MenuContribution("Claude", "claude.close_all_diffs", caption="Close All Diff Tabs"),
            MenuContribution("Claude", "claude.show_status", caption="Bridge Status…"),
            MenuContribution("Claude", "claude.restart_bridge", caption="Restart Bridge"),
        ]
    )
    from untitled3000.ui.extensions import WorkspaceHook

    ext.add_workspace_hook(WorkspaceHook(shown=lambda root, warm: service.workspace_shown()))
    ext.on_theme(service.apply_theme)
    ext.on_close(service.close)
