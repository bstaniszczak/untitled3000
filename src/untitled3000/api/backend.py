"""Plugin backends (API 1.2.0): a long-lived worker process of a plugin, spoken to with
JSON-RPC 2.0 — :meth:`untitled3000.api.PluginContext.backend` returns a :class:`Backend`.

A backend runs a module of the plugin (``backend/server.py`` …) in its **own Python
process** — the plugin's private environment (``env="plugin"``) or the project's
interpreter (``env="project"``). A driver or library that hangs or crashes there never
freezes or kills the editor: a request times out, the process is restarted. The process
side is the package ``untitled3000/api/backend_runtime/`` (standard library only), run
with ``-m``; the plugin's module defines ``setup(server)``. Author guide:
``docs/dev/plugin-backends.md``.

This module is part of the plugin API contract (it imports only the standard library).
"""

from __future__ import annotations

import abc
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from untitled3000.core.disposable import Disposable

__all__ = [
    "BACKEND_CRASHED",
    "BACKEND_STOPPED",
    "HANDLER_ERROR",
    "METHOD_NOT_FOUND",
    "REQUEST_CANCELLED",
    "START_FAILED",
    "Backend",
    "BackendCrashed",
    "BackendEnv",
    "BackendError",
    "BackendState",
]

type BackendState = Literal["starting", "ready", "crashed", "stopped"]
"""``"starting"`` (the process runs, ``setup`` has not finished), ``"ready"``, ``"crashed"``
(it died: restarting, or given up) or ``"stopped"`` (not running: never started, stopped)."""

type BackendEnv = Literal["plugin", "project"]
"""Which Python runs the backend: the plugin's private environment or the project's."""

# error codes (BackendError.code): JSON-RPC's own, LSP's "cancelled" and ours (-32096..-32098)
METHOD_NOT_FOUND = -32601
"""The backend has no handler for the method."""
HANDLER_ERROR = -32000
"""A handler raised: ``message`` is ``"<Type>: <text>"``, ``data`` ``{"type", "traceback"}``."""
REQUEST_CANCELLED = -32800
"""The request was cancelled (:meth:`Backend.cancel_all`)."""
BACKEND_CRASHED = -32098
"""The process exited while the request was pending (:class:`BackendCrashed`)."""
BACKEND_STOPPED = -32097
"""The backend was stopped (:meth:`Backend.stop`, the plugin stopped, the editor exits)."""
START_FAILED = -32096
"""The backend could not start: no environment, no project Python, ``setup`` failed …"""


class BackendError(Exception):
    """An error response of the backend, or a request that could not be answered.

    ``code``: one of the constants above or the code a handler raised
    (``server.Error(code, message, data)`` in the backend); ``message``: readable text;
    ``data``: any JSON value (a handler's traceback for :data:`HANDLER_ERROR`)."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.code}, {self.message!r})"


class BackendCrashed(BackendError):
    """The backend process died while a request was pending, or crashed too often and was
    given up (the user restarts it with *Plugins: Restart Plugin Backend…*)."""

    def __init__(self, message: str, data: Any = None) -> None:
        super().__init__(BACKEND_CRASHED, message, data)


class Backend(abc.ABC):
    """A plugin backend: a worker process spoken to with JSON-RPC (see the module doc).

    It starts **lazily** with the first :meth:`request` / :meth:`notify` and lives until
    the plugin stops (disabled, reloaded, uninstalled, the editor exits) or :meth:`stop`.
    A crash is restarted (with a growing delay; after 3 crashes within 60 s it is given
    up: state ``"crashed"``). ``request`` is a coroutine for the editor's asyncio loop
    (``ctx.run_async(backend.request(...), on_done=...)``); everything else is called on
    the GUI thread, and the callbacks (:meth:`on_notification`, :meth:`on_state`,
    ``on_progress``) run there too."""

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """The name given to :meth:`~untitled3000.api.PluginContext.backend`."""

    @property
    @abc.abstractmethod
    def state(self) -> BackendState: ...

    @abc.abstractmethod
    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        """Call ``method`` with ``params`` (any JSON value) and return its result.

        Starts the backend when it is not running. ``timeout`` (seconds): raises
        ``TimeoutError`` and tells the backend to cancel the request (its handler sees
        ``server.cancelled()`` / ``CancelledError``); cancelling the awaiting task does
        the same. ``on_progress(value)`` gets what the handler streams with
        ``server.progress(value)``, in order, on the GUI thread (before the result's
        ``on_done``). Raises :class:`BackendError` (a handler's error, the backend could
        not start, it was stopped or the request cancelled) or :class:`BackendCrashed`.
        Any thread's asyncio loop may await it; the editor's (``ctx.run_async``) is the
        usual one."""

    @abc.abstractmethod
    def notify(self, method: str, params: Any = None) -> None:
        """Send a notification (no answer); starts the backend when it is not running."""

    @abc.abstractmethod
    def on_notification(self, method: str, fn: Callable[[Any], None]) -> Disposable:
        """Call ``fn(params)`` for every ``server.notify(method, params)`` of the backend
        (GUI thread); added to the plugin's subscriptions."""

    @abc.abstractmethod
    def on_state(self, fn: Callable[[BackendState], None]) -> Disposable:
        """Call ``fn(state)`` whenever :attr:`state` changes (GUI thread); added to the
        plugin's subscriptions."""

    @abc.abstractmethod
    def cancel_all(self) -> None:
        """Cancel every pending request: each raises :class:`BackendError` with
        :data:`REQUEST_CANCELLED`, the backend is told to cancel them (the process keeps
        running)."""

    @abc.abstractmethod
    async def stop(self) -> None:
        """Stop the process: the ``$/shutdown`` notification, up to 2 s to exit, then its
        whole process tree is killed. Pending requests raise :class:`BackendError`
        (:data:`BACKEND_STOPPED`). A later request starts it again."""

    # -- API 1.3: paths
    @abc.abstractmethod
    def local_path(self, remote: str) -> Path | None:
        r"""The editor's path of a path the backend uses — a traceback's file, a location it
        found — or None when the editor cannot reach it. Added in API 1.3.0.

        * ``env="plugin"`` and a project on this machine: the same file system (a relative
          path is taken relative to the backend's working directory, the project folder).
        * A project inside **WSL**: ``/home/me/app.py`` →
          ``\\wsl.localhost\<distro>\home\me\app.py``, ``/mnt/c/Work/x`` → ``C:\Work\x``.
        * A **Docker** container: through the project's bind mounts (``/app/pkg/x.py`` →
          ``<project>\pkg\x.py``); a path outside every mount (``/usr/lib/python3/…``) →
          None. Relative paths: against the container's working directory.
        * Pure path work, no file system access (the file may not exist). For ``env="project"``
          the mapping is known from the backend's start on — after the first request or
          notification, by state ``"ready"`` at the latest (WSL / Docker is decided then);
          None before that. ``env="plugin"``: at once."""

    @abc.abstractmethod
    def remote_path(self, local: Path | str) -> str | None:
        """The backend's spelling of an editor path (to send in a request), or None when the
        backend cannot reach it (another WSL distribution, a folder no bind mount covers).
        The reverse of :meth:`local_path`, with the same rules. Added in API 1.3.0."""
