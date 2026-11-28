"""The editor's right-click menu (ui/editor_menu.py): which commands it offers, caret
placement on right-click. Code review entries: tests/ui/test_forge_ui.py."""

from __future__ import annotations

from typing import Any

import wx

from untitled3000.ui import editor_menu


def _ids(entries: list[editor_menu.Entry | None]) -> list[str | None]:
    return [e.command if e is not None else None for e in entries]


def test_plain_file_menu(u3k: Any) -> None:
    view = u3k.new_file()
    assert view.on_context_menu is not None  # our menu, not Scintilla's
    ids = _ids(editor_menu.entries(u3k, view))
    assert ids == [
        "editor.undo",
        "editor.redo",
        None,
        "editor.cut",
        "editor.copy",
        "editor.paste",
        "editor.select_all",
    ]
    state = {e.command: e.enabled for e in editor_menu.entries(u3k, view) if e is not None}
    assert not state["editor.undo"] and not state["editor.copy"] and state["editor.select_all"]
    view.AddText("hello world")
    view.SetSelection(0, 5)
    state = {e.command: e.enabled for e in editor_menu.entries(u3k, view) if e is not None}
    assert state["editor.undo"] and state["editor.copy"] and state["editor.cut"]
    view.SetReadOnly(True)
    state = {e.command: e.enabled for e in editor_menu.entries(u3k, view) if e is not None}
    assert state["editor.copy"] and not state["editor.cut"]
    view.SetReadOnly(False)
    # every entry is a registered command with a title
    for cid in filter(None, ids):
        info = u3k.app.registry.get(cid)
        assert info is not None and info.title, cid


def test_right_click_moves_the_caret_unless_inside_the_selection(u3k: Any) -> None:
    view = u3k.new_file()
    view.SetText("first line\nsecond line\nthird line\n")
    u3k.Layout()
    wx.Yield()
    view.SetSelection(0, 5)  # "first"
    inside = view.PointFromPosition(2)
    editor_menu.place_caret(view, inside)
    assert (view.GetSelectionStart(), view.GetSelectionEnd()) == (0, 5)
    target = view.PositionFromLine(2) + 3
    editor_menu.place_caret(view, view.PointFromPosition(target))
    assert view.GetSelectionEmpty() and view.GetCurrentLine() == 2


def test_context_menu_event_reaches_our_menu(u3k: Any, monkeypatch: Any) -> None:
    calls: list[Any] = []  # client points (Any: None for the keyboard)
    monkeypatch.setattr(editor_menu, "show", lambda frame, view, point: calls.append(point))
    view = u3k.new_file()
    key = wx.ContextMenuEvent(wx.wxEVT_CONTEXT_MENU, view.GetId(), wx.DefaultPosition)
    key.SetEventObject(view)
    view.ProcessWindowEvent(key)
    mouse = wx.ContextMenuEvent(wx.wxEVT_CONTEXT_MENU, view.GetId(), view.ClientToScreen((5, 5)))
    mouse.SetEventObject(view)
    view.ProcessWindowEvent(mouse)
    assert calls[0] is None and tuple(calls[1]) == (5, 5)
    # a real right click: the mouse button release opens it (wxSTC sends no context menu
    # event with Scintilla's popup off); a context menu event right after is the same click
    calls.clear()
    up = wx.MouseEvent(wx.wxEVT_RIGHT_UP)
    up.SetPosition(wx.Point(7, 3))
    up.SetEventObject(view)
    view.ProcessWindowEvent(up)
    view.ProcessWindowEvent(mouse)
    assert len(calls) == 1
    got: Any = calls[0]  # (no narrowing left over from calls[0] is None above)
    assert tuple(got) == (7, 3)
