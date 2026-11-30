"""``Window.groups`` / ``focus_group`` (Plugin API 1.2.0) with real split tab groups. Without
windows: ``test_plugin_groups.py``."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000.ui.plugins.wx_api import PluginRuntime, WxWindow

pytestmark = pytest.mark.gui


def _window(frame: Any) -> WxWindow:
    record = SimpleNamespace(name="vim", manifest=SimpleNamespace(version="1.0.0"))
    rt = PluginRuntime(frame.app.plugins, record)  # type: ignore[arg-type]
    return WxWindow(frame, rt)


def test_two_split_groups(u3k: Any) -> None:
    frame = u3k
    w = _window(frame)
    left = w.new_file("left", title="L")
    right = w.new_file("right", title="R")
    assert len(w.groups()) == 1
    assert frame.run_command("view.split_right")
    pump(lambda: False, timeout=0.1)
    groups = w.groups()
    assert len(groups) == 2
    assert groups[0].views == [left] and groups[1].views == [right]
    assert groups[1].active_view == right
    (x0, y0, w0, _h0), (x1, y1, _w1, _h1) = groups[0].rect, groups[1].rect
    assert x0 == 0 and y0 == y1 == 0 and x1 >= x0 + w0  # side by side
    assert w.active_group() == 1
    assert w.focus_group("left")
    assert w.active_group() == 0
    assert w.active_view() == left
    assert not w.focus_group("left")  # no wrap-around
    assert not w.focus_group("up")
    assert w.focus_group("next")
    assert w.active_view() == right
    assert w.focus_group("previous")
    assert w.active_view() == left
    assert w.focus_group(1)
    assert w.active_view() == right
    assert not w.focus_group(2)


def test_focus_group_command(u3k: Any) -> None:
    """``view.focus_group`` (keys, other plugins) picks the group as ``Window.focus_group``."""
    frame = u3k
    w = _window(frame)
    left = w.new_file("left", title="L")
    right = w.new_file("right", title="R")
    assert not frame.run_command("view.focus_group", {"direction": "left"})  # one group
    assert frame.run_command("view.split_right")
    pump(lambda: False, timeout=0.1)
    status = frame.status.GetStatusText

    def run(args: dict[str, Any]) -> None:
        assert frame.run_command("view.focus_group", args)
        pump(lambda: False, timeout=0.02)

    run({"direction": "left"})
    assert w.active_view() == left
    run({"direction": "left"})
    assert w.active_view() == left and "No tab group left" in status(0)
    run({"direction": "next"})
    assert w.active_view() == right
    run({"direction": "previous"})
    assert w.active_view() == left
    run({})  # "next" by default
    assert w.active_view() == right
    run({"group": 0})
    assert w.active_view() == left
    run({"group": 2})
    assert w.active_view() == left and "No tab group 2 (there are 2)" in status(0)
    run({"direction": "top"})
    assert "direction must be one of left, right, up, down, next, previous" in status(0)
