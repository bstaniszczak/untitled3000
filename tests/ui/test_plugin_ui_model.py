"""The host side of the Plugin API 1.1.0 additions without windows: a ``PluginRuntime``
over a fake host, fake windows (with the real ``StatusFields``, no status bar) and fake
editor widgets that count Scintilla's undo actions and keep the caret state.

The same in the real editor: ``test_plugin_api_ui.py`` (GUI)."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000 import api
from untitled3000.ui.extensions import StatusField, StatusFields
from untitled3000.ui.plugins.plugin_ui import PluginUI
from untitled3000.ui.plugins.wx_api import PluginRuntime, WxView, WxWindow

LINE, BLOCK = 1, 2


@dataclass(eq=False)
class FakeEditor:
    """What WxView uses of an EditorView for these additions."""

    buffer_id: int
    depth: int = 0  # open BeginUndoAction calls
    began: int = 0
    caret_style: int = LINE | 0x10  # an extra flag above the insert-mode bits
    overtype: bool = False

    @property
    def buffer(self) -> Any:
        return SimpleNamespace(id=self.buffer_id)

    def BeginUndoAction(self) -> None:
        self.depth += 1
        self.began += 1

    def EndUndoAction(self) -> None:
        assert self.depth > 0, "EndUndoAction without a group"
        self.depth -= 1

    def GetCaretStyle(self) -> int:
        return self.caret_style

    def SetCaretStyle(self, style: int) -> None:
        self.caret_style = style

    def GetOvertype(self) -> bool:
        return self.overtype

    def SetOvertype(self, on: bool) -> None:
        self.overtype = on


@dataclass(eq=False)
class FakeFrame:
    views: list[FakeEditor] = field(default_factory=list)
    keys: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.status = StatusFields(9)
        self._providers: list[Any] = []
        self.ext = SimpleNamespace(
            status=self.status,
            add_status_field=self.status.add,
            add_context_keys=self._providers.append,
            add_workspace_hook=lambda _hook: None,
            on_close=lambda _fn: None,
        )

    def active_view(self) -> FakeEditor | None:
        return self.views[-1] if self.views else None

    def context_keys(self) -> dict[str, Any]:
        keys = dict(self.keys)
        for provider in self._providers:
            keys.update(provider(None))
        return keys

    def field(self, name: str) -> StatusField:
        return next(f for f in self.status.fields if f.name == name)


class FakeHost:
    def __init__(self) -> None:
        self.app = SimpleNamespace(windows=[])
        self.ui = PluginUI(self)  # type: ignore[arg-type]
        self.reports: list[tuple[str, BaseException | None]] = []

    def report(self, rec: Any, message: str, exc: BaseException | None = None) -> None:
        self.reports.append((message, exc))

    def window(self) -> FakeFrame:
        frame = FakeFrame()
        self.ui.install(frame)  # type: ignore[arg-type]
        self.app.windows.append(frame)
        return frame


def runtime(host: FakeHost, name: str = "vim") -> PluginRuntime:
    record = SimpleNamespace(name=name, manifest=SimpleNamespace(version="1.0.0"))
    return PluginRuntime(host, record)  # type: ignore[arg-type]


def view(rt: PluginRuntime, ed: FakeEditor) -> WxView:
    return WxView(ed, rt)  # type: ignore[arg-type]


@pytest.fixture
def host() -> FakeHost:
    return FakeHost()


# -- context keys ----------------------------------------------------------------------------
def test_context_keys_per_view_in_every_window(host: FakeHost) -> None:
    rt = runtime(host)
    w1, w2 = host.window(), host.window()
    a, b = FakeEditor(1), FakeEditor(2)
    w1.views, w2.views = [a], [b]
    rt.set_context("vim.on", True)
    rt.set_context("vim.mode", "insert", view=view(rt, a))
    assert w1.context_keys() == {"vim.on": True, "vim.mode": "insert"}
    assert w2.context_keys() == {"vim.on": True}
    with pytest.raises(ValueError):
        rt.set_context("emacs.mode", "x")
    host.ui.view_closed(1)
    assert w1.context_keys() == {"vim.on": True}
    rt.set_context("vim.mode", "normal", view=view(rt, b))
    rt.dispose()
    assert w2.context_keys() == {} and not host.ui.context


# -- status fields ---------------------------------------------------------------------------
def test_status_fields_in_every_window_and_later_ones(host: FakeHost) -> None:
    rt = runtime(host)
    w1 = host.window()
    mode = rt.status_field("mode", width=170, order=5)
    cmd = rt.status_field("cmd", width=420, order=6, collapse_when_empty=True)
    assert [f.name for f in w1.status.fields] == ["plugin:vim.mode", "plugin:vim.cmd"]
    assert w1.status.widths() == [170, 0]
    mode.set("NORMAL")
    w2 = host.window()  # opened later: the field with the last text
    assert w2.status.text("plugin:vim.mode") == "NORMAL"
    mode.set("-- INSERT --", window=WxWindow(w2, rt))  # type: ignore[arg-type]
    assert w1.status.text("plugin:vim.mode") == "NORMAL"
    assert w2.status.text("plugin:vim.mode") == "-- INSERT --"
    assert mode.text == "-- INSERT --"
    cmd.set(":w")
    assert w1.status.widths() == [170, 420] and w2.status.widths() == [170, 420]
    with pytest.raises(ValueError, match="exists already"):
        rt.status_field("mode")
    with pytest.raises(ValueError):
        rt.status_field("a.b")
    with pytest.raises(TypeError):
        rt.status_field("w", width=True)
    with pytest.raises(ValueError):
        rt.status_field("w", width=0)
    with pytest.raises(TypeError):
        mode.set(None)  # type: ignore[arg-type]
    mode.dispose()
    mode.dispose()
    assert [f.name for f in w1.status.fields] == ["plugin:vim.cmd"]
    mode.set("ignored")  # a disposed field does nothing
    rt.dispose()
    assert w1.status.fields == [] and w2.status.fields == [] and not host.ui.fields
    with pytest.raises(RuntimeError):
        rt.status_field("late")  # a stale callback after the plugin stopped


def test_status_field_click_and_menu_are_guarded(host: FakeHost) -> None:
    rt = runtime(host)
    w = host.window()
    clicks: list[int] = []
    rt.status_field("a", on_click=lambda: clicks.append(1))
    rt.status_field("b", menu=lambda: [("Toggle", "vim.toggle")])

    def broken() -> None:
        raise ZeroDivisionError

    rt.status_field("c", on_click=broken)
    rt.status_field("d", menu=lambda: [("only a label",)])  # type: ignore[list-item]
    w.field("plugin:vim.a").on_click(None)  # type: ignore[misc]
    assert clicks == [1]
    assert w.field("plugin:vim.b").menu() == [("Toggle", "vim.toggle")]  # type: ignore[misc]
    w.field("plugin:vim.c").on_click(None)  # type: ignore[misc]
    assert w.field("plugin:vim.d").menu() == []  # type: ignore[misc]
    assert [m for m, _ in host.reports] == [
        "status field c click failed",
        "status field d menu",
    ]
    with pytest.raises(ValueError):
        rt.status_field("e", on_click=lambda: None, menu=lambda: [])


def test_two_plugins_keep_their_own_fields(host: FakeHost) -> None:
    vim, other = runtime(host, "vim"), runtime(host, "other")
    w = host.window()
    vim.status_field("mode")
    other.status_field("mode")
    assert [f.name for f in w.status.fields] == ["plugin:vim.mode", "plugin:other.mode"]
    vim.dispose()
    assert [f.name for f in w.status.fields] == ["plugin:other.mode"]


# -- caret -----------------------------------------------------------------------------------
def test_caret_style_and_overtype_restored_on_stop(host: FakeHost) -> None:
    rt = runtime(host)
    a, b = FakeEditor(1), FakeEditor(2, caret_style=LINE, overtype=True)
    view(rt, a).set_caret("block")
    assert a.caret_style == BLOCK | 0x10  # the flags above the insert-mode bits stay
    view(rt, a).set_caret(overtype=True)
    view(rt, a).set_caret("line")
    assert a.caret_style == LINE | 0x10 and a.overtype
    view(rt, b).set_caret("block", overtype=False)
    with pytest.raises(ValueError):
        view(rt, a).set_caret("bar")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        view(rt, a).set_caret(overtype="yes")  # type: ignore[arg-type]
    rt.dispose()
    assert (a.caret_style, a.overtype) == (LINE | 0x10, False)
    assert (b.caret_style, b.overtype) == (LINE, True)  # as before the plugin
    view(rt, a).set_caret("block")  # stopped: ignored
    assert a.caret_style == LINE | 0x10


# -- undo groups -----------------------------------------------------------------------------
def test_undo_groups_nest_end_once_and_close_on_stop(host: FakeHost) -> None:
    rt = runtime(host)
    ed = FakeEditor(1)
    v = view(rt, ed)
    outer = v.begin_undo_group()
    inner = v.begin_undo_group()
    assert ed.depth == 2
    inner.dispose()
    inner.dispose()
    assert ed.depth == 1
    v.begin_undo_group()  # left open, like outer
    assert ed.depth == 2
    rt.dispose()
    assert ed.depth == 0
    outer.dispose()  # already ended by the stop
    assert ed.depth == 0
    handle = v.begin_undo_group()  # a stopped plugin: no group
    assert handle.disposed and ed.depth == 0 and ed.began == 3


# -- typed text ------------------------------------------------------------------------------
def test_text_hooks_order_when_and_errors(host: FakeHost) -> None:
    vim, other = runtime(host, "vim"), runtime(host, "other")
    w = host.window()
    ed = FakeEditor(1)
    w.views = [ed]
    calls: list[str] = []

    def boom(inp: api.TextInput) -> bool:
        calls.append("boom")
        raise RuntimeError("x")

    def normal(inp: api.TextInput) -> bool:
        calls.append(f"normal {inp.text} {inp.view.id}")
        return True

    def maybe(inp: api.TextInput) -> Any:
        calls.append("maybe")
        return 1  # truthy but not True: not consumed

    vim.on_text_input(boom)
    other.on_text_input(maybe)
    vim.on_text_input(normal, when="vim.mode == 'normal'")
    assert host.ui.text_input(w, ed, "ą") is False  # type: ignore[arg-type]
    assert calls == ["boom", "maybe"]  # the when clause is false (no vim.mode)
    assert host.reports[-1][0] == "text input handler failed"
    vim.set_context("vim.mode", "normal", view=view(vim, ed))
    calls.clear()
    assert host.ui.text_input(w, ed, "ą") is True  # type: ignore[arg-type]
    assert calls == ["boom", "maybe", "normal ą 1"]
    with pytest.raises(ValueError):
        vim.on_text_input(normal, when="vim.mode ==")
    with pytest.raises(TypeError):
        vim.on_text_input(normal, when=3)  # type: ignore[arg-type]
    vim.dispose()
    calls.clear()
    assert host.ui.text_input(w, ed, "a") is False  # type: ignore[arg-type]
    assert calls == ["maybe"]
    other.dispose()
    assert host.ui.text_hooks == []


# -- scrolling -------------------------------------------------------------------------------
class ScrollEditor(FakeEditor):
    """Scintilla's display rows: ``heights[line]`` rows per document line (0 = inside a
    closed fold, > 1 = wrapped); ``page`` rows fit on screen."""

    def __init__(self, heights: list[int], page: int) -> None:
        super().__init__(1)
        self.heights = heights
        self.page = page
        self.top = 0

    def rows(self) -> int:
        return sum(self.heights)

    def GetLineCount(self) -> int:
        return len(self.heights)

    def LinesOnScreen(self) -> int:
        return self.page

    def GetFirstVisibleLine(self) -> int:
        return self.top

    def SetFirstVisibleLine(self, row: int) -> None:
        self.top = max(0, min(row, self.rows() - 1))  # Scintilla stops at the last row

    def VisibleFromDocLine(self, line: int) -> int:
        return sum(self.heights[:line])

    def DocLineFromVisible(self, row: int) -> int:
        if row >= self.rows():  # like Scintilla without folds: not clamped
            return len(self.heights) + row - self.rows()
        for line, h in enumerate(self.heights):
            if row < h:
                return line
            row -= h
        raise AssertionError

    def WrapCount(self, line: int) -> int:
        return max(self.heights[line], 1)

    def GetLineVisible(self, line: int) -> bool:
        return self.heights[line] > 0


def test_scroll_to_line_top_center_bottom_and_by_rows(host: FakeHost) -> None:
    rt = runtime(host)
    ed = ScrollEditor([1] * 500, page=40)
    v = view(rt, ed)  # type: ignore[arg-type]
    assert v.page_lines() == 40
    v.scroll_to_line(100)
    assert v.visible_lines() == (100, 139)
    v.scroll_to_line(100, at="center")
    assert v.visible_lines() == (80, 119)
    v.scroll_to_line(100, at="bottom")
    assert v.visible_lines() == (61, 100)
    v.scroll_to_line(3, at="bottom")  # near the start: the view stops at the first line
    assert v.visible_lines() == (0, 39)
    v.scroll_to_line(10_000)  # clamped to the last line
    assert v.visible_lines() == (499, 499)
    v.scroll_to_line(100)
    v.scroll_lines(5)  # Ctrl-E
    assert v.visible_lines()[0] == 105
    v.scroll_lines(-1)  # Ctrl-Y
    assert v.visible_lines()[0] == 104
    v.scroll_lines(-1000)
    assert v.visible_lines()[0] == 0
    with pytest.raises(ValueError):
        v.scroll_to_line(1, at="middle")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        v.scroll_to_line("1")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        v.scroll_lines(True)
    ed.page = 0  # a window too small for a row
    assert v.page_lines() == 1


def test_scrolling_respects_folds_and_wrapping(host: FakeHost) -> None:
    rt = runtime(host)
    heights = [1] * 200
    heights[10:20] = [0] * 10  # lines 10-19 inside a closed fold
    heights[100] = 3  # line 100 wraps into 3 rows
    ed = ScrollEditor(heights, page=40)
    v = view(rt, ed)  # type: ignore[arg-type]
    assert v.visible_lines() == (0, 49)  # rows 0-39: lines 0-9 and 20-49
    assert v.shift_line(5, 10) == 25  # 10 rows down skips the fold
    assert v.shift_line(25, -10) == 5
    assert v.shift_line(99, 1) == 100 and v.shift_line(99, 3) == 100  # wrapped rows count
    assert v.shift_line(99, 4) == 101
    assert v.shift_line(5, -50) == 0 and v.shift_line(190, 50) == 199  # clamped
    # zb on a wrapped line: its last row on the last row of the page
    v.scroll_to_line(100, at="bottom")
    row = ed.VisibleFromDocLine(100)
    assert ed.top == row + 3 - 40
    assert v.visible_lines()[1] == 100
