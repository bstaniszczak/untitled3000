"""The local history service: async API over the per-project stores (wx-free).

Routing: a file belongs to the deepest of the *open project roots* (``roots()``) that
contains it, else to the ``_noproject`` store. Renames are not tracked: history is per
path, a renamed file starts a new timeline (the old one stays under the old name and shows
up in :meth:`LocalHistory.deleted_files`).

Threading: every public coroutine runs the blocking store call off the event loop —
snapshots and prunes on one dedicated writer thread (FIFO: two saves of a file are stored
in the order they were asked; a long prune delays them, never the GUI), reads on the loop's
default executor. SQLite connections are opened per call, so no connection crosses threads.
No public call raises: failures are logged and answered with ``None`` / an empty result.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from pathspec import GitIgnoreSpec

from untitled3000.core import history_policy as policy
from untitled3000.core.async_bridge import DaemonThreadPool
from untitled3000.core.history_policy import HistoryLimits
from untitled3000.core.paths import default_paths
from untitled3000.core.settings import Settings
from untitled3000.services.local_history.store import (
    DeletedFile,
    Entry,
    ProjectStore,
    PruneResult,
    SnapshotId,
    StoreStats,
)

log = logging.getLogger(__name__)

PRUNE_EVERY = 50  # snapshots (per store) between background prunes


def history_dir() -> Path:
    """``<data dir>/history`` (``U3K_HOME`` aware)."""
    return default_paths().data_dir / "history"


class LocalHistory:
    def __init__(
        self,
        base_dir: Path | None = None,
        *,
        limits: Callable[[], HistoryLimits] = HistoryLimits,
        roots: Callable[[], Iterable[str | os.PathLike[str]]] = lambda: (),
        prune_every: int = PRUNE_EVERY,
    ) -> None:
        """``limits`` is read at every call (settings may change); ``roots`` returns the
        open project roots."""
        self.base_dir = base_dir if base_dir is not None else history_dir()
        self._limits = limits
        self._roots = roots
        self._prune_every = prune_every
        self._stores: dict[str, ProjectStore] = {}
        self._pruning: set[str] = set()
        self._spec: tuple[tuple[str, ...], GitIgnoreSpec] | None = None
        self._writer = DaemonThreadPool(1, name="u3k-history")

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        roots: Callable[[], Iterable[str | os.PathLike[str]]] = lambda: (),
        base_dir: Path | None = None,
    ) -> LocalHistory:
        return cls(
            base_dir,
            limits=lambda: HistoryLimits.from_settings(settings.get),
            roots=roots,
        )

    def shutdown(self) -> None:
        self._writer.shutdown(wait=False)

    # ------------------------------------------------------------------ routing

    def _store_for_root(self, root: str | os.PathLike[str] | None) -> ProjectStore:
        r = str(policy.display_path(root)) if root is not None else None
        pid = policy.project_id(root)
        store = self._stores.get(pid)
        if store is None:
            store = self._stores.setdefault(pid, ProjectStore(self.base_dir / pid, r))
        return store

    def store_for(self, path: str | os.PathLike[str]) -> ProjectStore:
        """The store a file belongs to (no file access)."""
        try:
            root = policy.project_for(path, self._roots())
        except Exception:
            log.exception("local history: reading the project roots failed")
            root = None
        return self._store_for_root(root)

    def _store_of_id(self, snapshot_id: str) -> ProjectStore | None:
        pid = snapshot_id.partition(":")[0]
        if not pid or not (self.base_dir / pid / "index.db").exists():
            return None
        store = self._stores.get(pid)
        if store is None:
            store = self._stores.setdefault(pid, ProjectStore(self.base_dir / pid))
        return store

    def _all_stores(self) -> list[ProjectStore]:
        try:
            names = [d.name for d in self.base_dir.iterdir() if (d / "index.db").exists()]
        except OSError:
            return []
        return [self._stores.setdefault(n, ProjectStore(self.base_dir / n)) for n in sorted(names)]

    def _spec_for(self, limits: HistoryLimits) -> GitIgnoreSpec:
        cached = self._spec
        if cached is None or cached[0] != limits.exclude:
            cached = (limits.exclude, policy.compile_exclude(limits.exclude))
            self._spec = cached
        return cached[1]

    # ------------------------------------------------------------------ plumbing

    async def _read[T](self, fn: Callable[[], T], default: T) -> T:
        try:
            return await asyncio.get_running_loop().run_in_executor(None, fn)
        except Exception:
            log.exception("local history: read failed")
            return default

    async def _write[T](self, fn: Callable[[], T], default: T) -> T:
        try:
            return await asyncio.get_running_loop().run_in_executor(self._writer, fn)
        except Exception:
            log.exception("local history: write failed")
            return default

    def _maybe_prune(self, store: ProjectStore) -> None:
        if store.id in self._pruning or not store.prune_due(self._prune_every):
            return
        self._pruning.add(store.id)

        def run() -> None:
            try:
                store.prune(self._limits())
            except Exception:
                log.exception("local history: prune failed")
            finally:
                self._pruning.discard(store.id)

        try:
            self._writer.submit(run)
        except RuntimeError:  # shut down
            self._pruning.discard(store.id)

    # ------------------------------------------------------------------ API

    async def snapshot(
        self,
        path: str | os.PathLike[str],
        data: bytes,
        reason: str,
        *,
        checkpoint_id: str | None = None,
        encoding_info: Mapping[str, Any] | None = None,
    ) -> SnapshotId | None:
        """Keep ``data`` as the newest version of ``path``. ``None`` = skipped (history
        disabled, path excluded, file too big, binary, same bytes as the newest snapshot —
        unless ``checkpoint_id`` is given: such a call always adds its row) or failed
        (logged). ``encoding_info`` (JSON-able, e.g. ``{"encoding": "utf-8", "bom": false,
        "eol": "\\n"}``) is kept with the snapshot, never interpreted."""
        limits = self._limits()
        if not limits.enabled:
            return None
        store = self.store_for(path)
        spec = self._spec_for(limits)

        def work() -> SnapshotId | None:
            return store.snapshot(
                path,
                data,
                reason,
                limits,
                checkpoint_id=checkpoint_id,
                encoding_info=encoding_info,
                spec=spec,
            )

        sid = await self._write(work, None)
        self._maybe_prune(store)
        return sid

    async def timeline(self, path: str | os.PathLike[str]) -> list[Entry]:
        """The versions of ``path``, newest first."""
        store = self.store_for(path)
        return await self._read(lambda: store.timeline(path), [])

    async def latest(
        self, path: str | os.PathLike[str], *, before: int | str | None = None
    ) -> Entry | None:
        """The newest version of ``path``, or the newest one before ``before`` (``int``:
        time in ms since the epoch; ``str``: a snapshot id)."""
        store = self.store_for(path)
        return await self._read(lambda: store.latest(path, before=before), None)

    async def read(self, snapshot_id: str) -> bytes | None:
        """The exact bytes of a snapshot (``None``: unknown id, or the blob is gone)."""
        store = self._store_of_id(snapshot_id)
        if store is None:
            return None
        rid = store.row_id(snapshot_id)
        if rid is None:
            return None
        return await self._read(lambda: store.read(rid), None)

    async def entry(self, snapshot_id: str) -> Entry | None:
        store = self._store_of_id(snapshot_id)
        rid = store.row_id(snapshot_id) if store else None
        if store is None or rid is None:
            return None
        return await self._read(lambda: store.entry(rid), None)

    async def entries_for_checkpoint(
        self, checkpoint_id: str, *, project_root: str | os.PathLike[str] | None = None
    ) -> list[Entry]:
        """The snapshots taken for ``checkpoint_id`` (oldest first), in the store of
        ``project_root`` or — without it — in every store."""

        def work() -> list[Entry]:
            stores = [self._store_for_root(project_root)] if project_root else self._all_stores()
            out = [e for s in stores for e in s.entries_for_checkpoint(checkpoint_id)]
            return sorted(out, key=lambda e: e.time_ms)

        return await self._read(work, [])

    async def deleted_files(self, project_root: str | os.PathLike[str] | None) -> list[DeletedFile]:
        """Files of the project (``None``: the no-project store) with history that are no
        longer on disk, newest first. The existence checks run off the loop and are bounded
        (5000 files, 5 s)."""
        store = self._store_for_root(project_root)
        return await self._read(store.deleted_files, [])

    async def prune(self) -> PruneResult:
        """Prune every store now (also runs on its own: after a store is first used and
        after every 50 snapshots)."""
        limits = self._limits()

        def work() -> PruneResult:
            total = PruneResult()
            for s in self._all_stores():
                r = s.prune(limits)
                total = PruneResult(
                    total.rows + r.rows, total.blobs + r.blobs, total.freed_bytes + r.freed_bytes
                )
            return total

        return await self._write(work, PruneResult())

    async def stats(self) -> StoreStats:
        """Counts and sizes over every store."""

        def work() -> StoreStats:
            total = StoreStats(stores=0)
            for s in self._all_stores():
                total = total + s.stats()
            return total

        return await self._read(work, StoreStats(stores=0))
