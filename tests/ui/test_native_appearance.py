"""ui.dark_mode → the native controls' appearance (explicit on every OS), switched live."""

from __future__ import annotations

import sys
from typing import Any

import pytest
import wx

from untitled3000 import platform
from untitled3000.core.settings import parse_settings_object
from untitled3000.ui import app as app_mod
from untitled3000.ui.app import native_appearance


@pytest.mark.parametrize(
    ("mode", "theme_dark", "want"),
    [
        ("auto", True, "dark"),
        ("auto", False, "light"),
        ("on", False, "dark"),
        ("off", True, "light"),
        ("bogus", True, "dark"),  # unknown values behave like "auto"
    ],
)
def test_native_appearance(mode: str, theme_dark: bool, want: str) -> None:
    assert native_appearance(mode, theme_dark) == want


# -- live switch --------------------------------------------------------------------------------
def _user(u3k: Any, data: dict[str, Any]) -> None:
    u3k.app.settings.set_layer("user", parse_settings_object(data))


def test_theme_change_switches_the_native_controls_live(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        app_mod,
        "apply_native_appearance",
        lambda wx_app, appearance, *, live=False: calls.append((appearance, live)),
    )
    app = u3k.app
    app.sync_native_appearance(live=False)  # what startup does (default theme: dark)
    assert calls == [("dark", False)]
    _user(u3k, {"theme": "light"})
    assert calls[-1] == ("light", True)
    _user(u3k, {"theme": "light", "editor": {"font_size": 12}})  # no theme change
    _user(u3k, {"theme": "untitled-light"})  # another light theme: nothing to switch
    assert len(calls) == 2
    _user(u3k, {"theme": "untitled-light", "ui": {"dark_mode": "on"}})
    assert calls[-1] == ("dark", True)
    _user(u3k, {"theme": "dark", "ui": {"dark_mode": "off"}})
    assert calls[-1] == ("light", True)
    _user(u3k, {"theme": "dark"})  # back to "auto"
    assert calls[-1] == ("dark", True)
    assert app.applied_appearance == "dark"


def test_no_live_switch_before_the_startup_appearance(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tests and tools that never applied an appearance get no native calls."""
    calls: list[str] = []
    monkeypatch.setattr(app_mod, "apply_native_appearance", lambda *a, **k: calls.append(a[1]))
    _user(u3k, {"theme": "light"})
    assert calls == []


class _FakeWxApp:
    def __init__(self) -> None:
        self.dark_modes: list[int] = []
        self.appearances: list[Any] = []

    def MSWEnableDarkMode(self, flags: int) -> bool:
        self.dark_modes.append(flags)
        return True

    def SetAppearance(self, appearance: Any) -> Any:
        self.appearances.append(appearance)
        return wx.App.AppearanceResult.Ok


@pytest.mark.skipif(wx.Platform != "__WXMSW__", reason="the Windows path")
def test_live_switch_on_windows_rethemes_every_window(monkeypatch: pytest.MonkeyPatch) -> None:
    themed: list[bool] = []
    monkeypatch.setattr(platform, "set_native_dark_mode", lambda dark: themed.append(dark) or 1)
    fake = _FakeWxApp()
    app_mod.apply_native_appearance(fake, "dark", live=False)  # type: ignore[arg-type]
    app_mod.apply_native_appearance(fake, "light", live=False)  # type: ignore[arg-type]
    assert fake.dark_modes == [wx.App.DarkMode_Always] and themed == []  # startup: wx only
    app_mod.apply_native_appearance(fake, "light", live=True)  # type: ignore[arg-type]
    app_mod.apply_native_appearance(fake, "dark", live=True)  # type: ignore[arg-type]
    assert fake.dark_modes[1:] == [wx.App.DarkMode_Auto, wx.App.DarkMode_Always]
    assert themed == [False, True]


@pytest.mark.skipif(wx.Platform == "__WXMSW__", reason="the macOS / GTK path")
def test_live_switch_elsewhere_uses_set_appearance() -> None:
    fake = _FakeWxApp()
    app_mod.apply_native_appearance(fake, "light", live=True)  # type: ignore[arg-type]
    assert fake.appearances == [wx.App.Appearance.Light]


# -- Windows: every native window of the GUI thread --------------------------------------------
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Win32 window themes")


@windows_only
@pytest.mark.parametrize(
    ("cls", "dark", "want"),
    [
        ("Scintilla", True, ("DarkMode_Explorer", None)),
        ("Scintilla", False, (None, None)),
        ("wxWindowNR", True, ("DarkMode_Explorer", None)),
        ("SysTreeView32", True, ("DarkMode_Explorer", None)),
        ("SysListView32", False, ("Explorer", None)),
        ("ComboBox", True, ("DarkMode_CFD", None)),
        ("SysHeader32", True, ("DarkMode_ItemsView", None)),
        ("msctls_statusbar32", True, (None, "ExplorerStatusBar")),
        ("msctls_statusbar32", False, (None, None)),
    ],
)
def test_theme_for_class(cls: str, dark: bool, want: tuple[str | None, str | None]) -> None:
    from untitled3000.platform import windark

    assert windark.theme_for_class(cls, dark) == want


@windows_only
def test_web_views_and_menus_are_left_alone() -> None:
    from untitled3000.platform import windark

    assert windark.skipped("Chrome_WidgetWin_0")
    assert windark.skipped("Chrome_RenderWidgetHostHWND")
    assert windark.skipped("#32768")
    assert not windark.skipped("Scintilla")


@windows_only
def test_apply_themes_every_child_window(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The editor, trees, panes and the minimap of an open window (and its hidden children)
    are all re-themed — nothing keeps the old scroll bars."""
    from untitled3000.platform import windark

    seen: dict[int, bool] = {}
    real = windark.theme_window

    def spy(hwnd: int, dark: bool) -> bool:
        seen[hwnd] = dark
        return real(hwnd, dark)

    monkeypatch.setattr(windark, "theme_window", spy)
    frame = u3k
    frame.new_file()
    wx.SafeYield()
    try:
        count = platform.set_native_dark_mode(True)
        wanted = [frame.active_view(), frame.minimap, frame.files_pane, frame.outline]
        for win in [w for w in wanted if isinstance(w, wx.Window)]:
            assert seen.get(int(win.GetHandle())) is True, win
        assert count > 10
        assert int(frame.GetHandle()) in seen
        seen.clear()
        platform.set_native_dark_mode(False)
        assert seen.get(int(frame.active_view().GetHandle())) is False
    finally:
        windark.set_app_mode(False)
