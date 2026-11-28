"""ui.dark_mode → the native controls' appearance (explicit on every OS)."""

from __future__ import annotations

import pytest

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
