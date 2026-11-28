"""Small modal questions of the git UI (one place, so tests can answer them)."""

from __future__ import annotations

import wx


def confirm(parent: wx.Window | None, message: str, *, action: str = "Discard") -> bool:
    """Yes/No question with ``action`` on the Yes button (default: No)."""
    dlg = wx.MessageDialog(
        parent, message, "Git", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING | wx.CENTRE
    )
    dlg.SetYesNoLabels(action, "Cancel")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def ask_text(parent: wx.Window | None, prompt: str, value: str = "") -> str | None:
    """One line of text (None = cancelled)."""
    dlg = wx.TextEntryDialog(parent, prompt, "Git", value)
    try:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return dlg.GetValue().strip() or None
    finally:
        dlg.Destroy()
