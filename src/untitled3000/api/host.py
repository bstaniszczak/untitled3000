"""Host services (Plugin API 1.3.0): results that arrive later (:class:`Pending`) and a
plugin's persistent key / value storage (:class:`Storage`). Re-exported by
:mod:`untitled3000.api`; author guide: ``docs/dev/plugins.md``, "Host services (API
1.3.0)".

Where they are used: :meth:`~untitled3000.api.Settings.set` / ``unset`` and the file dialogs
(:meth:`~untitled3000.api.Window.save_file_dialog`, ``open_file_dialog``) return a
:class:`Pending`; :attr:`~untitled3000.api.PluginContext.storage` and
:attr:`~untitled3000.api.PluginContext.project_storage` are :class:`Storage`.

This module is part of the plugin API contract (it imports only the standard library).
"""

from __future__ import annotations

import abc
import concurrent.futures
from collections.abc import Callable, Generator, Sequence
from typing import Any, Literal

__all__ = ["MAX_STORAGE_BYTES", "FileFilter", "Pending", "SettingScope", "Storage"]

type SettingScope = Literal["user", "project"]
"""Where :meth:`~untitled3000.api.Settings.set` writes: the user settings file or the
active project's ``.untitled/project.json`` (its ``"settings"`` object)."""

type FileFilter = tuple[str, str | Sequence[str]]
"""A file dialog filter: ``(label, pattern)`` — ``("STEP", "*.step;*.stp")`` or
``("Images", ["*.png", "*.jpg"])``; ``("All files", "*")`` matches everything."""

MAX_STORAGE_BYTES = 1024 * 1024
"""The largest :class:`Storage` (all its items as compact JSON, UTF-8)."""


class Pending[T](abc.ABC):
    """A result that arrives later — a file the user picks, a setting written to disk.
    Added in API 1.3.0.

    The call that returns it never waits: the work goes on in the background or in a
    dialog the editor shows once your code has returned. Get the result on the GUI thread
    with :meth:`then`, or await the object in a coroutine (``path = await pending``, e.g.
    inside :meth:`~untitled3000.api.PluginContext.run_async`); a failure raises there.
    Nothing needs to wait for it at all (``ctx.settings.set(...)`` and carry on)."""

    @property
    @abc.abstractmethod
    def done(self) -> bool:
        """The result (or the failure) is there."""

    @abc.abstractmethod
    def result(self) -> T:
        """The result; ``RuntimeError`` while it is not there yet; the failure's exception
        when it failed."""

    @abc.abstractmethod
    def then(
        self, fn: Callable[[T], None], on_error: Callable[[BaseException], None] | None = None
    ) -> None:
        """Call ``fn(result)`` on the GUI thread once it is there (soon after this call when
        it already is) — or ``on_error(exception)`` when it failed (without ``on_error`` the
        failure goes to the Plugins log). Neither runs after your plugin stopped."""

    @abc.abstractmethod
    def future(self) -> concurrent.futures.Future[T]:
        """The result as a :class:`concurrent.futures.Future` (set on the GUI thread)."""

    def __await__(self) -> Generator[Any, None, T]:
        import asyncio

        return asyncio.wrap_future(self.future()).__await__()


class Storage(abc.ABC):
    """A plugin's **persistent key / value storage**: small JSON values that survive
    restarts and plugin updates — remembered choices, recent items, a cache of what a slow
    tool found. Added in API 1.3.0.

    * :attr:`~untitled3000.api.PluginContext.storage` is global (in the editor's data
      folder); :attr:`~untitled3000.api.PluginContext.project_storage` belongs to one
      project and lives **outside** its folder (with the editor's per-project state), so
      it never shows up in the repository.
    * Keys: str, 1 to 256 characters without control characters. Values: JSON data (dict
      with str keys, list, str, int, float, bool, None) — ``TypeError`` otherwise; at most
      :data:`MAX_STORAGE_BYTES` for the whole store as JSON (``ValueError``, nothing
      changes).
    * Reading is instant (the store is read once, then kept in memory); :meth:`set` and
      :meth:`delete` change it at once and write it to disk in the background, atomically
      (a crash leaves the old or the new file, never a torn one).
    * Each plugin sees only its own. Uninstalling the plugin deletes it (with the plugin's
      other data); disabling or updating it does not.
    * Not for secrets (:attr:`~untitled3000.api.PluginContext.secrets`) nor for settings
      the user edits (:meth:`~untitled3000.api.Settings.set`)."""

    @abc.abstractmethod
    def get(self, key: str, default: Any = None) -> Any:
        """The value of ``key`` (a copy: change it and :meth:`set` it again), ``default``
        when there is none."""

    @abc.abstractmethod
    def set(self, key: str, value: Any) -> None:
        """Store ``value`` (JSON data) under ``key``, replacing an older one."""

    @abc.abstractmethod
    def delete(self, key: str) -> bool:
        """Forget ``key``; False when there was nothing."""

    @abc.abstractmethod
    def keys(self) -> list[str]:
        """Every key, sorted."""
