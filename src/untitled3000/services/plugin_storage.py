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
  reload) shares it: ``<data>/plugin-storage/<plugin>.json`` (global) and
  ``<data>/sessions/<project key>/plugin-storage/<plugin>.json`` (per project: with the
  project's session, outside the project folder; the key is ``core.session.session_key``).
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
from untitled3000.core.paths import path_key
from untitled3000.core.session import session_key

log = logging.getLogger(__name__)

STORAGE_DIR = "plugin-storage"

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
    """One plugin's storage in one file."""

    def __init__(self, file: Path, *, submit: Submit = _run_now, label: str = "") -> None:
        self.file = file
        self.label = label or file.stem
        self._submit = submit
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
        try:
            data: bytes | None = self.file.read_bytes()
        except FileNotFoundError:
            data = None
        except OSError as e:
            log.warning("plugin storage %s: cannot read %s: %s", self.label, self.file, e)
            data = None
        items = rules.decode_store(data)
        if data and data.strip() and not items and not _empty_store(data):
            quarantine(self.file, "not a plugin storage file")  # kept as <name>.bak
        with self._lock:
            if self._items is None:
                self._items = items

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
            try:
                atomic_write_bytes(self.file, data)
            except OSError as e:
                log.error("plugin storage %s: cannot write %s: %s", self.label, self.file, e)
                with self._lock:  # not written: the next change or flush() tries again
                    self.error = f"cannot write {self.file}: {e.strerror or e}"
                    self._writing = False
                return
            with self._lock:
                self.error = ""
            with self._lock:
                self._written = version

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
    except UnicodeDecodeError, ValueError:
        return False
    return isinstance(obj, dict) and obj.get("items") == {}


class PluginStorages:
    """Every plugin's stores (one object per file)."""

    def __init__(self, data_dir: Path, sessions_dir: Path, *, submit: Submit = _run_now) -> None:
        self.data_dir = data_dir
        self.sessions_dir = sessions_dir
        self._submit = submit
        self._stores: dict[str, PluginStore] = {}
        self._lock = threading.Lock()

    def global_file(self, plugin: str) -> Path:
        return self.data_dir / STORAGE_DIR / f"{plugin}.json"

    def project_file(self, plugin: str, root: Path) -> Path:
        return self.sessions_dir / session_key(root) / STORAGE_DIR / f"{plugin}.json"

    def global_store(self, plugin: str) -> PluginStore:
        return self._store(self.global_file(plugin), plugin)

    def project_store(self, plugin: str, root: Path) -> PluginStore:
        return self._store(self.project_file(plugin, root), f"{plugin} @ {root}")

    def _store(self, file: Path, label: str) -> PluginStore:
        key = path_key(file)
        with self._lock:
            store = self._stores.get(key)
            if store is None:
                store = self._stores[key] = PluginStore(file, submit=self._submit, label=label)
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
