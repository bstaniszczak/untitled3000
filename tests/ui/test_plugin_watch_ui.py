"""Plugin file watches in the real editor (API 1.3.0, ``ctx.watch``): a plugin runtime
(``cad``) watches a temp project — globs, a named file, a named folder —, gets coalesced
batches on the GUI thread, never the editor's own saves, and stops with the plugin. The
pure rules: tests/core/test_plugin_watch.py; the watcher: tests/core/test_watch.py."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000 import api
from untitled3000.core import watch as watch_mod

pytestmark = pytest.mark.gui

TIMEOUT = 5.0


@pytest.fixture
def plugin(u3k: Any, tmp_path: Path) -> Iterator[Any]:
    """A running plugin ``cad`` (its runtime, as ``activate`` would get it)."""
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    rec = PluginRecord("cad", tmp_path / "cad", builtin=False)
    rt = rec.runtime = PluginRuntime(u3k.app.plugins, rec)
    yield rt
    rt.dispose()


class Got:
    """What the plugin's function received (and on which thread)."""

    def __init__(self) -> None:
        self.batches: list[list[api.FileEvent]] = []
        self.threads: set[int] = set()

    def __call__(self, events: Sequence[api.FileEvent]) -> None:
        self.batches.append(list(events))
        self.threads.add(threading.get_ident())

    @property
    def events(self) -> list[tuple[str, str, str | None]]:
        return [
            (e.kind, e.path.name, e.dest.name if e.dest else None)
            for batch in self.batches
            for e in batch
        ]

    def wait(self, want: tuple[str, str, str | None], timeout: float = TIMEOUT) -> None:
        assert pump(lambda: want in self.events, timeout=timeout), (want, self.events)

    def clear(self) -> None:
        self.batches.clear()


def _ready(u3k: Any) -> None:
    watches = u3k.app.plugins.watches.watches
    assert pump(lambda: all(w.ready for w in watches), timeout=TIMEOUT)


def _project(u3k: Any, tmp_path: Path, config: dict[str, Any] | None = None) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "build").mkdir()
    if config is not None:
        (root / ".untitled").mkdir()
        (root / ".untitled" / "project.json").write_text(json.dumps(config), encoding="utf-8")
    u3k.workspace.load(root)
    wait_project(u3k)
    return u3k.project_root


def _write(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


# == globs ======================================================================================
def test_glob_watch_reports_changes_in_batches_on_the_gui_thread(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    root = _project(u3k, tmp_path, {"exclude": ["build/"]})
    got = Got()
    handle = plugin.watch("*.py", got, debounce_ms=50)  # root: the window's project
    assert isinstance(handle, api.Disposable)
    _ready(u3k)
    _write(root / "src" / "part.py", "a = 1\n")
    got.wait(("created", "part.py", None))
    assert got.threads == {threading.get_ident()}
    _write(root / "src" / "part.py", "a = 2\n")
    got.wait(("modified", "part.py", None))
    (root / "src" / "part.py").rename(root / "src" / "shape.py")
    # macOS (FSEvents) may not pair a rename: then it is deleted + created
    assert pump(
        lambda: (
            ("moved", "part.py", "shape.py") in got.events
            or {("deleted", "part.py", None), ("created", "shape.py", None)} <= set(got.events)
        ),
        timeout=TIMEOUT,
    ), got.events
    (root / "src" / "shape.py").unlink()
    got.wait(("deleted", "shape.py", None))
    # not matched, excluded by the project, or created and deleted within one batch
    _write(root / "notes.txt", "x")
    _write(root / "build" / "gen.py", "x")
    _write(root / "src" / "temp.py", "x")
    (root / "src" / "temp.py").unlink()
    _write(root / "src" / "last.py", "x")
    got.wait(("created", "last.py", None))
    names = {name for _, name, _ in got.events}
    assert not names & {"notes.txt", "gen.py"}
    # created + deleted in one batch is nothing — macOS may report a "deleted" for it
    assert ("created", "temp.py", None) not in got.events
    if watch_mod.ORDERED_KINDS:
        assert "temp.py" not in names
    assert all(batch for batch in got.batches)  # never an empty call
    assert all(isinstance(e.path, Path) and e.path.is_absolute() for b in got.batches for e in b)

    handle.dispose()
    got.clear()
    _write(root / "src" / "after.py", "x")
    pump(lambda: False, timeout=0.5)
    assert got.events == []
    assert u3k.app.plugins.watches.watches == []


def test_path_globs_and_non_recursive_names(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    root = tmp_path / "models"
    (root / "deep").mkdir(parents=True)
    got_path, got_flat = Got(), Got()
    plugin.watch(["deep/*.step"], got_path, root=root, debounce_ms=0)
    plugin.watch(str(root / "*.stl"), got_flat, recursive=False, debounce_ms=0)
    _ready(u3k)
    _write(root / "deep" / "a.step", "x")
    _write(root / "deep" / "b.stl", "x")  # too deep for the flat watch
    _write(root / "c.stl", "x")
    got_path.wait(("created", "a.step", None))
    got_flat.wait(("created", "c.stl", None))
    pump(lambda: False, timeout=0.3)
    assert ("created", "b.stl", None) not in got_flat.events
    assert {n for _, n, _ in got_path.events} == {"a.step"}


# == named files and folders ====================================================================
def test_named_file_and_folder(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    root = tmp_path / "w"
    (root / "pkg").mkdir(parents=True)
    script = root / "script.py"  # does not exist yet
    got_file, got_dir = Got(), Got()
    plugin.watch(script, got_file, debounce_ms=0)
    plugin.watch(root / "pkg", got_dir, debounce_ms=0)
    _ready(u3k)
    _write(script, "print(1)\n")
    got_file.wait(("created", "script.py", None))
    _write(script, "print(22)\n")
    got_file.wait(("modified", "script.py", None))
    _write(root / "pkg" / "mod.py", "x")
    got_dir.wait(("created", "mod.py", None))
    (root / "pkg" / "sub").mkdir()
    got_dir.wait(("created", "sub", None))
    script.unlink()
    got_file.wait(("deleted", "script.py", None))
    assert all(name == "script.py" for _, name, _ in got_file.events)


def test_the_editors_own_saves_are_not_reported(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    root = _project(u3k, tmp_path)
    path = root / "src" / "body.py"
    _write(path, "x = 1\n")
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(path) is not None)
    view = u3k.find_view(path)
    got_glob, got_file = Got(), Got()
    plugin.watch("**/*.py", got_glob, debounce_ms=0)
    plugin.watch(path, got_file, debounce_ms=0)
    _ready(u3k)
    view.AppendText("y = 2\n")
    assert u3k.save_view(view, sync=True)
    pump(lambda: False, timeout=0.6)
    assert got_glob.events == [] and got_file.events == []
    _write(path, "changed elsewhere\n")  # another program
    # macOS (FSEvents): a file created a moment ago may be "created" again
    want = {("modified", "body.py", None)}
    if not watch_mod.ORDERED_KINDS:
        want.add(("created", "body.py", None))
    assert pump(lambda: bool(want & set(got_glob.events)), timeout=TIMEOUT), got_glob.events
    got_file.wait(("modified", "body.py", None))


# == limits and lifetime ========================================================================
def test_bad_arguments_and_the_limit(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    def fn(_events: Sequence[api.FileEvent]) -> None:
        pass

    with pytest.raises(TypeError):
        plugin.watch("*.py", "not a function", root=tmp_path)
    with pytest.raises(ValueError):
        plugin.watch("*.py", fn, root="relative/folder")
    with pytest.raises(ValueError):
        plugin.watch([], fn, root=tmp_path)
    with pytest.raises(ValueError):
        plugin.watch("*.py", fn, root=tmp_path, debounce_ms=20_000)
    with pytest.raises(TypeError):
        plugin.watch("*.py", fn, root=tmp_path, recursive="yes")
    if u3k.project_root is None:
        with pytest.raises(ValueError, match="relative"):
            plugin.watch("*.py", fn)
    for i in range(api.MAX_WATCHES):
        plugin.watch(tmp_path / f"f{i}.txt", fn)
    with pytest.raises(ValueError, match="at most"):
        plugin.watch(tmp_path / "one_more.txt", fn)
    _ready(u3k)
    watcher = u3k.app.watcher
    assert str(tmp_path / "f0.txt") in {str(p) for p in watcher.watched_files()}
    plugin.dispose()  # the plugin stops: every watch goes, the files are unwatched
    assert u3k.app.plugins.watches.watches == []
    assert not any(p.name.startswith("f") for p in watcher.watched_files())
    with pytest.raises(RuntimeError):
        plugin.watch("*.py", fn, root=tmp_path)


def test_a_failing_function_is_logged_and_the_watch_goes_on(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    calls: list[int] = []

    def fn(events: Sequence[api.FileEvent]) -> None:
        calls.append(len(events))
        raise RuntimeError("boom")

    plugin.watch("*.txt", fn, root=tmp_path, debounce_ms=0)
    _ready(u3k)
    _write(tmp_path / "a.txt", "1")
    assert pump(lambda: len(calls) >= 1, timeout=TIMEOUT)
    _write(tmp_path / "b.txt", "1")
    assert pump(lambda: len(calls) >= 2, timeout=TIMEOUT)
    assert "file watch callback failed" in u3k.app.plugins.log.text()


@pytest.mark.skipif(os.name != "nt", reason="drive letters")
def test_remote_folder_is_noted_in_the_plugins_log(
    u3k: Any, tmp_path: Path, plugin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    watcher = u3k.app.watcher
    monkeypatch.setattr(watcher, "_classify", lambda _p: "remote")
    warnings: list[str] = []
    monkeypatch.setattr(plugin.log, "warning", warnings.append)
    plugin.watch("*.py", lambda _e: None, root=tmp_path)
    _ready(u3k)
    assert any("is not watched" in w for w in warnings)
