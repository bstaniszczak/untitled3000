"""Per-project file index for Goto Anything (and later find in files / LSP workspace roots).

Built in the background (rg, else a scandir walk) with the project's ignore rules
(.gitignore + ``exclude``), kept current by the file watcher's tree events on local disks and
by the manual Refresh commands everywhere (WSL / network shares send no events).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.core.file_index import FileIndex, resolve_rg
from untitled3000.core.goto import GotoMatcher
from untitled3000.core.ignore import IgnoreRules
from untitled3000.core.paths import path_key
from untitled3000.core.watch import Created, Deleted, Rescan, TreeEvent
from untitled3000.services.search.rg import list_files_rg

if TYPE_CHECKING:
    from untitled3000.ui.app import Application

log = logging.getLogger(__name__)

REBUILD_DELAY = 0.3  # s: ignore files changed → one rebuild after the burst
REFRESH_DELAY = 0.2  # s: new folders (or a watcher overflow) → one rescan per burst
IGNORE_FILES = (".gitignore", ".ignore", ".rgignore")


class ProjectIndex:
    def __init__(
        self,
        app: Application,
        root: Path,
        excludes: list[str],
        rules: IgnoreRules | None = None,
    ) -> None:
        """``rules``: built off the GUI thread (``ui/project_open.py``; reading the ignore
        files is slow on WSL / network shares)."""
        self.app = app
        self.root = root
        self.rules = rules if rules is not None else IgnoreRules.for_root(root, excludes)
        self.index = FileIndex(root, self.rules, rg_lister=list_files_rg)
        self.matcher = GotoMatcher(limit=60)
        self.building = False
        self._tree: Any = None  # core.watch.TreeWatch once started
        self._rebuild_timer: Cancellable | None = None
        # tree events from the watcher thread, handled in one GUI turn per burst (W-11)
        self._events: list[TreeEvent] = []
        self._events_lock = threading.Lock()
        # folders created (or to rescan) since the last refresh, and its timer
        self._new_dirs: set[Path] = set()
        self._refresh_timer: Cancellable | None = None
        # other consumers of the tree events (git status refresh), called on the GUI thread
        self.listeners: list[Callable[[TreeEvent], None]] = []
        self._closed = False
        self.watch_started = False  # the tree watch is set up (or failed)
        self.build()
        self._start_watch()

    def _start_watch(self) -> None:
        """Set up the tree watch in the executor: a native recursive watch walks the whole
        tree first (inotify on Linux: one watch per folder, ``node_modules`` included), which
        held the GUI thread while a project opened (W-33)."""
        app, root = self.app, self.root

        async def start() -> Any:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                None,
                lambda: app.watcher.watch_tree(root, self._queue_event, ignore=self._ignored_abs),
            )

        def done(tree: Any) -> None:
            self.watch_started = True
            if self._closed:
                tree.close()
            else:
                self._tree = tree

        def failed(exc: BaseException) -> None:
            self.watch_started = True
            log.error("tree watch failed for %s: %s", root, exc)

        run_async(app.runtime, app.dispatcher, start(), on_done=done, on_error=failed)

    @property
    def tree_watched(self) -> bool:
        """Changes under the root arrive as tree events (a native watch; not on WSL /
        network shares, where only the Refresh commands update it)."""
        return self._tree is not None and getattr(self._tree, "backend", "none") == "native"

    # -- ignore rules (shared with the file tree) -------------------------------------------
    def is_ignored(self, path: Path, is_dir: bool) -> bool:
        rel = self.index.relpath(path)
        if rel is None or rel == "":
            return False
        return self.rules.is_ignored(rel, is_dir)

    def _ignored_abs(self, path: Path) -> bool:
        rel = self.index.relpath(path)
        return rel is not None and rel != "" and self.rules.is_ignored(rel, False)

    def set_rules(self, rules: IgnoreRules) -> None:
        """New ignore rules (the project's ``exclude`` list changed): rebuild the index and
        re-list the project's file trees (greyed out / hidden entries)."""
        self.rules = rules
        self.index.rules = rules
        self.build()
        key = path_key(self.root)
        for w in list(self.app.windows):
            if not w:
                continue
            trees = [w.sidebar, *(ws.sidebar for ws in w.workspace.warm.values())]
            for sb in trees:
                if sb is not None and path_key(sb.root) == key:
                    sb.refresh_all()

    # -- building ---------------------------------------------------------------------------
    def rg(self) -> str | None:
        return _rg(str(self.app.settings.get("search.rg_path", "") or ""))

    def build(self, subdir: Path | None = None) -> None:
        """(Re)scan the whole project or one sub-folder in the background."""
        self.building = True
        setting = str(self.app.settings.get("search.rg_path", "") or "")
        index, root = self.index, self.root

        async def coro() -> None:
            # finding rg scans PATH (stats): in the executor, cached per setting value
            rg = await asyncio.get_running_loop().run_in_executor(None, _rg, setting)
            if subdir is None or subdir == root:
                await index.build(rg_path=rg)
            else:
                await index.refresh(subdir, rg_path=rg)

        from untitled3000.core import startup_trace as trace

        trace.mark("index_build_started")

        def done(_: None) -> None:
            self.building = False
            trace.mark("index_built")

        def failed(exc: BaseException) -> None:
            self.building = False
            self.app.show_error(f"Indexing {self.root.name} failed: {exc}")

        run_async(self.app.runtime, self.app.dispatcher, coro(), on_done=done, on_error=failed)

    def _rebuild_soon(self) -> None:
        """One full rebuild for a burst of ignore-file events (a checkout touching many
        .gitignore files rebuilt the whole index once per event)."""
        if self._rebuild_timer is not None:
            self._rebuild_timer.cancel()

        def run() -> None:
            self._rebuild_timer = None
            if not self._closed:
                self.build()

        self._rebuild_timer = self.app.dispatcher.call_later(REBUILD_DELAY, run)

    def _refresh_soon(self, folder: Path) -> None:
        """Rescan ``folder`` after the burst: a checkout creating 300 folders started 300
        scans (one ``rg`` each), most of them inside another one (W-11)."""
        self._new_dirs.add(folder)
        if self._refresh_timer is None:
            self._refresh_timer = self.app.dispatcher.call_later(
                REFRESH_DELAY, self._refresh_new_dirs
            )

    def _refresh_new_dirs(self) -> None:
        self._refresh_timer = None
        dirs, self._new_dirs = self._new_dirs, set()
        if self._closed or self._rebuild_timer is not None:
            return  # closed, or a full rebuild follows anyway
        keys = {path_key(d): d for d in dirs}
        for _key, folder in sorted(keys.items()):
            parent = folder.parent
            inside = False
            while parent != parent.parent:  # a folder inside another new one: scanned with it
                if path_key(parent) in keys:
                    inside = True
                    break
                parent = parent.parent
            if not inside:
                self.build(folder)

    def _queue_event(self, ev: TreeEvent) -> None:
        """The watcher's callback (its thread): one GUI turn handles everything queued."""
        with self._events_lock:
            first = not self._events
            self._events.append(ev)
        if first:
            self.app.dispatcher.post(self._drain_events)

    def _drain_events(self) -> None:
        with self._events_lock:
            events, self._events = self._events, []
        self._on_tree_events(events)

    def _on_tree_events(self, events: list[TreeEvent]) -> None:
        unknown: list[Path] = []  # deleted, not a known file: maybe a folder
        for ev in events:
            if isinstance(ev, Deleted):
                if not self.index.remove([ev.path]):
                    unknown.append(ev.path)
            else:
                if unknown:  # before anything is created again there
                    self.index.remove_prefixes(unknown)
                    unknown = []
                if isinstance(ev, Rescan):
                    self._refresh_soon(ev.path)
                elif isinstance(ev, Created):
                    if ev.is_dir:
                        self._refresh_soon(ev.path)
                    else:
                        self.index.add([ev.path])
            if ev.path.name in IGNORE_FILES:
                self.rules.invalidate()
                self._rebuild_soon()
            for fn in list(self.listeners):
                try:
                    fn(ev)
                except Exception:
                    log.exception("tree event listener failed")
            lsp = getattr(self.app, "lsp", None)
            if lsp is not None:  # the project's language servers watch files too
                try:
                    lsp.tree_event(self.root, ev)
                except Exception:
                    log.exception("forwarding a file change to the language servers failed")
        if unknown:
            self.index.remove_prefixes(unknown)  # one pass for the whole burst

    # -- Goto Anything ----------------------------------------------------------------------
    def matcher_for(self, mru_abs: list[Path]) -> GotoMatcher:
        version, paths = self.index.snapshot()
        self.matcher.set_paths(paths, version)
        rels = [r for r in (self.index.relpath(p) for p in mru_abs) if r]
        self.matcher.set_mru(rels)
        return self.matcher

    def close(self) -> None:
        self._closed = True
        if self._rebuild_timer is not None:
            self._rebuild_timer.cancel()
            self._rebuild_timer = None
        if self._refresh_timer is not None:
            self._refresh_timer.cancel()
            self._refresh_timer = None
        if self._tree is not None:
            self._tree.close()
            self._tree = None


_rg_cache: dict[str, str | None] = {}


def _rg(setting: str) -> str | None:
    """``resolve_rg`` once per ``search.rg_path`` value (any thread)."""
    if setting not in _rg_cache:
        _rg_cache[setting] = resolve_rg(setting or None)
    return _rg_cache[setting]
