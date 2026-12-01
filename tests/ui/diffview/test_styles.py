"""The diff view's :class:`Styler` job queue without a window: a fake styling control, the
real AsyncRuntime (style runs off the GUI thread) and a manual Dispatcher (one Colourise
slice per ``advance(0)``)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000.core.async_bridge import AsyncRuntime, ManualDispatcher
from untitled3000.ui.diffview import styles
from untitled3000.ui.diffview.controller import StyleResult


class FakeCtrl:
    """The calls of ``Styler`` on its ``StyledTextCtrl``: every byte gets style 1."""

    def __init__(self) -> None:
        self.data = b""

    def SetText(self, text: str) -> None:
        self.data = text.encode("utf-8")

    def GetLength(self) -> int:
        return len(self.data)

    def Colourise(self, start: int, end: int) -> None:
        pass

    def GetStyledText(self, start: int, end: int) -> bytes:
        return b"".join(bytes((b, 1)) for b in self.data[start:end])


class FakeStyler(styles.Styler):
    def __init__(self, frame: Any) -> None:
        super().__init__(frame)
        self.fake = FakeCtrl()
        self.started: list[Any] = []  # jobs that got the control
        self.overlaps: list[Any] = []  # jobs started while another one was colouring

    def ctrl(self) -> Any:
        return self.fake

    def _configure(self, job: Any) -> bool:
        busy = [j for j in self.started if j.index < len(j.texts) and not j.cancelled]
        if busy:
            self.overlaps.append(job)
        if job.syntax == "plain":
            return False
        self.started.append(job)
        return True

    def _table(self, used: set[int]) -> tuple[list[dict[str, Any]], dict[int, int | None]]:
        return [{"fg": "#ff0000"}], {n: 0 for n in used}


@pytest.fixture(scope="module")
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("styler-tests").start()
    yield rt
    rt.shutdown()


@pytest.fixture
def styler(runtime: AsyncRuntime, monkeypatch: pytest.MonkeyPatch) -> FakeStyler:
    monkeypatch.setattr(styles, "STEP", 4)  # bytes per Colourise call
    monkeypatch.setattr(styles, "SLICE", 0.0)  # one call per slice: many slices
    app = SimpleNamespace(dispatcher=ManualDispatcher(), runtime=runtime)
    return FakeStyler(SimpleNamespace(app=app))


def disp(s: FakeStyler) -> ManualDispatcher:
    d = s.app.dispatcher
    assert isinstance(d, ManualDispatcher)
    return d


def pump(s: FakeStyler, pred: Callable[[], bool], timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        disp(s).advance(0)
        if pred():
            return
        time.sleep(0.005)
    raise AssertionError("timed out")


TEXT = "".join(f"line {i}\n" for i in range(40))


def test_cancelled_current_job_releases_the_styler(styler: FakeStyler) -> None:
    got: list[tuple[str, StyleResult | None]] = []
    first = styler.style("python", TEXT, TEXT, lambda r: got.append(("first", r)))
    assert styler._current is not None  # in the middle of its slices
    first.cancel()
    second = styler.style("python", "a\n", "b\n", lambda r: got.append(("second", r)))
    assert second is not None
    pump(styler, lambda: bool(got))
    assert [name for name, _ in got] == ["second"]
    res = got[0][1]
    assert res is not None and res.new is not None and res.new[0] == [(0, 1, 0)]
    assert styler._current is None and not styler._queue
    # and the window keeps colouring later diffs
    styler.style("python", "c\n", None, lambda r: got.append(("third", r)))
    pump(styler, lambda: len(got) == 2)
    assert got[1][0] == "third" and got[1][1] is not None


def test_cancelled_job_during_conversion_delivers_nothing(styler: FakeStyler) -> None:
    got: list[StyleResult | None] = []
    job = styler.style("python", "a\n", "b\n", got.append)
    pump(styler, lambda: styler._current is None)  # coloured, runs being computed
    job.cancel()
    after: list[StyleResult | None] = []
    styler.style("python", "x\n", "y\n", after.append)
    pump(styler, lambda: bool(after))
    time.sleep(0.05)
    disp(styler).advance(0)
    assert got == [] and after[0] is not None


def test_done_callback_starting_a_job_does_not_run_two_at_once(styler: FakeStyler) -> None:
    order: list[str] = []
    styler.style("python", TEXT, None, lambda _r: order.append("a"))  # current

    # "plain" has no lexer: done(None) at once, from inside the queue's loop
    def plain_done(_r: StyleResult | None) -> None:
        order.append("plain")
        styler.style("python", TEXT, None, lambda _x: order.append("nested"))

    styler.style("plain", "p\n", None, plain_done)
    styler.style("python", TEXT, None, lambda _r: order.append("queued"))
    pump(styler, lambda: len(order) == 4)
    assert sorted(order) == ["a", "nested", "plain", "queued"]
    assert order.index("queued") < order.index("nested")  # in the order asked for
    assert styler.overlaps == []
    assert styler._current is None
