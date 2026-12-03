"""LanguageClient lifecycle edge cases against the fake server (real processes)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.services import process
from untitled3000.services.lsp import client as client_mod
from untitled3000.services.lsp.client import LanguageClient, ServerNotRunning
from untitled3000.services.lsp.servers import ServerSpec

TIMEOUT = 15


class Hooks:
    def __init__(self) -> None:
        self.exits: list[tuple[int | None, str]] = []
        self.alive_at_exit: list[bool] = []
        self.client: LanguageClient | None = None

    def on_spawned(self, client: LanguageClient) -> None:
        pass

    def on_ready(self, client: LanguageClient) -> None:
        pass

    def on_notification(self, client: LanguageClient, method: str, params: Any) -> None:
        pass

    async def on_request(self, client: LanguageClient, method: str, params: Any) -> Any:
        return None

    def on_exit(self, client: LanguageClient, returncode: int | None, message: str) -> None:
        proc = client._proc  # pyright: ignore[reportPrivateUsage]
        self.alive_at_exit.append(proc is not None and proc.returncode is None)
        self.exits.append((returncode, message))


def test_stop_while_spawning_leaves_no_process(
    runtime: AsyncRuntime,
    fake_spec: Callable[..., ServerSpec],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = fake_spec()
    spawned: list[process.Process] = []
    real_spawn = process.spawn

    async def slow_spawn(*args: Any, **kw: Any) -> process.Process:
        proc = await real_spawn(*args, **kw)
        spawned.append(proc)
        await asyncio.sleep(0.5)  # stop() runs meanwhile
        return proc

    monkeypatch.setattr(client_mod.process, "spawn", slow_spawn)
    hooks = Hooks()
    c = LanguageClient(spec, list(spec.command), tmp_path, hooks)

    async def scenario() -> None:
        start = asyncio.create_task(c.start())
        while not spawned:
            await asyncio.sleep(0.01)
        await c.stop()  # before: a no-op here, the server then ran until the app exited
        with pytest.raises(ServerNotRunning):
            await start
        assert not await c.wait_ready()

    runtime.submit(scenario()).result(TIMEOUT)
    assert spawned[0].returncode is not None
    assert hooks.exits == []  # a stop is no crash


def test_reader_failure_kills_the_process(
    runtime: AsyncRuntime,
    fake_spec: Callable[..., ServerSpec],
    tmp_path: Path,
) -> None:
    spec = fake_spec()
    hooks = Hooks()
    c = LanguageClient(spec, list(spec.command), tmp_path, hooks)

    async def scenario() -> process.Process:
        await c.start()
        proc = c._proc  # pyright: ignore[reportPrivateUsage]
        assert proc is not None

        def broken(data: bytes) -> list[Any]:
            raise RuntimeError("reader bug")

        c._conn.receive = broken  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ServerNotRunning):
            await c.request("workspace/executeCommand", {"command": "fake.log"}, timeout=10)
        for _ in range(500):
            if hooks.exits:
                break
            await asyncio.sleep(0.01)
        return proc

    proc = runtime.submit(scenario()).result(TIMEOUT)
    assert hooks.exits, "the failure is reported like an exit"
    assert hooks.alive_at_exit == [False]  # killed before the manager restarts it
    assert proc.returncode is not None


# == characterisation of the transport mechanics (pending map, timeout, cancel, stop) ==========
def _run[R](runtime: AsyncRuntime, coro: Coroutine[Any, Any, R]) -> R:
    return runtime.submit(coro).result(TIMEOUT)


async def _until(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


def test_crash_fails_pending_requests_and_reports_the_stderr_tail(
    runtime: AsyncRuntime, fake_spec: Callable[..., ServerSpec], tmp_path: Path
) -> None:
    spec = fake_spec(stderr_noise=3)
    hooks = Hooks()
    c = LanguageClient(spec, list(spec.command), tmp_path, hooks)

    async def scenario() -> None:
        await c.start()
        assert c.running and c.pid is not None
        await _until(lambda: len(c.stderr_tail) == 3)
        with pytest.raises(ServerNotRunning, match=r"^fake exited \(code 3\)$"):
            await c.request("workspace/executeCommand", {"command": "fake.crash"}, timeout=10)
        await _until(lambda: bool(hooks.exits))
        assert not c.running
        assert not await c.wait_ready()
        with pytest.raises(ServerNotRunning, match="is not running"):
            await c.request("workspace/executeCommand", {"command": "fake.log"})
        with pytest.raises(ServerNotRunning, match="has exited"):
            await c._request("shutdown", None, 1.0)  # pyright: ignore[reportPrivateUsage]
        c.notify("workspace/didChangeConfiguration", {"settings": {}})  # dropped, no error
        await c.stop()

    _run(runtime, scenario())
    assert len(hooks.exits) == 1
    rc, message = hooks.exits[0]
    assert rc == 3
    assert message.startswith("exited with code 3\nnoise 0 ")
    assert message.splitlines()[-1].startswith("noise 2 ")


def test_timeout_and_cancel_send_cancel_request_and_drop_the_late_answer(
    runtime: AsyncRuntime, fake_spec: Callable[..., ServerSpec], tmp_path: Path
) -> None:
    from lsp_helpers import read_log

    spec = fake_spec()
    c = LanguageClient(spec, list(spec.command), tmp_path, Hooks())
    uri = "file:///slow.py"
    hover = {"textDocument": {"uri": uri}, "position": {"line": 0, "character": 1}}

    async def scenario() -> None:
        await c.start()
        c.notify(
            "textDocument/didOpen",
            {"textDocument": {"uri": uri, "languageId": "python", "version": 1, "text": "slow\n"}},
        )
        with pytest.raises(TimeoutError):
            await c.request("textDocument/hover", hover, timeout=0.3)
        task = asyncio.create_task(c.request("textDocument/hover", hover))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # the late "cancelled" answers are dropped; the server still works
        res = await c.request("workspace/executeCommand", {"command": "fake.log"}, timeout=10)
        assert res == "logged"
        await c.stop()

    _run(runtime, scenario())
    log = read_log(tmp_path / "fake.jsonl")
    hovers = [m["id"] for m in log if m.get("method") == "textDocument/hover"]
    cancels = [m["params"]["id"] for m in log if m.get("method") == "$/cancelRequest"]
    assert len(hovers) == 2 and cancels == hovers


def test_stop_is_shutdown_then_exit_and_no_crash(
    runtime: AsyncRuntime, fake_spec: Callable[..., ServerSpec], tmp_path: Path
) -> None:
    from lsp_helpers import read_log

    spec = fake_spec()
    hooks = Hooks()
    c = LanguageClient(spec, list(spec.command), tmp_path, hooks)

    async def scenario() -> process.Process:
        await c.start()
        proc = c._proc  # pyright: ignore[reportPrivateUsage]
        assert proc is not None
        await c.stop()
        assert not c.running
        await c.stop()  # twice is harmless
        return proc

    proc = _run(runtime, scenario())
    assert proc.returncode == 0  # it exited by itself after "exit"
    assert hooks.exits == []
    methods = [m.get("method") for m in read_log(tmp_path / "fake.jsonl")]
    assert methods[-2:] == ["shutdown", "exit"]


def test_stop_while_initializing_fails_the_start_without_on_exit(
    runtime: AsyncRuntime, fake_spec: Callable[..., ServerSpec], tmp_path: Path
) -> None:
    spec = fake_spec(init_delay=5)
    hooks = Hooks()
    c = LanguageClient(spec, list(spec.command), tmp_path, hooks)

    async def scenario() -> process.Process:
        start = asyncio.create_task(c.start())
        await _until(lambda: c.pid is not None)
        proc = c._proc  # pyright: ignore[reportPrivateUsage]
        assert proc is not None
        waiter = asyncio.create_task(c.wait_ready())
        await c.stop()
        with pytest.raises(ServerNotRunning, match=r"^fake exited \(code "):
            await start
        assert await waiter is False
        return proc

    proc = _run(runtime, scenario())
    assert proc.returncode is not None
    assert hooks.exits == []


def test_server_requests_are_answered_and_errors_become_error_responses(
    runtime: AsyncRuntime, fake_spec: Callable[..., ServerSpec], tmp_path: Path
) -> None:
    """Built-in answers, hook answers and a hook failure (→ an error response)."""
    spec = fake_spec(settings={"a": {"b": 1}})

    class Failing(Hooks):
        async def on_request(self, client: LanguageClient, method: str, params: Any) -> Any:
            raise RuntimeError("boom")

    c = LanguageClient(spec, list(spec.command), tmp_path, Failing())

    async def scenario() -> tuple[Any, Any]:
        await c.start()
        cfg = await c.request(
            "workspace/executeCommand",
            {"command": "fake.configuration", "arguments": ["a.b", "x"]},
            timeout=10,
        )
        unknown = await c.request(
            "workspace/executeCommand", {"command": "fake.unknownRequest"}, timeout=10
        )
        await c.stop()
        return cfg, unknown

    cfg, unknown = _run(runtime, scenario())
    assert cfg == [1, None]
    assert unknown == {"error": {"code": -32603, "message": "boom"}}


def test_single_file_mode_sends_no_workspace(
    runtime: AsyncRuntime, fake_spec: Callable[..., ServerSpec], tmp_path: Path
) -> None:
    """W-20: servers of a loose file in a broad folder (home) get no workspace to index."""
    from untitled3000.services.lsp.capabilities import initialize_params
    from untitled3000.services.lsp.uris import path_to_uri

    params = initialize_params(tmp_path, single_file=True)
    assert params.get("rootUri", "") is None and params.get("workspaceFolders", "") is None
    params = initialize_params(tmp_path)
    assert params.get("rootUri") == path_to_uri(tmp_path)
    spec = fake_spec()
    single = LanguageClient(spec, list(spec.command), tmp_path, Hooks(), single_file=True)
    normal = LanguageClient(spec, list(spec.command), tmp_path, Hooks())

    async def folders(c: LanguageClient) -> Any:
        return await c._handle_request("workspace/workspaceFolders", None)  # pyright: ignore[reportPrivateUsage]

    assert runtime.submit(folders(single)).result(TIMEOUT) is None
    assert runtime.submit(folders(normal)).result(TIMEOUT)[0]["uri"] == path_to_uri(tmp_path)
