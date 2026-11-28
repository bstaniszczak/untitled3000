"""Questions the Docker debugging flow asks (small modal dialogs; tests monkeypatch them)."""

from __future__ import annotations

from collections.abc import Sequence

import wx

TITLE = "Debugging in a container"


def _ask(parent: wx.Window | None, message: str, yes: str, no: str) -> bool:
    dlg = wx.MessageDialog(
        parent, message, TITLE, wx.YES_NO | wx.YES_DEFAULT | wx.ICON_QUESTION | wx.CENTRE
    )
    dlg.SetYesNoLabels(yes, no)
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def ask_install_debugpy(parent: wx.Window | None, service: str) -> bool:
    """debugpy is missing in the image: install it into the debug container for this run?"""
    return _ask(
        parent,
        f'debugpy is not installed in the image of "{service}".\n\n'
        'The lasting fix: add "debugpy" to the image\'s requirements (e.g. requirements.txt '
        "or a dev dependency) and rebuild it.\n\n"
        'For now the debug container can run "pip install debugpy" every time it starts '
        "(needs network access; the image and your files stay unchanged).",
        "Install for this run",
        "Cancel",
    )


def ask_restore(parent: wx.Window | None, service: str) -> bool:
    """Debugging stopped: run the service normally again?"""
    return _ask(
        parent,
        f'"{service}" still runs in debug mode (debugpy listens on 127.0.0.1).\n\n'
        "Run it normally again (docker compose up -d without the debug override)?",
        "Run normally",
        "Keep debug mode",
    )


def show_notes(parent: wx.Window | None, heading: str, notes: Sequence[str]) -> None:
    """What the user should know about a new configuration (mappings that cannot work …)."""
    text = heading + "\n\n" + "\n".join(f"• {n}" for n in notes)
    wx.MessageBox(text, TITLE, wx.OK | wx.ICON_INFORMATION, parent)
