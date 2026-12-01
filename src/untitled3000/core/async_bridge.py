"""The one bridge between the GUI thread and the background asyncio loop.

* :class:`AsyncRuntime` runs an asyncio loop in a dedicated daemon thread; its default
  executor is a :class:`DaemonThreadPool` (blocking work that never returns — a stat on a
  dead share — cannot keep the process alive after the window closed).
* :class:`Dispatcher` (protocol) moves callbacks onto the GUI thread. The wx implementation
  lives in ``ui/app.py``; tests use :class:`ManualDispatcher`.
* :class:`DispatchQueue` is the thread-safe, GUI-agnostic heart of a dispatcher: callbacks are
  coalesced (one wake-up per burst) and drained in time slices so a flood of results never
  stalls the GUI (spike S4: one ``CallAfter`` per message drowns the loop, one big batch blocks
  it). ``post_latest(key, fn)`` keeps only the newest callback per key.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import heapq
import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine, Hashable
from typing import Any, Protocol

log = logging.getLogger(__name__)

Callback = Callable[[], None]


class Cancellable(Protocol):
    def cancel(self) -> None: ...


class Dispatcher(Protocol):
    def post(self, fn: Callback) -> None:
        """Run ``fn`` on the GUI thread (FIFO). Safe to call from any thread."""
        ...

    def post_latest(self, key: Hashable, fn: Callback) -> None:
        """Like :meth:`post`, but a newer callback with the same key replaces a pending one."""
        ...

    def call_later(self, delay: float, fn: Callback) -> Cancellable:
        """Run ``fn`` on the GUI thread after ``delay`` seconds. GUI thread only."""
        ...

    def is_gui_thread(self) -> bool: ...


class _LatestMarker:
    __slots__ = ("key",)

    def __init__(self, key: Hashable) -> None:
        self.key = key


class DispatchQueue:
    def __init__(
        self,
        wake: Callable[[], None],
        *,
        slice_seconds: float = 0.006,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._wake = wake
        self._slice = slice_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._queue: deque[Callback | _LatestMarker] = deque()
        self._latest: dict[Hashable, Callback] = {}
        self._scheduled = False

    def post(self, fn: Callback) -> None:
        with self._lock:
            self._queue.append(fn)
            wake = self._mark_scheduled()
        if wake:
            self._wake()

    def post_latest(self, key: Hashable, fn: Callback) -> None:
        with self._lock:
            if key not in self._latest:
                self._queue.append(_LatestMarker(key))
            self._latest[key] = fn
            wake = self._mark_scheduled()
        if wake:
            self._wake()

    def _mark_scheduled(self) -> bool:
        if self._scheduled:
            return False
        self._scheduled = True
        return True

    def pending(self) -> int:
        with self._lock:
            return len(self._queue)

    def drain(self) -> bool:
        """Run queued callbacks for at most one time slice. Returns True if work remains."""
        deadline = self._clock() + self._slice
        with self._lock:
            self._scheduled = False
        ran = 0
        while True:
            with self._lock:
                if not self._queue:
                    return False
                if ran and self._clock() >= deadline:
                    wake = self._mark_scheduled()
                    break
                item = self._queue.popleft()
                fn = self._latest.pop(item.key) if isinstance(item, _LatestMarker) else item
            ran += 1
            try:
                fn()
            except Exception:
                log.exception("dispatched callback failed")
        if wake:
            self._wake()
        return True


class _Timer:
    __slots__ = ("cancelled", "due", "fn", "seq")

    def __init__(self, due: float, seq: int, fn: Callback) -> None:
        self.due = due
        self.seq = seq
        self.fn = fn
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def __lt__(self, other: _Timer) -> bool:
        return (self.due, self.seq) < (other.due, other.seq)


class ManualDispatcher:
    """Deterministic test dispatcher: nothing runs until :meth:`run_pending` / :meth:`advance`."""

    def __init__(self) -> None:
        self.queue = DispatchQueue(lambda: None, slice_seconds=float("inf"))
        self.now = 0.0
        self._timers: list[_Timer] = []
        self._seq = itertools.count()
        self._gui_thread = threading.get_ident()

    def post(self, fn: Callback) -> None:
        self.queue.post(fn)

    def post_latest(self, key: Hashable, fn: Callback) -> None:
        self.queue.post_latest(key, fn)

    def call_later(self, delay: float, fn: Callback) -> Cancellable:
        t = _Timer(self.now + delay, next(self._seq), fn)
        heapq.heappush(self._timers, t)
        return t

    def is_gui_thread(self) -> bool:
        return threading.get_ident() == self._gui_thread

    def run_pending(self) -> None:
        while self.queue.drain():
            pass

    def advance(self, seconds: float) -> None:
        target = self.now + seconds
        while self._timers and self._timers[0].due <= target:
            t = heapq.heappop(self._timers)
            self.now = t.due
            if not t.cancelled:
                t.fn()
            self.run_pending()
        self.now = target
        self.run_pending()


class DaemonThreadPool(concurrent.futures.ThreadPoolExecutor):
    """A thread pool of *daemon* threads that is never waited for at exit.

    ``concurrent.futures.ThreadPoolExecutor`` joins its workers when the interpreter exits,
    so one blocked task (file I/O on a hung network share, a stuck pipe) kept a windowless
    editor process alive — holding the installer's mutex — until it returned. Here
    :meth:`shutdown` never waits for running work and the process ends regardless.
    Threads are started on demand up to ``max_workers`` and stay for later work. (A
    ``ThreadPoolExecutor`` only because asyncio's ``set_default_executor`` insists; none of
    its machinery is used.)
    """

    def __init__(self, max_workers: int | None = None, name: str = "u3k-pool") -> None:
        import os

        super().__init__(max_workers=1)  # unused: submit / shutdown are our own
        self._max = max_workers or min(32, (os.cpu_count() or 1) + 4)
        self._name = name
        self._queue: deque[
            tuple[concurrent.futures.Future[Any], Callable[..., Any], tuple[Any, ...]]
        ] = deque()
        self._cond = threading.Condition()
        self._workers: list[threading.Thread] = []
        self._idle = 0
        self._shutdown = False

    def submit(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> concurrent.futures.Future[Any]:
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        call = (lambda: fn(*args, **kwargs)) if kwargs else fn
        with self._cond:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._queue.append((fut, call, () if kwargs else args))
            # more queued work than idle workers (one may be woken but not have taken its
            # task yet): start another thread, so a task never waits behind a blocked one
            if len(self._queue) > self._idle and len(self._workers) < self._max:
                t = threading.Thread(
                    target=self._work, name=f"{self._name}-{len(self._workers)}", daemon=True
                )
                self._workers.append(t)
                t.start()
            else:
                self._cond.notify()
        return fut

    def _work(self) -> None:
        while True:
            with self._cond:
                self._idle += 1
                while not self._queue and not self._shutdown:
                    self._cond.wait()
                self._idle -= 1
                if not self._queue:  # shut down and nothing left
                    return
                fut, fn, args = self._queue.popleft()
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                result = fn(*args)
            except BaseException as e:
                fut.set_exception(e)
            else:
                fut.set_result(result)

    def shutdown(
        self, wait: bool = True, *, cancel_futures: bool = False, timeout: float = 0.1
    ) -> None:
        """Stop taking work. ``wait`` waits for running tasks at most ``timeout`` seconds
        in all — never for a task that does not end (see the class docstring)."""
        with self._cond:
            self._shutdown = True
            if cancel_futures:
                while self._queue:
                    self._queue.popleft()[0].cancel()
            self._cond.notify_all()
        if wait:
            deadline = time.monotonic() + timeout
            for t in list(self._workers):
                t.join(max(0.0, deadline - time.monotonic()))


class AsyncRuntime:
    """An asyncio event loop running forever in its own daemon thread."""

    def __init__(self, name: str = "u3k-async") -> None:
        self._name = name
        self.loop = asyncio.new_event_loop()
        self.executor = DaemonThreadPool(name=f"{name}-pool")
        self.loop.set_default_executor(self.executor)
        # plugin work (``run_async`` of a function, secret-store calls) has a pool of its own:
        # a hung plugin function or keyring call must not take the editor's workers (git,
        # LSP, search) with it
        self.plugin_executor = DaemonThreadPool(max_workers=8, name=f"{name}-plugin")
        self._thread: threading.Thread | None = None
        self._started = threading.Event()

    def start(self) -> AsyncRuntime:
        if self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        self._started.wait()
        return self

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(self._started.set)
        try:
            self.loop.run_forever()
        finally:
            try:
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
                # let running work finish, but never wait for blocked work for long
                # (shutdown_default_executor would wait forever)
                self.executor.shutdown(wait=True, cancel_futures=True, timeout=1.0)
                self.plugin_executor.shutdown(wait=False, cancel_futures=True)
            finally:
                self.loop.close()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def in_loop_thread(self) -> bool:
        return self._thread is not None and threading.current_thread() is self._thread

    def submit[T](self, coro: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        if not self.running:
            coro.close()
            raise RuntimeError("AsyncRuntime is not running")
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def call_soon(self, fn: Callable[[], Any]) -> None:
        self.loop.call_soon_threadsafe(fn)

    def run_blocking[T](self, fn: Callable[..., T], *args: Any) -> concurrent.futures.Future[T]:
        """Run a blocking function in the loop's default executor (from any thread)."""

        async def runner() -> T:
            return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

        return self.submit(runner())

    def shutdown(self, timeout: float = 2.0) -> None:
        if not self.running:
            return

        async def cancel_all() -> None:
            me = asyncio.current_task()
            tasks = [t for t in asyncio.all_tasks() if t is not me]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            asyncio.run_coroutine_threadsafe(cancel_all(), self.loop).result(timeout)
        except concurrent.futures.TimeoutError, RuntimeError:
            log.warning("AsyncRuntime: tasks did not cancel in time")
        self.loop.call_soon_threadsafe(self.loop.stop)
        assert self._thread is not None
        self._thread.join(timeout)


def run_async[T](
    runtime: AsyncRuntime,
    dispatcher: Dispatcher,
    coro: Coroutine[Any, Any, T],
    *,
    on_done: Callable[[T], None] | None = None,
    on_error: Callable[[BaseException], None] | None = None,
) -> concurrent.futures.Future[T]:
    """Run ``coro`` on the async loop; deliver the result/error on the GUI thread.

    Cancellation is silent (neither callback runs). Errors without ``on_error`` are logged.
    """
    fut = runtime.submit(coro)

    def done(f: concurrent.futures.Future[T]) -> None:
        if f.cancelled():
            return
        exc = f.exception()
        if exc is not None:
            if isinstance(exc, asyncio.CancelledError):
                return
            err_cb = on_error
            if err_cb is not None:
                dispatcher.post(lambda: err_cb(exc))
            else:
                log.error("async task failed", exc_info=exc)
            return
        done_cb = on_done
        if done_cb is not None:
            result = f.result()
            dispatcher.post(lambda: done_cb(result))

    fut.add_done_callback(done)
    return fut
