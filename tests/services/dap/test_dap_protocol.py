"""Sans-IO DAP codec: framing, seq/request_seq correlation, errors, events, reverse requests."""

from __future__ import annotations

import json
from typing import Any

from untitled3000.services.dap import protocol as P


def frame(obj: Any) -> bytes:
    body = json.dumps(obj).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def sent(conn: P.DapConnection) -> list[dict[str, Any]]:
    data = conn.data_to_send()
    out = []
    while data:
        head, _, rest = data.partition(b"\r\n\r\n")
        n = int(head.split(b":")[1])
        out.append(json.loads(rest[:n]))
        data = rest[n:]
    return out


def test_requests_get_increasing_seq_and_shape() -> None:
    c = P.DapConnection()
    a = c.send_request("initialize", {"adapterID": "x"})
    b = c.send_request("threads")
    msgs = sent(c)
    assert (a, b) == (1, 2)
    assert msgs[0] == {
        "seq": 1,
        "type": "request",
        "command": "initialize",
        "arguments": {"adapterID": "x"},
    }
    assert "arguments" not in msgs[1]
    assert c.pending_requests == {1: "initialize", 2: "threads"}


def test_response_correlation_success_and_error() -> None:
    c = P.DapConnection()
    a = c.send_request("evaluate", {"expression": "x"})
    b = c.send_request("launch")
    c.data_to_send()
    msgs = c.receive(
        frame(
            {
                "seq": 5,
                "type": "response",
                "request_seq": b,
                "command": "launch",
                "success": False,
                "message": "launch failed",
                "body": {
                    "error": {
                        "id": 1,
                        "format": "No file {f} ({n})",
                        "variables": {"f": "a.py", "n": 2},
                        "showUser": True,
                    }
                },
            }
        )
        + frame(
            {
                "seq": 6,
                "type": "response",
                "request_seq": a,
                "command": "evaluate",
                "success": True,
                "body": {"result": "1", "variablesReference": 0},
            }
        )
    )
    err, ok = msgs
    assert isinstance(err, P.ErrorResponse) and err.request_seq == b and err.command == "launch"
    assert err.error.message == "No file a.py (2)" and err.error.short == "launch failed"
    assert err.error.show_user and str(err.error) == "launch: No file a.py (2)"
    assert isinstance(ok, P.Response) and ok.body == {"result": "1", "variablesReference": 0}
    assert c.pending_requests == {}


def test_error_without_body_uses_message_and_unknown_variable_kept() -> None:
    c = P.DapConnection()
    s = c.send_request("next")
    (err,) = c.receive(
        frame(
            {
                "type": "response",
                "request_seq": s,
                "command": "next",
                "success": False,
                "message": "notStopped",
            }
        )
    )
    assert isinstance(err, P.ErrorResponse) and err.error.message == "notStopped"
    assert P.format_message({"format": "a {x} {y}", "variables": {"x": 1}}) == "a 1 {y}"
    assert P.format_message({}) == ""


def test_partial_frames_and_several_messages_per_chunk() -> None:
    c = P.DapConnection()
    data = frame(
        {"seq": 1, "type": "event", "event": "output", "body": {"output": "zażółć\n"}}
    ) + frame({"seq": 2, "type": "event", "event": "initialized"})
    got: list[P.Message] = []
    for i in range(0, len(data), 7):  # 7-byte slices split headers and UTF-8 sequences
        got += c.receive(data[i : i + 7])
    assert got == [P.Event("output", {"output": "zażółć\n"}), P.Event("initialized", None)]


def test_bad_json_and_malformed_messages_do_not_stop_the_stream() -> None:
    c = P.DapConnection()
    msgs = c.receive(
        b"Content-Length: 5\r\n\r\n{nope"
        + frame([1, 2])
        + frame({"type": "event"})
        + frame({"type": "response", "command": "x", "success": True})
        + frame({"type": "request", "seq": "1", "command": "x"})
        + frame({"type": "bogus"})
        + frame({"seq": 9, "type": "event", "event": "stopped", "body": {"reason": "step"}})
    )
    assert [type(m).__name__ for m in msgs] == ["ProtocolError"] * 6 + ["Event"]
    assert "invalid JSON" in msgs[0].message  # type: ignore[union-attr]


def test_unknown_and_forgotten_request_seq() -> None:
    c = P.DapConnection()
    s = c.send_request("evaluate")
    c.forget(s)
    late = frame({"type": "response", "request_seq": s, "command": "evaluate", "success": True})
    assert c.receive(late) == []  # dropped silently
    (err,) = c.receive(late)  # a second one is unknown
    assert isinstance(err, P.ProtocolError) and "unknown request_seq" in err.message


def test_reverse_request_and_responses() -> None:
    c = P.DapConnection()
    c.send_request("initialize")
    c.data_to_send()
    (req,) = c.receive(
        frame(
            {"seq": 3, "type": "request", "command": "runInTerminal", "arguments": {"args": ["x"]}}
        )
    )
    assert req == P.ReverseRequest(3, "runInTerminal", {"args": ["x"]})
    assert isinstance(req, P.ReverseRequest)
    c.respond(req, error="not supported")
    c.respond(req, {"processId": 1})
    fail, ok = sent(c)
    assert fail["type"] == "response" and fail["request_seq"] == 3
    assert fail["success"] is False and fail["message"] == "not supported"
    assert fail["body"]["error"]["format"] == "not supported"
    assert fail["seq"] == 2  # seq numbering is shared with our requests
    assert ok["success"] is True and ok["body"] == {"processId": 1} and ok["seq"] == 3
