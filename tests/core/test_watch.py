from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from untitled3000.core import watch as watch_mod
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.paths import PathClass, path_key
from untitled3000.core.textfile import TextFormat, write_text_file
from untitled3000.core.watch import (
    Changed,
    Created,
    Deleted,
    FileWatcher,
    Moved,
    Rescan,
    TreeEvent,
)

TIMEOUT = 5.0


class Collector:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[TreeEvent] = []
        self.threads: set[str] = set()

    def __call__(self, ev: TreeEvent) -> None:
        with self._lock:
            self.events.append(ev)
            self.threads.add(threading.current_thread().name)

    def snapshot(self) -> list[TreeEvent]:
        with self._lock:
            return list(self.events)

    def clear(self) -> None:
        with self._lock:
            self.events.clear()

    def wait_for(self, pred: Callable[[TreeEvent], bool], timeout: float = TIMEOUT) -> TreeEvent:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for ev in self.snapshot():
                if pred(ev):
                    return ev
            time.sleep(0.005)
        raise AssertionError(f"no matching event within {timeout}s; got {self.snapshot()}")

    def assert_quiet(self, seconds: float) -> None:
        time.sleep(seconds)
        assert self.snapshot() == []


def is_(kind: type, path: Path) -> Callable[[TreeEvent], bool]:
    key = path_key(path)
    return lambda ev: isinstance(ev, kind) and path_key(ev.path) == key


def remote(_p: Path) -> PathClass:
    return "remote"


def local(_p: Path) -> PathClass:
    return "local"


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("test-watch").start()
    yield rt
    rt.shutdown()


@pytest.fixture
def make_watcher(runtime: AsyncRuntime) -> Iterator[Callable[..., tuple[FileWatcher, Collector]]]:
    created: list[FileWatcher] = []

    def make(**kw: object) -> tuple[FileWatcher, Collector]:
        sink = Collector()
        opts: dict[str, object] = {
            "poll_active_s": 0.03,
            "poll_background_s": 0.03,
            "debounce_s": 0.02,
            "delete_confirm_s": 0.02,
            "observer_timeout_s": 0.05,
        }
        opts.update(kw)
        w = FileWatcher(runtime, sink, **opts)  # pyright: ignore[reportArgumentType]
        created.append(w)
        return w, sink

    yield make
    for w in created:
        w.close()


def write(path: Path, text: str) -> os.stat_result:
    path.write_text(text, encoding="utf-8")
    return path.stat()


def watch_known(w: FileWatcher, path: Path) -> None:
    st = path.stat()
    w.watch_file(path, mtime_ns=st.st_mtime_ns, size=st.st_size)


# --- backend choice ---------------------------------------------------------------------------


def test_backend_choice_follows_classifier_and_force_polling(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=lambda p: "remote" if "share" in p.name else "local")
    a, b = tmp_path / "a.txt", tmp_path / "share.txt"
    write(a, "a")
    write(b, "b")
    w.watch_file(a)
    w.watch_file(b)
    assert w.backend_of(a) == "native"
    assert w.backend_of(b) == "polling"
    assert w.backend_of(tmp_path / "other") is None

    w.configure(force_polling=["*.txt"])
    assert w.backend_of(a) == "polling"
    w.configure(force_polling=False)
    assert w.backend_of(a) == "native"
    w.configure(force_polling=True)
    assert w.choose_backend(tmp_path / "x.py") == "polling"


def test_native_failure_falls_back_to_polling(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=local)
    missing_dir = tmp_path / "not-yet"
    f = missing_dir / "later.txt"
    w.watch_file(f)
    assert w.backend_of(f) == "polling"  # parent does not exist: cannot watch natively
    w.poll_all_now().result(TIMEOUT)  # baseline (= missing) recorded
    missing_dir.mkdir()
    write(f, "hello")
    sink.wait_for(is_(Created, f))


# --- polling backend --------------------------------------------------------------------------


def test_polling_reports_change_delete_create(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=remote)
    f = tmp_path / "f.txt"
    write(f, "one")
    watch_known(w, f)
    assert w.backend_of(f) == "polling"

    st = write(f, "two!")
    ev = sink.wait_for(is_(Changed, f))
    assert isinstance(ev, Changed)
    assert (ev.mtime_ns, ev.size) == (st.st_mtime_ns, st.st_size)

    f.unlink()
    sink.wait_for(is_(Deleted, f))
    write(f, "three")
    sink.wait_for(is_(Created, f))
    assert sink.threads == {"test-watch"}  # sinks run on the AsyncRuntime loop thread


def test_polling_baseline_is_silent(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=remote)
    f = tmp_path / "f.txt"
    write(f, "x")
    w.watch_file(f)  # no known state: first stat is the baseline
    w.poll_all_now().result(TIMEOUT)
    sink.assert_quiet(0.1)


def test_active_file_polled_faster(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=remote, poll_active_s=0.03, poll_background_s=60)
    act, bg = tmp_path / "active.txt", tmp_path / "bg.txt"
    for p in (act, bg):
        write(p, "0")
        watch_known(w, p)
    w.set_active(act)
    write(act, "11")
    write(bg, "11")
    sink.wait_for(is_(Changed, act))
    time.sleep(0.1)
    assert not any(is_(Changed, bg)(e) for e in sink.snapshot())
    w.poll_all_now().result(TIMEOUT)  # e.g. on window activation
    sink.wait_for(is_(Changed, bg))


def test_poll_all_now_covers_native_files(make_watcher, tmp_path: Path) -> None:
    # A native watch that misses an event (simulated: never watched natively for changes
    # made before the watch) is still caught by the explicit re-stat.
    w, sink = make_watcher(classify=local)
    f = tmp_path / "f.txt"
    write(f, "a")
    st = f.stat()
    w.watch_file(f, mtime_ns=st.st_mtime_ns - 1, size=st.st_size)  # stale known state
    w.poll_all_now().result(TIMEOUT)
    sink.wait_for(is_(Changed, f))


def test_unreachable_root_is_not_reported_as_deleted(
    make_watcher, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, sink = make_watcher(classify=remote)
    f = tmp_path / "f.txt"
    write(f, "a")
    watch_known(w, f)

    async def unreachable(_fw: object) -> bool:
        return False

    monkeypatch.setattr(w, "_anchor_reachable", unreachable)
    f.unlink()
    w.poll_all_now().result(TIMEOUT)
    sink.assert_quiet(0.1)


def test_sink_errors_do_not_stop_watching(runtime: AsyncRuntime, tmp_path: Path) -> None:
    got: list[object] = []

    def bad_sink(ev: object) -> None:
        got.append(ev)
        raise ValueError("boom")

    f = tmp_path / "f.txt"
    write(f, "a")
    with FileWatcher(runtime, bad_sink, classify=remote, poll_active_s=0.03) as w:
        watch_known(w, f)
        w.set_active(f)
        write(f, "bb")
        deadline = time.monotonic() + TIMEOUT
        while len(got) < 1 and time.monotonic() < deadline:
            time.sleep(0.005)
        write(f, "ccc")
        while len(got) < 2 and time.monotonic() < deadline:
            time.sleep(0.005)
    assert len(got) == 2


def test_unwatch_stops_events(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=remote)
    f = tmp_path / "f.txt"
    write(f, "a")
    watch_known(w, f)
    watch_known(w, f)  # reference counted
    w.unwatch_file(f)
    assert w.backend_of(f) == "polling"
    w.unwatch_file(f)
    assert w.backend_of(f) is None
    write(f, "bbb")
    sink.assert_quiet(0.15)


# --- own writes -------------------------------------------------------------------------------


@pytest.mark.parametrize("classify", [remote, local], ids=["polling", "native"])
def test_own_writes_are_not_reported(make_watcher, tmp_path: Path, classify) -> None:
    w, sink = make_watcher(classify=classify)
    f = tmp_path / "f.txt"
    write(f, "a")
    watch_known(w, f)
    w.set_active(f)

    with w.writing(f):
        write_text_file(f, "saved by us\n", TextFormat())  # atomic temp + replace
    w.begin_write(f)
    st = write_text_file(f, "saved again\n", TextFormat())
    time.sleep(0.08)  # events arrive while the write is pending → held
    w.expect_write(f, st.st_mtime_ns, st.st_size)
    w.poll_all_now().result(TIMEOUT)
    sink.assert_quiet(0.15)

    # an external change after our save is still reported
    write(f, "external change")
    sink.wait_for(is_(Changed, f))


def test_external_change_during_own_write_is_reported(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=remote)
    f = tmp_path / "f.txt"
    write(f, "a")
    watch_known(w, f)
    w.set_active(f)
    w.begin_write(f)
    st = write(f, "ours")
    time.sleep(0.08)
    write(f, "someone else, longer")  # lands after our write, before expect_write
    w.expect_write(f, st.st_mtime_ns, st.st_size)
    sink.wait_for(is_(Changed, f))


def test_acknowledge_after_reload(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=remote, poll_active_s=60, poll_background_s=60)
    f = tmp_path / "f.txt"
    write(f, "a")
    watch_known(w, f)
    st = write(f, "changed")
    w.acknowledge(f, st.st_mtime_ns, st.st_size)  # e.g. the UI reloaded it already
    w.poll_all_now().result(TIMEOUT)
    sink.assert_quiet(0.05)


# --- native backend ---------------------------------------------------------------------------


def test_native_reports_change_delete_create(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=local, poll_background_s=60, poll_active_s=60)
    f = tmp_path / "n.txt"
    write(f, "one")
    watch_known(w, f)
    assert w.backend_of(f) == "native"

    st = write(f, "two!")
    ev = sink.wait_for(is_(Changed, f))
    assert isinstance(ev, Changed)
    assert ev.size == st.st_size

    sink.clear()
    f.unlink()
    sink.wait_for(is_(Deleted, f))
    write(f, "three")
    sink.wait_for(is_(Created, f))
    assert sink.threads == {"test-watch"}


def test_native_coalesces_bursts(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=local, debounce_s=0.1)
    f = tmp_path / "burst.txt"
    write(f, "")
    watch_known(w, f)
    for i in range(20):
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(f"line {i}\n")
    sink.wait_for(is_(Changed, f))
    time.sleep(0.25)
    changes = [e for e in sink.snapshot() if isinstance(e, Changed)]
    assert 1 <= len(changes) <= 3
    assert isinstance(changes[-1], Changed)
    assert changes[-1].size == f.stat().st_size


def test_native_external_atomic_replace(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=local)
    f = tmp_path / "atomic.txt"
    write(f, "v1")
    watch_known(w, f)
    write_text_file(f, "v2 written by another tool\n", TextFormat())
    ev = sink.wait_for(is_(Changed, f))
    assert isinstance(ev, Changed)
    time.sleep(0.1)
    assert not any(isinstance(e, Deleted) for e in sink.snapshot())


def test_native_parent_dir_removed_then_recreated(make_watcher, tmp_path: Path) -> None:
    w, sink = make_watcher(classify=local)
    d = tmp_path / "sub"
    d.mkdir()
    f = d / "f.txt"
    write(f, "x")
    watch_known(w, f)
    shutil.rmtree(d)  # must not be blocked by our directory handle
    sink.wait_for(is_(Deleted, f))
    d.mkdir()
    write(f, "back")
    w.poll_all_now().result(TIMEOUT)
    sink.wait_for(is_(Created, f))


# --- trees ------------------------------------------------------------------------------------


def test_tree_native_events_and_ignore(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local)
    tree_sink = Collector()
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "node_modules").mkdir()
    tw = w.watch_tree(root, tree_sink, ignore=lambda p: "node_modules" in p.parts)
    assert tw.backend == "native"

    (root / "node_modules" / "junk.js").write_text("x", encoding="utf-8")
    new = root / "src" / "new.py"
    new.write_text("print(1)\n", encoding="utf-8")
    tree_sink.wait_for(is_(Created, new))
    sub = root / "pkg"
    sub.mkdir()
    ev = tree_sink.wait_for(is_(Created, sub))
    assert isinstance(ev, Created)
    assert ev.is_dir

    with open(new, "a", encoding="utf-8") as fh:
        fh.write("print(2)\n")
    tree_sink.wait_for(is_(Changed, new))
    moved = root / "src" / "renamed.py"
    new.rename(moved)
    tree_sink.wait_for(is_(Deleted, new))
    tree_sink.wait_for(is_(Created, moved))
    assert not any("node_modules" in e.path.parts for e in tree_sink.snapshot())

    tw.close()
    tree_sink.clear()
    (root / "src" / "after_close.py").write_text("", encoding="utf-8")
    tree_sink.assert_quiet(0.15)


def test_tree_remote_is_not_watched(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=remote)
    tw = w.watch_tree(tmp_path, Collector())
    assert tw.backend == "none"
    tw.close()


def test_two_trees_on_same_root_are_independent(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local)
    s1, s2 = Collector(), Collector()
    t1 = w.watch_tree(tmp_path, s1)
    w.watch_tree(tmp_path, s2)
    t1.close()  # must not kill the second (watchdog shares the emitter)
    f = tmp_path / "x.txt"
    f.write_text("x", encoding="utf-8")
    s2.wait_for(is_(Created, f))
    assert s1.snapshot() == []


def test_closing_a_flat_tree_keeps_the_file_watch_in_that_folder(
    make_watcher, tmp_path: Path
) -> None:
    # A non-recursive tree watch and a file's directory watch share one watchdog emitter.
    w, sink = make_watcher(classify=local)
    f = tmp_path / "a.txt"
    write(f, "one")
    watch_known(w, f)
    tree_sink = Collector()
    tw = w.watch_tree(tmp_path, tree_sink, recursive=False)
    assert tw.backend == "native" and w.backend_of(f) == "native"
    tw.close()
    time.sleep(0.2)  # the release runs in the pool
    write(f, "two!")
    sink.wait_for(is_(Changed, f))


def test_reaping_a_directory_watch_keeps_the_flat_tree_on_that_folder(
    make_watcher, tmp_path: Path
) -> None:
    w, _ = make_watcher(classify=local, reap_delay_s=0.01)
    f = tmp_path / "a.txt"
    write(f, "one")
    tree_sink = Collector()
    w.watch_tree(tmp_path, tree_sink, recursive=False)
    watch_known(w, f)
    w.unwatch_file(f)
    time.sleep(0.3)  # past the reap delay
    g = tmp_path / "b.txt"
    write(g, "x")
    tree_sink.wait_for(is_(Created, g))


def test_rescan_event_type_is_exported() -> None:
    assert Rescan(Path("x")).path == Path("x")


def test_closed_watcher_rejects_new_watches(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher()
    w.close()
    w.close()
    with pytest.raises(RuntimeError):
        w.watch_file(tmp_path / "x")


def test_release_folder_closes_native_watches_so_the_folder_can_be_renamed(
    make_watcher, tmp_path: Path
) -> None:
    w, sink = make_watcher(classify=local, poll_background_s=60, poll_active_s=60)
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    inner, outer = pkg / "sub" / "m.txt", tmp_path / "o.txt"
    write(inner, "m")
    write(outer, "o")
    watch_known(w, inner)
    watch_known(w, outer)
    assert w.backend_of(inner) == "native"
    w.begin_write(inner)  # as the editor does around a rename
    w.release_folder(pkg)
    assert w.backend_of(inner) == "polling"
    assert w.backend_of(outer) == "native"  # outside the folder: untouched
    os.rename(pkg, tmp_path / "lib")  # Windows refuses this while a handle inside is open
    w.unwatch_file(inner)
    sink.assert_quiet(0.2)


# --- plugin watches: moves, non-recursive trees, own writes ------------------------------------


def test_tree_with_moves_reports_a_rename_as_one_event(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local)
    sink = Collector()
    root = tmp_path / "proj"
    root.mkdir()
    old = root / "a.py"
    old.write_bytes(b"x = 1\n")
    tw = w.watch_tree(root, sink, moves=True)
    assert tw.moves and tw.backend == "native"
    new = root / "b.py"
    old.rename(new)
    if not watch_mod.ORDERED_KINDS:  # macOS: FSEvents may not pair the rename
        ev = sink.wait_for(lambda e: isinstance(e, Moved) or is_(Created, new)(e))
        if not isinstance(ev, Moved):
            sink.wait_for(is_(Deleted, old))
            return
    ev = sink.wait_for(lambda e: isinstance(e, Moved))
    assert isinstance(ev, Moved)
    assert path_key(ev.path) == path_key(old) and path_key(ev.dest) == path_key(new)
    assert ev.size == 6 and not ev.is_dir
    assert not any(
        isinstance(e, Deleted | Created) and e.path.name != "proj" for e in sink.snapshot()
    )


def test_tree_with_moves_degrades_when_a_path_is_touched_again(
    make_watcher, tmp_path: Path
) -> None:
    w, _ = make_watcher(classify=local, debounce_s=0.2)
    sink = Collector()
    root = tmp_path / "proj"
    root.mkdir()
    a = root / "a.py"
    a.write_text("1", encoding="utf-8")
    w.watch_tree(root, sink, moves=True)
    b = root / "b.py"
    a.rename(b)
    a.write_text("22", encoding="utf-8")  # a new a.py in the same window
    sink.wait_for(is_(Created, b))
    sink.wait_for(is_(Created, a))
    assert not any(isinstance(e, Moved) for e in sink.snapshot())


def test_moves_with_an_ignored_side_become_a_creation(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local)
    sink = Collector()
    root = tmp_path / "proj"
    root.mkdir()
    target = root / "app.py"
    target.write_text("old", encoding="utf-8")
    w.watch_tree(root, sink, moves=True, ignore=lambda p: p.name.endswith(".tmp"))
    sink.clear()
    tmp = root / "app.py.tmp"
    tmp.write_text("new text", encoding="utf-8")
    os.replace(tmp, target)  # an atomic save
    ev = sink.wait_for(lambda e: path_key(e.path) == path_key(target))
    assert isinstance(ev, Created | Changed)
    assert not any(e.path.name.endswith(".tmp") for e in sink.snapshot())


def test_non_recursive_tree_sees_direct_entries_only(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local)
    sink = Collector()
    root = tmp_path / "proj"
    (root / "sub").mkdir(parents=True)
    tw = w.watch_tree(root, sink, recursive=False)
    assert not tw.recursive
    (root / "sub" / "deep.txt").write_text("x", encoding="utf-8")
    top = root / "top.txt"
    top.write_text("x", encoding="utf-8")
    sink.wait_for(is_(Created, top))
    time.sleep(0.1)
    assert not any(e.path.name == "deep.txt" for e in sink.snapshot())


def test_is_own_write_knows_the_editors_saves(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local)
    f = tmp_path / "a.py"
    f.write_text("1", encoding="utf-8")
    st = f.stat()
    assert not w.is_own_write(f, st.st_mtime_ns, st.st_size)  # not watched
    watch_known(w, f)
    assert not w.is_own_write(f, st.st_mtime_ns, st.st_size)  # loaded, not written by us
    w.begin_write(f)
    assert w.is_own_write(f, 0, 0)  # being written: anything is ours
    with open(f, "w", encoding="utf-8") as fh:
        fh.write("22")
    st2 = f.stat()
    w.expect_write(f, st2.st_mtime_ns, st2.st_size)
    assert w.is_own_write(f, st2.st_mtime_ns, st2.st_size)
    assert not w.is_own_write(f, st2.st_mtime_ns + 1, st2.st_size)
    with w.writing(f):
        f.write_text("333", encoding="utf-8")
    st3 = f.stat()
    assert w.is_own_write(f, st3.st_mtime_ns, st3.st_size)
    w.acknowledge(f, st3.st_mtime_ns + 5, 9)  # a reload keeps the record of our write
    assert w.is_own_write(f, st3.st_mtime_ns, st3.st_size)


@pytest.mark.skipif(not watch_mod.ORDERED_KINDS, reason="FSEvents merges a path's flags")
def test_tree_with_moves_reports_replacements_as_changes(make_watcher, tmp_path: Path) -> None:
    w, _ = make_watcher(classify=local, debounce_s=0.15)
    sink = Collector()
    root = tmp_path / "proj"
    root.mkdir()
    target = root / "model.py"
    target.write_text("old", encoding="utf-8")
    w.watch_tree(root, sink, moves=True)
    temp = root / "scratch.txt"
    temp.write_text("x", encoding="utf-8")
    temp.unlink()  # came and went: nothing
    target.unlink()
    target.write_text("new text", encoding="utf-8")  # deleted + created: a change
    sink.wait_for(is_(Changed, target))
    time.sleep(0.2)
    assert not any(path_key(e.path) == path_key(temp) for e in sink.snapshot())
    assert not any(isinstance(e, Created | Deleted) for e in sink.snapshot())


def test_without_ordered_kinds_replacements_are_creations(
    make_watcher, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS (FSEvents): the first kind says nothing about the past — a replaced file is
    Created and a file that came and went is Deleted, as for trees without moves."""
    monkeypatch.setattr(watch_mod, "ORDERED_KINDS", False)
    w, _ = make_watcher(classify=local, debounce_s=0.15)
    sink = Collector()
    root = tmp_path / "proj"
    root.mkdir()
    target = root / "model.py"
    target.write_text("old", encoding="utf-8")
    w.watch_tree(root, sink, moves=True)
    target.unlink()
    target.write_text("new text", encoding="utf-8")
    sink.wait_for(is_(Created, target))
    temp = root / "scratch.txt"
    temp.write_text("x", encoding="utf-8")
    temp.unlink()
    sink.wait_for(is_(Deleted, temp))
