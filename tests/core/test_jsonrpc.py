"""Sans-IO tests for the JSON-RPC layer: no processes, no event loop."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import jsonrpc as J


def frame(obj: object) -> bytes:
    body = json.dumps(obj).encode()
    return b"Content-Length: %d\r\n\r\n%s" % (len(body), body)


def decode_all(data: bytes) -> list[Any]:
    out = J.FrameParser().feed(data)
    assert not any(isinstance(x, J.ProtocolError) for x in out), out
    return out


def test_send_request_frames_and_increments_ids() -> None:
    c = J.Connection()
    a = c.send_request("initialize", {"x": 1})
    b = c.send_request("shutdown")
    assert (a, b) == (1, 2)
    msgs = decode_all(c.data_to_send())
    assert msgs == [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"x": 1}},
        {"jsonrpc": "2.0", "id": 2, "method": "shutdown"},
    ]
    assert c.data_to_send() == b""
    assert c.pending_requests == {1: "initialize", 2: "shutdown"}


def test_frame_uses_utf8_byte_length() -> None:
    data = J.encode_frame({"t": "zażółć 😀"})
    header, _, body = data.partition(b"\r\n\r\n")
    assert int(header.split(b":")[1]) == len(body)
    assert json.loads(body) == {"t": "zażółć 😀"}


def test_lone_surrogates_are_escaped() -> None:
    data = J.encode_frame({"t": "\ud800"})
    assert decode_all(data) == [{"t": "\ud800"}]


@pytest.mark.parametrize("chunk", [1, 2, 5, 17, 1000])
def test_partial_frames(chunk: int) -> None:
    c = J.Connection()
    rid = c.send_request("x")
    data = frame({"jsonrpc": "2.0", "id": rid, "result": {"ok": "żółw"}}) + frame(
        {"jsonrpc": "2.0", "method": "note", "params": [1]}
    )
    events: list[J.Event] = []
    for i in range(0, len(data), chunk):
        events += c.receive(data[i : i + chunk])
    assert events == [J.Response(rid, {"ok": "żółw"}, "x"), J.Notification("note", [1])]


def test_multiple_messages_in_one_chunk_and_extra_headers() -> None:
    c = J.Connection()
    body = json.dumps({"jsonrpc": "2.0", "method": "a"}).encode()
    data = (
        b"content-length: %d\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n%s"
        % (len(body), body)
    ) + frame({"jsonrpc": "2.0", "id": "s1", "method": "b", "params": {}})
    assert c.receive(data) == [J.Notification("a"), J.Request("s1", "b", {})]


def test_bad_json_is_reported_and_stream_continues() -> None:
    c = J.Connection()
    data = b"Content-Length: 5\r\n\r\n{nope" + frame({"jsonrpc": "2.0", "method": "ok"})
    events = c.receive(data)
    assert isinstance(events[0], J.ProtocolError)
    assert "invalid JSON" in events[0].message
    assert events[1] == J.Notification("ok")


def test_missing_content_length_and_junk_before_headers() -> None:
    c = J.Connection()
    events = c.receive(b"X-Foo: 1\r\n\r\n")
    assert len(events) == 1 and isinstance(events[0], J.ProtocolError)
    # A server printing a stray line before the header block still works.
    events = c.receive(b"hello from server\r\n" + frame({"jsonrpc": "2.0", "method": "n"}))
    assert events == [J.Notification("n")]


def test_stray_lf_line_before_header_does_not_desync() -> None:
    # A server printing "hello\n" (bare LF) right before its header: every frame still
    # arrives (before: the first was lost and every later one became a protocol error).
    c = J.Connection()
    frames = [frame({"jsonrpc": "2.0", "method": f"n{i}"}) for i in range(3)]
    events = c.receive(b"hello\n" + b"".join(frames))
    assert events == [J.Notification("n0"), J.Notification("n1"), J.Notification("n2")]


def test_resyncs_after_a_header_without_length() -> None:
    c = J.Connection()
    data = b"X: 1\r\n\r\njunk " + frame({"jsonrpc": "2.0", "method": "n"})
    events = c.receive(data)
    assert isinstance(events[0], J.ProtocolError)
    assert events[1:] == [J.Notification("n")]


def test_too_large_content_length_is_refused() -> None:
    c = J.Connection()
    big = J.MAX_CONTENT_LENGTH + 1
    events = c.receive(
        b"Content-Length: %d\r\n\r\n" % big + frame({"jsonrpc": "2.0", "method": "n"})
    )
    assert isinstance(events[0], J.ProtocolError) and "too large" in events[0].message
    assert events[1:] == [J.Notification("n")]
    events = c.receive(b"Content-Length: " + b"9" * 5000 + b"\r\n\r\n")
    assert len(events) == 1 and isinstance(events[0], J.ProtocolError)


def test_deeply_nested_json_is_one_protocol_error() -> None:
    c = J.Connection()
    deep = b"[" * 100_000 + b"]" * 100_000
    before = frame({"jsonrpc": "2.0", "method": "a"})
    after = frame({"jsonrpc": "2.0", "method": "b"})
    data = before + b"Content-Length: %d\r\n\r\n%s" % (len(deep), deep) + after
    events = c.receive(data)  # never raises: the events before the bad frame survive
    assert events[0] == J.Notification("a")
    # json refuses it (Windows) or decodes it and repr() cannot print it (Linux): either way
    # one protocol error, never an exception
    assert isinstance(events[1], J.ProtocolError)
    assert events[2] == J.Notification("b")
    deep_dict = b'{"a":' * 100_000 + b"1" + b"}" * 100_000
    events = c.receive(b"Content-Length: %d\r\n\r\n%s" % (len(deep_dict), deep_dict) + after)
    assert isinstance(events[0], J.ProtocolError) and events[1] == J.Notification("b")


def test_oversized_header_block_is_dropped() -> None:
    c = J.Connection()
    events = c.receive(b"x" * (J.MAX_HEADER_BYTES + 1))
    assert len(events) == 1 and isinstance(events[0], J.ProtocolError)
    assert c.receive(frame({"jsonrpc": "2.0", "method": "n"})) == [J.Notification("n")]


def test_invalid_messages() -> None:
    c = J.Connection()
    events = c.receive(
        frame(42)
        + frame({"jsonrpc": "2.0", "foo": 1})
        + frame({"jsonrpc": "2.0", "id": None, "method": "m"})
        + frame([])
    )
    assert len(events) == 4
    assert all(isinstance(e, J.ProtocolError) for e in events)


def test_unknown_response_id_is_a_protocol_error() -> None:
    c = J.Connection()
    events = c.receive(frame({"jsonrpc": "2.0", "id": 99, "result": None}))
    assert len(events) == 1 and isinstance(events[0], J.ProtocolError)
    assert "unknown id" in events[0].message


def test_error_response() -> None:
    c = J.Connection()
    rid = c.send_request("hover")
    (ev,) = c.receive(
        frame(
            {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "nope", "data": 7}}
        )
    )
    assert isinstance(ev, J.ErrorResponse)
    assert ev.method == "hover"
    assert (ev.error.code, ev.error.message, ev.error.data) == (-32601, "nope", 7)
    assert c.pending_requests == {}


def test_error_response_without_id() -> None:
    c = J.Connection()
    (ev,) = c.receive(
        frame({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse"}})
    )
    assert isinstance(ev, J.ProtocolError)


def test_malformed_error_object() -> None:
    err = J.ResponseError.from_json("boom")
    assert err.code == J.ErrorCode.INTERNAL_ERROR


def test_cancel_sends_notification_and_drops_late_response() -> None:
    c = J.Connection()
    rid = c.send_request("completion")
    c.data_to_send()
    c.cancel(rid)
    assert decode_all(c.data_to_send()) == [
        {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": rid}}
    ]
    late = frame({"jsonrpc": "2.0", "id": rid, "error": {"code": -32800, "message": "cancelled"}})
    assert c.receive(late) == []
    c.cancel(rid)  # no longer pending: no second notification
    assert c.data_to_send() == b""


def test_forget_drops_without_notification() -> None:
    c = J.Connection()
    rid = c.send_request("x")
    c.data_to_send()
    c.forget(rid)
    assert c.data_to_send() == b""
    assert c.receive(frame({"jsonrpc": "2.0", "id": rid, "result": 1})) == []


def test_responding_to_server_requests() -> None:
    c = J.Connection()
    (req,) = c.receive(frame({"jsonrpc": "2.0", "id": 5, "method": "workspace/configuration"}))
    assert req == J.Request(5, "workspace/configuration", None)
    c.send_response(5, [None])
    c.send_error(6, J.ErrorCode.METHOD_NOT_FOUND, "unknown", {"m": "x"})
    assert decode_all(c.data_to_send()) == [
        {"jsonrpc": "2.0", "id": 5, "result": [None]},
        {
            "jsonrpc": "2.0",
            "id": 6,
            "error": {"code": -32601, "message": "unknown", "data": {"m": "x"}},
        },
    ]


def test_incoming_batch_is_answered_as_one_array() -> None:
    c = J.Connection()
    rid = c.send_request("mine")
    c.data_to_send()
    batch = [
        {"jsonrpc": "2.0", "id": "a", "method": "m1"},
        {"jsonrpc": "2.0", "method": "n"},
        {"jsonrpc": "2.0", "id": "b", "method": "m2"},
        {"jsonrpc": "2.0", "id": rid, "result": 3},
    ]
    events = c.receive(frame(batch))
    assert events == [
        J.Request("a", "m1"),
        J.Notification("n"),
        J.Request("b", "m2"),
        J.Response(rid, 3, "mine"),
    ]
    c.send_response("b", 2)
    assert c.data_to_send() == b""  # waits for the whole batch
    c.send_error("a", -1, "x")
    assert decode_all(c.data_to_send()) == [
        [
            {"jsonrpc": "2.0", "id": "b", "result": 2},
            {"jsonrpc": "2.0", "id": "a", "error": {"code": -1, "message": "x"}},
        ]
    ]


def test_outgoing_batch() -> None:
    c = J.Connection()
    with c.batch():
        c.send_notification("a", {})
        with c.batch():  # nested blocks join the outer batch
            rid = c.send_request("b")
    assert decode_all(c.data_to_send()) == [
        [
            {"jsonrpc": "2.0", "method": "a", "params": {}},
            {"jsonrpc": "2.0", "id": rid, "method": "b"},
        ]
    ]
    with c.batch():
        c.send_notification("solo")
    assert decode_all(c.data_to_send()) == [{"jsonrpc": "2.0", "method": "solo"}]
    with c.batch():
        pass
    assert c.data_to_send() == b""


def test_bool_ids_are_rejected() -> None:
    c = J.Connection()
    (ev,) = c.receive(frame({"jsonrpc": "2.0", "id": True, "method": "m"}))
    assert isinstance(ev, J.ProtocolError)


def test_jsonrpc_module_is_protocol_agnostic() -> None:
    """Guard: the transport must not depend on LSP types (so they stay swappable)."""
    src = Path(J.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(("." * node.level) + (node.module or ""))
    assert not any(m.startswith((".", "untitled3000", "lsprotocol")) for m in imported), imported
