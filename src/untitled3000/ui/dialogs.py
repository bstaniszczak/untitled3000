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
type LossyAnswer = Literal["save", "reopen", "cancel"]


def owner(parent: wx.Window | None) -> wx.Window | None:
    """The window a dialog belongs to. For an editor window that is the one the user works
    in: a floating window when its editor area is the active one (``dialog_parent``)."""
    pick = getattr(parent, "dialog_parent", None)
    chosen = pick() if callable(pick) else parent
    return chosen if isinstance(chosen, wx.Window) else parent


def ask_save_changes(
    parent: wx.Window | None, names: list[str], *, verb: str = "Save changes to"
) -> SaveAnswer:
    """One batched Save / Don't Save / Cancel question for modified files."""
    dlg = wx.MessageDialog(
        owner(parent), save_prompt(names, verb=verb), TITLE, wx.YES_NO | wx.CANCEL | wx.ICON_WARNING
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


def ask_save_lossy(
    parent: wx.Window | None, name: str, encoding: str, suggestion: str
) -> LossyAnswer:
    """Saving a file whose undecodable bytes were replaced by U+FFFD on load: Save Anyway /
    Reopen with Encoding… / Cancel (the default). ``suggestion``: an encoding that decodes
    the file without loss ("" = none known)."""
    msg = (
        f"{name} contains bytes that are not valid {encoding}; the editor shows them as "
        "\ufffd.\n\nSaving writes \ufffd in their place: the original bytes are lost."
    )
    if suggestion:
        msg += f"\n\nThe file reads without errors as {suggestion}: reopen it with that encoding."
    dlg = wx.MessageDialog(
        owner(parent), msg, TITLE, wx.YES_NO | wx.CANCEL | wx.CANCEL_DEFAULT | wx.ICON_WARNING
    )
    dlg.SetYesNoCancelLabels("Save &Anyway", "&Reopen with Encoding…", "Cancel")
    try:
        answer = dlg.ShowModal()
    finally:
        dlg.Destroy()
    if answer == wx.ID_YES:
        return "save"
    if answer == wx.ID_NO:
        return "reopen"
    return "cancel"


def ask_save_path(parent: wx.Window | None, default_name: str, default_dir: str) -> Path | None:
    """Save As file dialog (None = cancelled)."""
    with wx.FileDialog(
        owner(parent),
        "Save As",
        defaultFile=default_name,
        defaultDir=default_dir,
        style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
    ) as dlg:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return Path(dlg.GetPath())


def ask_file_paths(
    parent: wx.Window | None,
    *,
    title: str,
    mode: Literal["save", "open"],
    folder: str,
    name: str,
    wildcard: str,
    multiple: bool,
) -> tuple[list[str], int] | None:
    """A plugin's file dialog (``window.save_file_dialog`` / ``open_file_dialog``): the
    chosen paths and the index of the chosen filter, or None = cancelled. ``wildcard`` ""
    = every file."""
    if mode == "save":
        style = wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT
    else:
        style = wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | (wx.FD_MULTIPLE if multiple else 0)
    with wx.FileDialog(
        owner(parent),
        title,
        defaultDir=folder,
        defaultFile=name,
        wildcard=wildcard or "*",
        style=style,
    ) as dlg:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        paths = list(dlg.GetPaths()) if mode == "open" else [dlg.GetPath()]
        return paths, dlg.GetFilterIndex()


def inform(parent: wx.Window | None, message: str, *, error: bool = False) -> None:
    """A message with an OK button (an information or an error icon)."""
    icon = wx.ICON_ERROR if error else wx.ICON_INFORMATION
    dlg = wx.MessageDialog(owner(parent), message, TITLE, wx.OK | icon | wx.CENTRE)
    try:
        dlg.ShowModal()
    finally:
        dlg.Destroy()


def confirm(parent: wx.Window | None, message: str, *, action: str) -> bool:
    """Yes/No question with ``action`` on the Yes button; the default button is Cancel."""
    dlg = wx.MessageDialog(
        owner(parent), message, TITLE, wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING | wx.CENTRE
    )
    dlg.SetYesNoLabels(action, "Cancel")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def ask_trust_folder(parent: wx.Window | None, folder: str, reasons: list[str]) -> bool:
    """ "Trust this folder?" (:mod:`untitled3000.ui.trust`): what the folder would run,
    Trust Folder / Keep Restricted (the default). True = trust it."""
    listed = "\n".join(f"  • {r}" for r in reasons) or "  • (nothing yet)"
    message = (
        f"Do you trust the authors of the files in this folder?\n\n{folder}\n\n"
        "The folder chooses programs the editor would run for it:\n"
        f"{listed}\n\n"
        "Trust Folder: the editor uses them, now and next time "
        "(Project: Stop Trusting This Folder undoes it).\n"
        "Keep Restricted: the editor runs only its own choices (programs on PATH, the tools "
        "it brings) and lists what it ignores in the Problems pane; Project: Trust This "
        "Folder trusts it later."
    )
    dlg = wx.MessageDialog(
        owner(parent),
        message,
        f"{TITLE} — Trust this folder?",
        wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING | wx.CENTRE,
    )
    dlg.SetYesNoLabels("&Trust Folder", "&Keep Restricted")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def ask_replace_history(parent: wx.Window | None, index: Path, aside: str) -> bool:
    """The local history stored in a project's folder is damaged: Replace (True) moves it
    aside as ``aside`` and starts a new one; Keep and use my data folder (also when the
    dialog is closed) leaves the file as it is."""
    message = (
        f"The local history stored in this project's folder ({index.parent}) is damaged "
        "and cannot be read.\n\n"
        "Replace it with a new, empty one? The damaged file is kept next to it as "
        f"{aside}.\n\n"
        "Keep and use my data folder: nothing in the project's folder is changed; versions "
        "go to your data folder until the editor is restarted."
    )
    dlg = wx.MessageDialog(
        owner(parent),
        message,
        f"{TITLE} — Damaged local history",
        wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING | wx.CENTRE,
    )
    dlg.SetYesNoLabels("&Replace", "&Keep and use my data folder")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def ask_secret(
    parent: wx.Window | None,
    title: str,
    message: str,
    *,
    plugin: str,
    remember: bool,
    can_remember: bool,
    note: str,
) -> tuple[str, bool] | None:
    """A plugin's password dialog (``ctx.secrets.prompt``): which plugin asks, ``message``,
    a masked text field and *Remember in the system keychain* (disabled without a store;
    ``note`` says where values go). ``(value, remember)``, or None = cancelled."""
    dlg = wx.Dialog(owner(parent), title=title or TITLE, style=wx.DEFAULT_DIALOG_STYLE)
    try:
        sizer = wx.BoxSizer(wx.VERTICAL)
        who = wx.StaticText(dlg, label=f"The plugin {plugin} asks:")
        who.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        sizer.Add(who, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        if message:
            text = wx.StaticText(dlg, label=message)
            text.Wrap(dlg.FromDIP(420))
            sizer.Add(text, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        field = wx.TextCtrl(dlg, style=wx.TE_PASSWORD, size=dlg.FromDIP(wx.Size(380, -1)))
        sizer.Add(field, 0, wx.EXPAND | wx.ALL, 12)
        box = wx.CheckBox(dlg, label="Remember in the system keychain")
        box.SetValue(remember and can_remember)
        box.Enable(can_remember)
        sizer.Add(box, 0, wx.LEFT | wx.RIGHT, 12)
        if note:
            hint = wx.StaticText(dlg, label=note)
            hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
            hint.Wrap(dlg.FromDIP(420))
            sizer.Add(hint, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        buttons = dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        sizer.Add(buttons, 0, wx.EXPAND | wx.ALL, 12)
        dlg.SetSizerAndFit(sizer)
        dlg.CentreOnParent()
        field.SetFocus()
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return field.GetValue(), bool(box.GetValue()) and can_remember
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
    dlg = wx.MessageDialog(owner(parent), msg, TITLE, wx.YES_NO | wx.CANCEL | wx.ICON_WARNING)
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
        dlg = wx.TextEntryDialog(owner(parent), message, TITLE, value)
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
    dlg = wx.MessageDialog(owner(parent), msg, TITLE, style)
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
