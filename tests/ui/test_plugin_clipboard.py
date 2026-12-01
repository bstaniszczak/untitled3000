"""``ctx.clipboard`` (Plugin API 1.3.0) against the real system clipboard: text round
trips (non-ASCII, several lines), text another writer put there, the checks, the GUI-thread
rule. The clipboard needs the wx application only (no window). The clipboard's text before
the test is put back afterwards.

A desktop's clipboard tools (a clipboard history, WSLg's clipboard sync …) open the
clipboard after every change, sometimes for longer than ``set_text`` / ``get_text`` retry:
the tests give the busy case (``OSError``, as documented) a few seconds more."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest
import wx

from untitled3000 import api
from untitled3000.ui.plugins.wx_api import PluginRuntime

pytestmark = pytest.mark.gui


def _eventually[T](fn: Callable[[], T], timeout: float = 5.0) -> T:
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fn()
        except OSError:
            if time.monotonic() > deadline:
                raise
            # a program may be waiting for this process to hand over its last text (it
            # does from the event loop, which a test does not run): let it
            wx.GetApp().Yield(True)
            wx.MilliSleep(20)


@pytest.fixture
def clip(wx_app: wx.App) -> Iterator[api.Clipboard]:
    record = SimpleNamespace(name="clipper", manifest=SimpleNamespace(version="1.0.0"))
    rt = PluginRuntime(SimpleNamespace(), record)  # type: ignore[arg-type]
    # wx's messages to stderr: no window would show them at exit
    wx.Log.SetActiveTarget(wx.LogStderr())
    cb = rt.clipboard
    try:
        before = _eventually(cb.get_text)
    except OSError:
        before = None
    yield cb
    if before is not None:
        _eventually(lambda: cb.set_text(before))


def test_text_round_trips(clip: api.Clipboard) -> None:
    assert isinstance(clip, api.Clipboard)
    _eventually(lambda: clip.set_text("SELECT 'zażółć' FROM t;"))
    assert _eventually(clip.get_text) == "SELECT 'zażółć' FROM t;"
    _eventually(lambda: clip.set_text("a\nb\n😀"))
    got = _eventually(clip.get_text)
    assert got is not None and got.replace("\r\n", "\n") == "a\nb\n😀"


def test_text_another_writer_put_there_is_read(clip: api.Clipboard) -> None:
    def write() -> None:
        cb = wx.TheClipboard
        with wx.LogNull():
            if not cb.Open():
                raise OSError("busy")
            try:
                ok = cb.SetData(wx.TextDataObject("from the editor"))
            finally:
                cb.Close()
        if not ok:
            raise OSError("busy")
        if wx.Platform == "__WXMSW__" and not cb.Flush():  # the system holds it now
            raise OSError("busy")

    _eventually(write)
    assert _eventually(clip.get_text) == "from the editor"


def test_checks(clip: api.Clipboard) -> None:
    with pytest.raises(TypeError):
        clip.set_text(b"bytes")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="limit"):
        clip.set_text("x" * (api.MAX_CLIPBOARD_BYTES + 1))
    errors: list[BaseException] = []

    def off_thread() -> None:
        for call in (clip.get_text, lambda: clip.set_text("x")):
            try:
                call()
            except BaseException as e:
                errors.append(e)

    t = threading.Thread(target=off_thread)
    t.start()
    t.join()
    assert len(errors) == 2 and all(isinstance(e, RuntimeError) for e in errors)
