"""Sans-IO JSON-RPC 2.0 over ``Content-Length`` framed streams (the LSP/DAP base protocol).

This module knows nothing about LSP types: payloads (``params``, ``result``, ``error.data``)
are plain JSON values (``dict``/``list``/``str``/``int``/``float``/``bool``/``None``). It never
does I/O either — the caller feeds received bytes in and takes bytes to send out
(h11-style), which keeps it trivially testable and reusable: the language servers
(``services/lsp``), the debug adapters' framing (``services/dap``) and plugin backends
(``services/plugin_backend.py``) all use it. Test vectors: ``tests/vectors/jsonrpc/``.

    conn = Connection()
    rid = conn.send_request("initialize", {...})
    stdin.write(conn.data_to_send())
    for event in conn.receive(chunk_from_stdout):
        match event:
            case Response(id=rid, result=result): ...
            case ErrorResponse(): ...
            case Request(): conn.send_response(event.id, ...)   # server → client request
            case Notification(): ...
            case ProtocolError(): log it

* **Framing** — ``Content-Length: N\\r\\n\\r\\n`` + ``N`` bytes of UTF-8 JSON. Other headers
  (``Content-Type``) are ignored; header names are case-insensitive; junk before a header
  block (also lines ending in a bare ``\\n``) is tolerated as long as the block contains
  ``Content-Length``. A length above :data:`MAX_CONTENT_LENGTH` is refused (the header is
  dropped, the parser looks for the next one); a body nested too deeply for ``json`` is a
  :class:`ProtocolError` like any other undecodable body.
* **Ids** — outgoing request ids are increasing integers; responses are correlated with the
  pending request (and carry its ``method``). A response to an unknown id is a
  :class:`ProtocolError`; a response to a request that was cancelled with
  :meth:`Connection.cancel` is dropped silently.
* **Batches** — an incoming JSON array yields its messages one by one; responses to the
  requests of an incoming batch are sent back together as one array once all are answered.
  :meth:`Connection.batch` groups outgoing messages into one array.
* **Errors** — undecodable frames and malformed messages become :class:`ProtocolError`
  events (the stream continues with the next frame).
"""

from __future__ import annotations

import contextlib
import itertools
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

type RequestId = int | str
type JsonValue = Any  # a value json.loads can produce; kept loose so TypedDicts flow through

CANCEL_METHOD = "$/cancelRequest"
MAX_HEADER_BYTES = 64 * 1024
# A larger frame is refused (not buffered): a bogus length must not grow memory without end.
MAX_CONTENT_LENGTH = 512 * 1024 * 1024
_CONTENT_LENGTH = re.compile(rb"content-length[ \t]*:[ \t]*(-?\d+)", re.IGNORECASE)


class ErrorCode:
    """JSON-RPC 2.0 reserved error codes."""

    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603


class ResponseError(Exception):
    """An error response (``{"code", "message", "data"?}``); raise it from request handlers."""

    def __init__(self, code: int, message: str, data: JsonValue = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data

    def to_json(self) -> dict[str, JsonValue]:
        out: dict[str, JsonValue] = {"code": self.code, "message": self.message}
        if self.data is not None:
            out["data"] = self.data
        return out

    @classmethod
    def from_json(cls, obj: JsonValue) -> ResponseError:
        if not isinstance(obj, dict):
            return cls(ErrorCode.INTERNAL_ERROR, f"malformed error object: {obj!r}")
        code = obj.get("code")
        return cls(
            code if isinstance(code, int) else ErrorCode.INTERNAL_ERROR,
            str(obj.get("message", "")),
            obj.get("data"),
        )


@dataclass(frozen=True, slots=True)
class Request:
    """A request *received* from the peer (it expects a response)."""

    id: RequestId
    method: str
    params: JsonValue = None


@dataclass(frozen=True, slots=True)
class Notification:
    method: str
    params: JsonValue = None


@dataclass(frozen=True, slots=True)
class Response:
    """Successful response to one of *our* requests."""

    id: RequestId
    result: JsonValue
    method: str


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    id: RequestId
    error: ResponseError
    method: str


@dataclass(frozen=True, slots=True)
class ProtocolError:
    message: str
    raw: bytes | None = None


type Event = Request | Notification | Response | ErrorResponse | ProtocolError


def encode_frame(obj: JsonValue) -> bytes:
    try:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates: let json escape them
        body = json.dumps(obj, separators=(",", ":")).encode("ascii")
    return b"Content-Length: %d\r\n\r\n%s" % (len(body), body)


class FrameParser:
    """Splits a byte stream into decoded JSON bodies (or :class:`ProtocolError`)."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._need: int | None = None  # body length once the header block was read

    def feed(self, data: bytes) -> list[JsonValue | ProtocolError]:
        self._buf += data
        out: list[JsonValue | ProtocolError] = []
        while True:
            if self._need is None:
                end = self._buf.find(b"\r\n\r\n")
                if end < 0:
                    if len(self._buf) > MAX_HEADER_BYTES:
                        out.append(ProtocolError("header block too long", bytes(self._buf[:200])))
                        self._buf.clear()
                    return out
                header = bytes(self._buf[:end])
                del self._buf[: end + 4]
                length = _content_length(header)
                if length is None:
                    out.append(ProtocolError("missing or invalid Content-Length", header[:200]))
                    continue
                if length > MAX_CONTENT_LENGTH:
                    # never buffer that much: drop the header, look for the next one
                    out.append(ProtocolError(f"Content-Length {length} too large", header[:200]))
                    continue
                self._need = length
            if len(self._buf) < self._need:
                return out
            body = bytes(self._buf[: self._need])
            del self._buf[: self._need]
            self._need = None
            try:
                out.append(json.loads(body))
            except (ValueError, UnicodeDecodeError, RecursionError) as e:
                # RecursionError: nested too deeply — one bad frame, not a broken stream
                out.append(ProtocolError(f"invalid JSON: {e!s:.200}", body[:200]))


def _content_length(header: bytes) -> int | None:
    """The block's ``Content-Length`` (the last one: junk before the header may hold
    anything), found anywhere in it — a stray line ending in a bare ``\\n`` before the
    header must not hide it."""
    matches = _CONTENT_LENGTH.findall(header)
    if not matches:
        return None
    digits: bytes = matches[-1]
    if len(digits) > 18:  # int() refuses very long digit strings; no body is that large
        return None
    n = int(digits)
    return n if n >= 0 else None


@dataclass(slots=True)
class _IncomingBatch:
    pending: set[RequestId]
    responses: list[JsonValue] = field(default_factory=list)


class Connection:
    """JSON-RPC endpoint state: framing, id correlation, batches, cancellation."""

    def __init__(self, *, cancel_method: str = CANCEL_METHOD) -> None:
        self._parser = FrameParser()
        self._out = bytearray()
        self._ids = itertools.count(1)
        self._pending: dict[RequestId, str] = {}  # our request id → method
        self._cancelled: set[RequestId] = set()
        self._batch_of: dict[RequestId, _IncomingBatch] = {}  # peer request id → its batch
        self._outgoing_batch: list[JsonValue] | None = None
        self._cancel_method = cancel_method

    # -- sending ---------------------------------------------------------------------------
    def send_request(self, method: str, params: JsonValue = None) -> RequestId:
        rid = next(self._ids)
        self._pending[rid] = method
        self._emit(_message(method, params, rid))
        return rid

    def send_notification(self, method: str, params: JsonValue = None) -> None:
        self._emit(_message(method, params))

    def send_response(self, rid: RequestId, result: JsonValue) -> None:
        self._respond(rid, {"jsonrpc": "2.0", "id": rid, "result": result})

    def send_error(
        self, rid: RequestId | None, code: int, message: str, data: JsonValue = None
    ) -> None:
        err = ResponseError(code, message, data).to_json()
        msg: dict[str, JsonValue] = {"jsonrpc": "2.0", "id": rid, "error": err}
        if rid is None:
            self._emit(msg)
        else:
            self._respond(rid, msg)

    def cancel(self, rid: RequestId) -> None:
        """Send ``$/cancelRequest`` and forget ``rid``; its late response is dropped."""
        if self._pending.pop(rid, None) is None:
            return
        self._cancelled.add(rid)
        self.send_notification(self._cancel_method, {"id": rid})

    def forget(self, rid: RequestId) -> None:
        """Stop tracking ``rid`` without telling the peer (e.g. the peer died)."""
        if self._pending.pop(rid, None) is not None:
            self._cancelled.add(rid)

    @contextlib.contextmanager
    def batch(self) -> Iterator[None]:
        """Messages sent inside the block go out as one JSON array (one frame)."""
        if self._outgoing_batch is not None:
            yield
            return
        self._outgoing_batch = []
        try:
            yield
        finally:
            items, self._outgoing_batch = self._outgoing_batch, None
            if len(items) == 1:
                self._out += encode_frame(items[0])
            elif items:
                self._out += encode_frame(items)

    def data_to_send(self) -> bytes:
        data = bytes(self._out)
        self._out.clear()
        return data

    @property
    def pending_requests(self) -> dict[RequestId, str]:
        return dict(self._pending)

    def _emit(self, msg: JsonValue) -> None:
        if self._outgoing_batch is not None:
            self._outgoing_batch.append(msg)
        else:
            self._out += encode_frame(msg)

    def _respond(self, rid: RequestId, msg: JsonValue) -> None:
        group = self._batch_of.pop(rid, None)
        if group is None:
            self._emit(msg)
            return
        group.pending.discard(rid)
        group.responses.append(msg)
        if not group.pending:
            self._out += encode_frame(group.responses)

    # -- receiving -------------------------------------------------------------------------
    def receive(self, data: bytes) -> list[Event]:
        events: list[Event] = []
        for body in self._parser.feed(data):
            if isinstance(body, ProtocolError):
                events.append(body)
            elif isinstance(body, list):
                if not body:
                    events.append(ProtocolError("empty batch"))
                    continue
                batch_events = [self._classify(m) for m in body]
                ids = {e.id for e in batch_events if isinstance(e, Request)}
                if ids:
                    group = _IncomingBatch(pending=set(ids))
                    for rid in ids:
                        self._batch_of[rid] = group
                events.extend(e for e in batch_events if e is not None)
            else:
                ev = self._classify(body)
                if ev is not None:
                    events.append(ev)
        return events

    def _classify(self, msg: JsonValue) -> Event | None:
        try:
            return self._classify_unsafe(msg)
        except RecursionError:  # json may decode deeper than repr() can print
            return ProtocolError("message nested too deeply")

    def _classify_unsafe(self, msg: JsonValue) -> Event | None:
        if not isinstance(msg, dict):
            return ProtocolError(f"not a JSON-RPC message: {msg!r:.200}")
        method = msg.get("method")
        rid = msg.get("id")
        if isinstance(method, str):
            params = msg.get("params")
            if "id" not in msg:
                return Notification(method, params)
            if isinstance(rid, (int, str)) and not isinstance(rid, bool):
                return Request(rid, method, params)
            return ProtocolError(f"request with invalid id: {msg!r:.200}")
        if "result" in msg or "error" in msg:
            if not isinstance(rid, (int, str)) or isinstance(rid, bool):
                err = msg.get("error")
                return ProtocolError(f"error response without id: {err!r:.200}")
            sent = self._pending.pop(rid, None)
            if sent is None:
                if rid in self._cancelled:
                    self._cancelled.discard(rid)
                    return None
                return ProtocolError(f"response for unknown id {rid!r}")
            if "error" in msg and msg["error"] is not None:
                return ErrorResponse(rid, ResponseError.from_json(msg["error"]), sent)
            return Response(rid, msg.get("result"), sent)
        return ProtocolError(f"not a JSON-RPC message: {msg!r:.200}")


def _message(method: str, params: JsonValue, rid: RequestId | None = None) -> JsonValue:
    msg: dict[str, JsonValue] = {"jsonrpc": "2.0"}
    if rid is not None:
        msg["id"] = rid
    msg["method"] = method
    if params is not None:
        msg["params"] = params
    return msg
