"""The editor's right-click menu (replaces Scintilla's built-in one).

Groups of named commands, separated by lines: undo / redo, the clipboard, code intelligence
(only while a language server has the file), git hunks (only on a changed line) and code
review (only for a file of the checked-out pull / merge request: *Comment on Line /
Selection…*, plus the thread actions when the line has a review thread). A right-click
outside the selection first moves the caret to the clicked spot, so line-based commands act
on the clicked line; inside the selection it is kept (comment on the selected lines).

:func:`entries` decides what is shown (tested); :func:`show` turns it into a ``wx.Menu``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import wx

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame


@dataclass(frozen=True, slots=True)
class Entry:
    command: str
    enabled: bool = True


def _git_change_here(view: EditorView) -> bool:
    """The caret's line carries a git gutter mark (added / modified / deleted below)."""
    if getattr(view, "git_doc", None) is None:
        return False
    from untitled3000.ui.editor.git_decor import MARKER_MASK

    return bool(view.MarkerGet(view.GetCurrentLine()) & MARKER_MASK)


def entries(frame: MainFrame, view: EditorView) -> list[Entry | None]:
    """What the menu shows for ``view`` at its caret (``None`` = separator)."""
    has_sel = not view.GetSelectionEmpty()
    writable = not view.GetReadOnly()
    groups: list[list[Entry]] = [
        [
            Entry("editor.undo", view.CanUndo()),
            Entry("editor.redo", view.CanRedo()),
        ],
        [
            Entry("editor.cut", has_sel and writable),
            Entry("editor.copy", has_sel),
            Entry("editor.paste", view.CanPaste()),
            Entry("editor.select_all"),
        ],
    ]
    if getattr(view, "lsp_doc", None) is not None:
        groups.append(
            [
                Entry("lsp.goto_definition"),
                Entry("lsp.find_references"),
                Entry("lsp.rename", writable),
                Entry("lsp.code_actions", writable),
            ]
        )
    if writable and _git_change_here(view):
        groups.append([Entry("git.stage_hunk"), Entry("git.discard_hunk")])
    forge = frame.forge
    if forge.in_change_request(view):
        review = [Entry("forge.add_comment")]
        items = forge.threads_at(view, view.GetCurrentLine())
        if items:
            review += [Entry("forge.reply"), Entry("forge.resolve")]
            if writable and any(c.is_suggestion for i in items for c in i.thread.comments):
                review.append(Entry("forge.apply_suggestion"))
            review.append(Entry("forge.thread_actions"))
        groups.append(review)
    out: list[Entry | None] = []
    for g in groups:
        if out:
            out.append(None)
        out.extend(g)
    return out


def place_caret(view: EditorView, point: wx.Point) -> None:
    """Move the caret to ``point`` (client coordinates) unless it is inside the selection."""
    pos = view.PositionFromPoint(point)
    if pos < 0:
        return
    if not view.GetSelectionEmpty():
        for i in range(view.GetSelections()):
            if view.GetSelectionNStart(i) <= pos <= view.GetSelectionNEnd(i):
                return
    view.SetEmptySelection(pos)


def show(frame: MainFrame, view: EditorView, point: wx.Point | None) -> None:
    """Pop the menu up at ``point`` (client coordinates; None: the keyboard menu key → at
    the caret)."""
    from untitled3000.core.keymap import format_keys
    from untitled3000.ui.main_frame import SHORTCUT_GUARD

    if point is not None:
        place_caret(view, point)
    else:
        caret = view.PointFromPosition(view.GetCurrentPos())
        point = wx.Point(caret.x, caret.y + view.TextHeight(view.GetCurrentLine()))
    reg = frame.app.registry
    ctx = frame.command_context("context_menu")
    menu = wx.Menu()
    with wx.LogNull():  # shortcut text is deliberately unparseable (no accelerators)
        for entry in entries(frame, view):
            if entry is None:
                menu.AppendSeparator()
                continue
            info = reg.get(entry.command)
            if info is None:
                continue
            label = info.short_title or info.title or entry.command
            keys = frame.app.keymap.keys_for(entry.command, {})
            if keys:
                label = f"{label}\t{format_keys(keys)}{SHORTCUT_GUARD}"
            item = menu.Append(wx.ID_ANY, label, info.description or "")
            item.Enable(entry.enabled and reg.is_available(info, ctx))
            menu.Bind(
                wx.EVT_MENU,
                lambda e, c=entry.command: wx.CallAfter(frame.run_command, c, {}, "context_menu"),
                item,
            )
    view.PopupMenu(menu, point)
    menu.Destroy()
