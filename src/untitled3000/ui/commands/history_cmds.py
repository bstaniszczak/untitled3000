"""Local history commands (``ui/history/``, ``docs/user/local-history.md``): the versions of
a file, restoring one, restoring a deleted file."""

from __future__ import annotations

from pathlib import Path

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _path_of(ctx: CommandContext, path: str | None) -> Path | None:
    """The file a command acts on: the ``path`` argument (the file tree's menu), the tab the
    menu was opened on, else the active tab's file."""
    if path:
        return Path(path)
    if ctx.target is not None:
        from untitled3000.ui.tab_ops import page_path

        return page_path(ctx.target)
    view = ctx.view
    return view.buffer.path if view is not None else None


def _history_diff_active(ctx: CommandContext) -> bool:
    return bool(ctx.keys.get("history_diff"))


@commands.command("history.show_file", title="Local History: Show File History")
def show_file(ctx: CommandContext, path: str | None = None) -> None:
    """List the saved versions of the file (the active tab's, the tab or tree item the menu
    was opened on; `path`), newest first, with when, why and how big. Enter compares the
    version with the file's current text in a diff tab; Ctrl+Enter restores it into the
    tab. Versions are kept on every save, before a reload after an outside change and
    before a Git discard (settings `history.*`)."""
    from untitled3000.ui.history import actions

    target = _path_of(ctx, path)
    if target is None:
        ctx.window.set_status_message("Local history: this tab has no file yet")
        return
    actions.show_file(ctx.window, target)


@commands.command(
    "history.restore_version",
    title="Local History: Restore This Version",
    is_enabled=_history_diff_active,
)
def restore_version(ctx: CommandContext) -> None:
    """Replace the text of the file's tab with the version shown in the active local history
    diff — one undo step; nothing is written to disk until you save. The file is opened
    first when it is not open."""
    from untitled3000.ui.history import actions

    actions.restore_active_diff(ctx.window)


@commands.command(
    "history.restore_hunk",
    title="Local History: Restore Hunk",
    is_enabled=_history_diff_active,
)
def restore_hunk(ctx: CommandContext) -> None:
    """Put the selected lines of the active local history diff — or, without a selection, the
    hunk at the cursor — back into the file's tab the way the stored version had them: one
    undo step, nothing is written to disk until you save. The diff page offers the same as
    *Restore hunk* / *Restore lines* buttons. Without the diff view (text diff tab) the hunk
    the caret is in is restored. The file is opened first when it is not open."""
    from untitled3000.ui.history import actions

    actions.restore_hunk(ctx.window)


@commands.command("history.restore_deleted", title="Local History: Restore Deleted File…")
def restore_deleted(ctx: CommandContext) -> None:
    """List the files of the project that have local history but are gone from disk (with
    when they were last seen); the one you choose opens as an unsaved tab bound to its
    old path — Save writes it back."""
    from untitled3000.ui.history import actions

    actions.show_deleted(ctx.window)
