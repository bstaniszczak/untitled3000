"""RepoHub's running operations without windows: a ``ManualDispatcher`` + a real
``AsyncRuntime`` and a stand-in application (``ui/git/hub.py``)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from untitled3000.core.async_bridge import AsyncRuntime, ManualDispatcher
from untitled3000.ui.git.hub import RepoHub, RepoState


@pytest.fixture(scope="module")
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("test-git-hub").start()
    yield rt
    rt.shutdown()


def make_hub(runtime: AsyncRuntime) -> tuple[RepoHub, RepoState, ManualDispatcher]:
    disp = ManualDispatcher()
    app = SimpleNamespace(
        runtime=runtime,
        dispatcher=disp,
        settings=SimpleNamespace(get=lambda key, default=None: default),
        windows=[],
        show_error=lambda msg: None,
        flash=lambda msg: None,
    )
    hub = RepoHub(cast(Any, app))
    repo = SimpleNamespace(root=Path.cwd())
    st = RepoState(hub, cast(Any, repo))
    return hub, st, disp


def settle(disp: ManualDispatcher, until: Callable[[], bool], timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        disp.run_pending()
        if until():
            return
        time.sleep(0.002)
    raise AssertionError("condition not reached")


def test_parallel_operations_keep_their_own_busy_label_and_cancel(
    runtime: AsyncRuntime,
) -> None:
    # busy / op_future were single fields: the first operation to finish cleared the
    # label of the other, and Cancel could hit the wrong one
    hub, st, disp = make_hub(runtime)
    gate_fetch, gate_commit = asyncio.Event(), asyncio.Event()

    async def wait(gate: asyncio.Event) -> str:
        await gate.wait()
        return "ok"

    commit_done: list[str] = []
    hub.run(st, wait(gate_fetch), label="Fetching…", cancellable=True, refresh=False)
    hub.run(st, wait(gate_commit), label="Committing…", refresh=False, on_done=commit_done.append)
    assert st.busy == "Committing…" and st.running("Fetching…")
    fetch_future = st.op_future
    assert fetch_future is not None  # the commit is not cancellable: Cancel = the fetch
    runtime.loop.call_soon_threadsafe(gate_commit.set)
    settle(disp, lambda: commit_done == ["ok"])
    assert st.busy == "Fetching…" and st.op_future is fetch_future
    hub.cancel(st)
    assert st.busy is None and st.op_future is None and not st.ops
    assert fetch_future.cancelled()
