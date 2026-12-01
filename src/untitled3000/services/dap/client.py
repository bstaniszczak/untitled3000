"""One debug adapter connection: process (stdio) or socket, request futures, events, exit.

:class:`DebugAdapterClient` runs on the async loop only (not thread-safe; a
:class:`~untitled3000.services.dap.session.DebugSession` is its only user). Two transports:

* :class:`~untitled3000.services.dap.adapters.AdapterCommand` — spawn the adapter with
  :func:`untitled3000.services.process.spawn` (no console window, job object: the adapter's
  tree — debugpy's launcher and the debuggee — dies with it) and speak DAP over its
  stdin/stdout; stderr is drained into the log (a short tail is kept for crash messages);
* :class:`~untitled3000.services.dap.adapters.AdapterSocket` — connect over TCP to an adapter
  that is already listening (``debugpy --listen``), retrying while it starts up.

Bytes go through :class:`~untitled3000.services.dap.protocol.DapConnection`; events and
reverse requests go to :class:`AdapterHooks`.

Requests: :meth:`DebugAdapterClient.request` returns the response ``body``; a failed response
raises :class:`~untitled3000.services.dap.protocol.DapError`, a timeout ``TimeoutError``, a
dead adapter :class:`AdapterNotRunning`. Cancelling the awaiting task (or the timeout) forgets
the request and, when the adapter supports it, sends DAP ``cancel``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from typing import Any, Protocol

from untitled3000.services import process
from untitled3000.services.dap import protocol
from untitled3000.services.dap.adapters import AdapterCommand, AdapterSocket

log = logging.getLogger(__name__)

STDERR_TAIL = 20
CONNECT_RETRY = 0.1  # s between TCP connection attempts


class AdapterHooks(Protocol):
    def on_event(self, event: str, body: Any) -> None: ...

    async def on_reverse_request(self, command: str, arguments: Any) -> Any:
        """Answer a reverse request (its response body) or raise ``protocol.DapError``."""
        ...

    def on_exit(self, returncode: int | None, message: str) -> None:
        """The connection ended (EOF) without :meth:`DebugAdapterClient.stop`."""
        ...


class AdapterNotRunning(ConnectionError):
    pass


class DebugAdapterClient:
    def __init__(
        self, name: str, target: AdapterCommand | AdapterSocket, hooks: AdapterHooks
    ) -> None:
        self.name = name
        self.target = target
        self.hooks = hooks
        self.supports_cancel = False  # set from the adapter's capabilities
        self.pid: int | None = None  # adapter process (None for a socket)
        self.returncode: int | None = None
        self._conn = protocol.DapConnection()
        self._proc: process.Process | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._futures: dict[int, asyncio.Future[Any]] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._incoming: set[asyncio.Task[None]] = set()
        self._stderr: deque[str] = deque(maxlen=STDERR_TAIL)
        self._exited = False
        self._stopping = False
        self._eof: asyncio.Event | None = None

    @property
    def running(self) -> bool:
        return self._reader is not None and not self._exited

    @property
    def stderr_tail(self) -> list[str]:
        return list(self._stderr)

    # -- lifecycle -------------------------------------------------------------------------
    async def start(self) -> None:
        """Spawn / connect. Raises ``OSError`` if the adapter cannot be reached, and
        :class:`AdapterNotRunning` when :meth:`stop` came while it was being spawned /
        connected (the new process is killed at once: Stop during start must not leave a
        debuggee without a debugger)."""
        self._eof = asyncio.Event()
        if isinstance(self.target, AdapterSocket):
            reader, writer = await _connect(self.target)
            if self._stopping:
                writer.close()
                raise AdapterNotRunning(f"{self.name}: stopped while connecting")
            self._reader, self._writer = reader, writer
            self._tasks = [asyncio.create_task(self._read_loop(), name=f"dap-{self.name}-tcp")]
            return
        proc = await process.spawn(
            self.target.argv,
            cwd=self.target.cwd,
            env=self.target.env,
            stdin=True,
            stdout=True,
            stderr=True,
        )
        if self._stopping:
            await process.kill_tree(proc)
            self.returncode = proc.returncode
            self._eof.set()
            raise AdapterNotRunning(f"{self.name}: stopped while starting")
        self._proc = proc
        self.pid = self._proc.pid
        self._reader = self._proc.stdout
        self._tasks = [
            asyncio.create_task(self._read_loop(), name=f"dap-{self.name}-stdout"),
            asyncio.create_task(self._drain_stderr(), name=f"dap-{self.name}-stderr"),
        ]

    async def wait_closed(self, timeout: float | None = None) -> bool:
        """Wait until the adapter closed its end (it exited). True if it did in time."""
        if self._eof is None:
            return True
        try:
            async with asyncio.timeout(timeout):
                await self._eof.wait()
        except TimeoutError:
            return False
        return True

    async def stop(self, timeout: float = 2.0) -> None:
        """Wait up to ``timeout`` for the adapter to close by itself, then kill its tree
        (process) or close the connection (socket)."""
        self._stopping = True
        if self._reader is None:
            return
        if not self._exited:
            await self.wait_closed(timeout)
        if self._proc is not None:
            await process.kill_tree(self._proc)
            self.returncode = self._proc.returncode
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._writer.wait_closed(), 1.0)
        for t in self._tasks:
            if not t.done():
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(t), 1.0)
            if not t.done():
                t.cancel()
        for t in list(self._incoming):
            t.cancel()

    # -- requests --------------------------------------------------------------------------
    async def request(self, command: str, arguments: Any = None, *, timeout: float | None) -> Any:
        if self._exited or self._reader is None:
            raise AdapterNotRunning(f"{self.name}: debug adapter is not running")
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        seq = self._conn.send_request(command, arguments)
        self._futures[seq] = fut
        self._flush()
        try:
            if timeout is None:
                return await fut
            async with asyncio.timeout(timeout):
                return await fut
        except BaseException:
            if self._futures.pop(seq, None) is not None:
                self._conn.forget(seq)
                if self.supports_cancel and not self._exited and command != "cancel":
                    cseq = self._conn.send_request("cancel", {"requestId": seq})
                    self._conn.forget(cseq)  # fire and forget
                self._flush()
            raise

    def _flush(self) -> None:
        data = self._conn.data_to_send()
        if not data or self._exited:
            return
        stream = (
            self._writer
            if self._writer is not None
            else (self._proc.stdin if self._proc is not None else None)
        )
        if stream is None:
            return
        try:
            if stream.is_closing():
                return
            stream.write(data)
        except (OSError, RuntimeError) as e:
            log.debug("%s: write failed: %r", self.name, e)

    # -- receiving -------------------------------------------------------------------------
    async def _read_loop(self) -> None:
        reader = self._reader
        assert reader is not None
        try:
            while True:
                data = await reader.read(process.CHUNK_SIZE)
                if not data:
                    break
                for msg in self._conn.receive(data):
                    self._dispatch(msg)
                self._flush()
        except asyncio.CancelledError:
            raise
        except ConnectionError as e:
            log.debug("%s: connection lost: %r", self.name, e)
        except Exception:
            log.exception("%s: reader failed", self.name)
        await self._on_eof()

    async def _on_eof(self) -> None:
        self._exited = True
        proc = self._proc
        if proc is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(proc.wait()), 2.0)
            self.returncode = proc.returncode
        what = f"exited (code {self.returncode})" if proc is not None else "closed the connection"
        err = AdapterNotRunning(f"{self.name}: debug adapter {what}")
        for fut in self._futures.values():
            if not fut.done():
                fut.set_exception(err)
        self._futures.clear()
        if self._eof is not None:
            self._eof.set()
        if not self._stopping:
            tail = "\n".join(self._stderr)
            message = f"debug adapter {what}" + (f"\n{tail}" if tail else "")
            try:
                self.hooks.on_exit(self.returncode, message)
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

    def _dispatch(self, msg: protocol.Message) -> None:
        match msg:
            case protocol.Response(request_seq=seq, body=body):
                fut = self._futures.pop(seq, None)
                if fut is not None and not fut.done():
                    fut.set_result(body)
            case protocol.ErrorResponse(request_seq=seq, error=error):
                fut = self._futures.pop(seq, None)
                if fut is not None and not fut.done():
                    fut.set_exception(error)
            case protocol.Event(event=event, body=body):
                try:
                    self.hooks.on_event(event, body)
                except Exception:
                    log.exception("%s: handling event %s failed", self.name, event)
            case protocol.ReverseRequest():
                task = asyncio.create_task(self._answer(msg))
                self._incoming.add(task)
                task.add_done_callback(self._incoming.discard)
            case protocol.ProtocolError(message=message):
                log.warning("%s: protocol error: %s", self.name, message)

    async def _answer(self, req: protocol.ReverseRequest) -> None:
        try:
            body = await self.hooks.on_reverse_request(req.command, req.arguments)
        except protocol.DapError as e:
            self._conn.respond(req, error=e.message)
        except asyncio.CancelledError:
            if not self._exited:
                self._conn.respond(req, error="cancelled")
                self._flush()
            raise
        except Exception as e:
            log.exception("%s: answering %s failed", self.name, req.command)
            self._conn.respond(req, error=str(e) or type(e).__name__)
        else:
            self._conn.respond(req, body)
        self._flush()


async def _connect(target: AdapterSocket) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """``open_connection`` with retries for ``target.connect_timeout`` seconds."""
    deadline = time.monotonic() + target.connect_timeout
    while True:
        try:
            return await asyncio.open_connection(target.host, target.port, limit=1 << 20)
        except OSError as e:
            if time.monotonic() >= deadline:
                raise OSError(
                    f"cannot connect to the debug adapter at {target.host}:{target.port}: {e}"
                ) from e
            await asyncio.sleep(CONNECT_RETRY)
