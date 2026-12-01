"""File watching: native (watchdog) for local paths, polling for remote ones (ARCHITECTURE §9a).

:class:`FileWatcher` watches **single files** (open buffers) and **directory trees** (file
index / sidebar). The backend is chosen per path:

* ``native`` — a ``watchdog`` observer (``ReadDirectoryChangesW`` on Windows, inotify on Linux)
  on the file's parent directory. Raw events are coalesced per path for ``debounce_s`` and then
  verified with ``stat``: only a real change of ``(mtime_ns, size)`` / existence is reported.
* ``polling`` — for :func:`~untitled3000.core.paths.classify_path` ``== "remote"`` (UNC shares,
  ``\\\\wsl.localhost\\…``, ``\\\\wsl$\\…``, mapped network drives) and for paths matching
  ``force_polling``: ``mtime_ns + size`` comparison every ``poll_active_s`` (default 1 s) for the
  file passed to :meth:`FileWatcher.set_active`, every ``poll_background_s`` (default 5 s) for
  the others. Native change notifications do not cross the WSL 9P bridge or most SMB shares.
  ``force_polling`` is ``True`` (everything) or a list of :mod:`fnmatch` globs matched against
  the full normalised path, case-insensitively on Windows (``*`` also matches separators),
  e.g. ``["S:*", "*\\mnt\\*"]``.

If a native watch dies (its directory was deleted, or a misclassified remote path — watchdog
on ``\\\\wsl.localhost`` reports the watched directory as deleted right after scheduling),
the affected files switch to polling automatically.

All ``stat`` calls run on a small dedicated thread pool (a hung network ``stat`` cannot starve
the runtime's default executor) with a timeout. :meth:`FileWatcher.poll_all_now` re-checks every
watched file regardless of backend — call it when the main window is activated (safety net).

Threads
-------
* Public methods may be called from any thread (the GUI thread, typically).
* **Sinks are called on the AsyncRuntime loop thread.** The UI wraps them, e.g.
  ``FileWatcher(rt, lambda ev: dispatcher.post(lambda: on_file_event(ev)))``. Sinks must not
  block; exceptions are logged and swallowed.
* Raw watchdog events arrive on watchdog's threads and are forwarded to the loop with
  ``call_soon_threadsafe``. Tree ``ignore`` predicates run on watchdog's thread (before the
  hand-off, so ignored floods such as ``node_modules`` never reach the loop) — they must be
  fast and thread-safe.

Own writes
----------
Our own saves must not come back as "changed on disk". Either::

    with watcher.writing(path):          # holds events for path while writing,
        write_text_file(path, text, fmt) # then records the new (mtime, size)

or ``begin_write(path)`` → write → ``expect_write(path, st.st_mtime_ns, st.st_size)``. A bare
``expect_write`` after the write works too, but leaves a tiny race with an in-flight poll.
Call :meth:`FileWatcher.acknowledge` after (re)loading a file to record what was loaded.

Deletions are confirmed by a second ``stat`` after ``delete_confirm_s`` (atomic "write temp,
delete, rename" saves by other tools briefly remove the file). For polling paths a missing file
whose share root is unreachable (WSL stopped, network down) is *not* reported as deleted.

Directory trees
---------------
:meth:`FileWatcher.watch_tree` uses a recursive native watch for local roots and reports
``Created`` / ``Changed`` / ``Deleted`` (with an ``is_dir`` hint — Windows does not say whether a
deleted entry was a directory) and :class:`Rescan` when events were lost (buffer overflow) — the
consumer must rescan that subtree. **Remote trees are not watched** (``backend == "none"``):
recursive polling of a share is expensive and still unreliable; the editor relies on the manual
``sidebar.refresh_folder`` / ``project.refresh`` commands and on polling of open files instead.
A rename inside the tree arrives as ``Deleted`` + ``Created`` — or, for a tree watched with
``moves=True`` (the plugins' watches), as one :class:`Moved` when nothing else happened to
either path in the same debounce window; such a tree also reports a file that was replaced
within the window (deleted + created, an atomic save) as ``Changed`` and drops one that came
and went — except on macOS, where FSEvents merges a path's flags (a file created a moment
before the window still says "created"), so the order of the kinds tells nothing: there a
replaced file is ``Created`` and a vanished one ``Deleted`` as for other trees, and a rename
FSEvents does not pair arrives as ``Deleted`` + ``Created``. ``recursive=False`` watches the
root's direct entries only.

:meth:`FileWatcher.is_own_write` tells a tree consumer whether a file's state is one the
editor wrote itself (a save of a watched file, or one still being written) — tree events
are not filtered for own writes on their own.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import fnmatch
import logging
import os
import stat as stat_mod
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver, ObservedWatch

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.paths import PathClass, classify_path, normalize_path, path_key

log = logging.getLogger(__name__)

# Whether a path's first event kind in a window says if it existed before: not with FSEvents,
# which merges the flags of everything that happened to the path lately (watchdog then
# reports "created" for a file that was there before the window).
ORDERED_KINDS = sys.platform != "darwin"


# --- events -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Changed:
    path: Path
    mtime_ns: int
    size: int


@dataclass(frozen=True, slots=True)
class Created:
    path: Path
    mtime_ns: int
    size: int
    is_dir: bool = False


@dataclass(frozen=True, slots=True)
class Deleted:
    path: Path
    is_dir: bool = False


@dataclass(frozen=True, slots=True)
class Moved:
    """Tree watches with ``moves=True`` only: ``path`` was renamed / moved to ``dest`` inside
    the tree (``mtime_ns`` / ``size``: ``dest``'s state)."""

    path: Path
    dest: Path
    mtime_ns: int
    size: int
    is_dir: bool = False


@dataclass(frozen=True, slots=True)
class Rescan:
    """Tree watches only: events under ``path`` were lost — rescan that subtree."""

    path: Path


type WatchEvent = Changed | Created | Deleted
type TreeEvent = Changed | Created | Deleted | Moved | Rescan
type Sink = Callable[[WatchEvent], None]
type TreeSink = Callable[[TreeEvent], None]
type Backend = Literal["native", "polling"]
type TreeBackend = Literal["native", "none"]
type Classifier = Callable[[Path], PathClass]
type IgnorePredicate = Callable[[Path], bool]


# --- internals --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Stat:
    mtime_ns: int
    size: int
    is_dir: bool = False

    def same(self, other: _Stat | None) -> bool:
        return other is not None and (self.mtime_ns, self.size) == (other.mtime_ns, other.size)


def _same(a: _Stat | None, b: _Stat | None) -> bool:
    return b is None if a is None else a.same(b)


def _stat(path: Path) -> _Stat | None:
    """``None`` if the path does not exist; other ``OSError``s propagate (= unknown)."""
    try:
        st = os.stat(path)
    except FileNotFoundError, NotADirectoryError:
        return None
    return _Stat(st.st_mtime_ns, st.st_size, stat_mod.S_ISDIR(st.st_mode))


def _stat_many(paths: list[Path]) -> list[_Stat | OSError | None]:
    out: list[_Stat | OSError | None] = []
    for p in paths:
        try:
            out.append(_stat(p))
        except OSError as e:
            out.append(e)
    return out


@dataclass(eq=False, slots=True)
class _FileWatch:
    path: Path
    key: str
    backend: Backend
    refs: int = 1
    known: _Stat | None = None
    baseline: bool = False  # ``known`` is valid
    writes: int = 0  # pending own writes (begin_write without expect_write yet)
    own: _Stat | None = None  # the state our last own write left (is_own_write)
    held: bool = False  # an event arrived during an own write: re-verify afterwards
    removed: bool = False
    unreachable: bool = False
    dir_key: str | None = None
    next_due: float = 0.0
    # loop-thread only
    task: asyncio.Task[None] | None = None
    again: bool = False


@dataclass(eq=False, slots=True)
class _NativeWatch:
    watch: ObservedWatch
    handler: FileSystemEventHandler
    files: set[str] = field(default_factory=set)


_SKIP_EVENTS = frozenset({"opened", "closed_no_write"})


def _decode(p: bytes | str) -> str:
    return os.fsdecode(p)


class _DirHandler(FileSystemEventHandler):
    """Non-recursive watch of a directory containing watched files."""

    def __init__(self, watcher: FileWatcher, dir_key: str, dir_path: str) -> None:
        self._w = watcher
        self._dir_key = dir_key
        self._dir_path = dir_path

    def on_any_event(self, event: FileSystemEvent) -> None:
        et = event.event_type
        if et in _SKIP_EVENTS or (event.is_directory and et == "modified"):
            return
        src = _decode(event.src_path)
        root_gone = et == "deleted" and event.is_directory and src == self._dir_path
        if et == "events_lost" or root_gone:
            self._w.call_in_loop(self._w._on_dir_trouble, self._dir_key, et)
            return
        self._w.call_in_loop(self._w._on_native_file_event, src)
        dest = _decode(event.dest_path)
        if dest:
            self._w.call_in_loop(self._w._on_native_file_event, dest)


class TreeWatch:
    """Handle returned by :meth:`FileWatcher.watch_tree`."""

    def __init__(
        self,
        watcher: FileWatcher,
        root: Path,
        sink: TreeSink,
        ignore: IgnorePredicate | None,
        *,
        moves: bool = False,
        recursive: bool = True,
    ) -> None:
        self.root = root
        self.backend: TreeBackend = "none"
        self.moves = moves
        self.recursive = recursive
        self._watcher = watcher
        self._sink = sink
        self._ignore = ignore
        self.closed = False
        self._native: tuple[ObservedWatch, FileSystemEventHandler] | None = None
        # loop-thread only: key -> (path, kinds, is_dir hint)
        self._pending: dict[str, tuple[Path, set[str], bool]] = {}
        self._moves: list[tuple[Path, Path, bool]] = []  # moves=True: (src, dest, is_dir)
        self._timer: asyncio.TimerHandle | None = None

    def close(self) -> None:
        self._watcher._close_tree(self)

    def dispose(self) -> None:  # Disposable-compatible
        self.close()


class _TreeHandler(FileSystemEventHandler):
    def __init__(self, watcher: FileWatcher, tree: TreeWatch) -> None:
        self._w = watcher
        self._tree = tree
        self._root = str(tree.root)

    def on_any_event(self, event: FileSystemEvent) -> None:
        if self._tree.closed:
            return
        et = event.event_type
        if et in _SKIP_EVENTS or (event.is_directory and et == "modified"):
            return
        src = _decode(event.src_path)
        if et == "events_lost":
            self._w.call_in_loop(self._w._on_tree_lost, self._tree, src or self._root)
            return
        if et == "deleted" and event.is_directory and src == self._root:
            self._w.call_in_loop(self._w._on_tree_root_gone, self._tree)
            return
        ignore = self._tree._ignore
        if et == "moved":
            dest = _decode(event.dest_path)
            if self._tree.moves and src and dest:
                src_ok = not self._ignored(src, ignore)
                dest_ok = not self._ignored(dest, ignore)
                if src_ok and dest_ok:
                    self._w.call_in_loop(
                        self._w._on_tree_move, self._tree, Path(src), Path(dest), event.is_directory
                    )
                    return
                src = src if src_ok else ""
                dest = dest if dest_ok else ""
            self._forward(src, "deleted", event.is_directory, ignore)
            self._forward(dest, "created", event.is_directory, ignore)
        else:
            self._forward(src, et, event.is_directory, ignore)

    @staticmethod
    def _ignored(p: str, ignore: IgnorePredicate | None) -> bool:
        if ignore is None:
            return False
        try:
            return bool(ignore(Path(p)))
        except Exception:
            log.exception("tree ignore predicate failed for %s", p)
            return False

    def _forward(self, p: str, kind: str, is_dir: bool, ignore: IgnorePredicate | None) -> None:
        if not p or self._ignored(p, ignore):
            return
        self._w.call_in_loop(self._w._on_tree_event, self._tree, Path(p), kind, is_dir)


# --- the facade -------------------------------------------------------------------------------


class FileWatcher:
    """Watches files and trees; see the module docstring for backends, threads and events."""

    def __init__(
        self,
        runtime: AsyncRuntime,
        sink: Sink,
        *,
        classify: Classifier = classify_path,
        poll_active_s: float = 1.0,
        poll_background_s: float = 5.0,
        debounce_s: float = 0.1,
        delete_confirm_s: float = 0.25,
        stat_timeout_s: float = 10.0,
        force_polling: bool | Sequence[str] = False,
        observer_factory: Callable[[], BaseObserver] | None = None,
        observer_timeout_s: float = 0.2,
        reap_delay_s: float = 10.0,
        stat_workers: int = 4,
    ) -> None:
        self._rt = runtime
        self._loop = runtime.loop
        self._sink = sink
        self._classify = classify
        self.poll_active_s = poll_active_s
        self.poll_background_s = poll_background_s
        self.debounce_s = debounce_s
        self.delete_confirm_s = delete_confirm_s
        self.stat_timeout_s = stat_timeout_s
        self._force_polling = force_polling
        self.reap_delay_s = reap_delay_s
        self._observer_factory = observer_factory or (lambda: Observer(timeout=observer_timeout_s))
        self._observer: BaseObserver | None = None
        self._lock = threading.RLock()
        self._files: dict[str, _FileWatch] = {}
        self._dirs: dict[str, _NativeWatch] = {}
        self._trees: set[TreeWatch] = set()
        self._active: str | None = None
        self._closed = False
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=stat_workers, thread_name_prefix="u3k-watch-stat"
        )
        # loop-thread only
        self._wake = asyncio.Event()
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._poller = runtime.submit(self._poll_loop())

    # -- configuration ------------------------------------------------------------------------

    def configure(
        self,
        *,
        poll_active_s: float | None = None,
        poll_background_s: float | None = None,
        force_polling: bool | Sequence[str] | None = None,
    ) -> None:
        """Change intervals / ``force_polling`` at runtime (e.g. on a settings change).

        Changing ``force_polling`` moves already watched files to their new backend; tree
        watches keep theirs until they are re-created.
        """
        with self._lock:
            if poll_active_s is not None:
                self.poll_active_s = poll_active_s
            if poll_background_s is not None:
                self.poll_background_s = poll_background_s
            if force_polling is not None:
                self._force_polling = force_polling
                for fw in list(self._files.values()):
                    want = self.choose_backend(fw.path)
                    if want != fw.backend:
                        self._detach(fw)
                        self._attach(fw, want)
            now = time.monotonic()
            for fw in self._files.values():
                fw.next_due = min(fw.next_due, now + self._interval(fw))
        self._wake_poller()

    def choose_backend(self, path: Path) -> Backend:
        """Backend a newly watched ``path`` would get (classification + ``force_polling``)."""
        if self._forced(path):
            return "polling"
        try:
            remote = self._classify(path) == "remote"
        except Exception:
            log.exception("path classification failed for %s", path)
            remote = True
        return "polling" if remote else "native"

    def _forced(self, path: Path) -> bool:
        fp = self._force_polling
        if isinstance(fp, bool):
            return fp
        s = os.path.normcase(str(path))
        return any(fnmatch.fnmatch(s, os.path.normcase(g)) for g in fp)

    # -- single files -------------------------------------------------------------------------

    def watch_file(
        self, path: str | os.PathLike[str], *, mtime_ns: int | None = None, size: int | None = None
    ) -> Path:
        """Start watching ``path`` (reference counted). Returns the normalised path used in
        events. Pass the ``mtime_ns``/``size`` the buffer was loaded with, otherwise the first
        ``stat`` becomes the silent baseline (a change in between would be missed). The file
        does not have to exist (a ``Created`` event follows when it appears).
        """
        p = normalize_path(path)
        key = path_key(p)
        with self._lock:
            self._check_open()
            fw = self._files.get(key)
            if fw is not None:
                fw.refs += 1
                if mtime_ns is not None and size is not None and not fw.baseline:
                    fw.known, fw.baseline = _Stat(mtime_ns, size), True
                return fw.path
            fw = _FileWatch(p, key, "polling")
            if mtime_ns is not None and size is not None:
                fw.known, fw.baseline = _Stat(mtime_ns, size), True
            self._files[key] = fw
            self._attach(fw, self.choose_backend(p))
            need_baseline = not fw.baseline
        if need_baseline:
            self.call_in_loop(self._spawn_verify, key)
        self._wake_poller()
        return p

    def unwatch_file(self, path: str | os.PathLike[str]) -> None:
        key = path_key(path)
        with self._lock:
            fw = self._files.get(key)
            if fw is None:
                return
            fw.refs -= 1
            if fw.refs > 0:
                return
            del self._files[key]
            fw.removed = True
            self._detach(fw)
            if self._active == key:
                self._active = None
        self.call_in_loop(self._cancel_timer, key)

    def backend_of(self, path: str | os.PathLike[str]) -> Backend | None:
        """Current backend of a watched file, ``None`` if not watched."""
        with self._lock:
            fw = self._files.get(path_key(path))
            return None if fw is None else fw.backend

    def watched_files(self) -> list[Path]:
        with self._lock:
            return [fw.path for fw in self._files.values()]

    def set_active(self, path: str | os.PathLike[str] | None) -> None:
        """The file in the focused editor: polled every ``poll_active_s`` and checked now."""
        key = None if path is None else path_key(path)
        with self._lock:
            self._active = key
            fw = self._files.get(key) if key is not None else None
            if fw is not None and fw.backend == "polling":
                fw.next_due = time.monotonic()
        self._wake_poller()

    def poll_all_now(self) -> concurrent.futures.Future[None]:
        """Re-``stat`` every watched file now (both backends). The future resolves when done."""
        return self._rt.submit(self._verify_all())

    # -- own writes ---------------------------------------------------------------------------

    def begin_write(self, path: str | os.PathLike[str]) -> None:
        """We are about to write ``path``: hold its events until :meth:`expect_write`."""
        with self._lock:
            fw = self._files.get(path_key(path))
            if fw is not None:
                fw.writes += 1

    def expect_write(self, path: str | os.PathLike[str], mtime_ns: int, size: int) -> None:
        """We wrote ``path`` and it now has ``(mtime_ns, size)``: do not report that state.

        Ends one :meth:`begin_write` (if any); held events are re-verified against the new state.
        """
        self._end_write(path, _Stat(mtime_ns, size), ending=True)

    def cancel_write(self, path: str | os.PathLike[str]) -> None:
        """End a :meth:`begin_write` whose write failed (state unknown → re-verify)."""
        self._end_write(path, None, ending=True, recheck=True)

    def acknowledge(self, path: str | os.PathLike[str], mtime_ns: int, size: int) -> None:
        """Record the disk state the buffer now reflects (after a load or reload)."""
        self._end_write(path, _Stat(mtime_ns, size), ending=False)

    def is_own_write(self, path: str | os.PathLike[str], mtime_ns: int, size: int) -> bool:
        """Whether ``path`` in the state ``(mtime_ns, size)`` is the editor's own doing: a
        watched file the editor is writing right now, or the state its last own write
        (:meth:`expect_write`) left. For tree consumers, whose events are not filtered."""
        with self._lock:
            fw = self._files.get(path_key(path))
            if fw is None:
                return False
            return fw.writes > 0 or (fw.own is not None and fw.own.same(_Stat(mtime_ns, size)))

    @contextlib.contextmanager
    def writing(self, path: str | os.PathLike[str]) -> Iterator[None]:
        """``begin_write`` → body → ``stat`` → ``expect_write`` (``cancel_write`` on error).

        The final ``stat`` runs on the calling thread — use it where the write itself runs.
        """
        self.begin_write(path)
        try:
            yield
        except BaseException:
            self.cancel_write(path)
            raise
        try:
            st = os.stat(path)
        except OSError:
            self.cancel_write(path)
            raise
        self.expect_write(path, st.st_mtime_ns, st.st_size)

    def _end_write(
        self,
        path: str | os.PathLike[str],
        new: _Stat | None,
        *,
        ending: bool,
        recheck: bool = False,
    ) -> None:
        key = path_key(path)
        with self._lock:
            fw = self._files.get(key)
            if fw is None:
                return
            if new is not None:
                fw.known, fw.baseline = new, True
                if ending:
                    fw.own = new
            if ending and fw.writes > 0:
                fw.writes -= 1
            if fw.writes == 0 and (fw.held or recheck):
                fw.held = False
                recheck = True
            else:
                recheck = False
        if recheck:
            self.call_in_loop(self._spawn_verify, key)

    # -- trees --------------------------------------------------------------------------------

    def watch_tree(
        self,
        root: str | os.PathLike[str],
        sink: TreeSink,
        *,
        ignore: IgnorePredicate | None = None,
        moves: bool = False,
        recursive: bool = True,
    ) -> TreeWatch:
        """Watch a directory tree recursively (native backend only, see module docstring).

        ``ignore(path)`` (absolute path) returning True drops events for that path; it runs on
        watchdog's thread. Check ``handle.backend``: ``"none"`` means not watched (remote root,
        ``force_polling``, or the native watch could not be created) — use manual refresh.
        ``moves``: report renames inside the tree as :class:`Moved` (see the module
        docstring). ``recursive=False``: the root's direct entries only. Trees with the same
        root and ``recursive`` share one OS watch (watchdog merges them).
        """
        p = normalize_path(root)
        tree = TreeWatch(self, p, sink, ignore, moves=moves, recursive=recursive)
        with self._lock:
            self._check_open()
            self._trees.add(tree)
            if self.choose_backend(p) == "native":
                handler = _TreeHandler(self, tree)
                try:
                    watch = self._ensure_observer().schedule(handler, str(p), recursive=recursive)
                except Exception as e:
                    log.warning("cannot watch tree %s natively: %s", p, e)
                else:
                    tree._native = (watch, handler)
                    tree.backend = "native"
        return tree

    def _close_tree(self, tree: TreeWatch) -> None:
        with self._lock:
            if tree.closed:
                return
            tree.closed = True
            self._trees.discard(tree)
            native, tree._native = tree._native, None
            if native is not None:
                self._release_tree_watch(*native)

        def cancel() -> None:
            if tree._timer is not None:
                tree._timer.cancel()
                tree._timer = None
            tree._pending.clear()
            tree._moves.clear()

        self.call_in_loop(cancel)

    def _release_tree_watch(self, watch: ObservedWatch, handler: FileSystemEventHandler) -> None:
        """Remove one tree's handler (see :meth:`_release_native`), in the pool."""

        def job() -> None:
            with self._lock:
                self._release_native(watch, handler)

        self._in_pool(job)

    def _watch_shared(self, watch: ObservedWatch) -> bool:
        """Whether a tree or a directory watch still uses ``watch`` (lock held).

        watchdog merges equal ``(path, recursive)`` watches into one emitter: a
        non-recursive tree watch of a folder and the directory watch of a file in it share
        one, so neither may unschedule it while the other lives."""
        if any(t._native is not None and t._native[0] == watch for t in self._trees):
            return True
        return any(nw.watch == watch for nw in self._dirs.values())

    def _release_native(self, watch: ObservedWatch, handler: FileSystemEventHandler) -> None:
        """Drop one user's handler; unschedule the watch only when nobody else uses it.
        The caller has already removed that user from ``_trees`` / ``_dirs``. Lock held;
        ``unschedule`` joins the emitter thread, so call it off the GUI thread."""
        obs = self._observer
        if obs is None:
            return
        with contextlib.suppress(Exception):
            if self._watch_shared(watch):
                obs.remove_handler_for_watch(handler, watch)
            else:
                obs.unschedule(watch)

    def _in_pool(self, job: Callable[[], None]) -> None:
        """Run observer housekeeping off the caller's thread: ``unschedule`` joins watchdog's
        emitter thread, which can take up to the observer timeout."""
        with contextlib.suppress(RuntimeError):  # pool shut down
            self._pool.submit(job)

    # -- lifecycle ----------------------------------------------------------------------------

    def close(self) -> None:
        """Stop all watches, the observer threads and the poller. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for tree in list(self._trees):
                tree.closed = True
            self._trees.clear()
            self._files.clear()
            self._dirs.clear()
            observer, self._observer = self._observer, None
        self._poller.cancel()
        if observer is not None:
            with contextlib.suppress(Exception):
                observer.unschedule_all()
                observer.stop()
                observer.join(timeout=2.0)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def __enter__(self) -> FileWatcher:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("FileWatcher is closed")

    # -- backend attach/detach (lock held) ----------------------------------------------------

    def _ensure_observer(self) -> BaseObserver:
        if self._observer is None:
            obs = self._observer_factory()
            obs.daemon = True
            obs.start()
            self._observer = obs
        return self._observer

    def _attach(self, fw: _FileWatch, backend: Backend) -> None:
        if backend == "native" and self._attach_native(fw):
            fw.backend = "native"
            return
        fw.backend = "polling"
        fw.next_due = time.monotonic() + self._interval(fw)

    def _attach_native(self, fw: _FileWatch) -> bool:
        parent = fw.path.parent
        dkey = path_key(parent)
        nw = self._dirs.get(dkey)
        if nw is None:
            # watchdog only notices a missing directory after a 2 s start-up timeout on Windows
            if not parent.is_dir():
                return False
            handler = _DirHandler(self, dkey, str(parent))
            try:
                watch = self._ensure_observer().schedule(handler, str(parent), recursive=False)
            except Exception as e:
                log.info("native watch of %s failed (%s); polling %s", parent, e, fw.path.name)
                return False
            nw = _NativeWatch(watch, handler)
            self._dirs[dkey] = nw
        nw.files.add(fw.key)
        fw.dir_key = dkey
        return True

    def _detach(self, fw: _FileWatch) -> None:
        dkey, fw.dir_key = fw.dir_key, None
        if dkey is None:
            return
        nw = self._dirs.get(dkey)
        if nw is None:
            return
        nw.files.discard(fw.key)
        if not nw.files:
            # Keep the idle watch for a while (closing and reopening files in one folder is
            # common), then unschedule it unless it got reused.
            self.call_in_loop(self._loop.call_later, self.reap_delay_s, self._reap_dir, dkey, nw)

    def _reap_dir(self, dkey: str, nw: _NativeWatch) -> None:
        def job() -> None:
            with self._lock:
                if self._dirs.get(dkey) is not nw or nw.files:
                    return
                del self._dirs[dkey]
                self._release_native(nw.watch, nw.handler)

        self._in_pool(job)

    def release_folder(self, folder: str | os.PathLike[str]) -> None:
        """Close the native directory watches of ``folder`` and every folder below it:
        Windows refuses to rename or delete a folder while a handle inside it is open. Their
        files fall back to polling until they are watched again (under the new path).
        Blocking (joins watchdog's emitter threads): call it off the GUI thread."""
        fkey = path_key(folder)
        prefix = fkey.rstrip("\\/") + os.sep
        with self._lock:
            gone = [(k, nw) for k, nw in self._dirs.items() if k == fkey or k.startswith(prefix)]
            for k, nw in gone:
                del self._dirs[k]
                for key in nw.files:
                    fw = self._files.get(key)
                    if fw is not None and fw.dir_key == k:
                        fw.dir_key = None
                        fw.backend = "polling"
                        fw.next_due = time.monotonic() + self._interval(fw)
            # decide under the lock, unschedule (joins emitter threads) outside it
            drops = [(nw, self._watch_shared(nw.watch)) for _, nw in gone]
            observer = self._observer
        for nw, shared in drops:
            if observer is not None:
                with contextlib.suppress(Exception):
                    if shared:
                        observer.remove_handler_for_watch(nw.handler, nw.watch)
                    else:
                        observer.unschedule(nw.watch)
        if gone:
            self._wake_poller()

    def _interval(self, fw: _FileWatch) -> float:
        return self.poll_active_s if fw.key == self._active else self.poll_background_s

    # -- loop side ----------------------------------------------------------------------------

    def call_in_loop(self, fn: Callable[..., object], *args: object) -> None:
        """Run ``fn(*args)`` on the loop thread (directly if already there)."""
        if self._rt.in_loop_thread():
            fn(*args)
            return
        with contextlib.suppress(RuntimeError):  # loop closed during shutdown
            self._loop.call_soon_threadsafe(fn, *args)

    def _wake_poller(self) -> None:
        self.call_in_loop(self._wake.set)

    def _cancel_timer(self, key: str) -> None:
        t = self._timers.pop(key, None)
        if t is not None:
            t.cancel()

    def _on_native_file_event(self, raw_path: str) -> None:
        key = path_key(raw_path)
        with self._lock:
            fw = self._files.get(key)
            if fw is None or fw.backend != "native" or self._closed:
                return
        if key in self._timers:
            return  # coalesce into the pending verification
        self._timers[key] = self._loop.call_later(self.debounce_s, self._debounced, key)

    def _debounced(self, key: str) -> None:
        self._timers.pop(key, None)
        self._spawn_verify(key)

    def _on_dir_trouble(self, dkey: str, kind: str) -> None:
        """Events lost (overflow) or the watched directory itself vanished."""
        with self._lock:
            nw = self._dirs.get(dkey)
            if nw is None:
                return
            keys = list(nw.files)
            if kind != "events_lost":
                # the emitter stopped: move its files to polling so re-creation is noticed
                del self._dirs[dkey]

                def job() -> None:
                    with self._lock:
                        self._release_native(nw.watch, nw.handler)

                self._in_pool(job)
                for k in keys:
                    fw = self._files.get(k)
                    if fw is not None:
                        fw.dir_key = None
                        fw.backend = "polling"
                        fw.next_due = time.monotonic() + self._interval(fw)
        for k in keys:
            self._spawn_verify(k)
        self._wake.set()

    def _spawn_verify(self, key: str) -> asyncio.Task[None] | None:
        with self._lock:
            fw = self._files.get(key)
            if fw is None or self._closed:
                return None
        if fw.task is not None and not fw.task.done():
            fw.again = True
            return fw.task
        fw.again = False
        fw.task = self._loop.create_task(self._verify_loop(fw))
        return fw.task

    async def _verify_all(self) -> None:
        with self._lock:
            keys = list(self._files)
        tasks = [t for k in keys if (t := self._spawn_verify(k)) is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _poll_loop(self) -> None:
        while not self._closed:
            self._wake.clear()
            now = time.monotonic()
            next_at = float("inf")
            due: list[str] = []
            with self._lock:
                for fw in self._files.values():
                    if fw.backend != "polling":
                        continue
                    if fw.task is not None and not fw.task.done():
                        continue  # in flight; rescheduled when it finishes
                    if fw.next_due <= now:
                        due.append(fw.key)
                        fw.next_due = now + self._interval(fw)
                    next_at = min(next_at, fw.next_due)
            for key in due:
                self._spawn_verify(key)
            timeout = None if next_at == float("inf") else max(0.005, next_at - time.monotonic())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)

    async def _stat_async(self, path: Path) -> _Stat | None:
        fut = self._loop.run_in_executor(self._pool, _stat, path)
        return await asyncio.wait_for(fut, self.stat_timeout_s)

    async def _verify_loop(self, fw: _FileWatch) -> None:
        try:
            while True:
                fw.again = False
                try:
                    await self._verify_once(fw)
                except (OSError, TimeoutError) as e:
                    if not fw.unreachable:
                        log.info("cannot stat %s: %s", fw.path, e or type(e).__name__)
                    fw.unreachable = True
                except RuntimeError:  # pool shut down
                    return
                if not fw.again or fw.removed or self._closed:
                    break
        finally:
            with self._lock:
                if fw.backend == "polling":
                    fw.next_due = time.monotonic() + self._interval(fw)
            self._wake.set()

    async def _verify_once(self, fw: _FileWatch) -> None:
        st = await self._stat_async(fw.path)
        fw.unreachable = False
        with self._lock:
            if fw.removed:
                return
            if not fw.baseline:
                fw.known, fw.baseline = st, True
                return
            known = fw.known
        if _same(st, known):
            return
        if st is None:
            await asyncio.sleep(self.delete_confirm_s)
            st = await self._stat_async(fw.path)
            if st is None and fw.backend == "polling" and not await self._anchor_reachable(fw):
                return
        with self._lock:
            if fw.removed:
                return
            if fw.writes > 0:
                fw.held = True
                return
            known = fw.known  # may have been acknowledged meanwhile
            if _same(st, known):
                return
            fw.known = st
        if st is None:
            event: WatchEvent = Deleted(fw.path)
        elif known is None:
            event = Created(fw.path, st.mtime_ns, st.size)
        else:
            event = Changed(fw.path, st.mtime_ns, st.size)
        self._emit(self._sink, event)

    async def _anchor_reachable(self, fw: _FileWatch) -> bool:
        anchor = Path(fw.path.anchor)
        try:
            ok = await self._stat_async(anchor) is not None
        except OSError, TimeoutError:
            ok = False
        if not ok and not fw.unreachable:
            log.info("%s unreachable; not reporting %s as deleted", anchor, fw.path.name)
            fw.unreachable = True
        return ok

    @staticmethod
    def _emit[E](sink: Callable[[E], None], event: E) -> None:
        try:
            sink(event)
        except Exception:
            log.exception("watch sink failed for %s", event)

    # -- tree events (loop thread) ------------------------------------------------------------

    def _on_tree_event(self, tree: TreeWatch, path: Path, kind: str, is_dir: bool) -> None:
        if tree.closed:
            return
        self._add_pending(tree, path, kind, is_dir)
        self._arm_tree(tree)

    @staticmethod
    def _add_pending(tree: TreeWatch, path: Path, kind: str, is_dir: bool) -> None:
        key = path_key(path)
        entry = tree._pending.get(key)
        if entry is None:
            # moves=True: "^" marks a path that existed when the window began
            exact = tree.moves and ORDERED_KINDS
            kinds = {kind, "^"} if exact and kind != "created" else {kind}
            tree._pending[key] = (path, kinds, is_dir)
        else:
            entry[1].add(kind)
            if is_dir and not entry[2]:
                tree._pending[key] = (entry[0], entry[1], True)

    def _on_tree_move(self, tree: TreeWatch, src: Path, dest: Path, is_dir: bool) -> None:
        if tree.closed:
            return
        tree._moves.append((src, dest, is_dir))
        self._arm_tree(tree)

    def _arm_tree(self, tree: TreeWatch) -> None:
        if tree._timer is None:
            tree._timer = self._loop.call_later(self.debounce_s, self._flush_tree_soon, tree)

    def _flush_tree_soon(self, tree: TreeWatch) -> None:
        tree._timer = None
        self._loop.create_task(self._flush_tree(tree))

    @classmethod
    def _split_moves(cls, tree: TreeWatch) -> list[tuple[Path, Path, bool]]:
        """The moves to report as :class:`Moved`: those whose paths nothing else touched in
        this window; the others become a deletion + a creation (verified by ``stat``)."""
        moves, tree._moves = tree._moves, []
        if not moves:
            return []
        uses: dict[str, int] = {}
        for src, dest, _ in moves:
            for p in (src, dest):
                k = path_key(p)
                uses[k] = uses.get(k, 0) + 1
        clean: list[tuple[Path, Path, bool]] = []
        for src, dest, is_dir in moves:
            ks, kd = path_key(src), path_key(dest)
            alone = uses[ks] == 1 and uses[kd] == 1
            if alone and ks not in tree._pending and kd not in tree._pending:
                clean.append((src, dest, is_dir))
            else:
                cls._add_pending(tree, src, "deleted", is_dir)
                cls._add_pending(tree, dest, "created", is_dir)
        return clean

    async def _flush_tree(self, tree: TreeWatch) -> None:
        if tree.closed:
            return
        moves = self._split_moves(tree)
        if not tree._pending and not moves:
            return
        items = list(tree._pending.values())
        tree._pending = {}
        paths = [p for p, _, _ in items]
        for src, dest, _ in moves:
            paths += [src, dest]
        try:
            stats = await self._loop.run_in_executor(self._pool, _stat_many, paths)
        except RuntimeError:
            return
        for (path, kinds, is_dir), st in zip(items, stats[: len(items)], strict=True):
            if tree.closed:
                return
            if isinstance(st, OSError):
                continue
            if st is None:
                if tree.moves and ORDERED_KINDS and "^" not in kinds:
                    continue  # created and deleted again within the window
                event: TreeEvent = Deleted(path, is_dir=is_dir)
            elif tree.moves and "^" in kinds and not st.is_dir:
                event = Changed(path, st.mtime_ns, st.size)  # modified, or deleted + created
            elif kinds & {"created", "deleted"}:
                event = Created(path, st.mtime_ns, st.size, is_dir=st.is_dir)
            elif st.is_dir:
                continue
            else:
                event = Changed(path, st.mtime_ns, st.size)
            self._emit(tree._sink, event)
        rest = stats[len(items) :]
        for i, (src, dest, is_dir) in enumerate(moves):
            if tree.closed:
                return
            st_src, st_dest = rest[2 * i], rest[2 * i + 1]
            if isinstance(st_src, OSError) or isinstance(st_dest, OSError):
                continue
            if st_src is None and st_dest is not None:
                moved = Moved(src, dest, st_dest.mtime_ns, st_dest.size, st_dest.is_dir)
                self._emit(tree._sink, moved)
                continue
            # something else happened meanwhile: report what is there now
            for p, st in ((src, st_src), (dest, st_dest)):
                if st is None:
                    self._emit(tree._sink, Deleted(p, is_dir=is_dir))
                else:
                    self._emit(tree._sink, Created(p, st.mtime_ns, st.size, is_dir=st.is_dir))

    def _on_tree_lost(self, tree: TreeWatch, raw: str) -> None:
        if not tree.closed:
            self._emit(tree._sink, Rescan(Path(raw)))

    def _on_tree_root_gone(self, tree: TreeWatch) -> None:
        if tree.closed:
            return
        with self._lock:
            native, tree._native = tree._native, None
            tree.backend = "none"
            if native is not None:
                self._release_tree_watch(*native)
        self._emit(tree._sink, Deleted(tree.root, is_dir=True))
