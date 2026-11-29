"""Project switching (Ctrl+Alt+P) and closing the folder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from untitled3000.core.commands import CommandContext, CommandSet
from untitled3000.core.keymap import shortcut
from untitled3000.core.paths import classify_path, display_name
from untitled3000.ui.palette import QuickItem

commands = CommandSet(owner="builtin")


@commands.command("project.switch", title="Project: Switch Project…")
def switch(ctx: CommandContext, path: str | None = None) -> None:
    """Pick a recent project; the current one is saved (with unsaved tabs) and restored later."""
    w = ctx.window
    if path:
        if classify_path(path) == "remote":  # check it off the GUI thread first
            from untitled3000.ui import folder_picker

            folder_picker.open_folder_checked(w, path)  # → open_folder → workspace.switch
        else:
            w.workspace.switch(Path(path))
        return
    current = w.project_root
    # projects with running terminals / Claude Code are marked (ui/terminal)
    term = w.ext.get("terminal") if w.ext.has("terminal") else None
    items = [
        QuickItem(_label(p, term), str(p.parent), str(p))
        for p in ctx.app.recent_projects.items()
        if p != current and _maybe_dir(p)
    ]
    if not items:
        keys = shortcut(ctx.app.keymap, "project.open_folder", fallback=("ctrl+k", "ctrl+o"))
        w.set_status_message(f"No other recent projects — open one with {keys}")
        return
    w.quick_panel().show(
        items,
        lambda it: w.run_command("project.switch", {"path": it.payload}),
        placeholder="Switch to project…",
    )


def _label(p: Path, term: Any) -> str:
    badge = term.project_badge(p) if term is not None else ""
    return f"{display_name(p)}   {badge}" if badge else display_name(p)


def _maybe_dir(p: Path) -> bool:
    """Hide recent projects whose folder is gone — but only check local disks here: a stat on
    a WSL / network path can block the GUI thread for seconds (it even boots a stopped WSL
    distribution); those are checked when chosen."""
    return classify_path(p) == "remote" or p.is_dir()


@commands.command(
    "project.close_folder",
    title="Project: Close Folder",
    is_enabled=lambda c: c.window.project_root is not None,
)
def close_folder(ctx: CommandContext) -> None:
    """Save this project's session and go back to the scratch (no project) workspace."""
    ctx.window.workspace.switch(None)


@commands.command("project.remove_recent", title="Project: Remove from Recent Projects…")
def remove_recent(ctx: CommandContext, path: str | None = None) -> None:
    """Forget a project in the switcher list (its folder and session are not deleted)."""
    w = ctx.window
    app = ctx.app
    if path:
        app.recent_projects.remove(Path(path))
        app.recent_projects.save()
        return
    items = [QuickItem(display_name(p), str(p.parent), str(p)) for p in app.recent_projects.items()]
    w.quick_panel().show(
        items,
        lambda it: w.run_command("project.remove_recent", {"path": it.payload}),
        placeholder="Remove from recent projects…",
    )
