"""Help: Create Tutorial Project… — pick a folder, copy the tutorial's sample project there
(``services/tutorial.py``: the files and a git history, in the background) and open it as the
project, with the tutorial next to it in the documentation tab."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import wx

from untitled3000 import platform
from untitled3000.core.async_bridge import run_async
from untitled3000.core.paths import docs_dir, normalize_path
from untitled3000.services import tutorial

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

TITLE = "Where should the tutorial project go?"
PAGE = "user/tutorial.md"


def initial_parent() -> Path:
    """Where the dialog starts: the Documents folder (else the home folder)."""
    docs = wx.StandardPaths.Get().GetDocumentsDir()
    return Path(docs) if docs and Path(docs).is_dir() else Path.home()


def pick_parent(window: MainFrame) -> Path | None:
    """The folder the project goes into (modal dialog); None when cancelled."""
    initial = initial_parent()
    try:
        return platform.pick_folder(window.GetHandle(), TITLE, initial)
    except platform.FolderPickerUnavailable:
        style = wx.DD_DEFAULT_STYLE | wx.DD_DIR_MUST_EXIST
        with wx.DirDialog(window, TITLE, defaultPath=str(initial), style=style) as dlg:
            return Path(dlg.GetPath()) if dlg.ShowModal() == wx.ID_OK else None


def create_project(window: MainFrame, parent: Path | None = None) -> None:
    """Copy the sample project into ``parent`` (asked when None) and open it."""
    if parent is None:
        parent = pick_parent(window)
        if parent is None:
            return
    app = window.app
    runner = app.git.runner if app.settings.get("git.enabled", True) else None
    window.set_status_message("Creating the tutorial project…", timeout=0)

    def done(result: tutorial.Created) -> None:
        if not window:
            return
        root = normalize_path(result.root)
        window.open_folder(root)
        window.open_docs(docs_dir() / PAGE)
        if result.git_error:
            log.warning("tutorial project without a git history: %s", result.git_error)
            window.show_error(
                f"Created {root} without a git history ({result.git_error}) — "
                "the Git chapter needs one"
            )
        else:
            window.set_status_message(f"Created the tutorial project in {root}", timeout=8)

    def failed(exc: BaseException) -> None:
        if window:
            window.show_error(f"Could not create the tutorial project in {parent}: {exc}")

    run_async(
        app.runtime,
        app.dispatcher,
        tutorial.create_tutorial_project(parent, runner),
        on_done=done,
        on_error=failed,
    )
