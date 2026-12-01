"""One language server process: lifecycle, JSON-RPC plumbing, built-in server requests.

:class:`LanguageClient` runs on the async loop only (not thread-safe; the manager is its
only user). It spawns the server (``services.process.spawn``: no console window, job
object), pumps stdout through :class:`~untitled3000.core.jsonrpc.Connection`,
drains stderr into the log (keeping a short tail for crash messages) and answers the
server→client requests that need no UI:

* ``workspace/configuration`` — from the spec's settings, by dotted section path;
* ``client/registerCapability`` / ``client/unregisterCapability`` — stored in
  :attr:`LanguageClient.registrations` (the manager uses them for watched files and routing);
* ``window/workDoneProgress/create`` — accepted (progress arrives as ``$/progress``);
* ``workspace/workspaceFolders`` — the project root.

Everything else goes to :class:`ClientHooks` (the manager), which raises ``MethodNotFound``
for what it does not know. Document sync decisions (open/close, full vs incremental) are the
manager's; this class only exposes the negotiated capabilities and ``positionEncoding``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from untitled3000.core import jsonrpc
from untitled3000.core.positions import Encoding
from untitled3000.services import process
from untitled3000.services.lsp import capabilities as caps_mod
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.servers import ServerSpec, lookup_section

log = logging.getLogger(__name__)

STDERR_TAIL = 20
INIT_TIMEOUT = 30.0


class ClientHooks(Protocol):
    def on_spawned(self, client: LanguageClient) -> None:
        """The process runs (``pid`` known); ``initialize`` is about to be sent."""
        ...

    def on_ready(self, client: LanguageClient) -> None:
        """``initialized`` was sent; runs before any request waiting for readiness resumes."""
        ...

    def on_notification(self, client: LanguageClient, method: str, params: Any) -> None: ...

    async def on_request(self, client: LanguageClient, method: str, params: Any) -> Any:
        """Answer a server→client request or raise ``jsonrpc.ResponseError``."""
        ...

    def on_exit(self, client: LanguageClient, returncode: int | None, message: str) -> None:
        """The process ended without :meth:`LanguageClient.stop` being called."""
        ...


class ServerNotRunning(ConnectionError):
    pass


class LanguageClient:
    def __init__(
        self,
        spec: ServerSpec,
        argv: list[str],
        root: Path,
        hooks: ClientHooks,
        *,
        settings: Mapping[str, Any] | None = None,
        init_timeout: float = INIT_TIMEOUT,
        single_file: bool = False,
    ) -> None:
        self.spec = spec
        self.name = spec.name
        self.argv = argv
        self.root = root  # the working directory; also the workspace unless single_file
        self.single_file = single_file
        self.hooks = hooks
        self.settings: Mapping[str, Any] = settings if settings is not None else spec.settings
        self.init_timeout = init_timeout
        self.capabilities: T.ServerCapabilities = {}
        self.server_info: T.ServerInfo | None = None
        self.encoding: Encoding = "utf-16"
        self.registrations: dict[str, T.Registration] = {}
        self.pid: int | None = None
        self._conn = jsonrpc.Connection()
        self._proc: process.Process | None = None
        self._futures: dict[jsonrpc.RequestId, asyncio.Future[Any]] = {}
        self._incoming: dict[jsonrpc.RequestId, asyncio.Task[None]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._ready: asyncio.Future[bool] | None = None
        self._stderr: deque[str] = deque(maxlen=STDERR_TAIL)
        self._initialized = False
        self._exited = False
        self._stopping = False

    # -- state -----------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._initialized and not self._exited

    @property
    def stderr_tail(self) -> list[str]:
        return list(self._stderr)

    def supports(self, feature: str) -> bool:
        return caps_mod.supports(
            self.capabilities, feature, self.registrations, self.spec.disabled_features
        )

    async def wait_ready(self) -> bool:
        """True once initialized; False if the start failed or the server is gone."""
        if self._ready is None:
            return False
        try:
            await asyncio.shield(self._ready)
        except Exception:
            return False
        return self.running

    # -- lifecycle -------------------------------------------------------------------------
    async def start(self) -> None:
        """Spawn + ``initialize`` + ``initialized``. Raises on failure (process killed)."""
        loop = asyncio.get_running_loop()
        self._ready = loop.create_future()
        self._ready.add_done_callback(_consume_exception)
        env = {**os.environ, **self.spec.env} if self.spec.env else None
        try:
            self._proc = await process.spawn(
                self.argv, cwd=self.root, env=env, stdin=True, stdout=True, stderr=True
            )
        except OSError as e:
            self._fail_ready(e)
            raise
        if self._stopping:
            # stop() ran while the process was being created: it found nothing to stop, so
            # the process must not outlive this call (it would run until the editor exits)
            err = ServerNotRunning(f"{self.name} was stopped while starting")
            self._fail_ready(err)
            await asyncio.shield(process.kill_tree(self._proc))
            raise err
        self.pid = self._proc.pid
        self.hooks.on_spawned(self)
        self._tasks = [
            asyncio.create_task(self._read_loop(), name=f"lsp-{self.name}-stdout"),
            asyncio.create_task(self._drain_stderr(), name=f"lsp-{self.name}-stderr"),
        ]
        params = caps_mod.initialize_params(
            self.root,
            initialization_options=self.spec.initialization_options,
            single_file=self.single_file,
        )
        try:
            result = await self._request("initialize", params, self.init_timeout)
        except BaseException as e:
            self._fail_ready(e if isinstance(e, Exception) else ServerNotRunning("cancelled"))
            self._stopping = True  # reported by the exception, not by on_exit
            await asyncio.shield(self._kill())
            raise
        result = result if isinstance(result, dict) else {}
        init: T.InitializeResult = {"capabilities": result.get("capabilities") or {}}
        self.capabilities = init["capabilities"]
        info = result.get("serverInfo")
        self.server_info = cast(T.ServerInfo, info) if isinstance(info, dict) else None
        self.encoding = caps_mod.negotiated_encoding(self.capabilities)
        self._send_notification("initialized", {})
        self._initialized = True
        try:
            self.hooks.on_ready(self)
        finally:
            if not self._ready.done():
                self._ready.set_result(True)

    async def stop(self, timeout: float = 2.0) -> None:
        """``shutdown`` (bounded by ``timeout``) → ``exit`` → wait briefly → kill the tree."""
        self._stopping = True
        if self._proc is None:
            return
        if self._initialized and not self._exited:
            try:
                await self._request("shutdown", None, timeout)
            except Exception as e:
                log.debug("%s: shutdown failed: %r", self.name, e)
            self._send_notification("exit", None)
        if self._proc.returncode is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._proc.wait()), 1.0)
        await self._kill()

    async def _kill(self) -> None:
        if self._proc is not None:
            await process.kill_tree(self._proc)
        for t in self._tasks:
            if not t.done():
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(t), 1.0)
            if not t.done():
                t.cancel()
        for t in list(self._incoming.values()):
            t.cancel()

    def _fail_ready(self, exc: BaseException) -> None:
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(exc)

    # -- sending ---------------------------------------------------------------------------
    def notify(self, method: str, params: Any) -> None:
        """Send a notification; dropped (debug log) unless the server is running."""
        if not self.running:
            log.debug("%s: dropping %s (not running)", self.name, method)
            return
        self._send_notification(method, params)

    async def request(self, method: str, params: Any, *, timeout: float | None = None) -> Any:
        """Send a request once the server is ready. Cancelling the awaiting task (or the
        timeout) sends ``$/cancelRequest``. Raises ``jsonrpc.ResponseError`` for error
        responses, :class:`ServerNotRunning` when the server is not (or no longer) there,
        ``TimeoutError`` on timeout."""
        if not await self.wait_ready():
            raise ServerNotRunning(f"{self.name} is not running")
        return await self._request(method, params, timeout)

    async def _request(self, method: str, params: Any, timeout: float | None) -> Any:
        if self._exited:
            raise ServerNotRunning(f"{self.name} has exited")
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        rid = self._conn.send_request(method, params)
        self._futures[rid] = fut
        self._flush()
        try:
            if timeout is None:
                return await fut
            async with asyncio.timeout(timeout):
                return await fut
        except BaseException:
            if self._futures.pop(rid, None) is not None and not self._exited:
                self._conn.cancel(rid)
                self._flush()
            raise

    def _send_notification(self, method: str, params: Any) -> None:
        if self._exited:
            return
        self._conn.send_notification(method, params)
        self._flush()

    def _flush(self) -> None:
        data = self._conn.data_to_send()
        proc = self._proc
        if not data or proc is None or proc.stdin is None or self._exited:
            return
        try:
            if proc.stdin.is_closing():
                return
            proc.stdin.write(data)
        except (OSError, RuntimeError) as e:
            log.debug("%s: write failed: %r", self.name, e)

    # -- receiving -------------------------------------------------------------------------
    async def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while True:
                data = await stdout.read(process.CHUNK_SIZE)
                if not data:
                    break
                for ev in self._conn.receive(data):
                    self._dispatch(ev)
                self._flush()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s: reader failed", self.name)
            # treated as the end of the server below (and maybe restarted): the process
            # must go too, or it lingers next to its successor
            with contextlib.suppress(Exception):
                await process.kill_tree(self._proc)
        await self._on_eof()

    async def _on_eof(self) -> None:
        self._exited = True
        proc = self._proc
        rc: int | None = None
        if proc is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(proc.wait()), 2.0)
            rc = proc.returncode
        err = ServerNotRunning(f"{self.name} exited (code {rc})")
        for fut in self._futures.values():
            if not fut.done():
                fut.set_exception(err)
        self._futures.clear()
        self._fail_ready(err)
        if not self._stopping:
            tail = "\n".join(self._stderr)
            message = f"exited with code {rc}" + (f"\n{tail}" if tail else "")
            try:
                self.hooks.on_exit(self, rc, message)
            except Exception:
                log.exception("%s: on_exit hook failed", self.name)

    async def _drain_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            async for batch in process.iter_lines(self._proc.stderr):
                for raw in batch:
                    line = raw.decode("utf-8", "replace")
                    self._stderr.append(line)
                    log.debug("%s stderr: %s", self.name, line)
        except OSError, ValueError:
            pass

    def _dispatch(self, ev: jsonrpc.Event) -> None:
        match ev:
            case jsonrpc.Response(id=rid, result=result):
                fut = self._futures.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.set_result(result)
            case jsonrpc.ErrorResponse(id=rid, error=error):
                fut = self._futures.pop(rid, None)
                if fut is not None and not fut.done():
                    fut.set_exception(error)
            case jsonrpc.Request():
                task = asyncio.create_task(self._answer(ev))
                self._incoming[ev.id] = task
            case jsonrpc.Notification(method="$/cancelRequest", params=params):
                rid = params.get("id") if isinstance(params, dict) else None
                task = self._incoming.get(rid) if isinstance(rid, (int, str)) else None
                if task is not None:
                    task.cancel()
            case jsonrpc.Notification(method=method, params=params):
                try:
                    self.hooks.on_notification(self, method, params)
                except Exception:
                    log.exception("%s: handling %s failed", self.name, method)
            case jsonrpc.ProtocolError(message=message):
                log.warning("%s: protocol error: %s", self.name, message)

    async def _answer(self, req: jsonrpc.Request) -> None:
        try:
            result = await self._handle_request(req.method, req.params)
        except jsonrpc.ResponseError as e:
            self._conn.send_error(req.id, e.code, e.message, e.data)
        except asyncio.CancelledError:
            if not self._exited:
                self._conn.send_error(req.id, T.LSPErrorCodes.RequestCancelled, "cancelled")
        except Exception as e:
            log.exception("%s: answering %s failed", self.name, req.method)
            self._conn.send_error(req.id, jsonrpc.ErrorCode.INTERNAL_ERROR, str(e))
        else:
            self._conn.send_response(req.id, result)
        finally:
            self._incoming.pop(req.id, None)
            self._flush()

    async def _handle_request(self, method: str, params: Any) -> Any:
        if method == "workspace/configuration":
            cfg = cast(T.ConfigurationParams, params if isinstance(params, dict) else {"items": []})
            return [lookup_section(self.settings, it.get("section")) for it in cfg["items"]]
        if method == "client/registerCapability":
            reg: T.RegistrationParams = params
            for r in reg.get("registrations") or []:
                self.registrations[r["id"]] = r
                log.debug("%s: registered %s (%s)", self.name, r["method"], r["id"])
            return None
        if method == "client/unregisterCapability":
            unreg: T.UnregistrationParams = params
            # The spec's field name has a typo; accept the corrected spelling too.
            items = unreg.get("unregisterations") or params.get("unregistrations") or []
            for u in items:
                self.registrations.pop(u["id"], None)
            return None
        if method == "window/workDoneProgress/create":
            return None
        if method == "workspace/workspaceFolders":
            return None if self.single_file else caps_mod.workspace_folders(self.root)
        return await self.hooks.on_request(self, method, params)


def _consume_exception(fut: asyncio.Future[bool]) -> None:
    if not fut.cancelled():
        fut.exception()  # mark retrieved: a failed start is reported elsewhere
