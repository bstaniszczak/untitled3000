"""Pane layout persistence: global default, per-project seeding, floating windows on screen."""

from __future__ import annotations

import re
from pathlib import Path

import wx
import wx.aui

from tests.ui.conftest import new_window, pump, wait_project


def _tick_twice(frame) -> None:
    keeper = frame.layout_keeper
    keeper._on_tick(None)  # change seen: candidate
    keeper._on_tick(None)  # stable for a tick: saved


def test_no_project_layout_becomes_the_global_default(u3k) -> None:
    app = u3k.app
    assert u3k.project_root is None
    assert u3k.panes.is_shown("minimap")
    u3k.panes.show("minimap", False)
    _tick_twice(u3k)
    path = app.paths.default_layout
    assert pump(lambda: path.exists(), timeout=3.0)
    saved = path.read_text(encoding="utf-8")
    assert "name=minimap" in saved
    # a new window starts from it
    u3k.Close(force=True)
    pump(lambda: False, timeout=0.1)
    other = new_window(app)
    assert pump(lambda: other.panes.global_default is not None)
    assert not other.panes.is_shown("minimap")


def test_new_project_is_seeded_from_the_global_default(u3k, tmp_path: Path) -> None:
    u3k.panes.show("outline", False)  # the no-project window's layout = the global default
    roots = []
    for name in ("b", "a"):
        root = tmp_path / name
        root.mkdir()
        (root / "x.txt").write_text("x")
        roots.append(root)
    u3k.open_folder(roots[0])
    wait_project(u3k)
    assert pump(lambda: u3k.project_root == roots[0].resolve())
    assert not u3k.panes.is_shown("outline")  # seeded from the global default
    u3k.panes.show("outline", True)  # project B gets its own layout
    u3k.open_folder(roots[1])
    wait_project(u3k)
    assert pump(lambda: u3k.project_root == roots[1].resolve())
    # A has no layout of its own: the global default, not B's layout
    assert not u3k.panes.is_shown("outline")
    u3k.open_folder(roots[0])
    wait_project(u3k)
    assert pump(lambda: u3k.project_root == roots[0].resolve())
    assert u3k.panes.is_shown("outline")  # B kept its own


def test_reset_default_layout_goes_back_to_builtin(u3k) -> None:
    u3k.panes.show("minimap", False)
    u3k.layout_keeper.write_global_default(sync=True)
    assert u3k.run_command("view.reset_default_layout")
    assert u3k.panes.is_shown("minimap")
    assert u3k.panes.global_default is None


def test_floating_pane_on_a_missing_monitor_comes_back(u3k) -> None:
    pane = u3k.panes.pane("outline")
    pane.Float().FloatingPosition(wx.Point(-5000, -5000)).FloatingSize(wx.Size(300, 400))
    u3k.panes.mgr.Update()
    layout = u3k.panes.save()
    if "floatx=-5000" not in layout:
        # macOS keeps floating frames on a screen, so the off-screen spot was not saved:
        # write it into the layout by hand, as a layout from a vanished monitor would hold it
        layout = re.sub(r"floatx=-?\d+", "floatx=-5000", layout)
        layout = re.sub(r"floaty=-?\d+", "floaty=-5000", layout)
    assert "floatx=-5000" in layout
    u3k.panes.load(layout)
    pos = u3k.panes.pane("outline").floating_pos
    area = wx.Display(next(i for i in range(wx.Display.GetCount()) if wx.Display(i).IsPrimary()))
    assert area.GetClientArea().Contains(pos)


def test_pane_that_comes_and_goes_keeps_its_place(u3k) -> None:
    """A plugin's pane (added while the window lives, removed when the plugin stops): the
    layout keeps its place while it is absent — also through a saved and loaded layout."""
    from untitled3000.ui.panes import PaneSpec

    def add() -> wx.Panel:
        panel = wx.Panel(u3k)
        u3k.ext.add_pane(PaneSpec("plugin.demo.log", "Log", "right", (200, 300)), panel)
        return panel

    add()
    info = u3k.panes.pane("plugin.demo.log")
    info.Bottom().Row(2).Show()
    u3k.panes.update()
    u3k.ext.remove_pane("plugin.demo.log")
    assert not u3k.panes.pane("plugin.demo.log").IsOk()
    saved = u3k.panes.save()
    assert "name=plugin.demo.log;" in saved
    u3k.panes.load(saved)  # e.g. a project switch back and forth
    assert "name=plugin.demo.log;" in u3k.panes.save()
    add()
    back = u3k.panes.pane("plugin.demo.log")
    assert back.IsOk() and back.IsShown()
    assert back.dock_direction == wx.aui.AUI_DOCK_BOTTOM and back.dock_row == 2
    assert back.caption == "Log"
    assert u3k.panes.save().count("name=plugin.demo.log;") == 1
