"""core/startup_trace: off by default (no-op), marks / spans / stalls when on."""

from __future__ import annotations

import time

from untitled3000.core import startup_trace as trace


def test_trace_off_is_a_no_op_and_on_records() -> None:
    trace.start(time.perf_counter(), enabled=False)
    trace.mark("x")
    with trace.span("s"):
        pass
    assert not any("x" in line for line in trace.report())
    trace.start(time.perf_counter(), enabled=True)
    trace.mark("frame_built")
    trace.mark("frame_built")  # the first occurrence wins
    with trace.span("view_create"):
        pass
    with trace.span("view_create"):
        pass
    trace.tick()
    time.sleep(0.06)
    trace.tick()  # a gap > 50 ms = a stall
    lines = trace.report()
    assert sum("frame_built" in line for line in lines) == 1
    assert any("view_create" in line and "n=2" in line for line in lines)
    assert any(line.startswith("trace stall") for line in lines)
    trace.start(time.perf_counter(), enabled=False)


def test_seeded_startup_gap_is_not_a_stall(monkeypatch) -> None:
    for name, value in (("_marks", []), ("_spans", {}), ("_stalls", []), ("_last_tick", None)):
        monkeypatch.setattr(trace, name, value)
    monkeypatch.setattr(trace, "_seeded", False)
    now = [0.0]
    monkeypatch.setattr(trace, "_now_ms", lambda: now[0])
    trace.start(time.perf_counter(), enabled=True)
    trace.tick(seed=True)  # right after Show()
    now[0] = 400.0  # restore + first tab before the main loop ticks
    trace.tick()
    now[0] = 410.0
    trace.tick()
    now[0] = 530.0  # a 120 ms stall
    trace.tick()
    lines = trace.report()
    assert any("first_heartbeat" in ln and "400.0" in ln for ln in lines)
    assert any("span  startup_busy" in ln and "400.0" in ln for ln in lines)
    stall = next(ln for ln in lines if ln.startswith("trace stall"))
    assert "120 ms at 410" in stall and "in 1 stalls" in stall
    trace.start(time.perf_counter(), enabled=False)
