"""Plugins' persistent key / value storage (Plugin API 1.3.0: ``ctx.storage``,
``ctx.project_storage``).

* :class:`PluginStore` implements :class:`untitled3000.api.Storage` for one file. It is read
  **once**, on first use (a small local file), then kept in memory: ``get`` / ``keys`` never
  touch the disk. ``set`` / ``delete`` check the value and the size limit
  (``core.plugin_host``), change the memory at once and schedule a write; the write runs in
  a worker (``submit``) and writes the newest content atomically — several changes in a
  row become one write, and at most one write per store is in flight, so they never
  overtake each other.
* :class:`PluginStorages` keeps one store per file, so every activation of a plugin (a
  reload) shares it: ``<data>/plugin-storage/<plugin>.json`` (global) and, per project,
  ``<project>/.untitled/local/plugin-storage/<plugin>.json`` when the project holds its own
  local state and is **trusted** (``core/project_state.LocalState.storage_file``), else
  ``<data>/sessions/<project key>/plugin-storage/<plugin>.json`` as before (the key is
  ``core.session.session_key``) — an untrusted folder's copy could have been committed by
  anyone, so plugins get the user data copy there.
* **Moving and falling back**: a project store reads its project file, or — while that does
  not exist — the user data file (written by an older version, or while the folder was not
  trusted); the first write into the project removes the user data file. A write into the
  project that fails (read-only folder) switches the store to the user data file for the
  rest of the run (``LocalState.failed``: said once in the log).
  :meth:`PluginStorages.remove_plugin` deletes a plugin's files (uninstall);
  :meth:`PluginStorages.flush` waits for pending writes (the editor exits).

Thread-safe (a lock per store); wx-free.
"""

from __future__ import annotations

import concurrent.futures
import copy
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from untitled3000 import api
from untitled3000.core import plugin_host as rules
from untitled3000.core.jsonstore import atomic_write_bytes, quarantine
from untitled3000.core.paths import normalize_path, path_key
from untitled3000.core.project_state import PLUGIN_STORAGE_DIR, LocalState, local_dir
from untitled3000.core.session import session_key

log = logging.getLogger(__name__)

STORAGE_DIR = PLUGIN_STORAGE_DIR  # the same name in the data folder and in a project
#: a store file larger than this is not read (the items are at most MAX_STORAGE_BYTES, as
#: compact JSON; the envelope and older, pretty-printed files fit easily)
MAX_FILE_BYTES = 2 * rules.MAX_STORAGE_BYTES

type Submit = Callable[[Callable[[], None]], concurrent.futures.Future[None]]


def _run_now(fn: Callable[[], None]) -> concurrent.futures.Future[None]:
    fut: concurrent.futures.Future[None] = concurrent.futures.Future()
    try:
        fn()
        fut.set_result(None)
    except BaseException as e:
        fut.set_exception(e)
    return fut


class PluginStore(api.Storage):
    """One plugin's storage in one file.

    ``fallback``: the user data file of a store whose ``file`` is in a project — read while
    ``file`` does not exist, removed after the first write into the project, and written
    instead once a write into the project failed (``on_failed`` is told). ``prepare`` runs
    before every write into the project (creates the self-ignoring folder)."""

    def __init__(
        self,
        file: Path,
        *,
        submit: Submit = _run_now,
        label: str = "",
        fallback: Path | None = None,
        prepare: Callable[[], None] | None = None,
        on_failed: Callable[[OSError], None] | None = None,
    ) -> None:
        self.file = file
        self.label = label or file.stem
        self._submit = submit
        self.fallback = fallback
        self._prepare = prepare
        self._on_failed = on_failed
        self._migrate = False  # the content came from ``fallback``: remove it once moved
        self._lock = threading.Lock()
        self._items: dict[str, Any] | None = None  # None: not read yet
        self._version = 0  # changes made
        self._written = 0  # the version on disk (or being written)
        self._writing = False  # a writer job is scheduled or running (one at a time)
        self._flushing: concurrent.futures.Future[None] | None = None
        self.removed = False
        self.error = ""  # why the last write failed ("" = the file holds what was written)

    def __repr__(self) -> str:
        return f"<Storage {self.label}>"

    # -- api.Storage ----------------------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        rules.check_storage_key(key)
        self._load()
        with self._lock:
            items = self._items or {}
            return copy.deepcopy(items[key]) if key in items else default

    def set(self, key: str, value: Any) -> None:
        rules.check_storage_key(key)
        rules.check_storage_value(value)
        value = copy.deepcopy(value)
        self._load()
        with self._lock:
            new = {**(self._items or {}), key: value}
            rules.encode_store(new)  # ValueError: too large — nothing changes
            write = self._change(new)
        if write:
            self._schedule()

    def delete(self, key: str) -> bool:
        rules.check_storage_key(key)
        self._load()
        with self._lock:
            items = self._items or {}
            if key not in items:
                return False
            write = self._change({k: v for k, v in items.items() if k != key})
        if write:
            self._schedule()
        return True

    def keys(self) -> list[str]:
        self._load()
        with self._lock:
            return sorted(self._items or {})

    # -- the editor's side ------------------------------------------------------------------
    def _load(self) -> None:
        with self._lock:
            if self._items is not None:
                return
        file = self.file
        data = self._read(file)
        if data is None and self.fallback is not None and self.fallback != file:
            file = self.fallback  # not moved into the project yet
            data = self._read(file)
        items = rules.decode_store(data)
        if data and data.strip() and not items and not _empty_store(data):
            quarantine(file, "not a plugin storage file")  # kept as <name>.bak
        with self._lock:
            if self._items is None:
                self._items = items
                self._migrate = file is not self.file and data is not None

    def _read(self, file: Path) -> bytes | None:
        """The file's bytes; None when it is missing, unreadable or larger than any store
        the editor writes (:data:`MAX_FILE_BYTES`: quarantined — a file in a project may
        come from anyone)."""
        try:
            with file.open("rb") as f:
                data = f.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return None
        except OSError as e:
            log.warning("plugin storage %s: cannot read %s: %s", self.label, file, e)
            return None
        if len(data) > MAX_FILE_BYTES:
            quarantine(file, f"larger than {MAX_FILE_BYTES} bytes")
            return None
        return data

    def _change(self, new: dict[str, Any]) -> bool:
        """Lock held: ``new`` becomes the content; True: a writer must be scheduled."""
        self._items = new
        if self.removed:
            return False
        self._version += 1
        if self._writing:
            return False  # the running writer picks the change up
        self._writing = True
        return True

    def _schedule(self) -> None:
        try:
            fut = self._submit(self._write_newest)
        except RuntimeError:  # the worker is gone (the editor is exiting): write here
            fut = _run_now(self._write_newest)
        with self._lock:
            self._flushing = fut

    def _write_newest(self) -> None:
        """The writer: writes the newest content until the file holds the last change."""
        while True:
            with self._lock:
                if self.removed or self._written == self._version or self._items is None:
                    self._writing = False
                    return
                version, data = self._version, rules.encode_store(self._items)
                file, fallback = self.file, self.fallback
            try:
                if fallback is not None and self._prepare is not None:
                    self._prepare()
                atomic_write_bytes(file, data)
            except OSError as e:
                if fallback is not None and fallback != file:
                    # the project folder cannot be written: the user data file from now on
                    if self._on_failed is not None:
                        self._on_failed(e)
                    with self._lock:
                        self.file, self.fallback, self._migrate = fallback, None, False
                    continue
                log.error("plugin storage %s: cannot write %s: %s", self.label, file, e)
                with self._lock:  # not written: the next change or flush() tries again
                    self.error = f"cannot write {file}: {e.strerror or e}"
                    self._writing = False
                return
            with self._lock:
                self.error = ""
                self._written = version
                moved, self._migrate = self._migrate, False
            if moved and fallback is not None:
                try:
                    fallback.unlink(missing_ok=True)  # moved into the project
                except OSError as e:
                    log.info("plugin storage %s: old copy %s kept: %s", self.label, fallback, e)

    def flush(self, timeout: float | None = None) -> None:
        """Wait for the write in flight (if any); changes a failed write left unwritten
        are written again first."""
        with self._lock:
            retry = (
                not self.removed
                and not self._writing
                and self._items is not None
                and self._written != self._version
            )
            if retry:
                self._writing = True
        if retry:
            self._schedule()
        with self._lock:
            fut = self._flushing
        if fut is not None:
            try:
                fut.result(timeout)
            except Exception:
                log.debug("plugin storage %s: flush failed", self.label, exc_info=True)


def _empty_store(data: bytes) -> bool:
    import json

    try:
        obj = json.loads(data.decode("utf-8-sig", "surrogatepass"))
    except ValueError, RecursionError:  # UnicodeDecodeError is a ValueError
        return False
    return isinstance(obj, dict) and obj.get("items") == {}


class PluginStorages:
    """Every plugin's stores (one object per file)."""

    def __init__(
        self,
        data_dir: Path,
        sessions_dir: Path,
        *,
        submit: Submit = _run_now,
        local: LocalState | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.sessions_dir = sessions_dir
        self._submit = submit
        self.local = local  # None: per-project stores stay in the data folder
        self._stores: dict[str, PluginStore] = {}
        self._lock = threading.Lock()

    def global_file(self, plugin: str) -> Path:
        return self.data_dir / STORAGE_DIR / f"{plugin}.json"

    def data_project_file(self, plugin: str, root: Path) -> Path:
        """The per-project file in the user data folder (older versions, untrusted folders,
        projects that cannot hold their own state)."""
        return self.sessions_dir / session_key(root) / STORAGE_DIR / f"{plugin}.json"

    def project_file(self, plugin: str, root: Path) -> Path:
        """Where ``plugin``'s store for ``root`` lives now (no file system access)."""
        if self.local is not None:
            local = self.local.storage_file(normalize_path(root), plugin)
            if local is not None:
                return local
        return self.data_project_file(plugin, root)

    def global_store(self, plugin: str) -> PluginStore:
        return self._store(self.global_file(plugin), plugin)

    def project_store(self, plugin: str, root: Path) -> PluginStore:
        """``plugin``'s store for ``root``. Its place is decided when it is first used in a
        run (a store that fell back, or whose folder's trust changed since, keeps its
        file: one store per plugin and project)."""
        local = self.local
        if local is not None:
            in_project = local_dir(root) / STORAGE_DIR / f"{plugin}.json"
            with self._lock:
                existing = self._stores.get(path_key(in_project))
            if existing is not None:
                return existing
        file = self.project_file(plugin, root)
        data_file = self.data_project_file(plugin, root)
        if local is None or path_key(file) == path_key(data_file):
            return self._store(file, f"{plugin} @ {root}")
        r = normalize_path(root)
        return self._store(
            file,
            f"{plugin} @ {root}",
            fallback=data_file,
            prepare=lambda: local.ensure(r, STORAGE_DIR),  # a link / junction there raises
            on_failed=lambda e: local.failed(r, e),
        )

    def _store(self, file: Path, label: str, **kw: Any) -> PluginStore:
        key = path_key(file)
        with self._lock:
            store = self._stores.get(key)
            if store is None:
                store = PluginStore(file, submit=self._submit, label=label, **kw)
                self._stores[key] = store
            return store

    def remove_plugin(self, plugin: str) -> concurrent.futures.Future[None]:
        """Uninstall: forget ``plugin``'s stores and delete their files (in the worker)."""
        name = f"{plugin}.json"
        with self._lock:
            mine = {k: s for k, s in self._stores.items() if s.file.name == name}
            for k in mine:
                del self._stores[k]
        for s in mine.values():
            with s._lock:  # pyright: ignore[reportPrivateUsage]
                s.removed = True

        def delete() -> None:
            for s in mine.values():
                s.flush(5.0)
            files = [self.global_file(plugin)]
            # the project files of the stores used in this run (other projects keep theirs:
            # the editor does not walk every folder it ever opened)
            files += [s.file for s in mine.values()]
            files += [s.fallback for s in mine.values() if s.fallback is not None]
            if self.sessions_dir.is_dir():
                files += self.sessions_dir.glob(f"*/{STORAGE_DIR}/{name}")
            for f in files:
                try:
                    f.unlink(missing_ok=True)
                except OSError as e:
                    log.warning("plugin storage: cannot delete %s: %s", f, e)

        return self._submit(delete)

    def flush(self, timeout: float = 3.0) -> None:
        """Wait (bounded) for every pending write: the editor exits."""
        with self._lock:
            stores = list(self._stores.values())
        for s in stores:
            s.flush(timeout)
