"""``await dialog`` (api.WebDialog.__await__): cancelling the awaiting task must not
cancel the dialog's own future — the dialog would be marked done while still open."""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Generator
from typing import Any

import pytest

from untitled3000 import api


class _Dialog:
    def __init__(self) -> None:
        self.fut: concurrent.futures.Future[Any] = concurrent.futures.Future()

    def future(self) -> concurrent.futures.Future[Any]:
        return self.fut

    def __await__(self) -> Generator[Any, None, Any]:
        return api.WebDialog.__await__(self)  # pyright: ignore[reportArgumentType]


def test_a_timeout_does_not_cancel_the_dialogs_future() -> None:
    dialog = _Dialog()

    async def main() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(dialog, 0.01)

    asyncio.run(main())
    assert not dialog.fut.cancelled() and not dialog.fut.done()


def test_the_result_still_arrives() -> None:
    dialog = _Dialog()

    async def main() -> Any:
        asyncio.get_running_loop().call_later(0.01, dialog.fut.set_result, {"ok": 1})
        return await dialog

    assert asyncio.run(main()) == {"ok": 1}
