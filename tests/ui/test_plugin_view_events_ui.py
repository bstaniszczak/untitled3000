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
