"""``View.get_state`` / ``View.set_state`` and ``Window.new_file(state=...)`` (Plugin API
1.2.0) without windows: ``WxView`` / ``WxWindow`` over fake editors, and the host forgetting
an uninstalled plugin's state. The rules themselves: ``tests/core/test_view_state.py`` and
``tests/vectors/view_state``; the session in the real editor: ``test_plugin_view_state_ui.py``
(GUI)."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from untitled3000 import api
from untitled3000.core import view_state
from untitled3000.core.buffer import Buffer
from untitled3000.core.session import ViewState
from untitled3000.ui.plugins.host import PluginHost
from untitled3000.ui.plugins.wx_api import PluginRuntime, WxView, WxWindow


@dataclass(eq=False)
class FakeEditor:
    buffer: Buffer = field(default_factory=Buffer)
    text: str = ""

    def SetText(self, text: str) -> None:
        self.text = text

    def EmptyUndoBuffer(self) -> None: ...
    def SetSavePoint(self) -> None: ...
    def GotoPos(self, _pos: int) -> None: ...


@dataclass(eq=False)
class FakeFrame:
    opened: list[FakeEditor] = field(default_factory=list)

    def new_file(self, *, plugin_state: dict[str, Any] | None = None) -> FakeEditor:
        ed = FakeEditor(Buffer(plugin_state=dict(plugin_state or {})))
        self.opened.append(ed)
        return ed


def runtime(name: str) -> PluginRuntime:
    host = SimpleNamespace(app=SimpleNamespace(windows=[]))
    record = SimpleNamespace(name=name, manifest=SimpleNamespace(version="1.0.0"))
    return PluginRuntime(host, record)  # type: ignore[arg-type]


def test_state_is_per_plugin_and_a_copy() -> None:
    ed = FakeEditor()
    sql, vim = runtime("sql_client"), runtime("vim")
    a, b = WxView(ed, sql), WxView(ed, vim)  # type: ignore[arg-type]
    assert a.get_state() == {}
    a.set_state({"connection": {"name": "dev"}})
    b.set_state({"mode": "normal"})
    got = a.get_state()
    assert got == {"connection": {"name": "dev"}}
    got["connection"]["name"] = "prod"  # a copy: nothing changes until set_state
    assert a.get_state() == {"connection": {"name": "dev"}}
    assert b.get_state() == {"mode": "normal"}
    assert ed.buffer.plugin_state == {
        "sql_client": {"connection": {"name": "dev"}},
        "vim": {"mode": "normal"},
    }
    a.set_state({})
    assert a.get_state() == {}
    assert ed.buffer.plugin_state == {"vim": {"mode": "normal"}}


def test_set_state_checks_its_argument() -> None:
    v = WxView(FakeEditor(), runtime("sql_client"))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        v.set_state([1, 2])  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        v.set_state({"x": {1, 2}})
    with pytest.raises(ValueError):
        v.set_state({"x": "y" * api.MAX_STATE_BYTES})
    assert v.get_state() == {}


def test_a_stopped_plugin_changes_nothing() -> None:
    ed = FakeEditor()
    rt = runtime("sql_client")
    v = WxView(ed, rt)  # type: ignore[arg-type]
    rt.stopped = True
    v.set_state({"a": 1})
    assert ed.buffer.plugin_state == {}
    with pytest.raises(TypeError):  # still checked
        v.set_state("x")  # type: ignore[arg-type]


def test_new_file_with_state() -> None:
    frame = FakeFrame()
    w = WxWindow(frame, runtime("sql_client"))  # type: ignore[arg-type]
    view = w.new_file(state={"connection": "dev"})
    assert view.get_state() == {"connection": "dev"}
    assert frame.opened[0].buffer.plugin_state == {"sql_client": {"connection": "dev"}}
    with pytest.raises(TypeError):
        w.new_file(state=["no"])  # type: ignore[arg-type]
    assert len(frame.opened) == 1  # checked before the tab opens
    plain = w.new_file("select 1")
    assert plain.get_state() == {}


def test_limits_match_the_api() -> None:
    assert view_state.MAX_STATE_BYTES == api.MAX_STATE_BYTES


# -- the host ---------------------------------------------------------------------------------
@dataclass(eq=False)
class Placeholder:
    state: ViewState
    buffer: Buffer | None = None


class FakeWindow:
    def __init__(self, views: list[FakeEditor], placeholders: list[Placeholder]) -> None:
        self._views = views
        self.lazy = SimpleNamespace(all_placeholders=lambda: placeholders)

    def all_views(self) -> list[FakeEditor]:
        return self._views


def test_uninstall_forgets_the_plugins_state_everywhere() -> None:
    both = {"sql_client": {"c": 1}, "vim": {"m": "n"}}
    ed = FakeEditor(Buffer(plugin_state=dict(both)))
    ph = Placeholder(ViewState(plugin_state=dict(both)))
    hot = Placeholder(ViewState(plugin_state=dict(both)), Buffer(plugin_state=dict(both)))
    app = SimpleNamespace(windows=[FakeWindow([ed], [ph, hot])])
    host = SimpleNamespace(app=app)
    host._forget_in = lambda frame, name: PluginHost._forget_in(host, frame, name)  # type: ignore[arg-type]
    PluginHost.forget_view_state(host, "sql_client")  # type: ignore[arg-type]
    for states in (ed.buffer.plugin_state, ph.state.plugin_state, hot.state.plugin_state):
        assert states == {"vim": {"m": "n"}}
    assert hot.buffer is not None and hot.buffer.plugin_state == {"vim": {"m": "n"}}


def test_knows_plugin() -> None:
    host = SimpleNamespace(started=False, records={})
    assert PluginHost.knows_plugin(host, "anything")  # type: ignore[arg-type]
    host.started, host.records = True, {"vim": object()}
    assert PluginHost.knows_plugin(host, "vim")  # type: ignore[arg-type]
    assert not PluginHost.knows_plugin(host, "gone")  # type: ignore[arg-type]
