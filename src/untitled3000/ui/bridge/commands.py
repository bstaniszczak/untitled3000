"""Claude Code bridge commands (``ui/bridge/service.py``): status, restart, diff tabs (the
selection as context: ``ui/bridge/actions/``). Light: imported at startup and by
``tools/gen_docs.py``."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.ui.bridge.presence import claude_shown

commands = CommandSet(owner="builtin")


def _svc(ctx: CommandContext) -> Any:  # ui.bridge.service.ClaudeBridgeService
    return ctx.window.ext.get("claude_bridge")


def _shown(ctx: CommandContext) -> bool:
    return claude_shown(ctx.window)


def _on_diff(ctx: CommandContext) -> bool:
    return claude_shown(ctx.window) and _svc(ctx).active_diff() is not None


@commands.command("claude.show_status", title="Claude: Show Bridge Status", is_enabled=_shown)
def show_status(ctx: CommandContext) -> None:
    """Show the Claude Code bridge of each project in this window: where it listens (address
    and port per environment — Windows, WSL distribution, Linux / macOS), its lock file, and
    the Claude Code sessions connected to it."""
    _svc(ctx).show_status()


@commands.command("claude.restart_bridge", title="Claude: Restart Bridge", is_enabled=_shown)
def restart_bridge(ctx: CommandContext) -> None:
    """Restart the current project's Claude Code bridge: drop its connections and listen
    again on the same port with the same token (rewriting the lock file), so the running
    Claude Code sessions reconnect. Use it when Claude Code reports the IDE as
    disconnected."""
    _svc(ctx).restart_bridge()


@commands.command(
    "claude.accept_diff", title="Claude: Accept Proposed Changes", is_enabled=_on_diff
)
def accept_diff(ctx: CommandContext) -> None:
    """Accept the changes shown in the active Claude Code diff tab: Claude Code writes the
    new content to the file (an open, unmodified tab of the file reloads)."""
    _svc(ctx).accept_active_diff()


@commands.command(
    "claude.reject_diff", title="Claude: Reject Proposed Changes", is_enabled=_on_diff
)
def reject_diff(ctx: CommandContext) -> None:
    """Reject the changes shown in the active Claude Code diff tab and close it; the file
    stays as it is and Claude Code is told the edit was rejected."""
    _svc(ctx).reject_active_diff()


@commands.command("claude.close_all_diffs", title="Claude: Close All Diff Tabs", is_enabled=_shown)
def close_all_diffs(ctx: CommandContext) -> None:
    """Close every Claude Code diff tab of this window; changes still waiting for a decision
    are rejected."""
    _svc(ctx).close_all_diffs()
