"""Sticky scroll over an editor view (ui/editor/sticky.py, core/sticky_scroll.py): GUI tests.

Written for CI (they open real windows): nothing here was run on the machine they were
written on. The logic itself is covered without a window by tests/core/test_sticky_scroll.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from tests.ui.conftest import pump
from untitled3000 import platform
from untitled3000.ui.editor.move import move_view
from untitled3000.ui.editor.sticky import StickyPanel

# 0 class A / 1   def f / 2..61 body of f / 62   def g / 63..122 body of g / 123 y = 1
SOURCE = (
    "class A:\n"
    + "    def f(self):\n"
    + "".join(f"        v{i} = {i}\n" for i in range(60))
    + "    def g(self):\n"
    + "".join(f"        w{i} = {i}\n" for i in range(60))
    + "y = 1\n"
)


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    view = frame.find_view(path.resolve())
    view.SetSavePoint()
    return view


def _py(frame: Any, tmp_path: Path) -> Any:
    p = tmp_path / "nested.py"
    p.write_bytes(SOURCE.encode("utf-8"))
    return _open(frame, p)


def _panels(view: Any) -> list[StickyPanel]:
    return [w for w in view.GetParent().GetChildren() if isinstance(w, StickyPanel)]


def _scroll_to(view: Any, line: int) -> None:
    view.SetFirstVisibleLine(view.VisibleFromDocLine(line))


def test_no_panel_until_a_header_is_needed(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    assert view._sticky is not None
    assert _panels(view) == []  # created lazily, at the top nothing is pinned


def test_panel_shows_the_enclosing_scopes_and_hides_again(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 10)  # inside def f, inside class A
    assert pump(lambda: view._sticky.lines == [0, 1])
    (panel,) = _panels(view)
    assert panel.IsShown()
    assert [row[0] for row in panel.rows] == [0, 1]
    assert panel.rows[0][1] == b"class A:" and panel.rows[1][1] == b"    def f(self):"
    assert len(set(panel.rows[0][2])) > 1  # the keyword and the name differ in style
    assert panel.GetSize().height == 2 * panel.line_height + 1
    assert panel.GetSize().width == view.GetClientSize().width
    assert panel.GetPosition() == view.GetPosition()
    _scroll_to(view, 0)
    assert pump(lambda: view._sticky.lines == [] and not panel.IsShown())


def test_the_panel_follows_the_scope_that_ends(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 70)  # inside def g
    assert pump(lambda: view._sticky.lines == [0, 62])
    _scroll_to(view, 124)  # past the class
    assert pump(lambda: view._sticky.lines == [])


def test_max_lines_keeps_the_innermost(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    view.set_override("editor.sticky_scroll_max_lines", 1)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [1])


def test_click_on_a_pinned_line_goes_to_it(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 70)  # inside def g
    assert pump(lambda: view._sticky.lines == [0, 62])
    view._sticky.activate(1)  # def g
    assert view.LineFromPosition(view.GetCurrentPos()) == 62
    # the header is the first row under its parent's pinned row
    assert view.GetFirstVisibleLine() == view.VisibleFromDocLine(62) - 1
    assert pump(lambda: view._sticky.lines == [0])
    view._sticky.activate(0)  # class A: at the very top nothing is pinned any more
    assert view.LineFromPosition(view.GetCurrentPos()) == 0
    assert pump(lambda: view._sticky.lines == [])


def test_a_caret_put_under_the_panel_is_scrolled_out(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [0, 1])
    view.GotoLine(10)  # the first visible row: behind the panel

    def clear() -> bool:
        caret = view.VisibleFromDocLine(view.LineFromPosition(view.GetCurrentPos()))
        return caret - view.GetFirstVisibleLine() >= len(view._sticky.lines)

    assert pump(clear)


def test_the_panel_never_takes_the_focus(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [0, 1])
    (panel,) = _panels(view)
    assert not panel.AcceptsFocus() and not panel.AcceptsFocusFromKeyboard()


def test_setting_off_creates_nothing(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    view.set_override("editor.sticky_scroll", False)
    assert view._sticky is None
    _scroll_to(view, 10)
    pump(lambda: False, timeout=0.2)
    assert _panels(view) == []


def test_setting_off_removes_the_panel(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [0, 1])
    view.set_override("editor.sticky_scroll", False)
    assert view._sticky is None
    assert pump(lambda: _panels(view) == [])


def test_a_view_flagged_no_sticky_scroll_never_gets_it(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    assert view._sticky is not None
    view.no_sticky_scroll = True  # what the diff view of a Claude proposal sets
    view.set_override("editor.sticky_scroll", True)
    assert view._sticky is None
    _scroll_to(view, 10)
    pump(lambda: False, timeout=0.2)
    assert _panels(view) == []


def test_large_file_mode_has_no_sticky_scroll(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    view.set_override("files.large_file_threshold_mb", 0.00001)
    assert view.is_large() and view._sticky is None


def test_plain_text_has_no_scopes(u3k: Any) -> None:
    view = u3k.new_file()
    view.AddText("".join(f"line {i}\n" for i in range(200)))
    _scroll_to(view, 50)
    pump(lambda: False, timeout=0.2)
    assert view._sticky is not None and view._sticky.lines == []
    assert _panels(view) == []


def test_zoom_and_theme_change_repaint(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [0, 1])
    (panel,) = _panels(view)
    view.set_font_delta(3)
    assert panel.line_height == view.TextHeight(0)
    assert panel.GetSize().height == 2 * panel.line_height + 1
    bitmap = wx.Bitmap(panel.GetSize().width, panel.GetSize().height)
    dc = wx.MemoryDC(bitmap)
    panel.draw(dc)  # no exception, with the new font size
    theme = u3k.app.theme
    view.configure(u3k.app.settings, theme)  # a theme change: the cached fonts are dropped
    assert panel._fonts == {}
    panel.draw(dc)
    dc.SelectObject(wx.NullBitmap)


def test_a_moved_view_gets_its_own_panel(u3k: Any, tmp_path: Path) -> None:
    old = _py(u3k, tmp_path)
    _scroll_to(old, 10)
    assert pump(lambda: old._sticky.lines == [0, 1])
    (old_panel,) = _panels(old)
    new = move_view(old, u3k.notebook)
    assert new._sticky is not None and new._sticky is not old._sticky
    assert pump(lambda: not old_panel)  # the old page (and its panel) is destroyed
    _scroll_to(new, 10)
    sticky = new._sticky
    assert pump(lambda: sticky.lines == [0, 1])
    (panel,) = _panels(new)
    assert panel is not old_panel and panel.IsShown()


def test_toggle_command_flips_the_user_setting(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    assert view._sticky is not None
    u3k.run_command("view.toggle_sticky_scroll")
    assert pump(lambda: not u3k.app.settings.get("editor.sticky_scroll", True))
    assert pump(lambda: view._sticky is None)
    u3k.run_command("view.toggle_sticky_scroll")
    assert pump(lambda: view._sticky is not None)


def test_fold_all_and_unfold_all_refresh_the_panel(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 70)  # inside def g
    assert pump(lambda: view._sticky.lines == [0, 62])
    (panel,) = _panels(view)
    u3k.run_command("editor.fold_all")
    # everything is folded: no document line at the top is inside a scope any more, and
    # nothing but the command told the panel
    assert view._sticky.lines == [] and not panel.IsShown()
    u3k.run_command("editor.unfold_all")
    _scroll_to(view, 70)
    assert pump(lambda: view._sticky.lines == [0, 62] and panel.IsShown())


def test_editing_a_pinned_header_shows_the_new_text(u3k: Any, tmp_path: Path) -> None:
    view = _py(u3k, tmp_path)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [0, 1])
    (panel,) = _panels(view)
    # same line count: the cheap key (pinned lines unchanged) must still see the new text
    view.SetTargetRange(view.PositionFromLine(1), view.GetLineEndPosition(1))
    view.ReplaceTarget("    def renamed(self):")
    _scroll_to(view, 11)
    assert pump(lambda: bool(panel.rows) and panel.rows[1][1] == b"    def renamed(self):")


def test_the_view_does_not_draw_over_its_siblings(u3k: Any, tmp_path: Path) -> None:
    # the panel is a sibling over the view: without WS_CLIPSIBLINGS on the view's native
    # window every paint and scroll of the editor wipes the pinned lines off the screen
    if not platform.IS_WINDOWS:
        return
    from untitled3000.platform import winclip

    view = _py(u3k, tmp_path)
    assert winclip.style(int(view.GetHandle())) & winclip.WS_CLIPSIBLINGS


def test_a_split_signature_pins_its_first_line(u3k: Any, tmp_path: Path) -> None:
    # 0 class A / 1 def f( / 2 self, / 3 ) -> None: / 4..43 body / 44 y = 1
    text = (
        "class A:\n    def f(\n        self,\n    ) -> None:\n"
        + "".join(f"        v{i} = {i}\n" for i in range(40))
        + "y = 1\n"
    )
    p = tmp_path / "split.py"
    p.write_bytes(text.encode("utf-8"))
    view = _open(u3k, p)
    _scroll_to(view, 10)
    assert pump(lambda: view._sticky.lines == [0, 1])  # "def f(", not ") -> None:"
    _scroll_to(view, 3)  # the closing line under the panel: still inside the def
    assert pump(lambda: view._sticky.lines == [0, 1])
