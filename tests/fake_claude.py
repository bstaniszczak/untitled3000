"""A fake Claude Code for the bridge tests: a WebSocket client speaking the IDE protocol
(MCP JSON-RPC) on its own asyncio loop thread, with a blocking and a future-based API.

GUI tests must keep the wx loop running while a tool call waits for the editor, so they
use :meth:`FakeClaude.request` (a ``concurrent.futures.Future``) and ``pump`` until done;
service tests may use the blocking :meth:`FakeClaude.call`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import itertools
import json
import queue
import threading
from collections.abc import Callable, Hashable
from typing import Any

from untitled3000.core.wsl_env import WslNetwork


class _Loop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro: Any, timeout: float = 10.0) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def submit(self, coro: Any) -> concurrent.futures.Future[Any]:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)


class FakeClaude:
    """``connect(port, token)`` then ``initialize()``, ``call(tool, args)`` …"""

    def __init__(self) -> None:
        self._io = _Loop()
        self.ws: Any = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.notifications: queue.Queue[dict[str, Any]] = queue.Queue()
        self.received: list[dict[str, Any]] = []
        self._reader: concurrent.futures.Future[Any] | None = None

    # -- connection -------------------------------------------------------------------------
    def connect(
        self,
        port: int,
        token: str | None,
        *,
        host: str = "127.0.0.1",
        timeout: float = 5.0,
        subprotocol: str | None = "mcp",
    ) -> None:
        """Open the WebSocket like Claude Code 2.1.332 (``/``, subprotocol ``mcp``, the
        auth header); raises ``websockets.InvalidStatus`` when refused."""
        from websockets.asyncio.client import connect
        from websockets.typing import Subprotocol

        headers = {"X-Claude-Code-Ide-Authorization": token} if token is not None else {}
        offered = [Subprotocol(subprotocol)] if subprotocol else None

        async def go() -> None:
            self.ws = await connect(
                f"ws://{host}:{port}/",
                additional_headers=headers,
                subprotocols=offered,
                max_size=None,
            )

        self._io.run(go(), timeout)
        self._reader = self._io.submit(self._read())

    async def _read(self) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                self.received.append(msg)
                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                else:
                    self.notifications.put(msg)
        except ConnectionClosed:
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("closed"))

    def close(self) -> None:
        """Close the connection and the client's loop (idempotent)."""
        ws, self.ws = self.ws, None
        if self._io.loop.is_closed() or not self._io.thread.is_alive():
            return
        if ws is not None:
            with _suppress():
                self._io.run(ws.close(), 5)
        self._io.close()

    @property
    def closed(self) -> bool:
        return self._reader is not None and self._reader.done()

    # -- messages ---------------------------------------------------------------------------
    def send_raw(self, text: str) -> None:
        self._io.run(self.ws.send(text))

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self.send_raw(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}))

    def request(
        self, method: str, params: dict[str, Any] | None = None
    ) -> concurrent.futures.Future[dict[str, Any]]:
        """Send a request; the future resolves to the whole response message."""
        msg_id = next(self._ids)

        async def go() -> dict[str, Any]:
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._pending[msg_id] = fut
            await self.ws.send(
                json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
            )
            return await fut

        return self._io.submit(go())

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10) -> Any:
        return self.request(method, params).result(timeout)

    def initialize(self) -> dict[str, Any]:
        r = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {"roots": {}},
                "clientInfo": {"name": "claude-code", "version": "2.1.332"},
            },
        )
        self.notify("notifications/initialized")
        self.notify("ide_connected", {"pid": 4242})
        return r

    def call_async(
        self, tool: str, arguments: dict[str, Any] | None = None
    ) -> concurrent.futures.Future[dict[str, Any]]:
        return self.request("tools/call", {"name": tool, "arguments": arguments or {}})

    def call(self, tool: str, arguments: dict[str, Any] | None = None, timeout: float = 10) -> Any:
        return self.call_async(tool, arguments).result(timeout)

    def next_notification(self, method: str, timeout: float = 5.0) -> dict[str, Any]:
        while True:
            msg = self.notifications.get(timeout=timeout)
            if msg.get("method") == method:
                return msg

    def drain_notifications(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            try:
                out.append(self.notifications.get_nowait())
            except queue.Empty:
                return out


def text_of(response: dict[str, Any], index: int = 0) -> str:
    """The text of a tool result's ``content[index]``."""
    return response["result"]["content"][index]["text"]


def json_of(response: dict[str, Any]) -> Any:
    return json.loads(text_of(response))


class _suppress:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> bool:
        return True


class ThreadDispatcher:
    """A Dispatcher whose "GUI thread" is one worker thread (service tests without wx)."""

    def __init__(self) -> None:
        self._q: queue.Queue[Callable[[], None] | None] = queue.Queue()
        self._latest: dict[Hashable, Callable[[], None]] = {}
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while True:
            fn = self._q.get()
            if fn is None:
                return
            try:
                fn()
            except Exception:  # pragma: no cover - surfaced by the test's assertions
                import traceback

                traceback.print_exc()

    def post(self, fn: Callable[[], None]) -> None:
        self._q.put(fn)

    def post_latest(self, key: Hashable, fn: Callable[[], None]) -> None:
        self._q.put(fn)

    def call_later(self, delay: float, fn: Callable[[], None]) -> Any:
        t = threading.Timer(delay, lambda: self.post(fn))
        t.daemon = True
        t.start()
        return t

    def is_gui_thread(self) -> bool:
        return threading.current_thread() is self.thread

    def run(self, fn: Callable[[], Any], timeout: float = 5.0) -> Any:
        """Run ``fn`` on the dispatcher thread and wait for its result."""
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()

        def go() -> None:
            try:
                fut.set_result(fn())
            except BaseException as e:
                fut.set_exception(e)

        self.post(go)
        return fut.result(timeout)

    def close(self) -> None:
        self._q.put(None)
        self.thread.join(2)


class FakeEnvironment:
    """``services.wsl_env.WslEnvironment`` with scripted results (no wsl.exe)."""

    def __init__(self, net: WslNetwork) -> None:
        self.net = net
        self.detected: list[tuple[str, bool]] = []
        self.cache: dict[str, WslNetwork] = {}

    def cached(self, distro: str) -> WslNetwork | None:
        return self.cache.get(distro.casefold())

    async def detect(self, distro: str, *, boot: bool = False) -> WslNetwork:
        self.detected.append((distro, boot))
        if self.net.ok:
            self.cache[distro.casefold()] = self.net
        return self.net
