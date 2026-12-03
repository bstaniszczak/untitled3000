"""Our requests waiting for an answer (loop thread only, not thread-safe).

The client sends a request through its sans-IO connection, registers the id here
(:meth:`PendingRequests.add`), flushes, and awaits :meth:`PendingRequests.wait`. The read
loop settles the future (:meth:`resolve` / :meth:`reject`); the end of the stream fails every
one still waiting (:meth:`fail_all`). When the waiting task gives up first (timeout,
cancellation) the request is forgotten and ``on_abandon`` runs — the client tells the peer
(``$/cancelRequest``, DAP ``cancel``) or just drops the late answer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable
from typing import Any


class PendingRequests[K: Hashable]:
    def __init__(self) -> None:
        self._futures: dict[K, asyncio.Future[Any]] = {}

    def __len__(self) -> int:
        return len(self._futures)

    def __contains__(self, key: object) -> bool:
        return key in self._futures

    def add(self, key: K) -> asyncio.Future[Any]:
        """A new future for request ``key`` (on the running loop)."""
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._futures[key] = fut
        return fut

    def resolve(self, key: K, result: Any) -> None:
        """The answer arrived (an unknown or given-up ``key`` is ignored)."""
        fut = self._futures.pop(key, None)
        if fut is not None and not fut.done():
            fut.set_result(result)

    def reject(self, key: K, exc: BaseException) -> None:
        """An error answer arrived (an unknown or given-up ``key`` is ignored)."""
        fut = self._futures.pop(key, None)
        if fut is not None and not fut.done():
            fut.set_exception(exc)

    def discard(self, key: K) -> bool:
        """Stop waiting for ``key``; True if it was still waiting."""
        return self._futures.pop(key, None) is not None

    def fail_all(self, exc: BaseException) -> None:
        """Fail every waiting request with ``exc`` (the same instance) and forget them."""
        for fut in self._futures.values():
            if not fut.done():
                fut.set_exception(exc)
        self._futures.clear()

    async def wait(
        self,
        key: K,
        fut: asyncio.Future[Any],
        timeout: float | None,
        on_abandon: Callable[[], None],
    ) -> Any:
        """The answer to ``key``; ``TimeoutError`` after ``timeout`` seconds (None: no limit).

        On a timeout or when the awaiting task is cancelled (any exception out of the
        wait), ``key`` is forgotten and — if it was still waiting — ``on_abandon()`` runs
        before the exception propagates."""
        try:
            if timeout is None:
                return await fut
            async with asyncio.timeout(timeout):
                return await fut
        except BaseException:
            if self.discard(key):
                on_abandon()
            raise
