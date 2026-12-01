"""Host services (Plugin API 1.3.0): results that arrive later (:class:`Pending`). Re-exported by
:mod:`untitled3000.api`; author guide: ``docs/dev/plugins.md``, "Host services (API
1.3.0)".

Where they are used: :meth:`~untitled3000.api.Settings.set` / ``unset`` and the file dialogs
(:meth:`~untitled3000.api.Window.save_file_dialog`, ``open_file_dialog``) return a
:class:`Pending`.

This module is part of the plugin API contract (it imports only the standard library).
"""

from __future__ import annotations

import abc
import concurrent.futures
from collections.abc import Callable, Generator, Sequence
from typing import Any, Literal

__all__ = ["FileFilter", "Pending", "SettingScope"]

type SettingScope = Literal["user", "project"]
"""Where :meth:`~untitled3000.api.Settings.set` writes: the user settings file or the
active project's ``.untitled/project.json`` (its ``"settings"`` object)."""

type FileFilter = tuple[str, str | Sequence[str]]
"""A file dialog filter: ``(label, pattern)`` — ``("STEP", "*.step;*.stp")`` or
``("Images", ["*.png", "*.jpg"])``; ``("All files", "*")`` matches everything."""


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
