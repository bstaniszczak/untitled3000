"""One project's history store: content-addressed blobs + a SQLite index (blocking, wx-free).

Layout of a store folder (``<data>/history/<project-id>/``)::

    index.db            SQLite (WAL); one row per snapshot
    blobs/<aa>/<sha256> zlib-compressed bytes, named by the SHA-256 of the *uncompressed* bytes

Every public method swallows its failures (logs them) and returns a neutral value, so a
broken store can never break the caller's save. Connections are opened **per call** (a
connection must stay on the thread that made it; the service runs calls on a few worker
threads, and a second editor process may use the same folder), with a busy timeout.

Write order (crash safety): the blob first (atomic replace), the index row second; pruning
deletes the index rows first and the blobs last. A crash in between leaves an orphan blob
(harmless, removed by a later prune) and never a row without a blob.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NewType

from pathspec import GitIgnoreSpec

from untitled3000.core import history_policy as policy
from untitled3000.core.history_policy import HistoryLimits, Row
from untitled3000.core.safe_write import TMP_SUFFIX, atomic_write

log = logging.getLogger(__name__)

#: ``<project-id>:<row id>`` — opaque to callers
SnapshotId = NewType("SnapshotId", str)

BUSY_TIMEOUT_MS = 5000
ORPHAN_GRACE_S = 3600.0  # an unreferenced blob / temp file younger than this is left alone
DELETED_CHECK_LIMIT = 5000  # most files whose existence ``deleted_files`` checks
DELETED_CHECK_BUDGET_S = 5.0

_SCHEMA_V1 = """
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,          -- history_policy.store_key(path)
    path TEXT NOT NULL,         -- the path as shown (normalised, original case)
    time_ms INTEGER NOT NULL,   -- UTC, ms since the epoch
    reason TEXT NOT NULL,       -- save | reload | agent | revert | manual | ...
    blob TEXT NOT NULL,         -- sha256 hex of the bytes
    size INTEGER NOT NULL,      -- bytes (uncompressed)
    stored INTEGER NOT NULL,    -- bytes of the compressed blob
    lines INTEGER,              -- line count (NULL = unknown)
    checkpoint_id TEXT,         -- agent review checkpoint (NULL = none)
    meta TEXT                   -- JSON: encoding info for reopening the text
);
CREATE INDEX snapshot_key ON snapshot (key, time_ms DESC, id DESC);
CREATE INDEX snapshot_checkpoint ON snapshot (checkpoint_id) WHERE checkpoint_id IS NOT NULL;
CREATE INDEX snapshot_blob ON snapshot (blob);
CREATE INDEX snapshot_time ON snapshot (time_ms);
"""


def _migrate_to_1(conn: sqlite3.Connection) -> None:
    for stmt in _SCHEMA_V1.split(";\n"):
        if stmt.strip():
            conn.execute(stmt)


#: ``MIGRATIONS[n]`` upgrades a database at ``user_version == n`` to ``n + 1`` (run inside
#: one ``BEGIN IMMEDIATE`` transaction). Append; never edit a released step.
MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_migrate_to_1]
SCHEMA_VERSION = len(MIGRATIONS)

_HEX = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class Entry:
    id: SnapshotId
    path: str
    time_ms: int
    reason: str
    size: int
    blob: str
    lines: int | None = None
    checkpoint_id: str | None = None
    encoding_info: Mapping[str, Any] | None = None
    stored: int = 0


@dataclass(frozen=True, slots=True)
class DeletedFile:
    path: str
    last: Entry  # the newest snapshot of it


@dataclass(frozen=True, slots=True)
class StoreStats:
    snapshots: int = 0
    files: int = 0
    blobs: int = 0
    stored_bytes: int = 0  # bytes of the distinct blobs on disk
    logical_bytes: int = 0  # sum of the snapshots' uncompressed sizes
    stores: int = 1

    def __add__(self, other: StoreStats) -> StoreStats:
        return StoreStats(
            self.snapshots + other.snapshots,
            self.files + other.files,
            self.blobs + other.blobs,
            self.stored_bytes + other.stored_bytes,
            self.logical_bytes + other.logical_bytes,
            self.stores + other.stores,
        )


@dataclass(frozen=True, slots=True)
class PruneResult:
    rows: int = 0
    blobs: int = 0
    freed_bytes: int = 0


class StoreUnavailable(Exception):
    """The store cannot be used in this process (newer schema, undeletable corrupt DB)."""


def _corrupt(exc: sqlite3.Error) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _disk_full(exc: BaseException) -> bool:
    if isinstance(exc, OSError):
        return exc.errno in (errno.ENOSPC, errno.EDQUOT)
    if isinstance(exc, sqlite3.Error):
        return (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xFF == sqlite3.SQLITE_FULL
    return False


class ProjectStore:
    """The history of one project (or of ``_noproject``). Thread-safe; blocking."""

    def __init__(self, directory: Path, root: str | None = None) -> None:
        self.directory = directory
        self.root = root
        self.db_path = directory / "index.db"
        self.blob_dir = directory / "blobs"
        self.id = policy.project_id(root)
        self._ready = False
        self._unavailable = False
        self._init_lock = threading.Lock()
        self._warned: set[str] = set()
        self._snapshots_since_prune = 0
        self.needs_open_prune = True  # the service prunes once after a store was opened

    # ------------------------------------------------------------------ connection

    def _warn_once(self, what: str, exc: BaseException) -> None:
        if what not in self._warned:
            self._warned.add(what)
            log.warning("local history (%s): %s: %s", self.directory.name, what, exc)

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._ensure_ready()
        conn = self._open()
        try:
            yield conn
        finally:
            conn.close()

    def _open(self, *, init: bool = False) -> sqlite3.Connection:
        # isolation_level=None: autocommit, transactions are explicit (BEGIN IMMEDIATE)
        conn = sqlite3.connect(self.db_path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            if init:
                self._set_wal(conn)
            conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    @staticmethod
    def _set_wal(conn: sqlite3.Connection) -> None:
        # WAL: readers never block the writer and the other way round, so a second
        # editor process (--new-instance) reading the timeline while this one saves does
        # not hit "database is locked"; synchronous=NORMAL is safe in WAL (a power cut may
        # lose the last commits, never corrupt the file). The mode is stored in the file, so
        # only the first connection (init) sets it; switching needs an exclusive moment that
        # SQLite's busy handler does not always wait for, hence the retry.
        deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
        while True:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or time.monotonic() > deadline:
                    raise
                time.sleep(0.02)

    def _ensure_ready(self) -> None:
        if self._ready:
            return
        if self._unavailable:
            raise StoreUnavailable("history store unavailable")
        with self._init_lock:
            if self._ready:
                return
            self.directory.mkdir(parents=True, exist_ok=True)
            try:
                self._init_db()
            except sqlite3.DatabaseError as e:
                if not _corrupt(e):
                    raise
                self._quarantine(e)
                self._init_db()
            self._ready = True

    def _init_db(self) -> None:
        conn = self._open(init=True)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    conn.execute("ROLLBACK")
                    self._unavailable = True
                    raise StoreUnavailable(
                        f"index schema {version} is newer than this editor's {SCHEMA_VERSION}"
                    )
                while version < SCHEMA_VERSION:
                    MIGRATIONS[version](conn)
                    version += 1
                    conn.execute(f"PRAGMA user_version={version}")
                if self.root is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO info (key, value) VALUES ('root', ?)",
                        (self.root,),
                    )
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("quick_check failed")
        finally:
            conn.close()

    def _quarantine(self, exc: BaseException) -> None:
        """Move a corrupt database (and its WAL files) aside; a fresh one is made next."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        log.warning("local history (%s): corrupt index, starting fresh: %s", self.id, exc)
        try:
            for suffix in ("", "-wal", "-shm"):
                src = Path(str(self.db_path) + suffix)
                if not src.exists():
                    continue
                if suffix:
                    src.unlink()
                else:
                    os.replace(src, self.directory / f"index.db.corrupt-{stamp}")
        except OSError as e:
            self._unavailable = True
            log.warning("local history (%s): cannot move the corrupt index aside: %s", self.id, e)
            raise StoreUnavailable("corrupt index cannot be replaced") from e

    def _run[T](self, fn: Callable[[sqlite3.Connection], T], default: T, what: str) -> T:
        """``fn(connection)`` with failures swallowed; a corrupt database is replaced once."""
        for attempt in (0, 1):
            try:
                with self._connect() as conn:
                    return fn(conn)
            except StoreUnavailable as e:
                self._warn_once("unavailable", e)
                return default
            except sqlite3.DatabaseError as e:
                if _corrupt(e) and attempt == 0:
                    try:
                        with self._init_lock:
                            self._ready = False
                            self._quarantine(e)
                    except StoreUnavailable:
                        return default
                    continue
                self._report(what, e)
                return default
            except OSError as e:
                self._report(what, e)
                return default
        return default

    def _report(self, what: str, exc: BaseException) -> None:
        if _disk_full(exc):
            self._warn_once("disk full", exc)
        else:
            log.warning("local history (%s): %s failed: %s", self.id, what, exc)

    # ------------------------------------------------------------------ blobs

    def blob_path(self, digest: str) -> Path:
        return self.blob_dir / digest[:2] / digest

    def _write_blob(self, digest: str, data: bytes) -> int:
        """Store ``data`` under ``digest`` unless already there; the stored size."""
        path = self.blob_path(digest)
        try:
            size = path.stat().st_size
            if size > 0:
                return size
        except OSError:
            pass
        packed = zlib.compress(data, 6)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, packed, private=True, keep_mode=False)
        return len(packed)

    def _delete_blob(self, digest: str) -> int:
        path = self.blob_path(digest)
        try:
            size = path.stat().st_size
            path.unlink()
            return size
        except OSError:
            return 0

    # ------------------------------------------------------------------ writing

    def snapshot(
        self,
        path: str | os.PathLike[str],
        data: bytes,
        reason: str,
        limits: HistoryLimits,
        *,
        checkpoint_id: str | None = None,
        encoding_info: Mapping[str, Any] | None = None,
        spec: GitIgnoreSpec | None = None,
        now_ms: int | None = None,
    ) -> SnapshotId | None:
        """Store ``data`` as the newest version of ``path``. ``None`` = nothing stored:
        disabled / excluded / too big / binary (:func:`~history_policy.skip_reason`), the
        same bytes as the file's newest snapshot (unless a ``checkpoint_id`` asks for its
        own row), or a failure (logged)."""
        spath = str(policy.display_path(path))
        rel = policy.relative_for_match(spath, self.root)
        encoding = encoding_info.get("encoding") if encoding_info else None
        why = policy.skip_reason(
            limits,
            rel=rel,
            data=data,
            spec=spec,
            encoding=encoding if isinstance(encoding, str) else None,
        )
        if why is not None:
            log.debug("local history: skipped %s (%s)", spath, why)
            return None
        key = policy.store_key(path)
        digest = hashlib.sha256(data).hexdigest()
        t = now_ms if now_ms is not None else int(time.time() * 1000)
        try:
            meta = json.dumps(dict(encoding_info)) if encoding_info else None
        except (TypeError, ValueError) as e:
            log.warning("local history: encoding_info of %s is not JSON: %s", spath, e)
            meta = None

        def work(conn: sqlite3.Connection) -> SnapshotId | None:
            if checkpoint_id is None:
                row = conn.execute(
                    "SELECT blob FROM snapshot WHERE key=? ORDER BY time_ms DESC, id DESC LIMIT 1",
                    (key,),
                ).fetchone()
                if row is not None and row[0] == digest:
                    return None
            stored = self._write_blob(digest, data)  # 1: the blob …
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    "INSERT INTO snapshot (key, path, time_ms, reason, blob, size, stored,"
                    " lines, checkpoint_id, meta) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        key,
                        spath,
                        t,
                        reason,
                        digest,
                        len(data),
                        stored,
                        policy.count_lines(data),
                        checkpoint_id,
                        meta,
                    ),
                )  # 2: … then the row
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            # a prune in another process may have removed a *shared* blob between 1 and 2
            if not self.blob_path(digest).exists():
                self._write_blob(digest, data)
            return SnapshotId(f"{self.id}:{cur.lastrowid}")

        result = self._run(work, None, "snapshot")
        if result is not None:
            self._snapshots_since_prune += 1
        return result

    def prune_due(self, every: int) -> bool:
        """Whether a prune should run now: once after the store was opened, then after every
        ``every`` snapshots."""
        return self.needs_open_prune or self._snapshots_since_prune >= every

    def prune(
        self,
        limits: HistoryLimits,
        *,
        now_ms: int | None = None,
        orphan_grace_s: float = ORPHAN_GRACE_S,
    ) -> PruneResult:
        """Apply ``max_days`` / ``max_total_mb`` (:func:`~history_policy.prune_plan`; the
        newest version of every file stays), then delete the blobs nothing references."""
        self.needs_open_prune = False
        self._snapshots_since_prune = 0
        t = now_ms if now_ms is not None else int(time.time() * 1000)

        def work(conn: sqlite3.Connection) -> PruneResult:
            # phase 1: the index rows (a crash after this leaves orphan blobs only)
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = [
                    Row(*r)
                    for r in conn.execute("SELECT id, key, time_ms, blob, stored FROM snapshot")
                ]
                doomed = policy.prune_plan(
                    rows,
                    now_ms=t,
                    max_days=limits.max_days,
                    max_total_bytes=limits.max_total_bytes,
                )
                doomed_ids = set(doomed)
                candidates = {r.blob for r in rows if r.id in doomed_ids}
                for i in range(0, len(doomed), 500):
                    chunk = doomed[i : i + 500]
                    conn.execute(
                        f"DELETE FROM snapshot WHERE id IN ({','.join('?' * len(chunk))})", chunk
                    )
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            # phase 2: the blobs, under the write lock so a concurrent snapshot either has
            # its row in (the blob is kept) or re-checks the blob after inserting it
            conn.execute("BEGIN IMMEDIATE")
            try:
                referenced = {r[0] for r in conn.execute("SELECT DISTINCT blob FROM snapshot")}
                blobs = freed = 0
                for digest in candidates - referenced:
                    n = self._delete_blob(digest)
                    blobs += 1
                    freed += n
                b, f = self._remove_orphans(referenced, t / 1000 - orphan_grace_s)
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            return PruneResult(len(doomed), blobs + b, freed + f)

        return self._run(work, PruneResult(), "prune")

    def _remove_orphans(self, referenced: set[str], older_than: float) -> tuple[int, int]:
        """Delete blobs no row references and stale temp files (older than ``older_than``,
        epoch seconds): leftovers of a crash between the blob and the row."""
        count = freed = 0
        try:
            dirs = [d for d in self.blob_dir.iterdir() if d.is_dir()]
        except OSError:
            return 0, 0
        for d in dirs:
            try:
                files = list(d.iterdir())
            except OSError:
                continue
            for f in files:
                is_blob = _HEX.match(f.name) is not None
                if (is_blob and f.name in referenced) or not (is_blob or TMP_SUFFIX in f.name):
                    continue
                try:
                    st = f.stat()
                    if st.st_mtime > older_than:
                        continue
                    f.unlink()
                except OSError:
                    continue
                count += 1
                freed += st.st_size
            with contextlib.suppress(OSError):
                d.rmdir()  # only when empty
        return count, freed

    # ------------------------------------------------------------------ reading

    def _entry(self, r: tuple[Any, ...]) -> Entry:
        meta: Mapping[str, Any] | None = None
        if r[9]:
            try:
                loaded = json.loads(r[9])
                meta = loaded if isinstance(loaded, dict) else None
            except ValueError:
                meta = None
        return Entry(
            id=SnapshotId(f"{self.id}:{r[0]}"),
            path=r[1],
            time_ms=r[2],
            reason=r[3],
            size=r[5],
            blob=r[4],
            lines=r[7],
            checkpoint_id=r[8],
            encoding_info=meta,
            stored=r[6],
        )

    _COLS = "id, path, time_ms, reason, blob, size, stored, lines, checkpoint_id, meta"

    def timeline(self, path: str | os.PathLike[str], limit: int | None = None) -> list[Entry]:
        """The versions of ``path``, newest first."""
        key = policy.store_key(path)

        def work(conn: sqlite3.Connection) -> list[Entry]:
            q = f"SELECT {self._COLS} FROM snapshot WHERE key=? ORDER BY time_ms DESC, id DESC"
            args: list[Any] = [key]
            if limit is not None:
                q += " LIMIT ?"
                args.append(limit)
            return [self._entry(r) for r in conn.execute(q, args)]

        return self._run(work, [], "timeline")

    def latest(
        self, path: str | os.PathLike[str], *, before: int | str | None = None
    ) -> Entry | None:
        """The newest version of ``path``; with ``before`` the newest one older than that
        time (``int``, ms since the epoch, strictly less) or than that snapshot id (a
        :data:`SnapshotId` of this store)."""
        key = policy.store_key(path)

        def work(conn: sqlite3.Connection) -> Entry | None:
            q = f"SELECT {self._COLS} FROM snapshot WHERE key=?"
            args: list[Any] = [key]
            if isinstance(before, int):
                q += " AND time_ms < ?"
                args.append(before)
            elif isinstance(before, str):
                rid = self.row_id(before)
                if rid is None:
                    return None
                q += " AND id < ?"
                args.append(rid)
            r = conn.execute(q + " ORDER BY time_ms DESC, id DESC LIMIT 1", args).fetchone()
            return self._entry(r) if r else None

        return self._run(work, None, "latest")

    def entry(self, rowid: int) -> Entry | None:
        def work(conn: sqlite3.Connection) -> Entry | None:
            r = conn.execute(f"SELECT {self._COLS} FROM snapshot WHERE id=?", (rowid,)).fetchone()
            return self._entry(r) if r else None

        return self._run(work, None, "entry")

    def entries_for_checkpoint(self, checkpoint_id: str) -> list[Entry]:
        def work(conn: sqlite3.Connection) -> list[Entry]:
            q = f"SELECT {self._COLS} FROM snapshot WHERE checkpoint_id=? ORDER BY time_ms, id"
            return [self._entry(r) for r in conn.execute(q, (checkpoint_id,))]

        return self._run(work, [], "entries_for_checkpoint")

    def row_id(self, snapshot_id: str) -> int | None:
        pid, _, n = snapshot_id.partition(":")
        if pid != self.id or not n.isdigit():
            return None
        return int(n)

    def read(self, rowid: int) -> bytes | None:
        """The bytes of a snapshot; ``None`` when unknown or its blob is missing / damaged."""
        e = self.entry(rowid)
        if e is None:
            return None
        try:
            data = zlib.decompress(self.blob_path(e.blob).read_bytes())
        except (OSError, zlib.error) as ex:
            log.warning("local history (%s): blob %s unreadable: %s", self.id, e.blob[:12], ex)
            return None
        if hashlib.sha256(data).hexdigest() != e.blob:
            log.warning("local history (%s): blob %s is damaged", self.id, e.blob[:12])
            return None
        return data

    def files(self) -> list[Entry]:
        """The newest snapshot of every file."""

        def work(conn: sqlite3.Connection) -> list[Entry]:
            q = (
                f"SELECT {self._COLS} FROM (SELECT *, ROW_NUMBER() OVER"
                " (PARTITION BY key ORDER BY time_ms DESC, id DESC) AS n FROM snapshot)"
                " WHERE n = 1 ORDER BY time_ms DESC, id DESC"
            )
            return [self._entry(r) for r in conn.execute(q)]

        return self._run(work, [], "files")

    def deleted_files(
        self,
        exists: Callable[[str], bool] = os.path.exists,
        *,
        limit: int = DELETED_CHECK_LIMIT,
        budget_s: float = DELETED_CHECK_BUDGET_S,
    ) -> list[DeletedFile]:
        """Files with history that no longer exist (``exists`` is called once per file,
        at most ``limit`` files, newest first, and no more once ``budget_s`` seconds are
        used — a hung network share must not hold the caller). Blocking."""
        out: list[DeletedFile] = []
        deadline = time.monotonic() + budget_s
        for e in self.files()[:limit]:
            if time.monotonic() > deadline:
                log.warning("local history: deleted-files check stopped after %.0f s", budget_s)
                break
            try:
                gone = not exists(e.path)
            except OSError:
                continue
            if gone:
                out.append(DeletedFile(e.path, e))
        return out

    def stats(self) -> StoreStats:
        def work(conn: sqlite3.Connection) -> StoreStats:
            n, files, logical = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT key), COALESCE(SUM(size), 0) FROM snapshot"
            ).fetchone()
            blobs, stored = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(stored), 0) FROM"
                " (SELECT blob, MAX(stored) AS stored FROM snapshot GROUP BY blob)"
            ).fetchone()
            return StoreStats(n, files, blobs, stored, logical)

        return self._run(work, StoreStats(stores=0), "stats")
