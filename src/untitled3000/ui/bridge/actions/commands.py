"""Claude actions commands: ask about the code at the caret, run a prompt preset, mention
the selection (``ui/bridge/actions/actions.py``); the installation check
(``ui/bridge/presence.py``). Every ``claude.*`` command except the check is unavailable
(not in the palette) while the window hides the Claude integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.ui.bridge.presence import SERVICE, claude_shown

if TYPE_CHECKING:
    from untitled3000.ui.bridge.actions.actions import ClaudeActions

commands = CommandSet(owner="builtin")


def _actions(ctx: CommandContext) -> ClaudeActions:
    return ctx.window.ext.get("claude_actions")


def _shown(ctx: CommandContext) -> bool:
    return claude_shown(ctx.window)


def _has_view(ctx: CommandContext) -> bool:
    return ctx.view is not None and claude_shown(ctx.window)


@commands.command("claude.ask", title="Claude: Ask Claude…", is_enabled=_has_view)
def ask(ctx: CommandContext, text: str | None = None) -> None:
    """Open the prompt box at the bottom of the editor area about the code at the caret —
    the selection, else the function / method / class around the caret (language server
    symbols, else the Python / Markdown outline), else the line — prefilled with
    `claude.ask_template` (or `text`). Enter sends it to the project's Claude Code running
    in the terminal and submits it — one prompt that starts with Claude Code's own file
    reference `@path#L12-30` (setting `claude.reference`); Escape cancels, Up / Down recall
    earlier prompts. While Claude Code is busy the prompt waits (status bar: click to
    cancel); when its input already holds text you choose: replace, append or cancel."""
    _actions(ctx).ask(ctx.view, text)


@commands.command("claude.run_preset", title="Claude: Run Prompt Preset…", is_enabled=_has_view)
def run_preset(ctx: CommandContext, name: str | None = None) -> None:
    """Send the prompt preset `name` (setting `claude.prompt_presets`, e.g. "Explain this",
    "Write tests") about the code at the caret to the project's Claude Code; without `name`
    pick the preset from a list. Also in the editor's right-click menu under Claude."""
    _actions(ctx).run_preset(ctx.view, name)


@commands.command(
    "claude.mention_selection",
    title="Claude: Mention Selection in Claude Code",
    is_enabled=_has_view,
)
def mention_selection(ctx: CommandContext) -> None:
    """Add the selected lines (without a selection: the symbol or line at the caret) of
    this file to Claude Code's prompt as context (an at-mention through the IDE bridge),
    without typing anything — then write the question in Claude Code yourself."""
    _actions(ctx).mention(ctx.view)


@commands.command(
    "claude.choose_target", title="Claude: Choose Claude Code Terminal…", is_enabled=_shown
)
def choose_target(ctx: CommandContext) -> None:
    """With several Claude Code terminals in the project: pick the one that gets the
    editor's selection, at-mentions and the Claude actions (the active one; focusing a
    Claude Code terminal also makes it active). The status bar shows it as
    "→ Claude Code in t2"."""
    _actions(ctx).choose_target()


@commands.command(
    "claude.cancel_waiting_prompt", title="Claude: Cancel Waiting Prompt", is_enabled=_shown
)
def cancel_waiting_prompt(ctx: CommandContext) -> None:
    """Drop the prompt that waits for a busy Claude Code (shown in the status bar as
    "1 prompt waiting for Claude Code — click to cancel"); nothing is typed."""
    _actions(ctx).cancel_waiting()


@commands.command("claude.check_installation", title="Claude: Check Installation")
def check_installation(ctx: CommandContext) -> None:
    """Look for Claude Code where this project's Claude Code terminal would start it (the
    profile of `terminal.claude_profile`, its `command`): on `PATH`, or inside the project's
    WSL distribution through your login shell — without running it. The status bar says
    where it was found, or that it is missing and how to install it. With `claude.enabled`
    set to `"auto"` the answer shows or hides the Claude menu, commands, terminal profile
    and status bar fields (this check runs on its own after startup, a project switch and
    changes of the profile settings)."""
    ctx.window.ext.get(SERVICE).check(report=True)
