"""``text_changed`` / ``caret_moved`` (Plugin API 1.2.0) in the real editor: Scintilla's
notifications are hooked only while a plugin listens, edits arrive once per pause, the caret
event carries the character offset. Without windows: ``test_plugin_view_events.py``."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000 import api
from untitled3000.ui.plugins.wx_api import PluginRuntime

pytestmark = pytest.mark.gui


def _runtime(frame: Any) -> PluginRuntime:
    record = SimpleNamespace(name="vim", manifest=SimpleNamespace(version="1.0.0"))
    return PluginRuntime(frame.app.plugins, record)  # type: ignore[arg-type]


def test_text_changed_once_per_pause(u3k: Any) -> None:
    frame = u3k
    ed = frame.new_file()
    host = frame.app.plugins
    assert host.ui._view_events is None  # nobody listens: nothing hooked
    rt = _runtime(frame)
    got: list[api.Event] = []
    sub = rt.events.on("text_changed", got.append)
    assert host.ui.view_events.hooked("text_changed") >= 1
    for ch in "abc":
        ed.AddText(ch)
    assert pump(lambda: bool(got), timeout=3)
    assert len(got) == 1  # one event for the three edits
    assert got[0].view is not None and got[0].view.text() == "abc"
    later = frame.new_file()  # editors made later are hooked too
    later.AddText("x")
    assert pump(lambda: len(got) == 2, timeout=3)
    assert got[1].view is not None and got[1].view.text() == "x"
    sub.dispose()
    assert host.ui.view_events.hooked("text_changed") == 0
    ed.AddText("d")
    pump(lambda: False, timeout=0.6)
    assert len(got) == 2


def test_caret_moved_carries_the_character_offset(u3k: Any) -> None:
    frame = u3k
    ed = frame.new_file()
    ed.SetText("ąćę xyz")  # 2-byte characters: offsets differ from Scintilla's bytes
    rt = _runtime(frame)
    got: list[api.Event] = []
    rt.events.on("caret_moved", got.append)
    ed.GotoPos(ed.PositionRelative(0, 4))
    assert pump(lambda: any(e.pos == 4 for e in got), timeout=3)
    ed.GotoPos(ed.GetLength())
    assert pump(lambda: got[-1].pos == 7, timeout=3)
    n = len(got)
    start = time.monotonic()
    for i in range(7):  # a burst: throttled, the last position arrives
        ed.GotoPos(ed.PositionRelative(0, i))
        ed.Update()
    assert pump(lambda: got[-1].pos == 6, timeout=3)
    assert len(got) - n < 7 or time.monotonic() - start > 0.3


# -- text_edited (API 1.7.0) ---------------------------------------------------------------------
def test_text_edited_reports_every_edit(u3k: Any) -> None:
    frame = u3k
    ed = frame.new_file()
    host = frame.app.plugins
    rt = _runtime(frame)
    got: list[api.Event] = []
    sub = rt.events.on("text_edited", got.append)
    assert host.ui.view_events.hooked("text_edited") >= 1
    ed.AddText("ąb")
    ed.AddText("\n")
    ed.SetSelection(0, 1)
    ed.ReplaceSelection("")
    assert pump(lambda: len(got) >= 3, timeout=3)
    edits = [e.edit for e in got if e.edit is not None]
    assert edits[0] == api.TextEdit("insert", 0, 2)
    assert edits[1] == api.TextEdit("insert", 2, 1, 1)  # Enter: one line break
    assert edits[2] == api.TextEdit("delete", 0, 1)
    assert all(e.view is not None and e.name == "text_edited" for e in got)
    ed.Undo()
    assert pump(lambda: got[-1].edit is not None and got[-1].edit.origin == "undo", timeout=3)
    sub.dispose()
    assert host.ui.view_events.hooked("text_edited") == 0


def test_text_edited_skips_what_the_editor_does_while_loading(u3k: Any) -> None:
    frame = u3k
    ed = frame.new_file()
    rt = _runtime(frame)
    got: list[api.Event] = []
    rt.events.on("text_edited", got.append)
    with ed._journal_off():  # what EditorView.load does around SetText
        ed.SetText("loaded text")
    ed.AppendText("!")  # at the end, wherever the load left the caret
    assert pump(lambda: len(got) >= 1, timeout=3)
    pump(lambda: False, timeout=0.3)
    assert [e.edit for e in got if e.edit] == [api.TextEdit("insert", 11, 1)]


def test_point_of(u3k: Any) -> None:
    frame = u3k
    ed = frame.new_file()
    ed.SetText("\n".join(f"line {i}" for i in range(500)))
    ed.GotoPos(0)
    pump(lambda: False, timeout=0.2)
    view = _runtime(frame).view(ed)
    p0 = view.point_of(0)
    p1 = view.point_of(len("line 0\n"))
    if p0 is None:  # the test frame's editor is not shown
        pytest.skip("editor not shown on screen")
    assert p1 is not None and p1.y == p0.y + p0.line_height and p1.x == p0.x
    assert p0.line_height > 0
    assert view.point_of(-1) is None
    assert view.point_of(10**9) is None
    assert view.point_of(view.length()) is None  # the last line is far below the screen
    ed.SetFirstVisibleLine(400)
    assert view.point_of(0) is None  # scrolled out
