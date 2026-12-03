"""Modal dialogs of the code review UI (one module, so tests can answer them): comment box
(single comment vs. review), text box, review submit (verdict + summary), create pull /
merge request, merge (method), yes / no questions."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import wx

from untitled3000.core.keymap import key_label

TITLE = "Code Review"

type CommentMode = Literal["single", "review"]
type Verdict = Literal["approve", "request_changes", "comment"]


@dataclass(frozen=True)
class CommentInput:
    body: str
    mode: CommentMode = "single"


@dataclass(frozen=True)
class SubmitInput:
    verdict: Verdict
    body: str = ""


@dataclass(frozen=True)
class CreateDefaults:
    noun: str  # "pull request" / "merge request"
    branch: str
    base: str
    bases: tuple[str, ...] = ()
    title: str = ""
    body: str = ""


@dataclass(frozen=True)
class CreateInput:
    base: str
    title: str
    body: str = ""
    draft: bool = False
    reviewers: str = ""  # comma / space separated (parsed by the bridge)
    labels: str = ""  # comma separated


@dataclass(frozen=True)
class MergeInput:
    method: str  # merge / squash / rebase
    delete_branch: bool = False


def open_url(url: str) -> None:
    """Open ``url`` in the default browser — http / https / mailto only, whatever a forge
    or a pull request author put there (tests replace this)."""
    from untitled3000.ui.external import open_external

    open_external(url)


def confirm(parent: wx.Window | None, message: str, *, action: str) -> bool:
    """Yes/No question with ``action`` on the Yes button (default: Cancel)."""
    dlg = wx.MessageDialog(
        parent, message, TITLE, wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION | wx.CENTRE
    )
    dlg.SetYesNoLabels(action, "Cancel")
    try:
        return dlg.ShowModal() == wx.ID_YES
    finally:
        dlg.Destroy()


def _text_box(dlg: wx.Dialog, value: str, hint: str, size: tuple[int, int]) -> wx.TextCtrl:
    t = wx.TextCtrl(dlg, value=value, style=wx.TE_MULTILINE | wx.TE_RICH2, size=size)
    t.SetHint(hint)
    return t


def _ctrl_enter(dlg: wx.Dialog, text: wx.TextCtrl, button_id: int) -> None:
    def on_key(evt: wx.KeyEvent) -> None:
        if evt.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and evt.ControlDown():
            dlg.EndModal(button_id)
            return
        evt.Skip()

    text.Bind(wx.EVT_KEY_DOWN, on_key)


def ask_comment(
    parent: wx.Window | None,
    title: str,
    *,
    context: str = "",
    pending: int | None = None,
    allow_review: bool = True,
    initial: str = "",
    suggestions: bool = True,
) -> CommentInput | None:
    """Comment box for a new comment / reply. ``pending`` = comments in the viewer's
    pending review (None: no pending review). Buttons: *Add Single Comment* and *Start a
    Review* / *Add to Review*; Ctrl+Enter = the review button when a review is pending,
    else the single comment. ``suggestions`` False: the commented lines are on the old side
    (a suggested change is not possible there; the hint says so)."""
    dlg = wx.Dialog(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
    try:
        s = wx.BoxSizer(wx.VERTICAL)
        if context:
            s.Add(wx.StaticText(dlg, label=context), 0, wx.ALL, 8)
        hint = (
            "Markdown; ```suggestion blocks work"
            if suggestions
            else "Markdown (old side: no suggested changes)"
        )
        text = _text_box(dlg, initial, hint, (560, 180))
        s.Add(text, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        row = wx.BoxSizer(wx.HORIZONTAL)
        single = wx.Button(dlg, wx.ID_OK, "Add &Single Comment")
        row.Add(single, 0, wx.RIGHT, 6)
        review_id = wx.ID_APPLY
        if allow_review:
            label = "Start a &Review" if pending is None else f"Add to &Review ({pending} pending)"
            review = wx.Button(dlg, review_id, label)
            review.Bind(wx.EVT_BUTTON, lambda e: dlg.EndModal(review_id))
            row.Add(review, 0, wx.RIGHT, 6)
        row.AddStretchSpacer()
        row.Add(wx.Button(dlg, wx.ID_CANCEL, "Cancel"), 0)
        s.Add(row, 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizerAndFit(s)
        dlg.CentreOnParent()
        default = review_id if allow_review and pending is not None else wx.ID_OK
        _ctrl_enter(dlg, text, default)
        text.SetFocus()
        answer = dlg.ShowModal()
        body = text.GetValue().strip()
        if answer not in (wx.ID_OK, review_id) or not body:
            return None
        return CommentInput(body, "review" if answer == review_id else "single")
    finally:
        dlg.Destroy()


def ask_text(
    parent: wx.Window | None, title: str, prompt: str = "", initial: str = ""
) -> str | None:
    """Multi-line text (edit a comment, a conversation comment); None = cancelled / empty."""
    dlg = wx.Dialog(parent, title=title, style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
    try:
        s = wx.BoxSizer(wx.VERTICAL)
        if prompt:
            s.Add(wx.StaticText(dlg, label=prompt), 0, wx.ALL, 8)
        text = _text_box(dlg, initial, f"Markdown ({key_label('ctrl+enter')} = OK)", (560, 180))
        s.Add(text, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        s.Add(dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizerAndFit(s)
        dlg.CentreOnParent()
        _ctrl_enter(dlg, text, wx.ID_OK)
        text.SetFocus()
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return text.GetValue().strip() or None
    finally:
        dlg.Destroy()


def ask_submit(
    parent: wx.Window | None,
    *,
    noun: str,
    pending: int,
    can_request_changes: bool = True,
    note: str = "",
    approve_blocked: str = "",
) -> SubmitInput | None:
    """Finish the review: Comment / Approve / Request changes + a summary.
    ``approve_blocked``: why the viewer cannot approve (Approve is disabled, the reason shown)."""
    dlg = wx.Dialog(
        parent, title=f"Submit Review — {noun}", style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER
    )
    try:
        s = wx.BoxSizer(wx.VERTICAL)
        what = f"{pending} pending comment{'s' if pending != 1 else ''}" if pending else ""
        s.Add(wx.StaticText(dlg, label=f"Your review{': ' + what if what else ''}"), 0, wx.ALL, 8)
        text = _text_box(dlg, "", "Summary (optional for Approve)", (520, 120))
        s.Add(text, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        choices = ["Comment", "Approve", "Request changes"]
        radio = wx.RadioBox(dlg, choices=choices, majorDimension=1, style=wx.RA_SPECIFY_COLS)
        if not can_request_changes:
            radio.EnableItem(2, False)
        if approve_blocked:
            radio.EnableItem(1, False)
        s.Add(radio, 0, wx.EXPAND | wx.ALL, 8)
        for line in (
            f"Approve is not available: {approve_blocked}." if approve_blocked else "",
            note,
        ):
            if line:
                s.Add(wx.StaticText(dlg, label=line), 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        btns = dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        ok = dlg.FindWindow(wx.ID_OK)
        if isinstance(ok, wx.Button):
            ok.SetLabel("&Submit Review")
        s.Add(btns, 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizerAndFit(s)
        dlg.CentreOnParent()
        _ctrl_enter(dlg, text, wx.ID_OK)
        text.SetFocus()
        if dlg.ShowModal() != wx.ID_OK:
            return None
        verdicts: tuple[Verdict, ...] = ("comment", "approve", "request_changes")
        return SubmitInput(verdicts[radio.GetSelection()], text.GetValue().strip())
    finally:
        dlg.Destroy()


def ask_create(parent: wx.Window | None, d: CreateDefaults) -> CreateInput | None:
    """Create a pull / merge request from the current branch."""
    noun = d.noun
    dlg = wx.Dialog(
        parent,
        title=f"Create {noun[:1].upper() + noun[1:]}",
        style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
    )
    try:
        grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
        grid.AddGrowableCol(1, 1)
        grid.AddGrowableRow(3, 1)
        grid.Add(wx.StaticText(dlg, label="From:"), 0, wx.ALIGN_CENTER_VERTICAL)
        grid.Add(wx.StaticText(dlg, label=d.branch), 0, wx.ALIGN_CENTER_VERTICAL)
        grid.Add(wx.StaticText(dlg, label="Into:"), 0, wx.ALIGN_CENTER_VERTICAL)
        bases = list(dict.fromkeys([d.base, *d.bases]))
        base = wx.ComboBox(dlg, value=d.base, choices=bases, size=(420, -1))
        grid.Add(base, 1, wx.EXPAND)
        grid.Add(wx.StaticText(dlg, label="Title:"), 0, wx.ALIGN_CENTER_VERTICAL)
        title = wx.TextCtrl(dlg, value=d.title)
        grid.Add(title, 1, wx.EXPAND)
        grid.Add(wx.StaticText(dlg, label="Description:"), 0, wx.TOP, 4)
        body = _text_box(dlg, d.body, "Markdown", (420, 160))
        grid.Add(body, 1, wx.EXPAND)
        grid.Add(wx.StaticText(dlg, label="Reviewers:"), 0, wx.ALIGN_CENTER_VERTICAL)
        reviewers = wx.TextCtrl(dlg)
        reviewers.SetHint("optional, comma separated (GitHub teams: org/team)")
        grid.Add(reviewers, 1, wx.EXPAND)
        grid.Add(wx.StaticText(dlg, label="Labels:"), 0, wx.ALIGN_CENTER_VERTICAL)
        labels = wx.TextCtrl(dlg)
        labels.SetHint("optional, comma separated")
        grid.Add(labels, 1, wx.EXPAND)
        grid.Add((0, 0))
        draft = wx.CheckBox(dlg, label="Create as &draft")
        grid.Add(draft, 0)
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(grid, 1, wx.EXPAND | wx.ALL, 10)
        btns = dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        ok = dlg.FindWindow(wx.ID_OK)
        if isinstance(ok, wx.Button):
            ok.SetLabel("&Create")
        s.Add(btns, 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizerAndFit(s)
        dlg.CentreOnParent()
        title.SetFocus()
        title.SelectAll()
        while True:
            if dlg.ShowModal() != wx.ID_OK:
                return None
            if title.GetValue().strip() and base.GetValue().strip():
                break
            wx.Bell()
        return CreateInput(
            base=base.GetValue().strip(),
            title=title.GetValue().strip(),
            body=body.GetValue().strip(),
            draft=draft.GetValue(),
            reviewers=reviewers.GetValue(),
            labels=labels.GetValue(),
        )
    finally:
        dlg.Destroy()


def ask_merge(
    parent: wx.Window | None, what: str, methods: Sequence[str], *, warning: str = ""
) -> MergeInput | None:
    """Merge ``what`` (e.g. ``#12 Fix the parser``) with a method; an explicit confirmation."""
    dlg = wx.Dialog(parent, title=TITLE)
    try:
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(wx.StaticText(dlg, label=f"Merge {what}?"), 0, wx.ALL, 10)
        if warning:
            s.Add(wx.StaticText(dlg, label=warning), 0, wx.LEFT | wx.RIGHT, 10)
        labels = {
            "merge": "Merge commit",
            "squash": "Squash and merge",
            "rebase": "Rebase and merge",
        }
        radio = wx.RadioBox(
            dlg,
            label="Method",
            choices=[labels.get(m, m) for m in methods],
            majorDimension=1,
            style=wx.RA_SPECIFY_COLS,
        )
        s.Add(radio, 0, wx.EXPAND | wx.ALL, 10)
        delete = wx.CheckBox(dlg, label="Delete the source branch on the server")
        s.Add(delete, 0, wx.LEFT | wx.RIGHT, 10)
        btns = dlg.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        ok = dlg.FindWindow(wx.ID_OK)
        if isinstance(ok, wx.Button):
            ok.SetLabel("&Merge")
        cancel = dlg.FindWindow(wx.ID_CANCEL)
        if isinstance(cancel, wx.Button):
            cancel.SetDefault()
        s.Add(btns, 0, wx.EXPAND | wx.ALL, 8)
        dlg.SetSizerAndFit(s)
        dlg.CentreOnParent()
        if dlg.ShowModal() != wx.ID_OK:
            return None
        return MergeInput(methods[radio.GetSelection()], delete.GetValue())
    finally:
        dlg.Destroy()
