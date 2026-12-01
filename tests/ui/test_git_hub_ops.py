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


class _PollRepo:
    """Counts status runs; ``fp`` is what fingerprint() answers."""

    def __init__(self) -> None:
        self.root = Path.cwd()
        self.fp: tuple[Any, ...] = ((1, 1),)
        self.statuses = 0
        self.fingerprints = 0

    def fingerprint(self) -> tuple[Any, ...]:
        self.fingerprints += 1
        return self.fp

    async def status(self, *, ignored: bool = False) -> Any:
        self.statuses += 1
        return ("status", self.statuses)

    async def merge_state(self) -> Any:
        return None


def test_poll_of_a_tree_watched_repository_checks_the_git_files_first(
    runtime: AsyncRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    # W-16: a full status (every untracked and ignored file) every 5 s even when nothing
    # happened; a tree-watched work tree reports its own changes
    from untitled3000.ui.git import hub as hub_mod

    monkeypatch.setattr(hub_mod, "tree_marks", lambda status, root: hub_mod.TreeMarks())
    hub, _st, disp = make_hub(runtime)
    repo = _PollRepo()
    st = RepoState(hub, cast(Any, repo))
    hub.refresh(st, delay=0)
    disp.advance(0.01)
    settle(disp, lambda: st.status is not None)
    assert repo.statuses == 1 and st.fingerprint == repo.fp

    def poll(watched: bool) -> None:
        st.last_refresh = 0.0  # due
        hub.poll([st], 5.0, frozenset({st.key}) if watched else frozenset())

        def idle() -> bool:
            disp.advance(0.01)  # fires the refresh a changed fingerprint schedules
            return not st._checking and not st._inflight and st._timer is None

        settle(disp, idle)

    poll(watched=True)
    assert repo.statuses == 1 and repo.fingerprints == 2  # unchanged: no status
    assert st.last_refresh > 0
    repo.fp = ((2, 1),)  # a commit / checkout / git add changed the index or HEAD
    poll(watched=True)
    assert repo.statuses == 2 and st.fingerprint == repo.fp
    poll(watched=False)  # not tree-watched (WSL, a tab's other repository): always
    assert repo.statuses == 3
    st.last_status -= hub_mod.WATCHED_FULL_POLL  # ignored files send no events: now and then
    poll(watched=True)
    assert repo.statuses == 4
