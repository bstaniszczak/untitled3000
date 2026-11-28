"""Small modal dialogs of the debugger UI (one module, so tests can answer them)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import wx

TITLE = "Debug"
type Field = Literal["condition", "hit_condition", "log_message"]


@dataclass(frozen=True)
class BreakpointEdit:
    condition: str = ""
    hit_condition: str = ""
    log_message: str = ""


def edit_breakpoint(
    parent: wx.Window | None,
    location: str,
    current: BreakpointEdit,
    *,
    focus: Field = "condition",
) -> BreakpointEdit | None:
    """Condition / hit count / log message of a breakpoint (None = cancelled)."""
    dlg = wx.Dialog(parent, title=f"Breakpoint — {location}")
    try:
        grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
        grid.AddGrowableCol(1, 1)
        fields: dict[str, wx.TextCtrl] = {}
        for key, label, hint, value in (
            ("condition", "Condition:", "stop only when true, e.g. i == 4", current.condition),
            ("hit_condition", "Hit count:", "e.g. 3 (the 3rd time) or >= 3", current.hit_condition),
            (
                "log_message",
                "Log message:",
                "logpoint: print this instead of stopping, e.g. i={i}",
                current.log_message,
            ),
        ):
            grid.Add(wx.StaticText(dlg, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            t = wx.TextCtrl(dlg, value=value, size=(380, -1))
            t.SetHint(hint)
            fields[key] = t
            grid.Add(t, 1, wx.EXPAND)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(grid, 1, wx.EXPAND | wx.ALL, 10)
        s.Add(dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizerAndFit(s)
        dlg.CentreOnParent()
        fields[focus].SetFocus()
        fields[focus].SelectAll()
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return BreakpointEdit(*(fields[k].GetValue().strip() for k in fields))
    finally:
        dlg.Destroy()


def ask_text(
    parent: wx.Window | None, prompt: str, value: str = "", title: str = TITLE
) -> str | None:
    """One line of text (None = cancelled; an empty answer is returned as "")."""
    dlg = wx.TextEntryDialog(parent, prompt, title, value)
    try:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return dlg.GetValue().strip()
    finally:
        dlg.Destroy()


def confirm(parent: wx.Window | None, message: str, *, action: str = "Stop") -> bool:
    dlg = wx.MessageDialog(
        parent, message, TITLE, wx.YES_NO | wx.YES_DEFAULT | wx.ICON_QUESTION | wx.CENTRE
    )
    dlg.SetYesNoLabels(action, "Cancel")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def launch_errors(parent: wx.Window | None, path: str, problems: Sequence[str]) -> int | None:
    """Show launch.json problems; returns the index of the one to open in the editor (None =
    close)."""
    dlg = wx.SingleChoiceDialog(
        parent,
        f"{path} has problems (the other configurations still work).\n"
        "Choose one to open the file there:",
        TITLE,
        list(problems),
    )
    try:
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return dlg.GetSelection()
    finally:
        dlg.Destroy()
