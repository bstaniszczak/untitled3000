"""Tab commands (tab context menu, palette): close this / others / to the right / unmodified /
with deleted files; copy the file name / full path; move to a new window / the main window.
Logic in ui/tab_ops.py.

The tab context menu passes the clicked tab as ``CommandContext.target`` (in any editor
area); ``index`` = a page index in the active area's tabs (key bindings, plugins); without
either the commands act on the active tab. "Others" / "to the right" / "unmodified" /
"deleted" stay inside the active tab's group (one tab bar of a split editor area).
"""

from __future__ import annotations

from collections.abc import Callable

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.ui import tab_ops

commands = CommandSet(owner="builtin")


def _has_tab(ctx: CommandContext) -> bool:
    """A tab to act on: the clicked one (tab menu), else the active area's."""
    return tab_ops.target_page(ctx.window, None, ctx.target) is not None


def _enabled(kind: tab_ops.CloseKind) -> Callable[[CommandContext], bool]:
    """Enabled when the active tab's group has tabs to close. The tab context menu
    (source ``context_menu``) decided for the clicked tab already."""

    def check(ctx: CommandContext) -> bool:
        return ctx.source == "context_menu" or bool(tab_ops.candidates(ctx.window, kind))

    return check


@commands.command("tab.close", title="Tab: Close Tab", is_enabled=_has_tab)
def close(ctx: CommandContext, index: int | None = None) -> None:
    """Close the tab (the clicked one from the tab menu, else the active one); asks to save
    if it is modified. Also closes the documentation tab."""
    tab_ops.run(ctx.window, "close", index, ctx.target)


@commands.command("tab.close_others", title="Tab: Close Other Tabs", is_enabled=_enabled("others"))
def close_others(ctx: CommandContext, index: int | None = None) -> None:
    """Close every other tab of the tab's group; one question about all modified ones
    (Save / Don't Save / Cancel)."""
    tab_ops.run(ctx.window, "others", index, ctx.target)


@commands.command(
    "tab.close_right", title="Tab: Close Tabs to the Right", is_enabled=_enabled("right")
)
def close_right(ctx: CommandContext, index: int | None = None) -> None:
    """Close the tabs to the right of the tab (in its group); one question about all
    modified ones."""
    tab_ops.run(ctx.window, "right", index, ctx.target)


@commands.command(
    "tab.close_unmodified",
    title="Tab: Close Unmodified Tabs",
    is_enabled=_enabled("unmodified"),
)
def close_unmodified(ctx: CommandContext, index: int | None = None) -> None:
    """Close the tabs of the group that have no unsaved changes (modified tabs stay open;
    no questions)."""
    tab_ops.run(ctx.window, "unmodified", index, ctx.target)


@commands.command(
    "tab.close_with_deleted_files",
    title="Tab: Close Tabs With Deleted Files",
    is_enabled=_enabled("deleted"),
)
def close_with_deleted_files(ctx: CommandContext, index: int | None = None) -> None:
    """Close the group's tabs whose file was deleted on disk (marked "(deleted)"). Each file
    is checked again first: one that is back keeps its tab. Modified tabs ask once
    (Save recreates the file)."""
    tab_ops.run(ctx.window, "deleted", index, ctx.target)


def _has_file(ctx: CommandContext) -> bool:
    """A saved file in the target tab: the clicked one (tab menu), else the active one. An
    ``index`` argument from a menu is checked by the command itself (no file: a message)."""
    if ctx.target is None and ctx.source == "context_menu":
        return True
    return tab_ops.page_path(tab_ops.target_page(ctx.window, None, ctx.target)) is not None


@commands.command("tab.copy_file_name", title="Tab: Copy File Name", is_enabled=_has_file)
def copy_file_name(ctx: CommandContext, index: int | None = None) -> None:
    """Copy the tab's file name (without its folder) to the clipboard (the clicked tab from
    the tab menu, else the active one)."""
    tab_ops.copy(ctx.window, "name", index, ctx.target)


@commands.command("tab.copy_path", title="Tab: Copy Full Path", is_enabled=_has_file)
def copy_path(ctx: CommandContext, index: int | None = None) -> None:
    """Copy the full path of the tab's file to the clipboard (the clicked tab from the tab
    menu, else the active one)."""
    tab_ops.copy(ctx.window, "path", index, ctx.target)


def _can_move(kind: tab_ops.MoveKind) -> Callable[[CommandContext], bool]:
    def check(ctx: CommandContext) -> bool:
        return tab_ops.can_move(ctx.window, kind, None, ctx.target)

    return check


@commands.command(
    "tab.move_to_new_window",
    title="Tab: Move to New Window",
    is_enabled=_can_move("new_window"),
)
def move_to_new_window(ctx: CommandContext, index: int | None = None) -> None:
    """Move the tab (the clicked one from the tab menu, else the active one) into a new
    floating window, with its unsaved changes, undo history, carets and scroll position.
    Not the only tab of a floating window; tabs can also be dragged out of every window."""
    tab_ops.move_to_window(ctx.window, "new_window", index, ctx.target)


@commands.command(
    "tab.move_to_main_window",
    title="Tab: Move to Main Window",
    is_enabled=_can_move("main_window"),
)
def move_to_main_window(ctx: CommandContext, index: int | None = None) -> None:
    """Move a tab of a floating window back to the main window (its active tab group). A
    floating window closes once its last tab has left; closing it moves every tab back."""
    tab_ops.move_to_window(ctx.window, "main_window", index, ctx.target)
