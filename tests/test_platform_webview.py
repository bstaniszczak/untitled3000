"""``platform/webview.py``: the WebKitGTK library is the one already loaded, never a second."""

from __future__ import annotations

from typing import Any

import pytest

from untitled3000.platform import webview


class _Lib:
    def __init__(self, name: str) -> None:
        self.name = name
        self.webkit_web_view_evaluate_javascript = lambda *a: None


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webview, "_found", {})


def _fake_cdll(monkeypatch: pytest.MonkeyPatch, loaded: set[str]) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    def cdll(name: str, mode: int = 0) -> Any:
        calls.append((name, mode))
        if name not in loaded:
            raise OSError(f"{name}: not loaded")
        return _Lib(name)

    monkeypatch.setattr(webview.ctypes, "CDLL", cdll)
    return calls


def test_uses_the_webkit_wx_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    # wx linked against 4.0: 4.1 is installed too, but must not be loaded next to it
    calls = _fake_cdll(monkeypatch, {"libwebkit2gtk-4.0.so.37"})
    lib = webview._webkit_lib()
    assert lib is not None and lib.name == "libwebkit2gtk-4.0.so.37"
    assert [n for n, _ in calls] == list(webview.WEBKITGTK_LIBS)
    assert all(mode == webview._NOLOAD for _, mode in calls)  # never a plain load
    assert webview._gtk_functions() is not None


def test_nothing_loaded_is_not_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_cdll(monkeypatch, set())
    assert webview._webkit_lib() is None
    assert webview._gtk_functions() is None
    assert webview._run_gtk(1, b"x") is False  # the caller falls back to wx
    _fake_cdll(monkeypatch, {"libwebkit2gtk-4.1.so.0"})  # wx's web view came up later
    assert webview._webkit_lib().name == "libwebkit2gtk-4.1.so.0"
