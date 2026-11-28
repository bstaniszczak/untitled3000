r"""Open Folder: the quick picker and the native folder dialog.

**Ctrl+K, Ctrl+O** shows the quick panel with the entries of
:func:`untitled3000.core.folder_choices.folder_choices` — *Browse…* first, then recent
projects, pinned roots and the Linux (WSL) distributions. The WSL entries are discovered in
the background (``wsl.exe``, :mod:`untitled3000.services.wsl`) and merged into the open panel
when they arrive; the last result is cached on the app so the next panel shows them at once.

*Browse…* opens the native picker (:func:`untitled3000.platform.pick_folder`, which shows the
Linux node), falling back to ``wx.DirDialog`` when it is unavailable. Every chosen folder is
checked (exists, is a directory) off the GUI thread before it is opened — WSL and network
folders can be slow, and the first access to a stopped distribution boots it.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000 import platform
from untitled3000.core.async_bridge import run_async
from untitled3000.core.folder_choices import FolderChoice, folder_choices, parse_pinned_roots
from untitled3000.core.paths import display_name, normalize_path
from untitled3000.core.wsl import Distro
from untitled3000.services import wsl as wsl_service
from untitled3000.ui.palette import QuickItem

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

LAST_FOLDER_KEY = "open_folder.last"  # GlobalState.misc: where Browse… opened a folder last
TITLE = "Open Folder"


# --- opening a chosen folder -----------------------------------------------------------------


def folder_exists(path: Path) -> bool:
    """Blocking check, run in the executor (tests replace it)."""
    try:
        return path.is_dir()
    except OSError:
        return False


def open_folder_checked(window: MainFrame, path: str | Path) -> None:
    """Open ``path`` as the project once a background check says it is a folder."""
    folder = normalize_path(path)
    app = window.app
    window.set_status_message(f"Opening {display_name(folder)}…", timeout=0)

    async def check() -> bool:
        return await asyncio.get_running_loop().run_in_executor(None, folder_exists, folder)

    def done(ok: bool) -> None:
        if not window:
            return
        if not ok:
            window.show_error(f"Folder not found: {folder}")
            return
        window.set_status_message("", timeout=0)
        window.open_folder(folder)

    def failed(exc: BaseException) -> None:
        if window:
            window.show_error(f"Cannot open {folder}: {exc}")

    run_async(app.runtime, app.dispatcher, check(), on_done=done, on_error=failed)


# --- Browse… ---------------------------------------------------------------------------------


def initial_folder(window: MainFrame) -> Path | None:
    """Where the folder dialog starts: the open project, else the last folder opened with it."""
    if window.project_root is not None:
        return window.project_root
    last = window.app.state.misc.get(LAST_FOLDER_KEY)
    return Path(last) if isinstance(last, str) and last else None


def wx_pick_folder(window: wx.Window, initial: Path | None) -> Path | None:
    """Fallback: wxWidgets' directory dialog (it hides the Linux / WSL node on Windows)."""
    style = wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST
    with wx.DirDialog(window, TITLE, defaultPath=str(initial or ""), style=style) as dlg:
        return Path(dlg.GetPath()) if dlg.ShowModal() == wx.ID_OK else None


def browse(window: MainFrame) -> None:
    """The native folder dialog (modal); the chosen folder is opened as the project."""
    initial = initial_folder(window)
    try:
        chosen = platform.pick_folder(window.GetHandle(), TITLE, initial)
    except platform.FolderPickerUnavailable as e:
        log.info("native folder picker unavailable (%s); using wx.DirDialog", e)
        chosen = wx_pick_folder(window, initial)
    if chosen is None:
        return
    window.app.state.misc[LAST_FOLDER_KEY] = str(normalize_path(chosen))
    open_folder_checked(window, chosen)


# --- the quick picker ------------------------------------------------------------------------


def quick_item(choice: FolderChoice) -> QuickItem:
    if choice.kind == "browse":
        return QuickItem(choice.title, "folder dialog: drives, network, Linux", choice)
    text = choice.title
    if choice.kind != "wsl":  # WSL titles already say where they lead
        text = f"{choice.title} — {choice.path}"
    hint = f"{choice.section} · {choice.note}" if choice.note else choice.section
    return QuickItem(text, hint, choice)


def show_picker(window: MainFrame) -> None:
    """The Open Folder quick panel (see the module docstring)."""
    app = window.app
    settings = app.settings
    recent = app.recent_projects.items()
    pinned = parse_pinned_roots(settings.get("projects.pinned_roots", []))
    wsl_enabled = bool(settings.get("projects.wsl.enabled", True))

    def items(distros: list[Distro]) -> list[QuickItem]:
        choices = folder_choices(
            recent=recent,
            pinned=pinned,
            distros=distros if wsl_enabled else (),
            current=window.project_root,
        )
        return [quick_item(c) for c in choices]

    panel = window.quick_panel()

    def on_select(item: QuickItem) -> None:
        choice: FolderChoice = item.payload
        if choice.path is None:
            window.run_command("project.browse_folder")
        else:
            window.run_command("project.open_folder", {"path": str(choice.path)})

    panel.show(items(app.wsl_distros), on_select, placeholder="Open folder…")
    if not wsl_enabled:
        return
    include = _str_list(settings.get("projects.wsl.include_distros", []))

    def found(distros: list[Distro]) -> None:
        app.wsl_distros = distros
        panel.replace_items(items(distros), owner=on_select)

    def failed(exc: BaseException) -> None:
        log.warning("WSL discovery failed: %s", exc)

    run_async(
        app.runtime,
        app.dispatcher,
        wsl_service.list_distros(include=include),
        on_done=found,
        on_error=failed,
    )


def _str_list(v: Any) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
