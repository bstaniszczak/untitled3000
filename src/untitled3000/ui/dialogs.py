"""Modal questions of the main window (one place, so tests can answer them).

Tests monkeypatch these functions; feature code calls them through the module
(``dialogs.ask_save_changes(...)``), never by importing the names directly.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

import wx

from untitled3000.core.fileops import save_prompt

TITLE = "Untitled 3000"

type SaveAnswer = Literal["save", "discard", "cancel"]
type DeletedAnswer = Literal["save_as", "close", "keep"]


def ask_save_changes(
    parent: wx.Window | None, names: list[str], *, verb: str = "Save changes to"
) -> SaveAnswer:
    """One batched Save / Don't Save / Cancel question for modified files."""
    dlg = wx.MessageDialog(
        parent, save_prompt(names, verb=verb), TITLE, wx.YES_NO | wx.CANCEL | wx.ICON_WARNING
    )
    dlg.SetYesNoCancelLabels("&Save", "&Don't Save", "Cancel")
    try:
        answer = dlg.ShowModal()
    finally:
        dlg.Destroy()
    if answer == wx.ID_YES:
        return "save"
    if answer == wx.ID_NO:
        return "discard"
    return "cancel"


def ask_save_path(parent: wx.Window | None, default_name: str, default_dir: str) -> Path | None:
    """Save As file dialog (None = cancelled)."""
    with wx.FileDialog(
        parent,
        "Save As",
        defaultFile=default_name,
        defaultDir=default_dir,
        style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
    ) as dlg:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return Path(dlg.GetPath())


def confirm(parent: wx.Window | None, message: str, *, action: str) -> bool:
    """Yes/No question with ``action`` on the Yes button; the default button is Cancel."""
    dlg = wx.MessageDialog(
        parent, message, TITLE, wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING | wx.CENTRE
    )
    dlg.SetYesNoLabels(action, "Cancel")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def ask_deleted_dirty(parent: wx.Window | None, names: list[str]) -> DeletedAnswer:
    """Deleted files still open with unsaved edits: Save As… / Close Without Saving / Keep."""
    if len(names) == 1:
        msg = f"{names[0]} was deleted, but its tab has unsaved changes."
    else:
        listed = "\n".join(f"  • {n}" for n in names[:15])
        msg = f"{len(names)} deleted files have unsaved changes:\n\n{listed}"
    msg += "\n\nKeep Open leaves the text in the tab (marked deleted); saving recreates the file."
    dlg = wx.MessageDialog(parent, msg, TITLE, wx.YES_NO | wx.CANCEL | wx.ICON_WARNING)
    dlg.SetYesNoCancelLabels("Save &As…", "&Close Without Saving", "&Keep Open")
    try:
        answer = dlg.ShowModal()
    finally:
        dlg.Destroy()
    if answer == wx.ID_YES:
        return "save_as"
    if answer == wx.ID_NO:
        return "close"
    return "keep"


def ask_name(
    parent: wx.Window | None, prompt: str, value: str, validate: Callable[[str], str]
) -> str | None:
    """A file / folder name (used when the item isn't shown in the file tree). Asks again
    while ``validate`` returns an error; None = cancelled."""
    message = prompt
    while True:
        dlg = wx.TextEntryDialog(parent, message, TITLE, value)
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return None
            value = dlg.GetValue()
        finally:
            dlg.Destroy()
        error = validate(value)
        if not error:
            return value
        message = f"{prompt}\n\n⚠ {error}"


type EnvAnswer = Literal["project", "plugin", "later"]


def ask_plugin_environment(
    parent: wx.Window | None, plugin: str, root: Path, missing: list[str], *, has_env: bool
) -> EnvAnswer:
    """A plugin with ``"env": "project"`` needs packages the project's environment lacks
    (or the project has none): install them there / use a private environment of the
    plugin / not now. The project's environment is never changed without this answer."""
    listed = "\n".join(f"  • {m}" for m in missing[:15])
    if has_env:
        msg = (
            f"The plugin {plugin} uses the Python environment of the project\n{root}\n"
            f"but these packages are not installed there:\n\n{listed}\n\n"
            "Install them into the project's environment, or give the plugin its own "
            "private environment (your project stays as it is)? The answer is remembered "
            "for this project."
        )
        style = wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
    else:
        msg = (
            f"The plugin {plugin} uses the Python environment of the project\n{root}\n"
            f"but the project has none (.venv). It needs:\n\n{listed}\n\n"
            "Give the plugin its own private environment? The answer is remembered for "
            "this project."
        )
        style = wx.YES_NO | wx.ICON_QUESTION
    dlg = wx.MessageDialog(parent, msg, TITLE, style)
    if has_env:
        dlg.SetYesNoCancelLabels(
            "&Install into the Project", "Use a &Private Environment", "&Not Now"
        )
    else:
        dlg.SetYesNoLabels("Use a &Private Environment", "&Not Now")
    try:
        answer = dlg.ShowModal()
    finally:
        dlg.Destroy()
    if has_env:
        return "project" if answer == wx.ID_YES else "plugin" if answer == wx.ID_NO else "later"
    return "plugin" if answer == wx.ID_YES else "later"
