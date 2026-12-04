"""Position conversion of :class:`~untitled3000.services.lsp.manager.LspManager`: the UI's
UTF-8 ``(line, byte column)`` positions to and from a server's negotiated encoding, using the
text mirrors of open documents and (cached) reads of files that are not open."""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path

from untitled3000.core.positions import split_lines
from untitled3000.core.textfile import decode_bytes
from untitled3000.services.lsp.client import LanguageClient
from untitled3000.services.lsp.convert import PositionMapper, UriCollector
from untitled3000.services.lsp.state import Doc
from untitled3000.services.lsp.uris import path_to_uri, uri_key, uri_to_path


class Positions:
    """Converts positions for the open documents (``docs``, shared with the manager) of one
    project; runs on the manager's loop."""

    def __init__(self, docs: Mapping[str, Doc], loop: asyncio.AbstractEventLoop) -> None:
        self._docs = docs
        self._loop = loop

    def _open_line(self, uri: str, n: int) -> str | None:
        doc = self._docs.get(uri_key(uri))
        return doc.mirror.line(n) if doc is not None else None

    def from_utf8(self, client: LanguageClient) -> PositionMapper:
        return PositionMapper(client.encoding, to_utf8=False, lines=self._open_line)

    async def to_utf8[R](self, client: LanguageClient, fn: Callable[[PositionMapper], R]) -> R:
        if client.encoding == "utf-8":
            return fn(
                PositionMapper("utf-8", to_utf8=True, lines=self._open_line, uris=self.ui_uri)
            )
        collector = UriCollector(client.encoding)
        fn(collector)
        missing = sorted(u for u in collector.uris if uri_key(u) not in self._docs)
        files: dict[str, list[str] | None] = {}
        if missing:
            files = await self._loop.run_in_executor(None, read_lines, missing)

        def lines(uri: str, n: int) -> str | None:
            doc = self._docs.get(uri_key(uri))
            if doc is not None:
                return doc.mirror.line(n)
            content = files.get(uri)
            return content[n] if content is not None and 0 <= n < len(content) else None

        return fn(PositionMapper(client.encoding, to_utf8=True, lines=lines, uris=self.ui_uri))

    def ui_uri(self, uri: str) -> str:
        """The URI the UI knows: the open document's, else one canonical spelling."""
        doc = self._docs.get(uri_key(uri))
        if doc is not None:
            return doc.uri
        path = uri_to_path(uri)
        return path_to_uri(path) if path is not None and path.is_absolute() else uri


#: line texts of recently converted closed files: path → (mtime_ns, size, lines). A server
#: answering in UTF-16 names the same closed files in answer after answer (references,
#: workspace symbols): they are read again only when they changed on disk
_LINES_CACHE: OrderedDict[str, tuple[int, int, list[str]]] = OrderedDict()
_LINES_CACHE_SIZE = 64
_LINES_LOCK = threading.Lock()


def read_lines(uris: list[str]) -> dict[str, list[str] | None]:
    """Executor: line texts of files that are not open (for position conversion)."""
    out: dict[str, list[str] | None] = {}
    for uri in uris:
        path = uri_to_path(uri)
        out[uri] = file_lines(path) if path is not None else None
    return out


def file_lines(path: Path) -> list[str] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    with _LINES_LOCK:
        hit = _LINES_CACHE.get(key)
        if hit is not None and hit[:2] == (st.st_mtime_ns, st.st_size):
            _LINES_CACHE.move_to_end(key)
            return hit[2]
    try:
        data = path.read_bytes()
    except OSError:
        return None
    lines = split_lines(decode_bytes(data)[0])
    with _LINES_LOCK:
        _LINES_CACHE[key] = (st.st_mtime_ns, st.st_size, lines)
        _LINES_CACHE.move_to_end(key)
        while len(_LINES_CACHE) > _LINES_CACHE_SIZE:
            _LINES_CACHE.popitem(last=False)
    return lines
