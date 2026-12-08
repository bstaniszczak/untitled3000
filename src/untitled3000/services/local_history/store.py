"""One project's history store: content-addressed blobs + a SQLite index (blocking, wx-free).

Layout of a store folder (``<data>/history/<project-id>/`` or, for a project that keeps its
history itself, ``<project>/.untitled/local/history/``)::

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
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NewType, NoReturn

from pathspec import GitIgnoreSpec

from untitled3000.core import history_policy as policy
from untitled3000.core.history_policy import HistoryLimits, Row
from untitled3000.core.safe_write import TMP_SUFFIX, atomic_write
from untitled3000.platform import is_redirected as _is_redirected

log = logging.getLogger(__name__)

#: bounds for reading a store that may be foreign (docs/dev/local-history.md, "Foreign stores")
MAX_READ_BYTES = 256 * 1024 * 1024  # one version, uncompressed (a zlib bomb is cut here)
MAX_INDEX_BYTES = 512 * 1024 * 1024  # an untrusted index.db bigger than this is not opened
MAX_ROWS = 100_000  # most rows one listing returns
PRUNE_MAX_ROWS = 200_000  # most index rows one prune reads (the newest ones)
#: an untrusted store: one SQL statement (running and fetching its rows) may take this long;
#: then it is interrupted and the store is not used again in this process
STATEMENT_BUDGET_S = 5.0
_PROGRESS_STEPS = 1000  # SQLite VM instructions between two deadline checks
_MAX_SCHEMA_OBJECTS = 64  # rows of a foreign sqlite_schema read for the comparison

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

#: rows whose time a listing can believe (history_policy.valid_time): a junk row with a text
#: or out-of-range time_ms sorts first and would hide the real newest version of its file
_TIME_OK = f"typeof(time_ms) = 'integer' AND time_ms BETWEEN 0 AND {policy.MAX_TIME_MS}"
_SCHEMA_QUERY = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
_expected: dict[int, list[tuple[Any, ...]]] = {}


def expected_schema(version: int) -> list[tuple[Any, ...]]:
    """The ``sqlite_schema`` rows (type, name, table, SQL text) of a database this editor
    made at ``user_version == version``: the migrations up to it, run on an in-memory
    database (cached)."""
    rows = _expected.get(version)
    if rows is None:
        conn = sqlite3.connect(":memory:")
        try:
            for step in MIGRATIONS[:version]:
                step(conn)
            rows = conn.execute(_SCHEMA_QUERY).fetchall()
        finally:
            conn.close()
        _expected[version] = rows
    return rows


class _BoundedConnection(sqlite3.Connection):
    """A connection whose every ``execute`` gets a deadline (``budget_s`` seconds from the
    call, for running the statement and fetching its rows), enforced by SQLite's progress
    handler: a statement past it fails with ``SQLITE_INTERRUPT``. ``budget_s`` None: no
    deadline (the user's own stores in the data folder)."""

    budget_s: float | None = None
    _deadline: float = 0.0

    def arm(self, budget_s: float) -> None:
        self.budget_s = budget_s
        self._deadline = time.monotonic() + budget_s
        self.set_progress_handler(self._tick, _PROGRESS_STEPS)

    def _tick(self) -> int:
        return 1 if time.monotonic() > self._deadline else 0

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:  # pyright: ignore[reportIncompatibleMethodOverride]
        if self.budget_s is not None:
            self._deadline = time.monotonic() + self.budget_s
        return super().execute(sql, parameters)


def _interrupted(exc: BaseException) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) == sqlite3.SQLITE_INTERRUPT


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


def check_deleted(
    entries: Iterable[Entry],
    exists: Callable[[str], bool] = os.path.exists,
    *,
    limit: int = DELETED_CHECK_LIMIT,
    budget_s: float = DELETED_CHECK_BUDGET_S,
) -> list[DeletedFile]:
    """The files among ``entries`` (the newest snapshot of each, newest first) that no longer
    exist: ``exists`` is called once per file, for at most ``limit`` files and until
    ``budget_s`` seconds are used. Blocking."""
    out: list[DeletedFile] = []
    deadline = time.monotonic() + budget_s
    for e in list(entries)[:limit]:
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

    def __init__(
        self,
        directory: Path,
        root: str | None = None,
        *,
        store_id: str | None = None,
        untrusted: bool = False,
        is_redirected: Callable[[str | os.PathLike[str]], bool] = _is_redirected,
        read_limit: Callable[[], int] | None = None,
        on_corrupt: Callable[[BaseException], None] | None = None,
        on_read_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        """``store_id``: the id snapshot ids carry (default: :func:`~history_policy.project_id`
        of ``root``). ``untrusted``: the folder lives in a project and may come from someone
        else: a huge index is not opened, an index whose schema is not exactly this
        editor's is refused (nothing in it is changed), every statement has a deadline
        (:data:`STATEMENT_BUDGET_S`), rows with a path outside ``root`` or bigger than
        ``read_limit()`` bytes are dropped (default: :func:`~history_policy.
        foreign_read_limit` of the default limits), a stored ``encoding_info`` is reduced
        to what the UI uses, no link / junction is followed under ``blobs/``. A corrupt
        untrusted index is **not** moved aside: the store is unavailable, :attr:`corrupt`
        is set and ``on_corrupt(error)`` is called once (on the calling thread, it must not
        block); :meth:`replace_corrupt` does the move when the user agrees.
        ``on_read_error(error)``: a read (not a snapshot) failed with an SQLite operational
        error such as ``database is locked`` (not for a corrupt index); the service stops
        reading this store."""
        self.directory = directory
        self.root = root
        self.db_path = directory / "index.db"
        self.blob_dir = directory / "blobs"
        self.id = store_id if store_id is not None else policy.project_id(root)
        self.untrusted = untrusted
        self._is_redirected = is_redirected
        self._read_limit = read_limit
        #: the last failure of a ``snapshot`` call (None: it did not fail); the service
        #: falls back to the data folder when a project store fails
        self.write_error: BaseException | None = None
        #: an untrusted index was found corrupt and left as it is (see ``replace_corrupt``)
        self.corrupt = False
        self._on_corrupt = on_corrupt
        self._on_read_error = on_read_error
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

    def _open(self) -> sqlite3.Connection:
        # isolation_level=None: autocommit, transactions are explicit (BEGIN IMMEDIATE)
        conn = sqlite3.connect(
            self.db_path,
            timeout=BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
            factory=_BoundedConnection,
        )
        try:
            if self.untrusted:  # before anything reads the foreign schema
                # + the busy timeout: waiting for another process's lock is no hang
                conn.arm(STATEMENT_BUDGET_S + BUSY_TIMEOUT_MS / 1000)
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            # the file may be foreign: a view / trigger in its schema must not run SQL
            # functions that touch the outside
            conn.execute("PRAGMA trusted_schema=OFF")
            with contextlib.suppress(AttributeError, sqlite3.Error):
                conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def _check_schema(self, conn: sqlite3.Connection) -> None:
        """An untrusted index must hold exactly what this editor creates — the tables,
        indexes and their SQL text of its ``user_version`` (:func:`expected_schema`): a
        view, trigger, virtual table, extra column, expression index or any other object
        could make a plain query endless or huge (a ``snapshot`` view over a recursive
        CTE). Read-only; raises :class:`StoreUnavailable` (the file is left as it is)."""
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if not isinstance(version, int) or not 0 <= version <= SCHEMA_VERSION:
            self._unavailable = True
            raise StoreUnavailable(f"index schema {version} is not one this editor knows")
        rows = conn.execute(_SCHEMA_QUERY + " LIMIT ?", (_MAX_SCHEMA_OBJECTS,)).fetchall()
        if rows != expected_schema(version):
            self._unavailable = True
            raise StoreUnavailable("index.db has an unexpected schema: not used")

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
            if self.untrusted:
                try:
                    too_big = self.db_path.stat().st_size > MAX_INDEX_BYTES
                except OSError:
                    too_big = False
                if too_big:
                    self._unavailable = True
                    raise StoreUnavailable("index.db is unreasonably big")
            if self.untrusted and not self._has_sqlite_header():
                # a file that is no database: SQLite would delete its -wal / -shm on open
                self._mark_corrupt(sqlite3.DatabaseError("file is not a database"))
            try:
                self._init_db()
            except sqlite3.DatabaseError as e:
                if not _corrupt(e):
                    raise
                if self.untrusted:
                    self._mark_corrupt(e)
                self._quarantine(e)
                self._init_db()
            self._ready = True

    def _init_db(self) -> None:
        conn = self._open()
        try:
            if self.untrusted:  # before anything is written to the file (WAL, migration)
                self._check_schema(conn)
            self._set_wal(conn)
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

    def _has_sqlite_header(self) -> bool:
        """The index is missing, empty or starts like a SQLite file (read without SQLite)."""
        try:
            with open(self.db_path, "rb") as f:
                head = f.read(16)
        except FileNotFoundError:
            return True
        except OSError:
            return True  # unreadable for other reasons: SQLite reports it as before
        return not head or head == b"SQLite format 3\x00"

    def _mark_corrupt(self, exc: sqlite3.Error) -> NoReturn:
        """An untrusted index is damaged: leave it alone, tell the owner once."""
        first = not self.corrupt
        self.corrupt = True
        self._unavailable = True
        self._ready = False
        log.warning("local history (%s): corrupt index left untouched: %s", self.id, exc)
        if first and self._on_corrupt is not None:
            try:
                self._on_corrupt(exc)
            except Exception:
                log.exception("local history: corrupt-index hook failed")
        raise StoreUnavailable("index.db is damaged: not used until the user decides")

    def replace_corrupt(self) -> bool:
        """Move the damaged index aside (as for a trusted store) so a new one starts at the
        next use. False: it could not be moved (the store stays unavailable)."""
        with self._init_lock:
            if not self.corrupt:
                return True
            try:
                self._quarantine(sqlite3.DatabaseError("replaced at the user's request"))
            except StoreUnavailable:
                return False
            self.corrupt = False
            self._unavailable = False
            self._ready = False
            self._warned.discard("unavailable")
            return True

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
                self._failed(what, e)
                return default
            except sqlite3.DatabaseError as e:
                if self.untrusted and _interrupted(e):  # past STATEMENT_BUDGET_S
                    self._unavailable = True
                    self._ready = False
                    self._warn_once("unavailable", StoreUnavailable(f"{what} took too long"))
                    self._failed(what, e)
                    return default
                if _corrupt(e) and self.untrusted:
                    with self._init_lock:
                        try:
                            self._mark_corrupt(e)
                        except StoreUnavailable as u:
                            self._warn_once("unavailable", u)
                    self._failed(what, e)
                    return default
                if _corrupt(e) and attempt == 0:
                    try:
                        with self._init_lock:
                            self._ready = False
                            self._quarantine(e)
                    except StoreUnavailable as u:
                        self._failed(what, u)
                        return default
                    continue
                self._report(what, e)
                self._failed(what, e)
                return default
            except OSError as e:
                self._report(what, e)
                self._failed(what, e)
                return default
        return default

    def _failed(self, what: str, exc: BaseException) -> None:
        if what == "snapshot":
            self.write_error = exc
        elif (
            self._on_read_error is not None
            and isinstance(exc, sqlite3.OperationalError)
            and not self.corrupt
        ):
            try:
                self._on_read_error(exc)
            except Exception:
                log.exception("local history: read-error hook failed")

    def _report(self, what: str, exc: BaseException) -> None:
        if _disk_full(exc):
            self._warn_once("disk full", exc)
        else:
            log.warning("local history (%s): %s failed: %s", self.id, what, exc)

    # ------------------------------------------------------------------ blobs

    def blob_path(self, digest: str) -> Path:
        return self.blob_dir / digest[:2] / digest

    def _redirected(self, *paths: Path) -> bool:
        """An untrusted store: one of ``paths`` is a link / junction (``lstat`` only: the
        link is not followed, so a link to ``\\\\host\\share`` connects nowhere)."""
        return self.untrusted and any(self._is_redirected(p) for p in paths)

    def _blob_redirected(self, path: Path) -> bool:
        """``blobs/``, ``blobs/<aa>`` or the blob file itself is a link (untrusted store)."""
        return self._redirected(self.blob_dir, path.parent, path)

    def _write_blob(self, digest: str, data: bytes) -> int:
        """Store ``data`` under ``digest`` unless already there; the stored size."""
        path = self.blob_path(digest)
        if self._blob_redirected(path):
            raise OSError(f"{path} or a folder above it is a link or junction: not written")
        try:
            size = path.stat().st_size
            if size > 0:
                return size
        except OSError:
            pass
        packed = zlib.compress(data, 6)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self._redirected(path.parent):
            raise OSError(f"{path.parent} is a link or junction: nothing is written there")
        atomic_write(path, packed, private=True, keep_mode=False)
        return len(packed)

    def _delete_blob(self, digest: str) -> int:
        if not policy.is_blob_name(digest):
            return 0
        path = self.blob_path(digest)
        if self._blob_redirected(path):
            return 0
        try:
            size = path.stat().st_size
            path.unlink()
            return size
        except OSError:
            return 0

    # ------------------------------------------------------------------ writing

    def skip_reason(
        self,
        path: str | os.PathLike[str],
        data: bytes,
        limits: HistoryLimits,
        spec: GitIgnoreSpec | None = None,
        encoding_info: Mapping[str, Any] | None = None,
    ) -> str | None:
        """Why :meth:`snapshot` would store nothing (disabled / excluded / too big / binary),
        or None. No I/O: the service asks before it creates a project's history folder."""
        rel = policy.relative_for_match(str(policy.display_path(path)), self.root)
        encoding = encoding_info.get("encoding") if encoding_info else None
        return policy.skip_reason(
            limits,
            rel=rel,
            data=data,
            spec=spec,
            encoding=encoding if isinstance(encoding, str) else None,
        )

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
        self.write_error = None
        spath = str(policy.display_path(path))
        why = self.skip_reason(path, data, limits, spec, encoding_info)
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
                rows: list[Row] = []
                bad: list[int] = []  # rows a foreign / damaged index filled with junk
                seen = 0
                # the newest PRUNE_MAX_ROWS rows: a file with a row among them has its
                # newest row among them too, so prune_plan protects the right one
                for r in conn.execute(
                    "SELECT id, key, time_ms, blob, stored FROM snapshot"
                    " ORDER BY time_ms DESC, id DESC LIMIT ?",
                    (PRUNE_MAX_ROWS,),
                ):
                    seen += 1
                    if policy.valid_row(*r):
                        rows.append(Row(*r))
                    elif isinstance(r[0], int):
                        bad.append(r[0])
                doomed = policy.prune_plan(
                    rows,
                    now_ms=t,
                    max_days=limits.max_days,
                    max_total_bytes=limits.max_total_bytes,
                )
                doomed_ids = set(doomed)
                candidates = {r.blob for r in rows if r.id in doomed_ids}
                doomed = [*doomed, *bad]
                for i in range(0, len(doomed), 500):
                    chunk = doomed[i : i + 500]
                    conn.execute(
                        f"DELETE FROM snapshot WHERE id IN ({','.join('?' * len(chunk))})", chunk
                    )
                tail = 0
                if seen >= PRUNE_MAX_ROWS and rows and limits.max_days > 0:
                    tail = self._prune_tail(conn, rows[-1].time_ms, t, limits.max_days)
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            # phase 2: the blobs, under the write lock so a concurrent snapshot either has
            # its row in (the blob is kept) or re-checks the blob after inserting it
            conn.execute("BEGIN IMMEDIATE")
            try:
                blobs = freed = 0
                for digest in candidates:
                    used = conn.execute(
                        "SELECT 1 FROM snapshot WHERE blob=? LIMIT 1", (digest,)
                    ).fetchone()
                    if used is None:
                        freed += self._delete_blob(digest)
                        blobs += 1
                referenced = {
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT blob FROM snapshot LIMIT ?", (PRUNE_MAX_ROWS + 1,)
                    )
                    if isinstance(r[0], str)
                }
                b = f = 0
                if len(referenced) <= PRUNE_MAX_ROWS:  # else: too many to know which are orphans
                    b, f = self._remove_orphans(referenced, t / 1000 - orphan_grace_s)
                conn.execute("COMMIT")
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                raise
            return PruneResult(len(doomed) + tail, blobs + b, freed + f)

        return self._run(work, PruneResult(), "prune")

    @staticmethod
    def _prune_tail(conn: sqlite3.Connection, oldest_seen: int, now_ms: int, max_days: int) -> int:
        """A store with more than :data:`PRUNE_MAX_ROWS` rows: of the rows older than every
        row the prune read, delete (in SQL, at most ``PRUNE_MAX_ROWS``) those past
        ``max_days`` that are not the newest of their file — the age rule of
        :func:`~history_policy.prune_plan` without reading them. Their blobs become orphans
        (removed by a later sweep). The size budget only looks at the rows read."""
        cutoff = now_ms - max_days * 86_400_000
        cur = conn.execute(
            "DELETE FROM snapshot WHERE id IN (SELECT s.id FROM snapshot s"
            " WHERE s.time_ms < ? AND s.time_ms < ? AND EXISTS (SELECT 1 FROM snapshot n"
            " WHERE n.key = s.key AND (n.time_ms > s.time_ms"
            " OR (n.time_ms = s.time_ms AND n.id > s.id))) LIMIT ?)",
            (oldest_seen, cutoff, PRUNE_MAX_ROWS),
        )
        return max(cur.rowcount, 0)

    def _remove_orphans(self, referenced: set[str], older_than: float) -> tuple[int, int]:
        """Delete blobs no row references and stale temp files (older than ``older_than``,
        epoch seconds): leftovers of a crash between the blob and the row. In an untrusted
        store nothing is swept when ``blobs/`` itself is a link / junction (it could be
        another store's), and a ``<aa>`` folder that is one is skipped."""
        count = freed = 0
        if self._redirected(self.blob_dir):
            return 0, 0
        try:
            dirs = [d for d in self.blob_dir.iterdir() if d.is_dir() and not self._redirected(d)]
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
                if self._redirected(f):  # stat() would follow it (e.g. to \\host\share)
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

    def max_read(self) -> int:
        """The most bytes one version may have to be listed and read: 256 MiB for the
        user's own stores, :func:`~history_policy.foreign_read_limit` for an untrusted one."""
        if not self.untrusted:
            return MAX_READ_BYTES
        try:
            limit = (
                self._read_limit() if self._read_limit is not None else policy.foreign_read_limit(0)
            )
        except Exception:
            log.exception("local history: reading the size limit failed")
            limit = policy.FOREIGN_READ_FLOOR
        return min(int(limit), MAX_READ_BYTES)

    def _entries(self, rows: Iterable[tuple[Any, ...]]) -> list[Entry]:
        """Entries of ``rows``; a row with a wrong-typed field, a bad blob name or (untrusted
        store) a path outside the project or a size over :meth:`max_read` is left out."""
        limit = self.max_read()
        out: list[Entry] = []
        for r in rows:
            e = self._entry(r, limit)
            if e is not None:
                out.append(e)
        return out

    def _entry(self, r: tuple[Any, ...], limit: int | None = None) -> Entry | None:
        # SQLite does not enforce column types and the file may be foreign: check everything
        # that later names a file, a path or a codec (docs/dev/local-history.md)
        if not (
            policy.valid_row(r[0], r[1], r[2], r[4], r[6])
            and isinstance(r[1], str)
            and isinstance(r[3], str)
            and isinstance(r[5], int)
            and not isinstance(r[5], bool)
            and r[5] >= 0
            and (r[7] is None or (isinstance(r[7], int) and not isinstance(r[7], bool)))
            and (r[8] is None or isinstance(r[8], str))
            and len(r[1]) <= policy.MAX_PATH_CHARS
        ):
            return None
        if r[5] > (limit if limit is not None else self.max_read()):
            return None
        if self.untrusted and not policy.safe_entry_path(r[1], self.root):
            return None
        meta: Mapping[str, Any] | None = None
        if isinstance(r[9], str) and r[9] and len(r[9]) <= policy.MAX_META_CHARS * 4:
            try:
                loaded = json.loads(r[9])
                meta = loaded if isinstance(loaded, dict) else None
            except ValueError, RecursionError:
                meta = None
        if self.untrusted:
            meta = policy.sanitize_encoding_info(meta)
        return Entry(
            id=SnapshotId(f"{self.id}:{r[0]}"),
            path=r[1],
            time_ms=r[2],
            reason=r[3][: policy.MAX_REASON_CHARS],
            size=r[5],
            blob=r[4],
            lines=r[7],
            checkpoint_id=r[8][: policy.MAX_TEXT_CHARS] if r[8] is not None else None,
            encoding_info=meta,
            stored=r[6],
        )

    _COLS = "id, path, time_ms, reason, blob, size, stored, lines, checkpoint_id, meta"

    def timeline(self, path: str | os.PathLike[str], limit: int | None = None) -> list[Entry]:
        """The versions of ``path``, newest first."""
        key = policy.store_key(path)

        def work(conn: sqlite3.Connection) -> list[Entry]:
            q = (
                f"SELECT {self._COLS} FROM snapshot WHERE key=? AND {_TIME_OK}"
                " ORDER BY time_ms DESC, id DESC"
            )
            args: list[Any] = [key, MAX_ROWS if limit is None else min(limit, MAX_ROWS)]
            return self._entries(conn.execute(q + " LIMIT ?", args))

        return self._run(work, [], "timeline")

    def latest(
        self, path: str | os.PathLike[str], *, before: int | str | None = None
    ) -> Entry | None:
        """The newest version of ``path``; with ``before`` the newest one older than that
        time (``int``, ms since the epoch, strictly less) or than that snapshot id (a
        :data:`SnapshotId` of this store)."""
        key = policy.store_key(path)

        def work(conn: sqlite3.Connection) -> Entry | None:
            q = f"SELECT {self._COLS} FROM snapshot WHERE key=? AND {_TIME_OK}"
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
            # not LIMIT 1: a junk row (see _entry) must not hide the real newest one
            rows = conn.execute(q + " ORDER BY time_ms DESC, id DESC LIMIT 20", args)
            found = self._entries(rows)
            return found[0] if found else None

        return self._run(work, None, "latest")

    def entry(self, rowid: int) -> Entry | None:
        def work(conn: sqlite3.Connection) -> Entry | None:
            r = conn.execute(f"SELECT {self._COLS} FROM snapshot WHERE id=?", (rowid,)).fetchone()
            return self._entry(r) if r else None

        return self._run(work, None, "entry")

    def entries_for_checkpoint(self, checkpoint_id: str) -> list[Entry]:
        def work(conn: sqlite3.Connection) -> list[Entry]:
            q = (
                f"SELECT {self._COLS} FROM snapshot WHERE checkpoint_id=?"
                " ORDER BY time_ms, id LIMIT ?"
            )
            return self._entries(conn.execute(q, (checkpoint_id, MAX_ROWS)))

        return self._run(work, [], "entries_for_checkpoint")

    def row_id(self, snapshot_id: str) -> int | None:
        pid, _, n = snapshot_id.partition(":")
        if pid != self.id or not n.isdigit():
            return None
        return int(n)

    def read(self, rowid: int) -> bytes | None:
        """The bytes of a snapshot; ``None`` when unknown or its blob is missing / damaged
        (or, in an untrusted store, reached through a link / junction)."""
        e = self.entry(rowid)
        if e is None:
            return None
        path = self.blob_path(e.blob)
        if self._blob_redirected(path):
            log.warning("local history (%s): blob %s is a link: not read", self.id, e.blob[:12])
            return None
        try:
            data = self._unpack(path, e.size)
        except (OSError, zlib.error, ValueError) as ex:
            log.warning("local history (%s): blob %s unreadable: %s", self.id, e.blob[:12], ex)
            return None
        if hashlib.sha256(data).hexdigest() != e.blob:
            log.warning("local history (%s): blob %s is damaged", self.id, e.blob[:12])
            return None
        return data

    @staticmethod
    def _unpack(path: Path, size: int) -> bytes:
        """The decompressed blob, never more than ``min(size, MAX_READ_BYTES)`` bytes (the
        size the index claims; a blob that inflates beyond it — a zlib bomb — is refused).
        The compressed file is read only up to what zlib can need for that many bytes."""
        limit = min(size, MAX_READ_BYTES)
        packed_limit = limit + limit // 100 + 1024  # zlib's worst-case growth is far less
        with open(path, "rb") as f:
            packed = f.read(packed_limit + 1)
        if len(packed) > packed_limit:
            raise ValueError("blob file is too big")
        inflater = zlib.decompressobj()
        data = inflater.decompress(packed, limit + 1)
        if len(data) > limit or inflater.unconsumed_tail:
            raise ValueError("blob inflates beyond its recorded size")
        return data

    def files(self) -> list[Entry]:
        """The newest snapshot of every file."""

        def work(conn: sqlite3.Connection) -> list[Entry]:
            q = (
                f"SELECT {self._COLS} FROM (SELECT *, ROW_NUMBER() OVER"
                " (PARTITION BY key ORDER BY time_ms DESC, id DESC) AS n FROM snapshot"
                f" WHERE {_TIME_OK})"
                " WHERE n = 1 ORDER BY time_ms DESC, id DESC LIMIT ?"
            )
            return self._entries(conn.execute(q, (MAX_ROWS,)))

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
        return check_deleted(self.files(), exists, limit=limit, budget_s=budget_s)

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
