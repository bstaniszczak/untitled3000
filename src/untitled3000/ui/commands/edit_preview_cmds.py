"""Edit Preview commands (``ui/lsp/edit_preview.py``): the pane that shows an edit of several
files (a rename, a code action, a language server's own edit) before it is applied."""

from __future__ import annotations

from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _pane(ctx: CommandContext) -> Any:  # ui.lsp.edit_preview.EditPreviewPane
    return ctx.window.edit_preview


def _pending(ctx: CommandContext) -> bool:
    return bool(_pane(ctx).pending)


@commands.command(
    "view.toggle_edit_preview",
    title="View: Toggle Edit Preview Pane",
    is_checked=lambda c: c.window.panes.is_shown("edit_preview"),
)
def toggle_edit_preview(ctx: CommandContext) -> None:
    """Show/hide the Edit Preview pane. It opens by itself when an edit of several files
    arrives; hiding it while an edit waits there cancels that edit."""
    pane = _pane(ctx)
    if ctx.window.panes.is_shown("edit_preview") and pane.pending:
        pane.cancel_pending()
        return
    ctx.window.panes.toggle("edit_preview")
    ctx.window.after_layout_change()


@commands.command("edit_preview.apply", title="Edit Preview: Apply", is_enabled=_pending)
def apply(ctx: CommandContext) -> None:
    """Apply the edit shown in the Edit Preview pane to the checked files. If a file changed
    since the preview was made, nothing is changed and the pane says which (then Refresh)."""
    _pane(ctx).apply()


@commands.command("edit_preview.cancel", title="Edit Preview: Cancel", is_enabled=_pending)
def cancel(ctx: CommandContext) -> None:
    """Close the Edit Preview pane without changing anything (a language server that asked
    for the edit is told it was not applied)."""
    _pane(ctx).cancel()


@commands.command(
    "edit_preview.select_all", title="Edit Preview: Select All Files", is_enabled=_pending
)
def select_all(ctx: CommandContext) -> None:
    """Check every file of the edit shown in the Edit Preview pane."""
    _pane(ctx).select_all(True)


@commands.command(
    "edit_preview.select_none", title="Edit Preview: Select No Files", is_enabled=_pending
)
def select_none(ctx: CommandContext) -> None:
    """Uncheck every file of the edit shown in the Edit Preview pane (Apply then needs at
    least one checked)."""
    _pane(ctx).select_all(False)


@commands.command(
    "edit.undo_multi_file_edit",
    title="Edit: Undo Last Multi-File Edit",
    is_enabled=lambda c: c.window.edit_preview.applied is not None,
)
def undo_multi_file_edit(ctx: CommandContext) -> None:
    """Undo the last edit of several files that was applied from the Edit Preview (a rename,
    a code action, a language server's edit), in all its files at once — also offered in the
    status bar right after it. It goes ahead only if **nothing it touched changed since**:
    open tabs must not have been typed in, files written on disk must still hold the
    written bytes; otherwise nothing is undone and the status bar lists the changed files.
    Open tabs take their one undo step, files written on disk get their old content back
    (all or nothing). A file that was not open when the edit ran but is a tab now is put
    back in the tab as one undo step and left modified — save it to write the old text.
    Only the last such edit is remembered; it is forgotten when you switch the project or
    close the window. Ctrl+Z in a single tab stays per tab."""
    from untitled3000.ui.lsp.edit_undo import undo_last

    undo_last(ctx.window)
