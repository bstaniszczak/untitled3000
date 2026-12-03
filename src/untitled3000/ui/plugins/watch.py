"""The plugins' file watches (Plugin API 1.3.0): ``ctx.watch(paths_or_globs, fn, …)``.

One app-wide :class:`PluginWatches` (``host.watches``, made with the first watch) on top of
the editor's :class:`~untitled3000.core.watch.FileWatcher` (``app.watcher``) — no watcher
of its own:

* **Files** the plugin names: ``watcher.watch_file`` (reference counted, shared with the
  open tabs; native, or polled on network shares / WSL). Their events come through the
  app's sink like the tabs' (``Application._on_disk_event`` → :meth:`disk_event`), already
  without the editor's own saves.
* **Folders and globs**: ``watcher.watch_tree(base, …, moves=True)`` per base folder —
  watchdog merges trees of the same folder into one OS watch, so a glob under the project
  root shares the project index's. The :class:`~untitled3000.core.plugin_watch.Matcher`
  runs as the tree's ``ignore`` predicate on watchdog's thread (a flood under
  ``node_modules`` never reaches the loop); the editor's own saves are dropped when the
  batch goes out (``watcher.is_own_write``). Remote folders are not watched (``backend ==
  "none"``: noted in the Plugins log).
* Which of the plugin's paths are folders is asked off the GUI thread (a ``stat`` on WSL
  may wake it), so watching starts a moment after the call; ``watch_tree`` (an inotify
  walk on Linux) runs there too.
* Each watch coalesces its events in a :class:`~untitled3000.core.plugin_watch.EventBatch`
  and calls the plugin once per debounce window (``flush_delay``) on the GUI thread.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000 import api
from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.core.disposable import Disposable
from untitled3000.core.paths import path_key
from untitled3000.core.plugin_watch import (
    MAX_BATCH,
    MAX_WATCHES,
    EventBatch,
    Matcher,
    TreeSpec,
    WatchPlan,
    check_debounce,
    flush_delay,
    plan_watch,
    relative_to,
)
from untitled3000.core.watch import Changed, Created, Deleted, Moved, Rescan

if TYPE_CHECKING:
    from untitled3000.core.watch import TreeEvent, TreeWatch, WatchEvent
    from untitled3000.ui.plugins.host import PluginHost
    from untitled3000.ui.plugins.wx_runtime import PluginRuntime

log = logging.getLogger(__name__)

CASE_SENSITIVE = os.name != "nt"


class _Watch:
    """One ``ctx.watch`` call."""

    def __init__(
        self,
        owner: PluginWatches,
        rt: PluginRuntime,
        plan: WatchPlan,
        fn: Callable[..., Any],
        *,
        root: Path | None,
        debounce_ms: int,
        recursive: bool,
    ) -> None:
        self.owner = owner
        self.rt = rt
        self.plan = plan
        self.fn = fn
        self.root = root
        self.debounce_s = debounce_ms / 1000
        self.recursive = recursive
        self.batch = EventBatch(case_sensitive=CASE_SENSITIVE)
        self.trees: list[TreeWatch] = []
        self.files: list[Path] = []  # as watch_file normalised them
        self.ready = False
        self.disposed = False
        self.dropped = 0
        self._timer: Cancellable | None = None
        self._first = 0.0
        self._last = 0.0

    # -- events (GUI thread) --------------------------------------------------------------------
    def _room(self) -> bool:
        if len(self.batch) < MAX_BATCH:
            return True
        self.dropped += 1
        return False

    def tree_event(self, tree: TreeWatch, ev: TreeEvent) -> None:
        if self.disposed or not self._room():
            return
        match ev:
            case Moved():
                self.batch.add_move(ev.path, ev.dest, (ev.mtime_ns, ev.size))
            case Created():
                self.batch.add("created", ev.path, (ev.mtime_ns, ev.size))
            case Changed():
                self.batch.add("modified", ev.path, (ev.mtime_ns, ev.size))
            case Deleted():
                self.batch.add("deleted", ev.path)
            case Rescan():
                # events were lost: the folder is "modified" (read it again)
                if relative_to(str(ev.path), str(tree.root), case_sensitive=CASE_SENSITIVE) is None:
                    return
                self.batch.add("modified", ev.path)
        self._arm()

    def file_event(self, ev: WatchEvent) -> None:
        if self.disposed or not self._room():
            return
        if isinstance(ev, Deleted):
            self.batch.add("deleted", ev.path)
        else:
            kind = "created" if isinstance(ev, Created) else "modified"
            self.batch.add(kind, ev.path, (ev.mtime_ns, ev.size))
        self._arm()

    def _arm(self) -> None:
        now = time.monotonic()
        if self._timer is None:
            self._first = now
            self._last = now
            self._timer = self.owner.dispatcher.call_later(self.debounce_s, self._tick)
        else:
            self._last = now

    def _tick(self) -> None:
        self._timer = None
        if self.disposed:
            return
        delay = flush_delay(self._first, self._last, time.monotonic(), self.debounce_s)
        if delay > 0:
            self._timer = self.owner.dispatcher.call_later(delay, self._tick)
            return
        self.flush()

    def flush(self) -> None:
        items = self.batch.drain()
        dropped, self.dropped = self.dropped, 0
        rt = self.rt
        if dropped:
            rt.log.warning(f"file watch: {dropped} events of a flood were dropped")
        watcher = self.owner.watcher
        events: list[api.FileEvent] = []
        for it in items:
            own = (
                it.kind in ("created", "modified")
                and it.stat is not None
                and watcher is not None
                and watcher.is_own_write(it.path, *it.stat)
            )
            if own:
                continue  # the editor saved a tab: not an outside change
            events.append(api.FileEvent(it.path, it.kind, it.dest))
        if events and not rt.stopped:
            rt.guard("file watch callback", self.fn, events)

    # -- lifetime -------------------------------------------------------------------------------
    def dispose(self) -> None:
        if self.disposed:
            return
        self.disposed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.batch.drain()
        self.owner.forget(self)
        if self.ready:
            self.release()

    def release(self) -> None:
        """Close the editor-side watches (GUI thread; nothing here blocks)."""
        trees, self.trees = self.trees, []
        files, self.files = self.files, []
        for t in trees:
            t.close()
        watcher = self.owner.watcher
        if watcher is not None:
            for p in files:
                try:
                    watcher.unwatch_file(p)
                except Exception:  # a closed watcher at shutdown
                    log.debug("unwatch %s", p, exc_info=True)


class PluginWatches:
    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self.dispatcher = host.app.dispatcher
        self.watches: list[_Watch] = []
        self._by_file: dict[str, list[_Watch]] = {}

    @property
    def watcher(self) -> Any:
        return getattr(self.host.app, "watcher", None)

    def count(self, rt: PluginRuntime) -> int:
        return sum(1 for w in self.watches if w.rt is rt)

    # -- ctx.watch ------------------------------------------------------------------------------
    def watch(
        self,
        rt: PluginRuntime,
        targets: Any,
        fn: Any,
        *,
        root: Any,
        debounce_ms: Any,
        recursive: Any,
    ) -> Disposable:
        if not callable(fn):
            raise TypeError("fn must be a function taking a list of FileEvent")
        debounce = check_debounce(debounce_ms)
        if root is None:
            frame = self.host.app.active_window()
            base = frame.project_root if frame is not None else None
        elif isinstance(root, str | os.PathLike):
            base = Path(os.fspath(root))  # pyright: ignore[reportUnknownArgumentType]
            if not base.is_absolute():
                raise ValueError(f"root must be an absolute path: {root!r}")
        else:
            raise TypeError(f"root must be a path, not {type(root).__name__}")
        plan = plan_watch(targets, base, recursive=recursive)
        if self.count(rt) >= MAX_WATCHES:
            raise ValueError(f"a plugin may have at most {MAX_WATCHES} file watches")
        w = _Watch(self, rt, plan, fn, root=base, debounce_ms=debounce, recursive=recursive)
        self.watches.append(w)
        self._start(w)
        return rt.subscriptions.add(Disposable(w.dispose))

    def _start(self, w: _Watch) -> None:
        watcher = self.watcher
        if watcher is None:
            return
        dispatcher = self.dispatcher
        root, recursive = w.root, w.recursive

        def setup() -> tuple[list[TreeWatch], list[Path], list[str]]:
            from untitled3000.core.settings import read_project_layer

            specs = list(w.plan.trees)
            files: list[Path] = []
            for p in w.plan.paths:
                try:
                    is_dir = p.is_dir()
                except OSError:
                    is_dir = False
                if is_dir:
                    specs.append(TreeSpec(p, (), recursive))
                else:
                    files.append(watcher.watch_file(p))
            excludes: tuple[str, ...] = ()
            if root is not None and any(s.patterns for s in specs):
                try:
                    excludes = tuple(
                        read_project_layer(root / ".untitled" / "project.json").excludes
                    )
                except Exception:
                    log.debug("reading the excludes of %s", root, exc_info=True)
            trees: list[TreeWatch] = []
            notes: list[str] = []
            for spec in specs:
                matcher = Matcher(
                    spec,
                    recursive=recursive,
                    case_sensitive=CASE_SENSITIVE,
                    project_root=root,
                    excludes=excludes,
                )
                holder: list[TreeWatch] = []

                def sink(ev: TreeEvent, holder: list[TreeWatch] = holder) -> None:
                    if holder:
                        tree = holder[0]
                        dispatcher.post(lambda: w.tree_event(tree, ev))

                tree = watcher.watch_tree(
                    spec.base, sink, ignore=matcher.ignored, moves=True, recursive=spec.deep
                )
                holder.append(tree)
                trees.append(tree)
                if tree.backend == "none":
                    notes.append(
                        f"file watch: {spec.base} is not watched (a network or WSL folder, or "
                        "it does not exist): name its files to have them polled"
                    )
            return trees, files, notes

        async def work() -> tuple[list[TreeWatch], list[Path], list[str]]:
            import asyncio

            return await asyncio.get_running_loop().run_in_executor(None, setup)

        def done(result: tuple[list[TreeWatch], list[Path], list[str]]) -> None:
            w.trees, w.files, notes = result
            w.ready = True
            if w.disposed:  # stopped meanwhile
                w.release()
                return
            for f in w.files:
                self._by_file.setdefault(path_key(f), []).append(w)
            for note in notes:
                w.rt.log.warning(note)

        def failed(exc: BaseException) -> None:
            w.ready = True
            if not w.disposed:
                w.rt.log.error(f"file watch could not start: {exc}")

        run_async(self.host.app.runtime, dispatcher, work(), on_done=done, on_error=failed)

    def forget(self, w: _Watch) -> None:
        if w in self.watches:
            self.watches.remove(w)
        for f in w.files:
            lst = self._by_file.get(path_key(f))
            if lst is not None and w in lst:
                lst.remove(w)
                if not lst:
                    del self._by_file[path_key(f)]

    # -- the app's watcher sink (GUI thread) ----------------------------------------------------
    def disk_event(self, ev: WatchEvent) -> None:
        for w in list(self._by_file.get(path_key(ev.path), ())):
            w.file_event(ev)

    def close(self) -> None:
        for w in list(self.watches):
            w.dispose()
