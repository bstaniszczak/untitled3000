"""DebugAdapterClient transport mechanics (characterisation): the pending-request map on a
crash, timeouts and ``cancel``, stop, reverse requests, and the TCP transport against a tiny
in-test adapter."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest
from dap_helpers import FAKE_ADAPTER, commands, read_log

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.services import process
from untitled3000.services.dap.adapters import AdapterCommand, AdapterSocket
from untitled3000.services.dap.client import AdapterNotRunning, DebugAdapterClient

TIMEOUT = 20


class Hooks:
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self.exits: list[tuple[int | None, str]] = []
        self.alive_at_exit: list[bool] = []
        self.client: DebugAdapterClient | None = None
        self.answer: Callable[[str, Any], Any] = lambda command, arguments: {"ok": command}

    def on_event(self, event: str, body: Any) -> None:
        self.events.append((event, body))

    async def on_reverse_request(self, command: str, arguments: Any) -> Any:
        return self.answer(command, arguments)

    def on_exit(self, returncode: int | None, message: str) -> None:
        c = self.client
        proc = c._proc if c is not None else None  # pyright: ignore[reportPrivateUsage]
        self.alive_at_exit.append(proc is not None and proc.returncode is None)
        self.exits.append((returncode, message))


def _run[R](runtime: AsyncRuntime, coro: Coroutine[Any, Any, R]) -> R:
    return runtime.submit(coro).result(TIMEOUT)


async def _until(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


def _fake(tmp_path: Path, hooks: Hooks, **cfg: Any) -> DebugAdapterClient:
    cfg.setdefault("log", str(tmp_path / "fake.jsonl"))
    path = tmp_path / "fake.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    target = AdapterCommand((sys.executable, str(FAKE_ADAPTER), str(path)))
    c = DebugAdapterClient("fake", target, hooks)
    hooks.client = c
    return c


# == stdio ====================================================================================
def test_crash_fails_pending_requests_and_reports_the_stderr_tail(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    hooks = Hooks()
    c = _fake(tmp_path, hooks, crash_on="threads")

    async def scenario() -> None:
        await c.start()
        assert c.running and c.pid is not None and c.returncode is None
        caps = await c.request("initialize", {"adapterID": "fake"}, timeout=10)
        assert isinstance(caps, dict)
        with pytest.raises(AdapterNotRunning, match=r"^fake: debug adapter exited \(code 5\)$"):
            await c.request("threads", timeout=10)
        assert await c.wait_closed(0)
        assert not c.running
        with pytest.raises(AdapterNotRunning, match="is not running"):
            await c.request("threads", timeout=1)
        await c.stop()

    _run(runtime, scenario())
    assert c.returncode == 5
    assert hooks.exits == [(5, "debug adapter exited (code 5)\ncrash")]
    assert c.stderr_tail == ["crash"]


def test_timeout_sends_cancel_only_when_the_adapter_supports_it(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    hooks = Hooks()
    c = _fake(tmp_path, hooks, slow={"evaluate": 3})
    log = tmp_path / "fake.jsonl"

    async def scenario() -> None:
        await c.start()
        await c.request("initialize", {"adapterID": "fake"}, timeout=10)
        with pytest.raises(TimeoutError):
            await c.request("evaluate", {"expression": "a"}, timeout=0.2)
        await asyncio.sleep(0.2)
        assert "cancel" not in commands(log)
        c.supports_cancel = True
        with pytest.raises(TimeoutError):
            await c.request("evaluate", {"expression": "b"}, timeout=0.2)
        task = asyncio.create_task(c.request("evaluate", {"expression": "c"}, timeout=None))
        await _until(lambda: commands(log).count("evaluate") == 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await _until(lambda: commands(log).count("cancel") == 2)
        # the late answers (one "cancelled", one after 3 s) are dropped; the adapter still works
        assert await c.request("threads", timeout=10) is not None
        await c.stop(timeout=0.2)

    _run(runtime, scenario())
    msgs = [m for m in read_log(log) if m.get("type") == "request"]
    evaluates = [m["seq"] for m in msgs if m["command"] == "evaluate"]
    cancels = [m["arguments"]["requestId"] for m in msgs if m["command"] == "cancel"]
    assert cancels == evaluates[1:]
    assert hooks.exits == []


def test_stop_waits_for_the_adapter_then_kills_it_without_on_exit(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    hooks = Hooks()
    c = _fake(tmp_path, hooks)

    async def scenario() -> process.Process:
        await c.start()
        proc = c._proc  # pyright: ignore[reportPrivateUsage]
        assert proc is not None
        await c.request("initialize", {"adapterID": "fake"}, timeout=10)
        await c.stop(timeout=0.2)  # the fake does not exit by itself
        assert await c.wait_closed(0)
        await c.stop()  # twice is harmless
        return proc

    proc = _run(runtime, scenario())
    assert proc.returncode is not None and c.returncode == proc.returncode
    assert hooks.exits == []


def test_an_adapter_exiting_by_itself_is_reported(runtime: AsyncRuntime, tmp_path: Path) -> None:
    hooks = Hooks()
    c = _fake(tmp_path, hooks)

    async def scenario() -> None:
        await c.start()
        await c.request("initialize", {"adapterID": "fake"}, timeout=10)
        await c.request("disconnect", {}, timeout=10)  # the fake exits with 0
        assert await c.wait_closed(10)
        await c.stop()

    _run(runtime, scenario())
    assert hooks.exits == [(0, "debug adapter exited (code 0)")]


def test_events_and_reverse_requests(runtime: AsyncRuntime, tmp_path: Path) -> None:
    hooks = Hooks()
    hooks.answer = lambda command, arguments: {"shellProcessId": 7}
    c = _fake(tmp_path, hooks, reverse_request=True, lines=3)
    log = tmp_path / "fake.jsonl"

    async def scenario() -> None:
        await c.start()
        await c.request("initialize", {"adapterID": "fake"}, timeout=10)
        launch = asyncio.create_task(c.request("launch", {"program": "x"}, timeout=10))
        await _until(lambda: ("initialized", None) in hooks.events)
        await c.request("configurationDone", timeout=10)
        await launch
        await _until(lambda: any(m.get("type") == "response" for m in read_log(log)))
        await c.stop(timeout=0.2)

    _run(runtime, scenario())
    resp = next(m for m in read_log(log) if m.get("type") == "response")
    assert resp["command"] == "runInTerminal" and resp["success"] is True
    assert resp["body"] == {"shellProcessId": 7}
    assert "terminated" in [e for e, _ in hooks.events]


def test_reader_failure_ends_the_connection_but_leaves_the_process_to_stop(
    runtime: AsyncRuntime, tmp_path: Path
) -> None:
    """Unlike LanguageClient, a reader failure does not kill the adapter by itself: it is
    reported like an exit (the session then stops the client, which kills the tree)."""
    hooks = Hooks()
    c = _fake(tmp_path, hooks)

    async def scenario() -> process.Process:
        await c.start()
        proc = c._proc  # pyright: ignore[reportPrivateUsage]
        assert proc is not None

        def broken(data: bytes) -> list[Any]:
            raise RuntimeError("reader bug")

        c._conn.receive = broken  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(AdapterNotRunning):
            await c.request("initialize", {"adapterID": "fake"}, timeout=10)
        await _until(lambda: bool(hooks.exits))
        await c.stop(timeout=0.2)
        return proc

    proc = _run(runtime, scenario())
    assert hooks.alive_at_exit == [True]
    assert proc.returncode is not None  # stop() killed it


def test_stop_while_spawning_kills_the_new_process(
    runtime: AsyncRuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.services.dap import client as client_mod

    spawned: list[process.Process] = []
    real_spawn = process.spawn

    async def slow_spawn(*args: Any, **kw: Any) -> process.Process:
        proc = await real_spawn(*args, **kw)
        spawned.append(proc)
        await asyncio.sleep(0.3)  # stop() runs meanwhile
        return proc

    monkeypatch.setattr(client_mod.process, "spawn", slow_spawn)
    hooks = Hooks()
    c = _fake(tmp_path, hooks)

    async def scenario() -> None:
        start = asyncio.create_task(c.start())
        await _until(lambda: bool(spawned))
        await c.stop()
        with pytest.raises(AdapterNotRunning, match="stopped while starting"):
            await start
        assert await c.wait_closed(0)
        assert not c.running and c.pid is None

    _run(runtime, scenario())
    assert spawned[0].returncode is not None and c.returncode == spawned[0].returncode
    assert hooks.exits == []


# == TCP ======================================================================================
class TinyAdapter:
    """A listening DAP adapter (own framing): answers every request with success and its
    arguments as the body; ``bye`` closes the connection without answering."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.received: list[dict[str, Any]] = []
        self.port = 0

    async def start(self, port: int = 0) -> None:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        seq = 0
        try:
            while True:
                header = await reader.readuntil(b"\r\n\r\n")
                length = int(header.split(b":")[1].strip().split(b"\r\n")[0])
                msg = json.loads(await reader.readexactly(length))
                self.received.append(msg)
                if msg.get("command") == "bye":
                    break
                seq += 1
                resp = {
                    "seq": seq,
                    "type": "response",
                    "request_seq": msg["seq"],
                    "command": msg["command"],
                    "success": True,
                    "body": msg.get("arguments"),
                }
                body = json.dumps(resp).encode()
                writer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
                await writer.drain()
        except asyncio.IncompleteReadError, ConnectionError:
            pass
        finally:
            writer.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_tcp_round_trip_and_the_adapter_closing_the_connection(runtime: AsyncRuntime) -> None:
    hooks = Hooks()
    tiny = TinyAdapter()

    async def scenario() -> None:
        await tiny.start()
        c = DebugAdapterClient("tcp", AdapterSocket("127.0.0.1", tiny.port), hooks)
        hooks.client = c
        await c.start()
        assert c.running and c.pid is None
        assert await c.request("initialize", {"x": 1}, timeout=10) == {"x": 1}
        with pytest.raises(AdapterNotRunning, match=r"^tcp: debug adapter closed the connection$"):
            await c.request("bye", timeout=10)
        assert await c.wait_closed(5)
        assert c.returncode is None
        await c.stop()
        await tiny.close()

    _run(runtime, scenario())
    assert hooks.exits == [(None, "debug adapter closed the connection")]
    assert hooks.alive_at_exit == [False]


def test_tcp_connect_retries_until_the_adapter_listens(runtime: AsyncRuntime) -> None:
    hooks = Hooks()
    tiny = TinyAdapter()
    port = _free_port()

    async def scenario() -> None:
        c = DebugAdapterClient("tcp", AdapterSocket("127.0.0.1", port, 10.0), hooks)
        start = asyncio.create_task(c.start())
        await asyncio.sleep(0.4)
        assert not start.done()
        await tiny.start(port)
        await start
        assert await c.request("threads", timeout=10) is None
        await c.stop(timeout=0.2)
        await tiny.close()

    _run(runtime, scenario())
    assert hooks.exits == []


def test_tcp_connect_gives_up_after_the_timeout(runtime: AsyncRuntime) -> None:
    port = _free_port()
    c = DebugAdapterClient("tcp", AdapterSocket("127.0.0.1", port, 0.3), Hooks())
    with pytest.raises(OSError, match=rf"cannot connect to the debug adapter at 127.0.0.1:{port}"):
        _run(runtime, c.start())
    assert not c.running


def test_tcp_stop_while_connecting_closes_the_new_connection(runtime: AsyncRuntime) -> None:
    hooks = Hooks()
    tiny = TinyAdapter()
    port = _free_port()

    async def scenario() -> None:
        c = DebugAdapterClient("tcp", AdapterSocket("127.0.0.1", port, 10.0), hooks)
        start = asyncio.create_task(c.start())
        await asyncio.sleep(0.3)
        await c.stop()
        await tiny.start(port)
        with pytest.raises(AdapterNotRunning, match="stopped while connecting"):
            await start
        assert not c.running
        await tiny.close()

    _run(runtime, scenario())
    assert hooks.exits == []
