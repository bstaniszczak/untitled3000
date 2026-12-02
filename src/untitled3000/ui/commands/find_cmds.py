"""Find / replace commands (the panel lives in ui/find_panel.py)."""

from __future__ import annotations

from untitled3000.core import selection
from untitled3000.core.commands import CommandContext, CommandSet, has_view

commands = CommandSet(owner="builtin")


@commands.command("find.show", title="Find: Find…", is_enabled=has_view)
def show(ctx: CommandContext, replace: bool = False) -> None:
    """Open the find panel (with the selection as the query)."""
    ctx.window.dock_find_panel()  # in the window the user works in
    ctx.window.find_panel.open(replace=replace)


@commands.command("find.show_replace", title="Find: Replace…", is_enabled=has_view)
def show_replace(ctx: CommandContext) -> None:
    """Open the find panel with the replace field."""
    ctx.window.dock_find_panel()  # in the window the user works in
    ctx.window.find_panel.open(replace=True)


@commands.command("find.in_files", title="Find: Find in Files…")
def in_files(ctx: CommandContext, where: str | None = None) -> None:
    """Search the project (or the folders / globs typed in Where); results in a pane."""
    ctx.window.dock_find_panel()
    panel = ctx.window.find_panel
    if where is not None:
        panel.where_text.ChangeValue(where)
    panel.open(files=True)


@commands.command("find.next_result", title="Find: Next Result (Find in Files)")
def next_result(ctx: CommandContext) -> None:
    """F4: open the next Find in Files result."""
    ctx.window.find_results.step(1)


@commands.command("find.prev_result", title="Find: Previous Result (Find in Files)")
def prev_result(ctx: CommandContext) -> None:
    """Shift+F4: open the previous Find in Files result."""
    ctx.window.find_results.step(-1)


@commands.command(
    "view.toggle_find_results",
    title="View: Toggle Find Results Pane",
    is_checked=lambda c: c.window.panes.is_shown("find_results"),
)
def toggle_find_results(ctx: CommandContext) -> None:
    """Show/hide the Find Results pane."""
    ctx.window.panes.toggle("find_results")


@commands.command("find.next", title="Find: Find Next", is_enabled=has_view)
def find_next(ctx: CommandContext) -> None:
    """F3: go to the next match of the find panel's query."""
    ctx.window.find_panel.find_next(forward=True)


@commands.command("find.prev", title="Find: Find Previous", is_enabled=has_view)
def find_prev(ctx: CommandContext) -> None:
    """Shift+F3: go to the previous match of the find panel's query."""
    ctx.window.find_panel.find_next(forward=False)


def _find_under(ctx: CommandContext, *, forward: bool) -> None:
    v = ctx.view
    panel = ctx.window.find_panel
    start, end = v.GetSelectionStart(), v.GetSelectionEnd()
    if start == end:
        w = selection.word_at(v.GetTextRaw(), v.GetCurrentPos())
        if w is None:
            return
        start, end = w
        panel.word.SetValue(True)
    else:
        panel.word.SetValue(False)
    panel.case.SetValue(True)
    panel.regex.SetValue(False)
    panel.find_text.ChangeValue(v.GetTextRange(start, end))
    v.set_selections([(start, end)])
    panel.refresh()
    panel.find_next(forward=forward)


@commands.command("find.find_under", title="Find: Find Next Under Caret", kind="text")
def find_under(ctx: CommandContext) -> None:
    """Ctrl+F3: search for the word under the caret / the selection."""
    _find_under(ctx, forward=True)


@commands.command("find.find_under_prev", title="Find: Find Previous Under Caret", kind="text")
def find_under_prev(ctx: CommandContext) -> None:
    """Ctrl+Shift+F3: like Find Next Under Caret, but backwards."""
    _find_under(ctx, forward=False)


@commands.command(
    "find.close", title="Find: Close Panel", is_enabled=lambda c: c.window.find_panel.IsShown()
)
def close(ctx: CommandContext) -> None:
    """Close the find panel and clear match highlights."""
    ctx.window.find_panel.close()
