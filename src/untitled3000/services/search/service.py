"""Find in files: one entry point over the rg and Python backends.

API (callback-based, chosen so results can go straight to ``Dispatcher.post``)::

    summary = await find_in_files(query, scopes, rg_path=rg, on_batch=cb)

* ``on_batch(list[LineMatch])`` runs **on the asyncio loop thread**, at most every
  ``batch_interval`` seconds (or every ``batch_size`` lines) — wrap it with
  ``dispatcher.post`` to reach the GUI. Batches are in file order per file (rg searches files
  in parallel, so the order of *files* is not deterministic).
* Returns a :class:`SearchSummary` after the last batch was delivered.
* Cancel by cancelling the task/future (``run_async(...).cancel()``): rg is killed, the Python
  worker thread stops at the next file; no further batches are delivered.
* Raises :class:`SearchError` for an invalid query (bad regex, empty pattern).

Backend per scope: rg when ``rg_path`` is set and starts, else Python (see ``fallback.py``).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Sequence

from untitled3000.services.search.fallback import FallbackStats, search_python
from untitled3000.services.search.model import (
    LineMatch,
    SearchError,
    SearchQuery,
    SearchScope,
    SearchSummary,
)
from untitled3000.services.search.rg import search_rg

log = logging.getLogger(__name__)

BatchCallback = Callable[[list[LineMatch]], None]
MAX_ERRORS = 50


class _Collector:
    """Counts results, enforces the limit and flushes batches by time/size."""

    def __init__(
        self,
        deliver: BatchCallback,
        limit: int,
        *,
        interval: float,
        batch_size: int,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._deliver = deliver
        self.remaining = limit
        self._interval = interval
        self._batch_size = batch_size
        self._loop = loop  # loop thread: flush via a timer; worker thread: on add/after_file
        self._timer: asyncio.TimerHandle | None = None
        self._pending: list[LineMatch] = []
        self._first = 0.0
        self.lines = 0
        self.submatches = 0
        self.files: set[tuple[str, str]] = set()
        self.truncated = False

    def add(self, lm: LineMatch) -> bool:
        if not lm.is_context:
            if self.remaining <= 0:
                self.truncated = True
                return False
            self.remaining -= 1
            self.lines += 1
            self.submatches += len(lm.submatches)
            self.files.add((lm.root, lm.rel))
        if not self._pending:
            self._first = time.perf_counter()
            if self._loop is not None and self._timer is None:
                self._timer = self._loop.call_later(self._interval, self.flush)
        self._pending.append(lm)
        if len(self._pending) >= self._batch_size:
            self.flush()
        return True

    def tick(self) -> None:
        if self._pending and time.perf_counter() - self._first >= self._interval:
            self.flush()

    def flush(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._pending:
            batch, self._pending = self._pending, []
            self._deliver(batch)

    def discard(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._pending = []


async def find_in_files(
    query: SearchQuery,
    scopes: Sequence[SearchScope],
    *,
    rg_path: str | None,
    on_batch: BatchCallback,
    batch_interval: float = 0.05,
    batch_size: int = 1000,
) -> SearchSummary:
    if not query.pattern:
        raise SearchError("empty search pattern")
    loop = asyncio.get_running_loop()
    t0 = time.perf_counter()
    summary = SearchSummary()
    backends: list[str] = []
    searched: int | None = 0
    files: set[tuple[str, str]] = set()
    remaining = query.max_results if query.max_results > 0 else 1 << 62  # <= 0: unlimited
    for scope in scopes:
        if remaining <= 0:
            summary.truncated = True
            break
        used, n_searched, col = await _search_scope(
            query, scope, rg_path, on_batch, loop, remaining, batch_interval, batch_size, summary
        )
        backends.append(used)
        searched = None if searched is None or n_searched is None else searched + n_searched
        remaining = col.remaining
        summary.lines_matched += col.lines
        summary.submatches += col.submatches
        summary.truncated = summary.truncated or col.truncated
        files |= col.files
    summary.backend = ",".join(dict.fromkeys(backends))
    summary.files_searched = searched
    summary.files_matched = len(files)
    summary.elapsed = time.perf_counter() - t0
    del summary.errors[MAX_ERRORS:]
    return summary


async def _search_scope(
    query: SearchQuery,
    scope: SearchScope,
    rg_path: str | None,
    on_batch: BatchCallback,
    loop: asyncio.AbstractEventLoop,
    remaining: int,
    interval: float,
    batch_size: int,
    summary: SearchSummary,
) -> tuple[str, int | None, _Collector]:
    if rg_path:
        col = _Collector(on_batch, remaining, interval=interval, batch_size=batch_size, loop=loop)
        try:
            stats, errors, stopped = await search_rg(rg_path, scope, query, col.add)
        except OSError as e:
            col.discard()
            log.warning("rg search failed to start (%s); using the Python fallback", e)
        except BaseException:
            col.discard()
            raise
        else:
            col.flush()
            summary.errors.extend(errors)
            n = None if stopped or stats is None else int(stats.get("searches", 0))
            return "rg", n, col

    # Python fallback in a worker thread; batches hop back to the loop thread.
    cancel = threading.Event()

    def on_loop(batch: list[LineMatch]) -> None:
        if not cancel.is_set():  # nothing reaches the caller after cancellation
            on_batch(batch)

    def deliver(batch: list[LineMatch]) -> None:
        loop.call_soon_threadsafe(on_loop, batch)

    col = _Collector(deliver, remaining, interval=interval, batch_size=batch_size)
    stats = FallbackStats()

    def work() -> None:
        search_python(scope, query, col.add, cancel=cancel, stats=stats, after_file=col.tick)
        if not cancel.is_set():
            col.flush()

    query.python_regex()  # raise SearchError here, not in the thread
    try:
        await loop.run_in_executor(None, work)
    except asyncio.CancelledError:
        cancel.set()
        raise
    # let batches queued by the worker run before the summary is returned
    await asyncio.sleep(0)
    summary.errors.extend(stats.errors)
    return "python", stats.files_searched, col
