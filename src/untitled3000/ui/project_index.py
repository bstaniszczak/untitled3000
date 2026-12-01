"""Per-project file index for Goto Anything (and later find in files / LSP workspace roots).

Built in the background (rg, else a scandir walk) with the project's ignore rules
(.gitignore + ``exclude``), kept current by the file watcher's tree events on local disks and
by the manual Refresh commands everywhere (WSL / network shares send no events).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.core.file_index import FileIndex, resolve_rg
from untitled3000.core.goto import GotoMatcher
from untitled3000.core.ignore import IgnoreRules
from untitled3000.core.paths import path_key
from untitled3000.core.watch import Created, Deleted, Rescan, TreeEvent

if TYPE_CHECKING:
    from untitled3000.ui.app import Application

log = logging.getLogger(__name__)

REBUILD_DELAY = 0.3  # s: ignore files changed → one rebuild after the burst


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
        self.index = FileIndex(root, self.rules)
        self.matcher = GotoMatcher(limit=60)
        self.building = False
        self._tree = None
        self._rebuild_timer: Cancellable | None = None
        # other consumers of the tree events (git status refresh), called on the GUI thread
        self.listeners: list[Callable[[TreeEvent], None]] = []
        self.build()
        try:
            self._tree = app.watcher.watch_tree(
                root,
                lambda ev: app.dispatcher.post(lambda: self._on_tree_event(ev)),
                ignore=self._ignored_abs,
            )
        except Exception:
            log.exception("tree watch failed for %s", root)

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
            if self._tree is not None:  # not closed meanwhile
                self.build()

        self._rebuild_timer = self.app.dispatcher.call_later(REBUILD_DELAY, run)

    def _on_tree_event(self, ev: TreeEvent) -> None:
        if isinstance(ev, Rescan):
            self.build(ev.path)
        elif isinstance(ev, Created):
            if ev.is_dir:
                self.build(ev.path)
            else:
                self.index.add([ev.path])
        elif isinstance(ev, Deleted) and not self.index.remove([ev.path]):
            self.index.remove_prefix(ev.path)  # not a known file → a deleted directory
        if ev.path.name in (".gitignore", ".ignore", ".rgignore"):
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

    # -- Goto Anything ----------------------------------------------------------------------
    def matcher_for(self, mru_abs: list[Path]) -> GotoMatcher:
        version, paths = self.index.snapshot()
        self.matcher.set_paths(paths, version)
        rels = [r for r in (self.index.relpath(p) for p in mru_abs) if r]
        self.matcher.set_mru(rels)
        return self.matcher

    def close(self) -> None:
        if self._rebuild_timer is not None:
            self._rebuild_timer.cancel()
            self._rebuild_timer = None
        if self._tree is not None:
            self._tree.close()
            self._tree = None


_rg_cache: dict[str, str | None] = {}


def _rg(setting: str) -> str | None:
    """``resolve_rg`` once per ``search.rg_path`` value (any thread)."""
    if setting not in _rg_cache:
        _rg_cache[setting] = resolve_rg(setting or None)
    return _rg_cache[setting]
