"""The local history service: async API over the per-project stores (wx-free).

Routing: a file belongs to the deepest of the *open project roots* (``roots()``) that
contains it, else to the ``_noproject`` store. Where that project's versions are kept: in
``<project>/.untitled/local/history/`` when the project is eligible (``LocalState``: a local,
not-too-broad folder, no link / junction on the way, no write failure yet), else in the data
folder; reading merges both places. Renames are not tracked: history is per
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
from untitled3000.core.history_corrupt import CorruptStores
from untitled3000.core.history_policy import HistoryLimits
from untitled3000.core.paths import default_paths
from untitled3000.core.project_state import HISTORY_DIR, LocalState
from untitled3000.core.settings import Settings
from untitled3000.services.local_history.store import (
    DeletedFile,
    Entry,
    ProjectStore,
    PruneResult,
    SnapshotId,
    StoreStats,
    check_deleted,
)

log = logging.getLogger(__name__)

PRUNE_EVERY = 50  # snapshots (per store) between background prunes
#: appended to the project id to make the id of the store inside the project folder, so the
#: snapshot ids of the two places of one project never clash
LOCAL_SUFFIX = "-p"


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
        local_state: LocalState | None = None,
        on_corrupt: Callable[[str, Path], None] | None = None,
    ) -> None:
        """``limits`` is read at every call (settings may change); ``roots`` returns the
        open project roots; ``local_state`` decides which projects keep their history in
        their own folder (None: every project uses the data folder). ``on_corrupt(root,
        index_path)``: the index in a project's own folder is damaged (called once per
        project and session, on any thread, must not block — it posts the question to the
        user); until :meth:`resolve_corrupt` the project's versions go to the data folder
        and the damaged file is not touched."""
        self.base_dir = base_dir if base_dir is not None else history_dir()
        self._limits = limits
        self._roots = roots
        self._local = local_state
        self._on_corrupt = on_corrupt
        self._corrupt = CorruptStores()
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
        local_state: LocalState | None = None,
        on_corrupt: Callable[[str, Path], None] | None = None,
    ) -> LocalHistory:
        return cls(
            base_dir,
            limits=lambda: HistoryLimits.from_settings(settings.get),
            roots=roots,
            local_state=local_state,
            on_corrupt=on_corrupt,
        )

    def shutdown(self) -> None:
        self._writer.shutdown(wait=False)

    def limits(self) -> HistoryLimits:
        """The ``history.*`` limits now (read at every call; settings may change)."""
        return self._limits()

    # ------------------------------------------------------------------ routing

    def _store_for_root(self, root: str | os.PathLike[str] | None) -> ProjectStore:
        """The store in the data folder (``_noproject`` for None)."""
        r = str(policy.display_path(root)) if root is not None else None
        pid = policy.project_id(root)
        store = self._stores.get(pid)
        if store is None:
            store = self._stores.setdefault(pid, ProjectStore(self.base_dir / pid, r))
        return store

    def _local_store(self, root: str | None, *, writing: bool) -> ProjectStore | None:
        """The store inside project ``root``'s own folder, when it has one (see
        ``LocalState.history_dir``); for reading only when it already exists (nothing is
        created). A few ``lstat`` calls."""
        if root is None or self._local is None:
            return None
        try:
            d = self._local.history_dir(Path(root), writing=writing)
        except Exception:
            log.exception("local history: choosing the store location failed")
            return None
        if d is None or (not writing and not (d / "index.db").exists()):
            return None
        sid = policy.project_id(root) + LOCAL_SUFFIX
        if self._corrupt.blocked(sid):  # damaged, the user has not allowed a replace
            return None
        store = self._stores.get(sid)
        if store is None or store.directory != d:
            store = ProjectStore(
                d,
                root,
                store_id=sid,
                untrusted=True,
                read_limit=self._foreign_read_limit,
                on_corrupt=lambda _exc, sid=sid, root=root, d=d: self._corrupt_found(sid, root, d),
                on_read_error=lambda exc, root=root: self._read_failed(root, exc),
            )
            self._stores[sid] = store
        return store

    def _read_failed(self, root: str, error: BaseException) -> None:
        """Reading a project's own store failed (e.g. ``database is locked`` on a mapped
        network drive): it is not tried again in this run, like after a failed write."""
        if self._local is not None:
            self._local.failed(Path(root), error, reading=True)

    def _corrupt_found(self, sid: str, root: str, directory: Path) -> None:
        """A project's own index is damaged: ask the user, once per project and session."""
        if self._corrupt.found(sid) and self._on_corrupt is not None:
            try:
                self._on_corrupt(root, directory / "index.db")
            except Exception:
                log.exception("local history: asking about a damaged index failed")

    def corrupt_asked(self, root: str | os.PathLike[str]) -> None:
        """The question about ``root``'s damaged index is on screen."""
        self._corrupt.asked(policy.project_id(root) + LOCAL_SUFFIX)

    async def resolve_corrupt(self, root: str | os.PathLike[str], *, replace: bool) -> bool:
        """The user's answer. ``replace=False``: the project's versions stay in the data
        folder this session and its history folder is not touched. ``replace=True``: the
        damaged index is moved aside on the writer thread and the project's own store is
        used again (True when that worked; on failure the data folder stays)."""
        sid = policy.project_id(root) + LOCAL_SUFFIX
        if not replace:
            return self._corrupt.decide(sid, replace=False)

        def work() -> bool:
            store = self._stores.get(sid)
            ok = store.replace_corrupt() if store is not None else True
            if not ok:
                self._corrupt.give_up(sid)
                return False
            return self._corrupt.decide(sid, replace=True)

        return await self._write(work, False)

    def _foreign_read_limit(self) -> int:
        """The biggest version a project's own (untrusted) store may list and read now."""
        return policy.foreign_read_limit(self._limits().max_file_bytes)

    def _root_of(self, path: str | os.PathLike[str]) -> str | None:
        try:
            return policy.project_for(path, self._roots())
        except Exception:
            log.exception("local history: reading the project roots failed")
            return None

    def store_for(self, path: str | os.PathLike[str]) -> ProjectStore:
        """The store new versions of a file go to now (no file access beyond a few
        ``lstat``): the project's own one when it has one, else the data folder's."""
        root = self._root_of(path)
        return self._local_store(root, writing=True) or self._store_for_root(root)

    def _read_stores(self, root: str | None) -> list[ProjectStore]:
        """Every store holding versions of ``root``'s files (``None``: no project), the one
        in the project folder first. The data folder's is left out when it has no index and
        the project has its own (nothing is created just to be read)."""
        data = self._store_for_root(root)
        local = self._local_store(root, writing=False)
        if local is None:
            return [data]
        return [local, data] if (data.directory / "index.db").exists() else [local]

    def _store_of_id(self, snapshot_id: str) -> ProjectStore | None:
        pid = snapshot_id.partition(":")[0]
        if not pid:
            return None
        if pid.endswith(LOCAL_SUFFIX):
            try:
                roots = [str(policy.display_path(r)) for r in self._roots()]
            except Exception:
                log.exception("local history: reading the project roots failed")
                return None
            for r in roots:
                if policy.project_id(r) + LOCAL_SUFFIX == pid:
                    return self._local_store(r, writing=False)
            return None
        if (
            "/" in pid
            or "\\" in pid
            or pid in (".", "..")
            or not (self.base_dir / pid / "index.db").exists()
        ):
            return None
        store = self._stores.get(pid)
        if store is None:
            store = self._stores.setdefault(pid, ProjectStore(self.base_dir / pid, store_id=pid))
        return store

    def _all_stores(self) -> list[ProjectStore]:
        """Every store: the data folder's and those of the open projects' own folders."""
        try:
            names = [d.name for d in self.base_dir.iterdir() if (d / "index.db").exists()]
        except OSError:
            names = []
        out = [
            self._stores.setdefault(n, ProjectStore(self.base_dir / n, store_id=n))
            for n in sorted(names)
        ]
        try:
            roots = {str(policy.display_path(r)) for r in self._roots()}
        except Exception:
            log.exception("local history: reading the project roots failed")
            roots = set()
        for r in sorted(roots):
            local = self._local_store(r, writing=False)
            if local is not None:
                out.append(local)
        return out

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
        spec = self._spec_for(limits)

        def store_it(store: ProjectStore) -> SnapshotId | None:
            return store.snapshot(
                path,
                data,
                reason,
                limits,
                checkpoint_id=checkpoint_id,
                encoding_info=encoding_info,
                spec=spec,
            )

        def work() -> tuple[SnapshotId | None, ProjectStore | None]:
            # on the writer thread: choosing the location takes a few lstat calls
            root = self._root_of(path)
            local = self._local_store(root, writing=True)
            if local is not None and root is not None and self._local is not None:
                if local.skip_reason(path, data, limits, spec, encoding_info) is not None:
                    return None, None  # nothing to keep: do not create the folder
                try:
                    self._local.ensure(Path(root), HISTORY_DIR, "blobs")
                    sid = store_it(local)
                    if sid is not None or local.write_error is None:
                        return sid, local
                    error: BaseException = local.write_error
                except OSError as e:
                    error = e
                if not local.corrupt:
                    # the project folder cannot be written: the data folder from now on
                    self._local.failed(Path(root), error)
                # a damaged index waits for the user's answer: this version goes to the
                # data folder, the project's folder stays usable for later
            data_store = self._store_for_root(root)
            return store_it(data_store), data_store

        result = await self._write(work, None)
        if result is None:
            return None
        sid, store = result
        if store is not None:
            self._maybe_prune(store)
        return sid

    async def timeline(self, path: str | os.PathLike[str]) -> list[Entry]:
        """The versions of ``path``, newest first."""
        return await self._read(lambda: self.timeline_sync(path), [])

    def timeline_sync(self, path: str | os.PathLike[str]) -> list[Entry]:
        """:meth:`timeline`, blocking (worker threads, tests): the versions of every place
        that holds some, merged newest first, a version recorded twice shown once."""
        stores = self._read_stores(self._root_of(path))
        return policy.merge_newest_first([s.timeline(path) for s in stores])

    async def latest(
        self, path: str | os.PathLike[str], *, before: int | str | None = None
    ) -> Entry | None:
        """The newest version of ``path``, or the newest one before ``before`` (``int``:
        time in ms since the epoch; ``str``: a snapshot id)."""
        return await self._read(lambda: self.latest_sync(path, before=before), None)

    def latest_sync(
        self, path: str | os.PathLike[str], *, before: int | str | None = None
    ) -> Entry | None:
        """:meth:`latest`, blocking (the newest across every place that holds versions)."""
        stores = self._read_stores(self._root_of(path))
        if len(stores) == 1 and not isinstance(before, str):
            return stores[0].latest(path, before=before)
        owner: ProjectStore | None = None
        when: int | None = before if isinstance(before, int) else None
        if isinstance(before, str):  # a snapshot id: its store compares ids, the others times
            owner = self._store_of_id(before)
            ref = self._entry_sync(before)
            if owner is None or ref is None:
                return None
            when = ref.time_ms
        found: list[Entry] = []
        for s in stores:
            e = s.latest(path, before=before if owner is not None and s.id == owner.id else when)
            if e is not None:
                found.append(e)
        return max(found, key=lambda e: e.time_ms) if found else None

    def _entry_sync(self, snapshot_id: str) -> Entry | None:
        store = self._store_of_id(snapshot_id)
        rid = store.row_id(snapshot_id) if store else None
        return store.entry(rid) if store is not None and rid is not None else None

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
        return await self._read(lambda: self._entry_sync(snapshot_id), None)

    async def entries_for_checkpoint(
        self, checkpoint_id: str, *, project_root: str | os.PathLike[str] | None = None
    ) -> list[Entry]:
        """The snapshots taken for ``checkpoint_id`` (oldest first), in the store of
        ``project_root`` or — without it — in every store."""

        def work() -> list[Entry]:
            stores = (
                self._read_stores(str(policy.display_path(project_root)))
                if project_root
                else self._all_stores()
            )
            out = [e for s in stores for e in s.entries_for_checkpoint(checkpoint_id)]
            return sorted(out, key=lambda e: e.time_ms)

        return await self._read(work, [])

    async def deleted_files(self, project_root: str | os.PathLike[str] | None) -> list[DeletedFile]:
        """Files of the project (``None``: the no-project store) with history that are no
        longer on disk, newest first. The existence checks run off the loop and are bounded
        (5000 files, 5 s)."""
        root = str(policy.display_path(project_root)) if project_root is not None else None

        def work() -> list[DeletedFile]:
            newest: dict[str, Entry] = {}
            for s in self._read_stores(root):
                for e in s.files():
                    k = policy.store_key(e.path)
                    cur = newest.get(k)
                    if cur is None or e.time_ms > cur.time_ms:
                        newest[k] = e
            return check_deleted(sorted(newest.values(), key=lambda e: -e.time_ms))

        return await self._read(work, [])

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
