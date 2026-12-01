"""Settings, theme and zoom changes restyle only the tabs that are shown; hidden tabs catch up
when they are shown (review W-14: every change restyled every tab, 20-80 ms each)."""

from __future__ import annotations

from typing import Any

import wx.stc as stc

from tests.ui.conftest import pump
from untitled3000.core.settings import parse_settings_object
from untitled3000.ui.editor.page import EditorPage


def _settings(frame: Any, values: dict[str, Any]) -> None:
    frame.app.settings.set_layer("user", parse_settings_object(values))


def _count_configures(monkeypatch: Any) -> list[Any]:
    calls: list[Any] = []
    real = EditorPage.configure

    def counting(self: EditorPage, settings: Any, theme: Any) -> None:
        calls.append(self.view)
        real(self, settings, theme)

    monkeypatch.setattr(EditorPage, "configure", counting)
    return calls


def test_a_settings_change_configures_the_shown_tab_and_the_rest_when_shown(
    u3k: Any, monkeypatch: Any
) -> None:
    views = [u3k.new_file() for _ in range(5)]
    shown = views[-1]
    assert u3k.active_view() is shown
    calls = _count_configures(monkeypatch)
    _settings(u3k, {"editor": {"tab_size": 7}})
    assert calls == [shown] and shown.GetTabWidth() == 7
    assert all(v.GetTabWidth() != 7 for v in views[:-1])
    u3k.focus_view(views[0])
    assert pump(lambda: views[0].GetTabWidth() == 7)
    assert calls == [shown, views[0]]
    u3k.focus_view(shown)  # already up to date: not configured again
    pump(lambda: False, timeout=0.1)
    assert calls == [shown, views[0]]


def test_zoom_restyles_hidden_tabs_when_shown(u3k: Any, monkeypatch: Any) -> None:
    a = u3k.new_file()
    b = u3k.new_file()
    size = a.StyleGetSize(stc.STC_STYLE_DEFAULT)
    calls = _count_configures(monkeypatch)
    assert u3k.run_command("view.font_bigger")
    assert calls == [b] and b.StyleGetSize(stc.STC_STYLE_DEFAULT) == size + 1
    assert a.StyleGetSize(stc.STC_STYLE_DEFAULT) == size
    u3k.focus_view(a)
    assert pump(lambda: a.StyleGetSize(stc.STC_STYLE_DEFAULT) == size + 1)
    assert u3k.run_command("view.font_reset")
    assert a.StyleGetSize(stc.STC_STYLE_DEFAULT) == size
    u3k.focus_view(b)
    assert pump(lambda: b.StyleGetSize(stc.STC_STYLE_DEFAULT) == size)


def test_the_shown_tab_of_every_group_is_configured_at_once(u3k: Any) -> None:
    left = u3k.new_file()
    right = u3k.new_file()
    assert u3k.run_command("view.split_right")  # the active tab (right) → a new group
    assert pump(lambda: u3k.notebook.group_count() == 2)
    _settings(u3k, {"editor": {"tab_size": 5}})
    assert left.GetTabWidth() == 5 and right.GetTabWidth() == 5
