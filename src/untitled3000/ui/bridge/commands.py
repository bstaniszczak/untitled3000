"""Claude Code bridge commands (``ui/bridge/service.py``): status, restart, diff tabs,
sending the selection as context. Light: imported at startup and by ``tools/gen_docs.py``."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _svc(ctx: CommandContext) -> Any:  # ui.bridge.service.ClaudeBridgeService
    return ctx.window.ext.get("claude_bridge")


def _on_diff(ctx: CommandContext) -> bool:
    return _svc(ctx).active_diff() is not None


@commands.command("claude.show_status", title="Claude Code: Show Bridge Status")
def show_status(ctx: CommandContext) -> None:
    """Show the Claude Code bridge of each project in this window: where it listens (address
    and port per environment — Windows, WSL distribution, Linux / macOS), its lock file, and
    the Claude Code sessions connected to it."""
    _svc(ctx).show_status()


@commands.command("claude.restart_bridge", title="Claude Code: Restart Bridge")
def restart_bridge(ctx: CommandContext) -> None:
    """Restart the current project's Claude Code bridge: drop its connections and listen
    again on the same port with the same token (rewriting the lock file), so the running
    Claude Code sessions reconnect. Use it when Claude Code reports the IDE as
    disconnected."""
    _svc(ctx).restart_bridge()


@commands.command(
    "claude.accept_diff", title="Claude Code: Accept Proposed Changes", is_enabled=_on_diff
)
def accept_diff(ctx: CommandContext) -> None:
    """Accept the changes shown in the active Claude Code diff tab: Claude Code writes the
    new content to the file (an open, unmodified tab of the file reloads)."""
    _svc(ctx).accept_active_diff()


@commands.command(
    "claude.reject_diff", title="Claude Code: Reject Proposed Changes", is_enabled=_on_diff
)
def reject_diff(ctx: CommandContext) -> None:
    """Reject the changes shown in the active Claude Code diff tab and close it; the file
    stays as it is and Claude Code is told the edit was rejected."""
    _svc(ctx).reject_active_diff()


@commands.command("claude.close_all_diffs", title="Claude Code: Close All Diff Tabs")
def close_all_diffs(ctx: CommandContext) -> None:
    """Close every Claude Code diff tab of this window; changes still waiting for a decision
    are rejected."""
    _svc(ctx).close_all_diffs()


@commands.command(
    "claude.mention_selection",
    title="Claude Code: Add Selection to Context",
    kind="text",
)
def mention_selection(ctx: CommandContext) -> None:
    """Send the selected lines (or the line with the caret) of the current file to the
    project's Claude Code as context (an @-mention like `@src/app.py#L10-20` in its
    prompt). Nothing is sent to Claude until you send a prompt yourself."""
    view = ctx.view
    if view is not None:
        _svc(ctx).mention_view(view)
