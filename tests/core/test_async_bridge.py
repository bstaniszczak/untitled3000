from __future__ import annotations

import asyncio
import threading
import time

import pytest

from untitled3000.core.async_bridge import (
    AsyncRuntime,
    DispatchQueue,
    ManualDispatcher,
    run_async,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_queue_wakes_once_per_burst() -> None:
    wakes = []
    q = DispatchQueue(lambda: wakes.append(1))
    out: list[int] = []
    for i in range(100):
        q.post(lambda i=i: out.append(i))
    assert len(wakes) == 1
    assert q.drain() is False
    assert out == list(range(100))
    q.post(lambda: out.append(100))
    assert len(wakes) == 2


def test_queue_time_slices_and_rewakes() -> None:
    clock = FakeClock()
    wakes = []
    q = DispatchQueue(lambda: wakes.append(1), slice_seconds=0.005, clock=clock)
    out: list[int] = []

    def work(i: int) -> None:
        out.append(i)
        clock.t += 0.002  # each callback "costs" 2 ms

    for i in range(10):
        q.post(lambda i=i: work(i))
    assert q.drain() is True  # slice exhausted, more remains
    assert out == [0, 1, 2]
    assert len(wakes) == 2  # initial + re-wake
    while q.drain():
        pass
    assert out == list(range(10))


def test_queue_runs_at_least_one_even_if_slow() -> None:
    clock = FakeClock()
    q = DispatchQueue(lambda: None, slice_seconds=0.001, clock=clock)
    out = []

    def slow() -> None:
        out.append(1)
        clock.t += 1

    q.post(slow)
    q.post(slow)
    q.drain()
    assert out == [1]


def test_post_latest_keeps_newest_at_first_position() -> None:
    q = DispatchQueue(lambda: None)
    out: list[str] = []
    q.post_latest("diag:a", lambda: out.append("a1"))
    q.post(lambda: out.append("x"))
    q.post_latest("diag:a", lambda: out.append("a2"))
    q.post_latest("diag:b", lambda: out.append("b1"))
    q.drain()
    assert out == ["a2", "x", "b1"]


def test_callback_exception_does_not_stop_queue(caplog: pytest.LogCaptureFixture) -> None:
    q = DispatchQueue(lambda: None)
    out = []

    def boom() -> None:
        raise RuntimeError("boom")

    q.post(boom)
    q.post(lambda: out.append(1))
    while q.drain():  # logging the traceback may exhaust the time slice → several drains
        pass
    assert out == [1]
    assert "dispatched callback failed" in caplog.text


def test_queue_thread_safety_under_load() -> None:
    q = DispatchQueue(lambda: None, slice_seconds=float("inf"))
    out: list[tuple[int, int]] = []
    n_threads, per_thread = 8, 2000

    def producer(t: int) -> None:
        for j in range(per_thread):
            q.post(lambda t=t, j=j: out.append((t, j)))

    threads = [threading.Thread(target=producer, args=(t,)) for t in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    while q.drain():
        pass
    assert len(out) == n_threads * per_thread
    for t in range(n_threads):  # per-producer order preserved
        seq = [j for (tt, j) in out if tt == t]
        assert seq == list(range(per_thread))


def test_manual_dispatcher_timers() -> None:
    d = ManualDispatcher()
    out: list[str] = []
    d.call_later(1.0, lambda: out.append("1s"))
    h = d.call_later(0.5, lambda: out.append("cancelled"))
    d.call_later(0.2, lambda: d.post(lambda: out.append("posted-from-timer")))
    h.cancel()
    d.advance(0.3)
    assert out == ["posted-from-timer"]
    d.advance(1.0)
    assert out == ["posted-from-timer", "1s"]


@pytest.fixture
def runtime():
    rt = AsyncRuntime().start()
    yield rt
    rt.shutdown()


def test_runtime_submit_runs_in_loop_thread(runtime: AsyncRuntime) -> None:
    async def which() -> str:
        return threading.current_thread().name

    assert runtime.submit(which()).result(2) == "u3k-async"


def test_run_async_delivers_on_dispatcher(runtime: AsyncRuntime) -> None:
    d = ManualDispatcher()
    got = []

    async def work() -> int:
        await asyncio.sleep(0.01)
        return 7

    fut = run_async(runtime, d, work(), on_done=got.append)
    fut.result(2)
    time.sleep(0.01)
    assert got == []  # not delivered until the GUI side drains
    d.run_pending()
    assert got == [7]


def test_run_async_errors_and_cancellation(runtime: AsyncRuntime) -> None:
    d = ManualDispatcher()
    errors: list[BaseException] = []
    done = []

    async def fail() -> None:
        raise ValueError("nope")

    f = run_async(runtime, d, fail(), on_error=errors.append)
    with pytest.raises(ValueError):
        f.result(2)
    time.sleep(0.01)
    d.run_pending()
    assert isinstance(errors[0], ValueError)

    async def forever() -> None:
        await asyncio.sleep(10)

    f2 = run_async(runtime, d, forever(), on_done=done.append, on_error=errors.append)
    f2.cancel()
    time.sleep(0.05)
    d.run_pending()
    assert done == []
    assert len(errors) == 1


def test_run_blocking_uses_executor(runtime: AsyncRuntime) -> None:
    fut = runtime.run_blocking(lambda x: (x * 2, threading.current_thread().name), 21)
    value, thread_name = fut.result(2)
    assert value == 42
    assert thread_name != "u3k-async"


def test_shutdown_cancels_pending_tasks() -> None:
    rt = AsyncRuntime().start()
    cancelled = threading.Event()

    async def long() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    rt.submit(long())
    time.sleep(0.05)
    rt.shutdown()
    assert cancelled.is_set()
    assert not rt.running
    with pytest.raises(RuntimeError):
        rt.submit(long())


def test_daemon_pool_runs_work_concurrently_and_never_waits_at_shutdown() -> None:
    import threading as th

    from untitled3000.core.async_bridge import DaemonThreadPool

    pool = DaemonThreadPool(max_workers=4)
    gate = th.Event()
    blocked = pool.submit(gate.wait, 30)  # e.g. a stat on a hung network share
    assert pool.submit(lambda: 2 + 2).result(2) == 4  # not stuck behind the blocked task
    assert pool.submit(lambda x, y=0: x + y, 1, y=2).result(2) == 3
    failed = pool.submit(lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        failed.result(2)
    t = time.monotonic()
    pool.shutdown(wait=True, cancel_futures=True)
    assert time.monotonic() - t < 1.0
    with pytest.raises(RuntimeError):
        pool.submit(print)
    gate.set()
    assert blocked.result(2) is True


def test_process_exits_although_a_background_task_blocks(tmp_path) -> None:
    # D-35: a blocked executor task kept the windowless editor process alive
    import subprocess
    import sys

    script = tmp_path / "exit.py"
    script.write_text(
        "import time\n"
        "from untitled3000.core.async_bridge import AsyncRuntime\n"
        "rt = AsyncRuntime().start()\n"
        "rt.run_blocking(time.sleep, 60)\n"
        "time.sleep(0.2)\n"
        "rt.shutdown(timeout=0.5)\n",
        encoding="utf-8",
    )
    t = time.monotonic()
    subprocess.run([sys.executable, str(script)], check=True, timeout=30)
    assert time.monotonic() - t < 15
