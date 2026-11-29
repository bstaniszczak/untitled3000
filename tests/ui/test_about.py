"""Help: About — the dialog shows the logo (on a light card) and the versions."""

from __future__ import annotations

from typing import Any

from untitled3000 import __version__
from untitled3000.ui.about import AboutDialog, logo_bundle, version_text


def test_logo_is_shipped_and_scaled(wx_app: Any) -> None:
    bundle = logo_bundle()
    assert bundle is not None and bundle.IsOk()
    size = bundle.GetDefaultSize()
    assert (size.width, size.height) == (480, 160)


def test_about_dialog(u3k: Any) -> None:
    dlg = AboutDialog(u3k)
    try:
        assert dlg.logo is not None
        assert f"Version {__version__}" in dlg.info.GetLabel()
        assert "Marcin Staniszczak" in dlg.author.GetLabel()
        assert "Python " in version_text() and "wxPython" in version_text()
    finally:
        dlg.Destroy()


def test_a_development_build_says_so(monkeypatch: Any, wx_app: Any) -> None:
    from untitled3000.ui import about

    monkeypatch.setattr(about, "__version__", "0.2.0.dev0")
    assert version_text().startswith("Version 0.2.0.dev0 (development build)\n")
    monkeypatch.setattr(about, "__version__", "0.2.0")
    assert version_text().startswith("Version 0.2.0\n")


def test_about_dialog_width_is_bounded(u3k: Any) -> None:
    # macOS: an oversized best size of a child made the fitted dialog span the whole screen
    from untitled3000.ui.about import LOGO_WIDTH

    dlg = AboutDialog(u3k)
    try:
        limit = dlg.FromDIP(LOGO_WIDTH) + 2 * dlg.FromDIP(18)
        assert dlg.GetClientSize().width <= limit
        assert dlg.GetClientSize().width >= dlg.FromDIP(LOGO_WIDTH)
    finally:
        dlg.Destroy()
