"""Open Folder quick picker (recent / pinned / WSL / Browse…) and the folder dialog fallback.

No real modal dialog is ever shown: ``platform.pick_folder`` and ``wx_pick_folder`` are
replaced, ``wsl.exe`` is never run (``services.wsl.list_distros`` is faked) and the background
existence check is replaced where paths don't exist.
"""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump
from untitled3000 import platform
from untitled3000.core.folder_choices import FolderChoice
from untitled3000.core.paths import normalize_path, wsl_path
from untitled3000.core.settings import parse_settings_object
from untitled3000.core.wsl import Distro
from untitled3000.services import wsl as wsl_service
from untitled3000.ui import folder_picker
from untitled3000.ui.palette import QuickPanel

UBUNTU = Distro("Ubuntu-22.04", running=True, homes=("me",))


@pytest.fixture
def opened(u3k: Any, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Folders the window was asked to open (``MainFrame.open_folder`` is recorded)."""
    calls: list[Path] = []
    monkeypatch.setattr(u3k, "open_folder", lambda root, **kw: calls.append(root))
    return calls


@pytest.fixture
def distros(monkeypatch: pytest.MonkeyPatch) -> list[Distro]:
    found: list[Distro] = [UBUNTU, Distro("Debian")]

    async def fake(**kw: Any) -> list[Distro]:
        return list(found)

    monkeypatch.setattr(wsl_service, "list_distros", fake)
    return found


@pytest.fixture(autouse=True)
def _panel_keeps_focus(monkeypatch: pytest.MonkeyPatch) -> None:
    """The quick panel closes when it is deactivated and the focus is elsewhere
    (``QuickPanel._maybe_dismiss``). Activation is the desktop's, not the test's: under load
    the new main frame's own activation can arrive after the panel was shown and close it
    at a random point (the pump dispatches it before checking anything). These tests are
    about the picker's entries, so focus loss leaves the panel open here."""
    monkeypatch.setattr(QuickPanel, "_maybe_dismiss", lambda self: None)


def _show_picker(u3k: Any) -> Any:
    assert u3k.run_command("project.open_folder")
    panel = u3k.palette
    assert panel is not None and panel.IsShown()  # shown synchronously: nothing to wait for
    return panel


def _choose(panel: Any, kind: str, title_part: str = "") -> None:
    for i, (item, _m) in enumerate(panel.results):
        choice: FolderChoice = item.payload
        if choice.kind == kind and title_part in choice.title:
            panel.list.SetSelection(i)
            panel._accept()
            return
    raise AssertionError(f"no {kind} entry {title_part!r}")


def test_picker_sections(u3k: Any, tmp_path: Path, distros: list[Distro]) -> None:
    recent, pinned = tmp_path / "recent-proj", tmp_path / "pinned"
    u3k.app.recent_projects.add(recent)
    u3k.app.settings.set_layer(
        "user",
        parse_settings_object(
            {"projects": {"pinned_roots": [{"path": str(pinned), "name": "My pins"}]}}
        ),
    )
    panel = _show_picker(u3k)
    assert pump(lambda: any(it.payload.kind == "wsl" for it in panel.items))
    rows = [(it.payload.kind, it.text, it.hint) for it in panel.items]
    assert rows[0][:2] == ("browse", "Browse…")  # Enter right away = the folder dialog
    assert rows[1] == ("recent", f"recent-proj — {normalize_path(recent)}", "Recent")
    assert rows[2] == ("pinned", f"My pins — {normalize_path(pinned)}", "Pinned")
    assert rows[3:] == [
        ("wsl", "Ubuntu-22.04: /", "Linux (WSL)"),
        ("wsl", "Ubuntu-22.04: /home/me", "Linux (WSL)"),
        ("wsl", "Debian: /", "Linux (WSL) · not running"),
    ]
    assert u3k.app.wsl_distros == distros  # cached: the next panel shows them at once
    panel.dismiss()


def test_picker_without_wsl_has_no_wsl_section(
    u3k: Any, monkeypatch: pytest.MonkeyPatch, distros: list[Distro]
) -> None:
    distros.clear()
    panel = _show_picker(u3k)
    pump(lambda: False, timeout=0.2)
    assert [it.payload.kind for it in panel.items] == ["browse"]
    panel.dismiss()
    # ...and none at all when switched off (no discovery either)
    u3k.app.settings.set_layer(
        "user", parse_settings_object({"projects": {"wsl": {"enabled": False}}})
    )
    u3k.app.wsl_distros = [UBUNTU]

    async def boom(**kw: Any) -> list[Distro]:
        raise AssertionError("WSL discovery must not run when disabled")

    monkeypatch.setattr(wsl_service, "list_distros", boom)
    panel = _show_picker(u3k)
    pump(lambda: False, timeout=0.2)
    assert [it.payload.kind for it in panel.items] == ["browse"]
    panel.dismiss()


@pytest.mark.skipif(sys.platform != "win32", reason="WSL folders exist on Windows only")
def test_choosing_a_wsl_entry_opens_its_path(
    u3k: Any,
    monkeypatch: pytest.MonkeyPatch,
    distros: list[Distro],
    opened: list[Path],
) -> None:
    checked: list[Path] = []
    monkeypatch.setattr(folder_picker, "folder_exists", lambda p: checked.append(p) or True)
    panel = _show_picker(u3k)
    assert pump(lambda: any(it.payload.kind == "wsl" for it in panel.items))
    _choose(panel, "wsl", "/home/me")
    home = wsl_path("Ubuntu-22.04", "/home/me")
    assert pump(lambda: opened == [home])
    assert str(opened[0]) == r"\\wsl.localhost\Ubuntu-22.04\home\me"
    assert checked == [home]  # checked in the background before opening


def test_missing_folder_is_reported_not_opened(
    u3k: Any, tmp_path: Path, distros: list[Distro], opened: list[Path]
) -> None:
    gone = tmp_path / "gone"
    u3k.app.recent_projects.add(gone)
    panel = _show_picker(u3k)
    _choose(panel, "recent", "gone")
    assert pump(lambda: "Folder not found" in u3k.status.GetStatusText(0))
    assert opened == []


def test_browse_uses_the_native_picker(
    u3k: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    distros: list[Distro],
    opened: list[Path],
) -> None:
    calls: list[tuple[Any, ...]] = []

    def pick(hwnd: int | None, title: str = "", initial: Any = None) -> Path | None:
        calls.append((hwnd, title, initial))
        return tmp_path

    monkeypatch.setattr(platform, "pick_folder", pick)
    monkeypatch.setattr(
        folder_picker, "wx_pick_folder", lambda *a: pytest.fail("no fallback expected")
    )
    panel = _show_picker(u3k)
    _choose(panel, "browse")
    assert pump(lambda: opened == [normalize_path(tmp_path)])
    assert calls == [(u3k.GetHandle(), "Open Folder", None)]
    assert u3k.app.state.misc[folder_picker.LAST_FOLDER_KEY] == str(normalize_path(tmp_path))
    # the next dialog starts in the folder used last
    assert u3k.run_command("project.browse_folder")
    assert calls[-1][2] == normalize_path(tmp_path)


def test_browse_falls_back_to_wx_dir_dialog(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: list[Path]
) -> None:
    def unavailable(*a: Any, **kw: Any) -> Path | None:
        raise platform.FolderPickerUnavailable("CoCreateInstance failed")

    fallback: list[Any] = []
    monkeypatch.setattr(platform, "pick_folder", unavailable)
    monkeypatch.setattr(
        folder_picker, "wx_pick_folder", lambda win, initial: fallback.append(win) or tmp_path
    )
    assert u3k.run_command("project.browse_folder")
    assert fallback == [u3k]
    assert pump(lambda: opened == [normalize_path(tmp_path)])


def test_browse_cancelled_opens_nothing(
    u3k: Any, monkeypatch: pytest.MonkeyPatch, opened: list[Path]
) -> None:
    monkeypatch.setattr(platform, "pick_folder", lambda *a, **kw: None)
    assert u3k.run_command("project.browse_folder")
    pump(lambda: False, timeout=0.1)
    assert opened == []


def test_open_folder_with_path_opens_the_project(u3k: Any, tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    assert u3k.run_command("project.open_folder", {"path": str(proj)})
    assert pump(lambda: u3k.project_root == normalize_path(proj))
    assert u3k.GetTitle().startswith("proj — ")


def test_late_wsl_results_do_not_touch_a_reused_panel(
    u3k: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    async def late(**kw: Any) -> list[Distro]:  # answers only when the test says so
        await asyncio.get_running_loop().run_in_executor(None, release.wait, 10)
        return [UBUNTU]

    monkeypatch.setattr(wsl_service, "list_distros", late)
    try:
        panel = _show_picker(u3k)
        assert [it.payload.kind for it in panel.items] == ["browse"]  # discovery running
        # another picker takes the panel over before the WSL results arrive
        panel.show([], lambda it: None)
        assert not panel.replace_items([], owner=lambda it: None)
    finally:
        release.set()  # (a failed assertion must not leave the fake waiting)
    # the results arrive (they are cached for the next picker) but the panel is left alone
    assert pump(lambda: u3k.app.wsl_distros == [UBUNTU])
    assert panel.IsShown() and panel.items == []
    panel.dismiss()
