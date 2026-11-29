"""wx test fixtures: one wx.App per session, an Application with an isolated U3K_HOME."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import wx


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "lsp: GUI test that starts real language servers")
    config.addinivalue_line(
        "markers", "lsp_integration: tests against real language servers (deselect with -m)"
    )
    config.addinivalue_line(
        "markers", "dap_integration: tests against the real debugpy adapter (deselect with -m)"
    )


# a "CLI" that fails at once (not logged in): GUI tests never reach the real gh / glab
NO_FORGE_CLI = [sys.executable, "-I", "-c", "import sys; sys.exit(1)"]


@pytest.fixture(scope="session")
def wx_app() -> Iterator[wx.App]:
    app = wx.App(False)
    from untitled3000.ui.app import configure_wx

    configure_wx()
    yield app


@pytest.fixture
def u3k(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wx_app: wx.App,
) -> Iterator[Any]:
    from untitled3000.core.paths import default_paths
    from untitled3000.ui.app import Application
    from untitled3000.ui.commands import register_builtin_commands
    from untitled3000.ui.lsp.hub import LspHub
    from untitled3000.ui.main_frame import MainFrame

    monkeypatch.setenv("U3K_HOME", str(tmp_path / "home"))
    # Claude Code lock files of the bridge: never in the user's ~/.claude
    monkeypatch.setenv("U3K_CLAUDE_HOME", str(tmp_path / "claude-home"))
    if request.node.get_closest_marker("lsp") is None:
        # GUI tests open .py files: don't start real language servers unless asked to
        monkeypatch.setattr(LspHub, "enabled", lambda self: False)
    app = Application(default_paths())
    # never the real gh / glab: tests that need a forge install the fakes (use_cli)
    app.forge.gh_argv = app.forge.glab_argv = NO_FORGE_CLI
    register_builtin_commands(app.registry)
    frame = MainFrame(app)
    frame.Show()
    yield frame
    for w in list(app.windows):  # a test may have closed/replaced the frame
        if w:
            w.Close(force=True)
    pump(lambda: False, timeout=0.05)
    app.shutdown()


def new_window(app: Any) -> Any:
    """Open another MainFrame on the same Application (e.g. after closing the first)."""
    from untitled3000.ui.main_frame import MainFrame

    frame = MainFrame(app)
    frame.Show()
    return frame


def pump(until: Callable[[], bool], timeout: float = 3.0) -> bool:
    """Run the wx event loop until ``until()`` is true (or timeout).

    Uses an *active* GUI event loop so that timers (``wx.CallLater``, debounces) fire too —
    a bare ``wx.Yield()`` outside ``MainLoop`` doesn't deliver them.
    """
    deadline = time.monotonic() + timeout
    app = wx.GetApp()
    loop = wx.GUIEventLoop()
    previous = wx.EventLoopBase.GetActive()
    wx.EventLoopBase.SetActive(loop)
    try:
        while time.monotonic() < deadline:
            # bounded: a WebView2 child keeps the queue non-empty (it posts messages all the
            # time), so "while Pending()" would never end
            for _ in range(200):
                # DispatchTimeout, not Dispatch: on macOS Pending() can be true while no event
                # is ready, and Dispatch() then blocks until the next OS event (a test or its
                # teardown hung for minutes)
                if not loop.Pending() or loop.DispatchTimeout(1) <= 0:
                    break
            app.ProcessPendingEvents()
            loop.ProcessIdle()
            if until():
                return True
            time.sleep(0.005)
        return until()
    finally:
        wx.EventLoopBase.SetActive(previous)


def wait_project(frame: Any, timeout: float = 5.0) -> None:
    """After ``workspace.load`` / ``switch`` / ``open_folder``: the project's settings, file
    tree and index arrive asynchronously (ui/project_open.py) — wait for them."""
    assert pump(lambda: not frame.opener.pending, timeout=timeout)


def wait_tabs(frame: Any, timeout: float = 5.0) -> None:
    """After a restore: the active tab and the hot-exit buffers are built asynchronously;
    the other restored tabs stay placeholders (ui/lazy_tabs.py)."""
    assert pump(
        lambda: (
            not any(ph.dirty or ph.loading for ph in frame.lazy.placeholders())
            and (frame.notebook.GetSelection() < 0 or frame.active_view() is not None)
        ),
        timeout=timeout,
    )


# -- modal questions (ui/dialogs.py) and the Recycle Bin, answered by tests ------------
class Answers:
    """Scripted answers for ui/dialogs.py; records every question."""

    def __init__(self, mp: pytest.MonkeyPatch) -> None:
        from untitled3000.ui import dialogs

        self.calls: list[tuple[str, Any]] = []
        self.save = "discard"
        self.confirms: list[bool] = []
        self.deleted = "keep"
        self.names: list[str | None] = []
        self.save_paths: list[Path | None] = []
        mp.setattr(dialogs, "ask_save_changes", self._save)
        mp.setattr(dialogs, "confirm", self._confirm)
        mp.setattr(dialogs, "ask_deleted_dirty", self._deleted)
        mp.setattr(dialogs, "ask_name", self._name)
        mp.setattr(dialogs, "ask_save_path", self._save_path)

    def _save(self, parent: Any, names: list[str], *, verb: str = "") -> str:
        self.calls.append(("save", list(names)))
        return self.save

    def _confirm(self, parent: Any, message: str, *, action: str) -> bool:
        self.calls.append(("confirm", message))
        return self.confirms.pop(0) if self.confirms else False

    def _deleted(self, parent: Any, names: list[str]) -> str:
        self.calls.append(("deleted", list(names)))
        return self.deleted

    def _name(self, parent: Any, prompt: str, value: str, validate: Any) -> str | None:
        self.calls.append(("name", prompt))
        return self.names.pop(0) if self.names else None

    def _save_path(self, parent: Any, name: str, folder: str) -> Path | None:
        self.calls.append(("save_path", name))
        return self.save_paths.pop(0) if self.save_paths else None

    def kinds(self) -> list[str]:
        return [k for k, _ in self.calls]


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Answers:
    return Answers(monkeypatch)


@pytest.fixture
def trash(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """send2trash.send2trash → record the call and remove the item (never the real bin)."""
    import send2trash

    from untitled3000.core import fileops

    calls: list[str] = []

    def fake(path: str) -> None:
        calls.append(path)
        fileops.delete_permanently(Path(path))

    monkeypatch.setattr(send2trash, "send2trash", fake)
    return calls
