"""LanguageClient lifecycle edge cases against the fake server (real processes)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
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
