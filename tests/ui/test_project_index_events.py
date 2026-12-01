"""ProjectIndex without windows: the watcher's tree events are handled in one GUI turn per
burst, deleted folders are removed in one pass, new folders rescanned once per burst."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.core.watch import Changed, Created, Deleted, Rescan, TreeEvent
from untitled3000.ui import project_index as pi
from untitled3000.ui.project_index import ProjectIndex


class FakeTree:
    def __init__(self, sink: Any) -> None:
        self.sink = sink
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeWatcher:
    def __init__(self) -> None:
        self.tree: FakeTree | None = None

    def watch_tree(self, root: Path, sink: Any, *, ignore: Any = None) -> FakeTree:
        self.tree = FakeTree(sink)
        return self.tree


class Recorder:
    """Listener and stand-in for the language servers' ``tree_event``."""

    def __init__(self) -> None:
        self.events: list[TreeEvent] = []
        self.lsp: list[TreeEvent] = []

    def __call__(self, ev: TreeEvent) -> None:
        self.events.append(ev)

    def tree_event(self, root: Path, ev: TreeEvent) -> None:
        self.lsp.append(ev)


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    builds: list[Path | None] = []
    monkeypatch.setattr(ProjectIndex, "build", lambda self, subdir=None: builds.append(subdir))
    rec = Recorder()
    app = SimpleNamespace(
        dispatcher=ManualDispatcher(),
        watcher=FakeWatcher(),
        settings=SimpleNamespace(get=lambda k, d=None: d),
        lsp=rec,
        windows=[],
    )
    idx = ProjectIndex(app, tmp_path, [])  # type: ignore[arg-type]
    idx.listeners.append(rec)
    builds.clear()  # the initial full build
    return SimpleNamespace(app=app, idx=idx, root=tmp_path, builds=builds, rec=rec)


def send(s: Any, *events: TreeEvent) -> None:
    for ev in events:
        s.app.watcher.tree.sink(ev)


def created(path: Path, is_dir: bool = False) -> Created:
    return Created(path, 0, 0, is_dir)


def test_a_burst_is_one_dispatcher_post(setup) -> None:
    s = setup
    send(s, *(created(s.root / f"f{i}.py") for i in range(50)))
    assert s.app.dispatcher.queue.pending() == 1  # one GUI turn for the whole burst
    assert len(s.idx.index) == 0  # nothing handled before it runs
    s.app.dispatcher.run_pending()
    assert len(s.idx.index) == 50
    assert len(s.rec.events) == 50 and len(s.rec.lsp) == 50  # every event still forwarded
    assert [e.path.name for e in s.rec.events] == [f"f{i}.py" for i in range(50)]
    send(s, created(s.root / "late.py"))  # the next burst posts again
    assert s.app.dispatcher.queue.pending() == 1
    s.app.dispatcher.run_pending()
    assert "late.py" in s.idx.index


def test_events_from_another_thread(setup) -> None:
    s = setup
    threads = [
        threading.Thread(
            target=lambda t=t: send(s, *(created(s.root / f"t{t}_{i}.py") for i in range(200)))
        )
        for t in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    s.app.dispatcher.run_pending()
    assert len(s.idx.index) == 800 and len(s.rec.events) == 800


def test_deleted_folders_are_removed_in_one_pass(setup, monkeypatch) -> None:
    s = setup
    s.idx.index.replace(["a/x.py", "a/y.py", "b/z.py", "c/w.py", "keep.py"])
    calls: list[list[Path]] = []
    real = s.idx.index.remove_prefixes
    monkeypatch.setattr(
        s.idx.index, "remove_prefixes", lambda dirs: (calls.append(list(dirs)), real(dirs))[1]
    )
    send(
        s,
        Deleted(s.root / "a" / "x.py"),  # a known file: removed on its own
        Deleted(s.root / "a"),
        Deleted(s.root / "b"),
        Deleted(s.root / "c"),
    )
    s.app.dispatcher.run_pending()
    assert calls == [[s.root / "a", s.root / "b", s.root / "c"]]
    assert list(s.idx.index.paths()) == ["keep.py"]


def test_deletions_are_applied_before_a_later_creation(setup) -> None:
    s = setup
    s.idx.index.replace(["a/x.py", "b/y.py"])
    send(
        s,
        Deleted(s.root / "a"),  # folder a deleted …
        created(s.root / "a" / "x.py"),  # … and a file created in its place again
        Deleted(s.root / "b"),
    )
    s.app.dispatcher.run_pending()
    assert list(s.idx.index.paths()) == ["a/x.py"]


def test_new_folders_are_rescanned_once_after_the_burst(setup) -> None:
    s = setup
    top = s.root / "new"
    send(
        s,
        created(top, is_dir=True),
        *(created(top / f"d{i}", is_dir=True) for i in range(30)),
        created(top / "d1" / "deep", is_dir=True),
        created(s.root / "other", is_dir=True),
        created(s.root / "file.py"),
    )
    s.app.dispatcher.run_pending()
    assert s.builds == []  # not yet: more may follow
    assert "file.py" in s.idx.index  # files are added at once
    s.app.dispatcher.advance(pi.REFRESH_DELAY / 2)
    send(s, created(s.root / "other" / "more", is_dir=True))  # same burst: no new timer
    s.app.dispatcher.run_pending()
    s.app.dispatcher.advance(pi.REFRESH_DELAY / 2)
    assert sorted(s.builds) == sorted([top, s.root / "other"])  # inner folders: with these
    s.builds.clear()
    s.app.dispatcher.advance(1.0)
    assert s.builds == []


def test_rescan_of_the_root_covers_everything(setup) -> None:
    s = setup
    send(s, created(s.root / "x", is_dir=True), Rescan(s.root))
    s.app.dispatcher.run_pending()
    s.app.dispatcher.advance(pi.REFRESH_DELAY)
    assert s.builds == [s.root]


def test_ignore_file_change_rebuilds_instead_of_refreshing(setup) -> None:
    s = setup
    send(s, created(s.root / "x", is_dir=True), Changed(s.root / ".gitignore", 0, 0))
    s.app.dispatcher.run_pending()
    s.app.dispatcher.advance(pi.REBUILD_DELAY)
    assert s.builds == [None]  # one full rebuild, no extra folder scan


def test_close_cancels_a_pending_refresh(setup) -> None:
    s = setup
    send(s, created(s.root / "x", is_dir=True))
    s.app.dispatcher.run_pending()
    tree = s.app.watcher.tree
    s.idx.close()
    s.app.dispatcher.advance(1.0)
    assert s.builds == [] and tree.closed
