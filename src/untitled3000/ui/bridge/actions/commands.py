"""Claude actions commands: ask about the code at the caret, run a prompt preset, mention
the selection (``ui/bridge/actions/actions.py``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from untitled3000.core.commands import CommandContext, CommandSet

if TYPE_CHECKING:
    from untitled3000.ui.bridge.actions.actions import ClaudeActions

commands = CommandSet(owner="builtin")


def _actions(ctx: CommandContext) -> ClaudeActions:
    return ctx.window.ext.get("claude_actions")


def _has_view(ctx: CommandContext) -> bool:
    return ctx.view is not None


@commands.command("claude.ask", title="Claude: Ask Claude…", is_enabled=_has_view)
def ask(ctx: CommandContext, text: str | None = None) -> None:
    """Open the prompt box at the bottom of the editor area about the code at the caret —
    the selection, else the function / method / class around the caret (language server
    symbols, else the Python / Markdown outline), else the line — prefilled with
    `claude.ask_template` (or `text`). Enter sends it to the project's Claude Code running
    in the terminal (with the code's file and lines as an at-mention), Escape cancels,
    Up / Down recall earlier prompts."""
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
