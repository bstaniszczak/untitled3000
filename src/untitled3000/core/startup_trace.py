"""Startup trace: named marks and accumulated spans from process start (wx-free).

Off by default (every call is a cheap no-op); ``--bench-startup`` or ``U3K_STARTUP_TRACE=1``
turns it on and :func:`report` prints one line per mark / span, e.g.::

    trace mark  frame_built      312.4 ms
    trace span  view_create      n=12  total 410.2 ms  max 61.0 ms

Also records **GUI stalls**: :func:`tick` is called by a short timer on the GUI thread;
the longest gap between ticks is the longest time the GUI thread was busy (no paint, no
input) — what "the window draws in pieces" feels like.

``U3K_TRACE_STACKS=1`` adds a watchdog thread (:func:`start_watchdog`): when the GUI thread
has not ticked for ``U3K_TRACE_STACKS_MS`` (default 150 ms) it samples the stacks of all
threads once per stall, so the report says *what* the GUI thread (or a thread holding the
GIL) was doing.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager

_t0: float | None = None
_enabled = False
_marks: list[tuple[str, float]] = []
_spans: dict[str, list[float]] = {}
_last_tick: float | None = None
_seeded = False  # tick(seed=True) was the last tick: the next gap is startup_busy
_stalls: list[tuple[float, float]] = []  # (at ms, gap ms)
_samples: list[tuple[float, str]] = []  # (at ms, formatted stacks)


def start(t0: float, *, enabled: bool | None = None) -> None:
    global _t0, _enabled
    _t0 = t0
    _enabled = bool(os.environ.get("U3K_STARTUP_TRACE")) if enabled is None else enabled


def enabled() -> bool:
    return _enabled


def _now_ms() -> float:
    return (time.perf_counter() - (_t0 or 0.0)) * 1000


def mark(name: str) -> None:
    """Record ``name`` at the current time (the first occurrence wins)."""
    if _enabled and all(n != name for n, _ in _marks):
        _marks.append((name, _now_ms()))


@contextmanager
def span(name: str) -> Iterator[None]:
    """Accumulate the duration of the block under ``name``."""
    if not _enabled:
        yield
        return
    t = time.perf_counter()
    try:
        yield
    finally:
        _spans.setdefault(name, []).append((time.perf_counter() - t) * 1000)


def tick(*, seed: bool = False) -> None:
    """GUI heartbeat (a ~10 ms timer): gaps over 50 ms are recorded as stalls.

    ``seed=True`` (right after ``Show()``) starts the clock without being a heartbeat: the
    gap to the first real tick is reported as ``startup_busy`` instead of a stall — timer
    messages only arrive once the startup callbacks have drained (input and paint are
    handled between them), so that gap overstates how long the window was unresponsive;
    the startup spans (``restore_sync``, ``lazy_tab_build``, …) give the real blocks."""
    global _last_tick, _seeded
    if not _enabled:
        return
    now = _now_ms()
    if seed:
        _seeded = True
    elif _seeded and _last_tick is not None:
        _seeded = False
        _marks.append(("first_heartbeat", now))
        _spans.setdefault("startup_busy", []).append(now - _last_tick)
    elif _last_tick is not None and now - _last_tick > 50:
        _stalls.append((_last_tick, now - _last_tick))
    _last_tick = now


def start_watchdog(gui_thread: int, threshold_ms: float = 150.0) -> None:
    """Sample all thread stacks once per GUI stall longer than ``threshold_ms``."""
    if not _enabled:
        return

    def run() -> None:
        sampled_for: float | None = None
        while True:
            time.sleep(0.02)
            last = _last_tick
            if last is None or last == sampled_for:
                continue
            if _now_ms() - last > threshold_ms:
                sampled_for = last
                frames = sys._current_frames()  # pyright: ignore[reportPrivateUsage]
                parts = []
                for ident, frame in frames.items():
                    if ident == threading.get_ident():
                        continue
                    who = "GUI" if ident == gui_thread else f"thread {ident}"
                    stack = "".join(traceback.format_stack(frame, limit=14))
                    parts.append(f"  [{who}]\n{stack}")
                _samples.append((_now_ms(), "\n".join(parts)))

    threading.Thread(target=run, name="u3k-trace-watchdog", daemon=True).start()


def report() -> list[str]:
    lines = [f"trace mark  {n:<24} {t:8.1f} ms" for n, t in sorted(_marks, key=lambda m: m[1])]
    for name, ds in sorted(_spans.items(), key=lambda kv: -sum(kv[1])):
        lines.append(
            f"trace span  {name:<24} n={len(ds):<4} total {sum(ds):8.1f} ms  max {max(ds):7.1f} ms"
        )
    if _stalls:
        worst = sorted(_stalls, key=lambda s: -s[1])[:5]
        lines.append(
            "trace stall "
            + ", ".join(f"{gap:.0f} ms at {at:.0f}" for at, gap in worst)
            + f"  (total {sum(g for _, g in _stalls):.0f} ms in {len(_stalls)} stalls)"
        )
    for at, text in _samples:
        lines.append(f"trace stack at {at:.0f} ms")
        lines.extend("trace stack " + ln for ln in text.splitlines())
    return lines
