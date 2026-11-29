"""Project / sidebar commands."""

from __future__ import annotations

from pathlib import Path

from untitled3000.core.commands import CommandContext, CommandSet

commands = CommandSet(owner="builtin")


def _has_project(ctx: CommandContext) -> bool:
    return ctx.window.sidebar is not None


@commands.command("project.open_folder", title="Project: Open Folder…")
def open_folder(ctx: CommandContext, path: str | None = None) -> None:
    """Open a folder as the project. Without a path: a quick list with **Browse…** (the
    system folder dialog, incl. Linux / WSL), recent projects, pinned roots
    (``projects.pinned_roots``) and the WSL distributions. The folder is checked in the
    background before it opens (WSL and network folders can be slow)."""
    from untitled3000.ui import folder_picker

    if path:
        folder_picker.open_folder_checked(ctx.window, path)
    else:
        folder_picker.show_picker(ctx.window)


@commands.command("project.browse_folder", title="Project: Open Folder with Dialog…")
def browse_folder(ctx: CommandContext) -> None:
    r"""Choose the project folder in the system folder dialog: drives, network shares and
    **Linux** (WSL distributions, ``\\wsl.localhost\<distro>``)."""
    from untitled3000.ui import folder_picker

    folder_picker.browse(ctx.window)


@commands.command(
    "project.open_settings",
    title="Project: Open Project Settings",
    is_enabled=lambda c: c.window.project_root is not None,
)
def open_project_settings(ctx: CommandContext) -> None:
    """Open the project's `.untitled/project.json` (name, exclude, python, settings,
    syntax, terminal, micropython, docker). When it does not exist yet it is created with a
    commented template listing every key — with a `"docker"` section when the project has
    a compose file. Saving it applies it at once."""
    from untitled3000.ui.project_settings import open_project_settings as open_settings

    open_settings(ctx.window)


def _reindex(ctx: CommandContext, folder: Path | None) -> None:
    idx = ctx.window.project_index
    if idx is not None:
        idx.build(folder)  # Goto Anything sees the same rescan


def _selected_folder(ctx: CommandContext) -> Path | None:
    sb = ctx.window.sidebar
    p = sb.selected_path()
    if p is None or p == sb.root:
        return None
    return p if p.is_dir() else p.parent


def refresh(ctx: CommandContext) -> None:
    """Rescan the whole project tree and file index (independent of the file watcher)."""
    sb = ctx.window.sidebar
    sb.refresh_folder(sb.root)
    _reindex(ctx, None)


commands.command("project.refresh", title="Project: Refresh", is_enabled=_has_project)(refresh)


@commands.command(
    "sidebar.refresh_folder", title="Sidebar: Refresh Folder", is_enabled=_has_project
)
def refresh_folder(ctx: CommandContext, path: str | None = None) -> None:
    """Rescan a folder recursively (default: the folder selected in the tree), incl. the
    Goto Anything index for it."""
    folder = Path(path) if path else _selected_folder(ctx)
    ctx.window.sidebar.refresh_folder(folder)
    _reindex(ctx, folder)


@commands.command("sidebar.refresh_selected", is_enabled=_has_project)
def refresh_selected(ctx: CommandContext) -> None:
    """F5 in the sidebar: the selected folder, or the whole project on the root."""
    folder = _selected_folder(ctx)
    ctx.window.sidebar.refresh_folder(folder)
    _reindex(ctx, folder)


@commands.command(
    "view.toggle_sidebar",
    title="View: Toggle Files Pane",
    is_checked=lambda c: c.window.panes.is_shown("files"),
)
def toggle_sidebar(ctx: CommandContext) -> None:
    """Show/hide the Files pane (file tree). Drag its title to dock it elsewhere or float it."""
    ctx.window.panes.toggle("files")


@commands.command("sidebar.focus", title="View: Focus Files Pane", is_enabled=_has_project)
def focus_sidebar(ctx: CommandContext) -> None:
    """Show the Files pane and move keyboard focus to the file tree."""
    w = ctx.window
    w.show_sidebar(True)
    w.sidebar.tree.SetFocus()


@commands.command("view.reset_layout", title="View: Reset Pane Layout")
def reset_layout(ctx: CommandContext) -> None:
    """Put all panes back to the default layout: in a project, your default layout (the one
    of the window without a project); without a project, the built-in one."""
    w = ctx.window
    if w.project_root is None:
        w.panes.load(w.panes.builtin_default)
        w.layout_keeper.write_global_default()
    else:
        w.panes.load(None)
    w.after_layout_change()


@commands.command("view.reset_default_layout", title="View: Reset Default Pane Layout")
def reset_default_layout(ctx: CommandContext) -> None:
    """Forget your default pane layout (the one new projects start with) and go back to the
    built-in one. Projects that have their own layout keep it."""
    w = ctx.window
    w.layout_keeper.write_global_default(w.panes.builtin_default or "")
    w.panes.global_default = None
    if w.project_root is None:
        w.panes.load(None)
        w.layout_keeper.baseline()
        w.after_layout_change()
    w.set_status_message("Default pane layout reset")
