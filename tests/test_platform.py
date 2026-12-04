"""platform.pick_folder: the portable wrapper around the native folder picker.

The real dialog is modal, so it is never shown here — ``winfolder.pick_folder`` is replaced.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000 import platform
from untitled3000.platform import FolderPickerUnavailable


def test_pick_folder_unavailable_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "IS_WINDOWS", False)
    with pytest.raises(FolderPickerUnavailable):
        platform.pick_folder(None, "Open Folder")


@pytest.mark.skipif(not platform.IS_WINDOWS, reason="Windows folder picker")
def test_pick_folder_result_cancel_and_com_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from untitled3000.platform import winfolder

    calls: list[tuple[object, ...]] = []
    answers: list[object] = [
        "\\\\wsl.localhost\\Ubuntu\\home\\me",
        None,
        winfolder.FolderPickerError("CoCreateInstance failed"),
    ]

    def fake(hwnd: int | None, title: str, initial: object) -> str | None:
        calls.append((hwnd, title, initial))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer  # pyright: ignore[reportReturnType]

    monkeypatch.setattr(winfolder, "pick_folder", fake)
    assert platform.pick_folder(42, "Open Folder", "C:\\") == Path(
        r"\\wsl.localhost\Ubuntu\home\me"
    )
    assert platform.pick_folder(42, "Open Folder") is None
    with pytest.raises(FolderPickerUnavailable, match="CoCreateInstance"):
        platform.pick_folder(None)
    assert calls[0] == (42, "Open Folder", "C:\\")


@pytest.mark.skipif(not platform.IS_WINDOWS, reason="Windows folder picker")
def test_winfolder_com_ids_parse() -> None:
    from untitled3000.platform import winfolder

    g = winfolder._guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")  # pyright: ignore[reportPrivateUsage]
    assert g.Data1 == 0xDC1C5A9C
    with pytest.raises(winfolder.FolderPickerError):
        winfolder._guid("not a guid")  # pyright: ignore[reportPrivateUsage]


# -- hide_from_taskbar (the GUI tests' quiet windows) -------------------------------------------
def test_hide_from_taskbar_is_false_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "IS_WINDOWS", False)
    assert platform.hide_from_taskbar(1234) is False
    assert platform.hide_from_taskbar(0) is False


@pytest.mark.skipif(not platform.IS_WINDOWS, reason="Win32 window owners")
def test_hide_from_taskbar_owns_the_window_and_drops_app_window() -> None:
    # never-shown ctypes windows: nothing appears on the screen
    from untitled3000.platform import winquiet

    hwnd = winquiet.hidden_window(winquiet.WS_EX_APPWINDOW)
    try:
        assert winquiet.owner_of(hwnd) == 0
        assert platform.hide_from_taskbar(hwnd)
        owner = winquiet.hidden_owner()
        assert owner and winquiet.owner_of(hwnd) == owner
        assert not winquiet.ex_style(hwnd) & winquiet.WS_EX_APPWINDOW
        assert winquiet.hidden_owner() == owner  # one owner per process
    finally:
        winquiet.destroy(hwnd)
    assert not platform.hide_from_taskbar(hwnd)  # gone


# -- clip_siblings (the sticky scroll panel over the editor) ------------------------------------
def test_clip_siblings_is_false_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "IS_WINDOWS", False)
    assert platform.clip_siblings(1234) is False
    assert platform.clip_siblings(0) is False


@pytest.mark.skipif(not platform.IS_WINDOWS, reason="Win32 window styles")
def test_clip_siblings_sets_the_window_style() -> None:
    # a never-shown ctypes window: nothing appears on the screen
    from untitled3000.platform import winclip, winquiet

    top = winquiet.hidden_window(0)
    try:
        # a child: Windows gives every top-level window the style by itself
        hwnd = int(
            winquiet._user32.CreateWindowExW(  # pyright: ignore[reportPrivateUsage]
                0, "STATIC", "", 0x40000000, 0, 0, 0, 0, top, None, None, None
            )
        )
        assert hwnd
        assert not winclip.style(hwnd) & winclip.WS_CLIPSIBLINGS
        assert platform.clip_siblings(hwnd)
        assert winclip.style(hwnd) & winclip.WS_CLIPSIBLINGS
        assert platform.clip_siblings(hwnd)  # again: still there
    finally:
        winquiet.destroy(top)  # takes the child with it
    assert not platform.clip_siblings(hwnd)  # gone


def test_is_redirected_sees_links_and_junctions(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "plain").mkdir()
    (tmp_path / "file").write_text("x", encoding="utf-8")
    assert not platform.is_redirected(tmp_path / "plain")
    assert not platform.is_redirected(tmp_path / "file")
    assert not platform.is_redirected(tmp_path / "missing")
    assert not platform.is_redirected(tmp_path / "file" / "below")  # not a directory
    try:
        platform.make_directory_link(target, tmp_path / "link")  # a junction on Windows
    except OSError as e:  # pragma: no cover - a file system without links
        pytest.skip(f"cannot make a link: {e}")
    assert platform.is_redirected(tmp_path / "link")
    assert not platform.is_redirected(tmp_path / "link" / "x")  # below it: missing


def test_prefers_reduced_motion_is_a_bool_or_unknown() -> None:
    assert platform.prefers_reduced_motion() in (True, False, None)


def test_prefers_reduced_motion_unknown_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "IS_WINDOWS", False)
    assert platform.prefers_reduced_motion() is None


@pytest.mark.skipif(not platform.IS_WINDOWS, reason="Windows animation setting")
def test_prefers_reduced_motion_follows_the_animation_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from untitled3000.platform import windows

    monkeypatch.setattr(windows, "client_area_animation", lambda: False)
    assert platform.prefers_reduced_motion() is True
    monkeypatch.setattr(windows, "client_area_animation", lambda: True)
    assert platform.prefers_reduced_motion() is False
    monkeypatch.setattr(windows, "client_area_animation", lambda: None)
    assert platform.prefers_reduced_motion() is None
