"""Plugin backends (API 1.2.0), the host side: one worker process per (plugin, name, project)
spoken to with JSON-RPC 2.0 over its stdin / stdout (``core/jsonrpc.py``).

* :class:`PluginBackend` implements :class:`untitled3000.api.Backend`. Its state lives on the
  :class:`~untitled3000.core.async_bridge.AsyncRuntime` loop; the GUI-thread methods
  (``notify``, ``cancel_all``, ``close``) hop there, ``request`` / ``stop`` are coroutines
  that may be awaited on any loop. Plugin callbacks (notifications, progress, state) go
  through the injected ``call`` (the glue runs them guarded on the GUI thread).
* **Lifecycle** — started lazily by the first request / notification: ``resolve()`` says
  what to run (:class:`Launch`, raising :class:`StartError` with a readable reason), the
  process is spawned (``services/process.py``: no console window, a job object / its own
  process group), ``$/ready`` makes it *ready*. Its stderr goes to the Plugins log
  (``log``). An exit nobody asked for fails the pending requests (:class:`BackendCrashed`)
  and restarts it with a growing delay (``core/plugin_backend.after_crash``: the 3rd crash
  within 60 s gives up → ``on_gave_up``). A process that exits before ``$/ready`` (an
  import error in ``setup``) is a failed start: counted, but not restarted by itself.
* **Stop** — ``$/shutdown``, :data:`~untitled3000.core.plugin_backend.STOP_GRACE_S` to
  exit, then the whole process tree is killed (:func:`untitled3000.services.process.kill_tree`).
* :func:`local_launch` / :func:`project_interpreter` / :func:`plugin_interpreter` build the
  :class:`Launch` of a backend on this machine (WSL and Docker projects:
  ``services/plugin_backend_transports.py``).

wx-free; docs: ``docs/dev/plugin-backends.md``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import os
import shutil
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from untitled3000.api.backend import (
    BACKEND_STOPPED,
    METHOD_NOT_FOUND,
    REQUEST_CANCELLED,
    START_FAILED,
    Backend,
    BackendCrashed,
    BackendError,
    BackendState,
)
from untitled3000.core import jsonrpc
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.disposable import Disposable
from untitled3000.core.plugin_backend import (
    MAX_CRASHES,
    PROGRESS,
    READY,
    SHUTDOWN,
    STOP_GRACE_S,
    BackendPaths,
    BackendRequest,
    after_crash,
    project_python,
    python_candidates,
    runner_argv,
)
from untitled3000.services import process

log = logging.getLogger(__name__)

STDERR_TAIL = 30  # lines kept for crash messages
IS_WINDOWS = sys.platform == "win32"

#: Variables of the editor's own environment that would make another Python misbehave.
_DROP_ENV = ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "VIRTUAL_ENV", "CONDA_PREFIX")


def runner_dir() -> Path:
    """The runner folder (``untitled3000/api/backend_runtime``) — run as a script."""
    import untitled3000.api.backend_runtime as rt  # stdlib only, imports nothing

    return Path(rt.__file__).parent


class StartError(Exception):
    """The backend cannot be started (``str()``: why, for the plugin and the log)."""


@dataclass(frozen=True, slots=True)
class Launch:
    """What runs a backend: ``argv`` (``env``: the complete environment, None = the
    editor's), ``cwd``; ``where``: a short description for the log ("python 3.12 …");
    ``paths``: how the backend's paths map to the editor's (None: the same file system)."""

    argv: tuple[str, ...]
    cwd: str | None = None
    env: Mapping[str, str] | None = None
    where: str = ""
    paths: BackendPaths | None = None


type Resolve = Callable[[], Awaitable[Launch]]
type CallPlugin = Callable[..., None]  # call(what, fn, *args): plugin code, guarded
type LogFn = Callable[[str, str], None]  # log(level, message)


@dataclass(frozen=True, slots=True)
class BackendKey:
    """One backend per plugin, name and project (``root``: the project's path key, ""
    without a project)."""

    plugin: str
    name: str
    root: str = ""


def _direct_call(what: str, fn: Callable[..., Any], *args: Any) -> None:
    try:
        fn(*args)
    except Exception:
        log.exception("plugin backend: %s failed", what)


class PluginBackend(Backend):
    def __init__(
        self,
        key: BackendKey,
        request: BackendRequest,
        resolve: Resolve,
        runtime: AsyncRuntime,
        *,
        call: CallPlugin = _direct_call,
        log_fn: LogFn | None = None,
        on_gave_up: Callable[[PluginBackend, str], None] | None = None,
        track: Callable[[Disposable], Disposable] | None = None,
        clock: Callable[[], float] = time.monotonic,
        grace: float = STOP_GRACE_S,
        paths: BackendPaths | None = None,
    ) -> None:
        self.key = key
        self.paths = paths  # API 1.3: known now (env "plugin") or once it starts
        self.spec = request
        self._resolve = resolve
        self._runtime = runtime
        self._call = call
        self._log_fn = log_fn
        self._on_gave_up = on_gave_up
        self._track = track
        self._clock = clock
        self._grace = grace
        self._state: BackendState = "stopped"
        self._notification_fns: dict[str, list[Callable[[Any], None]]] = {}
        self._state_fns: list[Callable[[BackendState], None]] = []
        # loop side
        self._proc: process.Process | None = None
        self._conn: jsonrpc.Connection | None = None
        self._futures: dict[jsonrpc.RequestId, asyncio.Future[Any]] = {}
        self._progress: dict[jsonrpc.RequestId, Callable[[Any], None]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._starting: asyncio.Task[None] | None = None
        self._restart_handle: asyncio.TimerHandle | None = None
        self._stderr: deque[str] = deque(maxlen=STDERR_TAIL)
        self._ready = False
        self._stopping = False
        self._crashes: tuple[float, ...] = ()
        self.closed = False
        self.gave_up = False
        self.pid: int | None = None
        self.info: dict[str, Any] = {}  # what $/ready said (python, pid, methods)
        self.last_error = ""

    def __repr__(self) -> str:
        return f"<PluginBackend {self.key.plugin}.{self.key.name} {self._state}>"

    # == api.Backend ==========================================================================
    @property
    def name(self) -> str:
        return self.key.name

    @property
    def state(self) -> BackendState:
        return self._state

    async def request(
        self,
        method: str,
        params: Any = None,
        *,
        timeout: float | None = None,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Any:
        _check_method(method)
        if timeout is not None and (
            isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0
        ):
            raise ValueError("timeout must be a positive number of seconds (or None)")
        if on_progress is not None and not callable(on_progress):
            raise TypeError("on_progress must be a function")
        coro = self._request(method, params, timeout, on_progress)
        if self._runtime.in_loop_thread():
            return await coro
        return await asyncio.wrap_future(self._runtime.submit(coro))

    def notify(self, method: str, params: Any = None) -> None:
        _check_method(method)
        self._runtime.call_soon(lambda: self._notify(method, params))

    def on_notification(self, method: str, fn: Callable[[Any], None]) -> Disposable:
        if not isinstance(method, str) or not method:
            raise TypeError("method must be a non-empty string")
        if not callable(fn):
            raise TypeError("a notification handler must be a function")
        self._notification_fns.setdefault(method, []).append(fn)

        def remove() -> None:
            fns = self._notification_fns.get(method, [])
            if fn in fns:
                fns.remove(fn)

        return self._tracked(Disposable(remove))

    def on_state(self, fn: Callable[[BackendState], None]) -> Disposable:
        if not callable(fn):
            raise TypeError("a state handler must be a function")
        self._state_fns.append(fn)

        def remove() -> None:
            if fn in self._state_fns:
                self._state_fns.remove(fn)

        return self._tracked(Disposable(remove))

    def cancel_all(self) -> None:
        self._runtime.call_soon(self._cancel_all)

    async def stop(self) -> None:
        coro = self._stop()
        if self._runtime.in_loop_thread():
            await coro
        else:
            await asyncio.wrap_future(self._runtime.submit(coro))

    # -- API 1.3: paths
    def local_path(self, remote: str) -> Path | None:
        if not isinstance(remote, str):
            raise TypeError(f"remote must be a str, not {type(remote).__name__}")
        paths = self.paths
        if paths is None:
            return None
        local = paths.to_local(remote)
        return Path(local) if local is not None else None

    def remote_path(self, local: Path | str) -> str | None:
        if not isinstance(local, str | os.PathLike):
            raise TypeError(f"local must be a Path, not {type(local).__name__}")
        paths = self.paths
        return paths.to_remote(os.fspath(local)) if paths is not None else None

    # == editor side ==========================================================================
    def close(self) -> concurrent.futures.Future[None] | None:
        """The plugin stopped: no more callbacks, requests fail, the process is stopped
        (the returned future: done once it is gone; None when there was nothing to do)."""
        if self.closed:
            return None
        self.closed = True
        self._notification_fns.clear()
        self._state_fns.clear()
        try:
            return self._runtime.submit(self._stop())
        except RuntimeError:  # the loop is gone (editor exit)
            return None

    def restart(self) -> concurrent.futures.Future[None]:
        """*Plugins: Restart Plugin Backend*: stop it (a given-up backend too) and start it
        again now."""

        async def go() -> None:
            await self._stop()
            if self.closed:
                return
            try:
                await self._ensure_started()
            except BackendError as e:
                self._log("error", f"restart failed: {e.message}")

        return self._runtime.submit(go())

    @property
    def running(self) -> bool:
        return self._alive()

    # == internals (loop thread) =============================================================
    def _tracked(self, d: Disposable) -> Disposable:
        return self._track(d) if self._track is not None else d

    def _log(self, level: str, message: str) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(level, message)
            except Exception:
                log.exception("plugin backend log failed")
        else:
            log.log(logging.ERROR if level == "error" else logging.INFO, "%s", message)

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None and self._conn is not None

    def _set_state(self, state: BackendState) -> None:
        if state == self._state:
            return
        self._state = state
        for fn in list(self._state_fns):
            self._call("backend state handler", fn, state)

    def _usable(self) -> None:
        if self.closed:
            raise BackendError(BACKEND_STOPPED, f"backend {self.name!r}: the plugin has stopped")
        if self.gave_up:
            raise BackendCrashed(
                f"backend {self.name!r} crashed {MAX_CRASHES} times and was given up "
                f"({self.last_error}); Plugins: Restart Plugin Backend… starts it again"
            )

    async def _ensure_started(self) -> None:
        self._usable()
        if self._alive():
            return
        if self._starting is None or self._starting.done():
            self._starting = asyncio.create_task(self._start(), name=f"backend-{self.name}-start")
            self._starting.add_done_callback(_consume)
        await asyncio.shield(self._starting)

    async def _start(self) -> None:
        if self._restart_handle is not None:
            self._restart_handle.cancel()
            self._restart_handle = None
        self._set_state("starting")
        self._stderr.clear()
        self._ready = False
        try:
            launch = await self._resolve()
        except StartError as e:
            raise self._start_failed(str(e)) from None
        except Exception as e:
            log.debug("resolving backend %s failed", self.key, exc_info=True)
            raise self._start_failed(f"{type(e).__name__}: {e}") from None
        if launch.paths is not None:
            self.paths = launch.paths
        try:
            proc = await process.spawn(
                launch.argv, cwd=launch.cwd, env=launch.env, stdin=True, stdout=True, stderr=True
            )
        except OSError as e:
            raise self._start_failed(f"could not run {launch.argv[0]}: {e}") from None
        conn = jsonrpc.Connection()
        self._proc, self._conn, self.pid = proc, conn, proc.pid
        self._log("debug", f"started (pid {proc.pid}){': ' + launch.where if launch.where else ''}")
        self._tasks = [
            asyncio.create_task(self._read_loop(proc, conn), name=f"backend-{self.name}-out"),
            asyncio.create_task(self._drain_stderr(proc), name=f"backend-{self.name}-err"),
        ]

    def _start_failed(self, message: str) -> BackendError:
        self.last_error = message
        self._log("error", f"could not start: {message}")
        self._set_state("crashed")
        return BackendError(START_FAILED, f"backend {self.name!r} could not start: {message}")

    async def _request(
        self,
        method: str,
        params: Any,
        timeout: float | None,
        on_progress: Callable[[Any], None] | None,
    ) -> Any:
        await self._ensure_started()
        conn = self._conn
        assert conn is not None
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        rid = conn.send_request(method, params)  # TypeError: params are not JSON
        self._futures[rid] = fut
        if on_progress is not None:
            self._progress[rid] = on_progress
        self._flush(conn)
        try:
            async with asyncio.timeout(timeout):
                return await fut
        finally:
            self._progress.pop(rid, None)
            if self._futures.pop(rid, None) is not None and self._conn is conn and self._alive():
                conn.cancel(rid)  # timeout / the awaiting task was cancelled: $/cancelRequest
                self._flush(conn)

    def _notify(self, method: str, params: Any) -> None:
        if self.closed:
            return
        if self._alive():
            assert self._conn is not None
            self._send_notification(self._conn, method, params)
            return

        async def later() -> None:
            try:
                await self._ensure_started()
            except BackendError as e:
                self._log("warning", f"notification {method} dropped: {e.message}")
                return
            if self._conn is not None:
                self._send_notification(self._conn, method, params)

        asyncio.get_running_loop().create_task(later())

    def _send_notification(self, conn: jsonrpc.Connection, method: str, params: Any) -> None:
        try:
            conn.send_notification(method, params)
        except (TypeError, ValueError) as e:
            self._log("error", f"notification {method}: params are not JSON ({e})")
            return
        self._flush(conn)

    def _flush(self, conn: jsonrpc.Connection) -> None:
        data = conn.data_to_send()
        proc = self._proc
        if not data or proc is None or conn is not self._conn or proc.stdin is None:
            return
        try:
            if not proc.stdin.is_closing():
                proc.stdin.write(data)
        except (OSError, RuntimeError) as e:
            log.debug("backend %s: write failed: %r", self.key, e)

    def _cancel_all(self) -> None:
        conn = self._conn
        for rid, fut in list(self._futures.items()):
            del self._futures[rid]
            self._progress.pop(rid, None)
            if conn is not None and self._alive():
                conn.cancel(rid)
            if not fut.done():
                fut.set_exception(BackendError(REQUEST_CANCELLED, "cancelled"))
        if conn is not None:
            self._flush(conn)

    def _fail_pending(self, make: Callable[[], BackendError]) -> None:
        futures, self._futures = self._futures, {}
        self._progress.clear()
        for fut in futures.values():
            if not fut.done():
                fut.set_exception(make())

    # -- receiving --------------------------------------------------------------------------
    async def _read_loop(self, proc: process.Process, conn: jsonrpc.Connection) -> None:
        assert proc.stdout is not None
        try:
            while True:
                data = await proc.stdout.read(process.CHUNK_SIZE)
                if not data:
                    break
                for ev in conn.receive(data):
                    self._dispatch(conn, ev)
                self._flush(conn)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("backend %s: reader failed", self.key)
        await self._on_exit(proc)

    def _dispatch(self, conn: jsonrpc.Connection, ev: jsonrpc.Event) -> None:
        match ev:
            case jsonrpc.Response(id=rid, result=result):
                fut = self._futures.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.set_result(result)
            case jsonrpc.ErrorResponse(id=rid, error=error):
                fut = self._futures.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.set_exception(BackendError(error.code, error.message, error.data))
            case jsonrpc.Request(id=rid, method=method):
                conn.send_error(rid, METHOD_NOT_FOUND, f"the editor answers no requests ({method})")
            case jsonrpc.Notification(method=method, params=params) if method == READY:
                self._ready = True
                self.info = params if isinstance(params, dict) else {}
                python = self.info.get("python", "?")
                self._log("info", f"ready (Python {python}, pid {self.pid})")
                self._set_state("ready")
            case jsonrpc.Notification(method=method, params=params) if method == PROGRESS:
                rid = params.get("id") if isinstance(params, dict) else None
                fn = self._progress.get(rid) if isinstance(rid, int | str) else None
                if fn is not None and isinstance(params, dict):
                    self._call("progress callback", fn, params.get("value"))
            case jsonrpc.Notification(method=method, params=params):
                for fn in list(self._notification_fns.get(method, ())):
                    self._call(f"notification handler {method}", fn, params)
            case jsonrpc.ProtocolError(message=message):
                self._log("warning", f"protocol error: {message}")

    async def _drain_stderr(self, proc: process.Process) -> None:
        assert proc.stderr is not None
        try:
            async for batch in process.iter_lines(proc.stderr):
                for raw in batch:
                    line = raw.decode("utf-8", "replace")
                    self._stderr.append(line)
                    self._log("info", line)
        except OSError, ValueError:
            pass

    async def _on_exit(self, proc: process.Process) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(proc.wait()), 2.0)
        if proc is not self._proc or self._stopping:
            return  # stopped on purpose, or an old process
        err_task = self._tasks[1] if len(self._tasks) > 1 else None
        if err_task is not None and not err_task.done():  # the last words on stderr
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(err_task), 1.0)
        await process.kill_tree(proc)  # what it started
        rc = proc.returncode
        was_ready = self._ready
        self._proc = self._conn = None
        self._ready = False
        tail = "\n".join(self._stderr)
        if was_ready:
            message = f"exited unexpectedly (code {rc})"
            self._fail_pending(lambda: BackendCrashed(f"backend {self.name!r} {message}", tail))
        else:
            message = f"exited during startup (code {rc})"
            last = next((ln for ln in reversed(self._stderr) if ln.strip()), "")
            if last:
                message += f": {last.strip()}"
            self._fail_pending(
                lambda: BackendError(
                    START_FAILED, f"backend {self.name!r} could not start: {message}", tail
                )
            )
        self.last_error = message
        decision = after_crash(self._crashes, self._clock())
        self._crashes = decision.crashes
        self._log("error", message)
        if self.closed:
            self._set_state("stopped")
            return
        self._set_state("crashed")
        if decision.delay is None:
            self.gave_up = True
            self._log("error", f"given up after {MAX_CRASHES} crashes within a minute")
            if self._on_gave_up is not None:
                self._on_gave_up(self, message)
            return
        if was_ready and self.spec.restart:
            loop = asyncio.get_running_loop()
            self._restart_handle = loop.call_later(decision.delay, self._auto_restart)

    def _auto_restart(self) -> None:
        self._restart_handle = None
        if self.closed or self.gave_up or self._alive():
            return
        if self._starting is None or self._starting.done():
            self._log("info", "restarting")
            self._starting = asyncio.get_running_loop().create_task(self._start())
            self._starting.add_done_callback(_consume)

    # -- stopping ---------------------------------------------------------------------------
    async def _stop(self) -> None:
        if self._restart_handle is not None:
            self._restart_handle.cancel()
            self._restart_handle = None
        starting = self._starting
        if starting is not None and not starting.done():
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(starting)
        self._crashes = ()
        self.gave_up = False
        proc, conn = self._proc, self._conn
        if proc is not None:
            self._stopping = True
            try:
                if conn is not None and proc.returncode is None:
                    self._send_notification(conn, SHUTDOWN, None)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(proc.wait()), self._grace)
                await process.kill_tree(proc)
                for t in self._tasks:
                    if not t.done():
                        with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                            await asyncio.wait_for(asyncio.shield(t), 1.0)
                    if not t.done():
                        t.cancel()
            finally:
                self._stopping = False
            if self._proc is proc:
                self._proc = self._conn = None
            self._ready = False
            self._log("debug", f"stopped (pid {proc.pid}, code {proc.returncode})")
        self._fail_pending(
            lambda: BackendError(BACKEND_STOPPED, f"backend {self.name!r} was stopped")
        )
        self._set_state("stopped")


def _consume(task: asyncio.Task[None]) -> None:
    if not task.cancelled():
        task.exception()  # reported to the requests that waited, and in the log


def _check_method(method: Any) -> None:
    if not isinstance(method, str) or not method:
        raise TypeError("method must be a non-empty string")
    if method.startswith("$/"):
        raise ValueError(f"{method!r}: methods starting with $/ belong to the protocol")


# -- the backends of the editor ----------------------------------------------------------------
class PluginBackends:
    """Every backend handle the plugins asked for (one per :class:`BackendKey`)."""

    def __init__(self) -> None:
        self.backends: dict[BackendKey, PluginBackend] = {}
        self._stopping: set[concurrent.futures.Future[None]] = set()  # closed, not gone yet
        self._lock = threading.Lock()

    def get(self, key: BackendKey) -> PluginBackend | None:
        b = self.backends.get(key)
        return b if b is not None and not b.closed else None

    def add(self, backend: PluginBackend) -> None:
        self.backends[backend.key] = backend

    def of_plugin(self, plugin: str) -> list[PluginBackend]:
        return [b for b in self.backends.values() if b.key.plugin == plugin and not b.closed]

    def all(self) -> list[PluginBackend]:
        return [b for b in self.backends.values() if not b.closed]

    def close(self, backend: PluginBackend) -> concurrent.futures.Future[None] | None:
        if self.backends.get(backend.key) is backend:
            del self.backends[backend.key]
        fut = backend.close()
        if fut is not None:
            with self._lock:
                self._stopping.add(fut)
            fut.add_done_callback(self._stopped)
        return fut

    def _stopped(self, fut: concurrent.futures.Future[None]) -> None:
        with self._lock:
            self._stopping.discard(fut)

    def close_all(self, timeout: float = STOP_GRACE_S + 1.0) -> None:
        """Stop every backend and wait (bounded) until they — and those closed before, still
        stopping — are gone: the editor exits."""
        for b in list(self.backends.values()):
            self.close(b)
        with self._lock:
            futures = list(self._stopping)
        if futures:
            concurrent.futures.wait(futures, timeout=timeout)


# -- launching on this machine -----------------------------------------------------------------
def backend_environ(
    python: str, base: Mapping[str, str] | None = None, *, venv: str | None = None
) -> dict[str, str]:
    """The environment of a local backend: the editor's without the variables that point
    Python elsewhere (``PYTHONPATH``, the editor's own ``VIRTUAL_ENV`` …), the backend's venv
    "activated" (``VIRTUAL_ENV``, its scripts first on ``PATH``), UTF-8 stdio."""
    env = {k: v for k, v in (os.environ if base is None else base).items()}
    for k in list(env):
        if k.upper() in _DROP_ENV:
            del env[k]
    if venv is None:
        from untitled3000.services.dap.python import venv_of

        venv = venv_of(python)
    if venv is not None:
        env["VIRTUAL_ENV"] = venv
        bin_dir = os.path.join(venv, "Scripts" if IS_WINDOWS else "bin")
        path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
        env[path_key] = os.pathsep.join(
            [bin_dir, *(p for p in env.get(path_key, "").split(os.pathsep) if p)]
        )
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def local_launch(
    python: str,
    plugin_dir: Path,
    request: BackendRequest,
    *,
    cwd: Path | None = None,
    runner: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> Launch:
    """Run ``request``'s module of the plugin in ``python`` on this machine."""
    argv = runner_argv(
        [python],
        str(runner or runner_dir()),
        plugin_dir=str(plugin_dir),
        module=request.module,
        name=request.name,
        args=request.args,
    )
    return Launch(
        tuple(argv),
        cwd=str(cwd) if cwd is not None else None,
        env=backend_environ(python, base_env),
        where=python,
        paths=local_paths(cwd),
    )


def local_paths(cwd: Path | None) -> BackendPaths:
    """A backend on this machine: the editor's paths (relative ones: against ``cwd``)."""
    return BackendPaths("local", cwd=str(cwd) if cwd is not None else None, windows=IS_WINDOWS)


def project_interpreter(
    root: Path | None, configured: Any = None, *, search_path: str | None = None
) -> str:
    """The project's Python for ``env: "project"`` (blocking; raises :class:`StartError`):
    ``project.json`` ``"python"``, else ``.venv`` / ``venv`` in the root — never another one."""
    if root is None:
        raise StartError('no project is open (env "project" runs in the project\'s Python)')
    windows = IS_WINDOWS
    files: set[str] = set()
    dirs: set[str] = set()
    for c in python_candidates(str(root), configured, windows=windows):
        p = Path(c)
        if p.is_dir():
            dirs.add(c)
        elif p.is_file():
            files.add(c)
    choice = project_python(str(root), configured, files=files, dirs=dirs, windows=windows)
    if choice.path is not None:
        return choice.path
    if choice.command is not None:
        found = shutil.which(choice.command, path=search_path)
        if found:
            return found
        raise StartError(f'project.json "python": {choice.command!r} is not on PATH')
    if choice.error == "not_found":
        raise StartError(f'project.json "python": interpreter not found: {configured!r}')
    raise StartError(
        f'no project Python in {root}: set "python" in .untitled/project.json or create a '
        ".venv (the editor never installs one)"
    )


def plugin_interpreter(kind: str, ready: bool, python: Path | None) -> str:
    """The Python of ``env: "plugin"``: the plugin's private environment when it has one
    (it must be ready), else — a plugin that needs no packages — the editor's Python
    (the running interpreter from source, the bundled one in an installed build)."""
    if kind == "plugin":
        if not ready or python is None:
            raise StartError(
                "the plugin's Python environment is not ready (it is created when the plugin "
                "is installed; Plugins: Retry Plugin Environment…)"
            )
        return str(python)
    from untitled3000.services.plugin_env import editor_python

    exe = editor_python()
    if Path(exe).is_file():
        return exe
    from untitled3000.core import bundled

    shipped = bundled.program("python")
    if shipped is not None:
        return shipped[0]
    raise StartError("no Python found to run the backend (this build ships none)")
