"""Goto Anything (Ctrl+P)."""

from __future__ import annotations

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


@commands.command("goto.anything", title="Goto: Anything…")
def goto_anything(ctx: CommandContext, initial: str = "") -> None:
    """Ctrl+P: open a project file by fuzzy name; `:N` jumps to a line, `name:N` to a line in
    a file. Moving through the results previews them; Esc returns to where you were."""
    from untitled3000.ui.goto_anything import GotoAnything

    w = ctx.window
    if getattr(w, "goto", None) is None:
        w.goto = GotoAnything(w)
    w.goto.show(initial)
