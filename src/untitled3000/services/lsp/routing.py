"""How the answers of several language servers are combined (see the routing section of
:mod:`untitled3000.services.lsp.manager`): the first non-empty answer in configured order, or
all answers concatenated."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from untitled3000.core.jsonrpc import ResponseError
from untitled3000.services.lsp import types as T
from untitled3000.services.lsp.client import LanguageClient, ServerNotRunning
from untitled3000.services.lsp.state import Server

log = logging.getLogger(__name__)

SOFT_ERRORS = (T.LSPErrorCodes.RequestCancelled, T.LSPErrorCodes.ContentModified)


async def first[R, D](
    servers: list[tuple[Server, LanguageClient]],
    ask: Callable[[Server, LanguageClient], Awaitable[R | None]],
    is_empty: Callable[[R], bool],
    default: D,
) -> R | D:
    """Ask all ``servers`` at once; first non-empty answer in configured order wins."""
    if not servers:
        return default
    tasks = [asyncio.ensure_future(ask(s, c)) for s, c in servers]
    fallback: R | None = None
    errors: list[BaseException] = []
    try:
        for (srv, _c), task in zip(servers, tasks, strict=True):
            try:
                result = await task
            except (ResponseError, ServerNotRunning, TimeoutError) as e:
                if not (isinstance(e, ResponseError) and e.code in SOFT_ERRORS):
                    log.info("LSP %s: request failed: %r", srv.name, e)
                    errors.append(e)
                continue
            if result is None:
                continue
            if not is_empty(result):
                return result
            if fallback is None:
                fallback = result
        if fallback is not None:
            return fallback
        if errors and len(errors) == len(tasks):
            raise errors[0]
        return default
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()


async def gather[R](
    servers: list[tuple[Server, LanguageClient]],
    ask: Callable[[Server, LanguageClient], Awaitable[list[R]]],
) -> list[R]:
    """Ask all ``servers`` at once and concatenate their answers in configured order."""
    results = await asyncio.gather(*(ask(s, c) for s, c in servers), return_exceptions=True)
    out: list[R] = []
    for (srv, _c), res in zip(servers, results, strict=True):
        if isinstance(res, BaseException):
            if isinstance(res, asyncio.CancelledError):
                raise res
            if not (isinstance(res, ResponseError) and res.code in SOFT_ERRORS):
                log.info("LSP %s: request failed: %r", srv.name, res)
            continue
        out.extend(res)
    return out
