"""Plugin web surfaces (API 1.2.0) without windows: the bookkeeping of ``ui/plugins/web.py``
(validation, messages, states, the session, stopping) over a fake host. What a page serves:
``test_webview_site.py``.

With real web views: ``test_plugin_web.py`` (GUI, CI)."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.plugin_helpers import FIXTURES
from untitled3000 import api
from untitled3000.core import webview as rules
from untitled3000.core.async_bridge import ManualDispatcher
from untitled3000.ui.plugins.plugin_ui import PluginUI
from untitled3000.ui.plugins.web import PaneSurface
from untitled3000.ui.plugins.wx_api import PluginRuntime


class FakeLog:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, str]] = []

    def write(self, plugin: str, level: str, message: str, exc: Any = None) -> None:
        self.lines.append((plugin, level, message))


class FakeHost:
    def __init__(self) -> None:
        self.app = SimpleNamespace(
            windows=[],
            settings=SimpleNamespace(get=lambda k, d=None: d),
            dispatcher=ManualDispatcher(),
        )
        self.ui = PluginUI(self)  # type: ignore[arg-type]
        self.log = FakeLog()
        self.reports: list[tuple[str, BaseException | None]] = []
        self.activated: list[str] = []
        self.on_activate: Any = None
        self.declared: list[tuple[str, str]] = []  # (key, title): contributes.panes

    def declared_panes(self) -> list[tuple[str, str]]:
        return list(self.declared)

    def report(self, rec: Any, message: str, exc: BaseException | None = None) -> None:
        self.reports.append((message, exc))

    def activate(self, name: str, reason: str = "api") -> bool:
        self.activated.append(name)
        if self.on_activate is not None:
            self.on_activate()
            return True
        return False


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    dest = tmp_path / "webdemo"
    shutil.copytree(FIXTURES / "webdemo", dest)
    return dest


def runtime(host: FakeHost, path: Path, name: str = "webdemo") -> PluginRuntime:
    manifest = SimpleNamespace(version="1.0.0", web_wasm=True)
    record = SimpleNamespace(name=name, manifest=manifest, path=path)
    return PluginRuntime(host, record)  # type: ignore[arg-type]


def _msg(kind: str, data: Any = None) -> rules.PageMessage:
    return rules.PageMessage(kind, data)


# -- panes -----------------------------------------------------------------------------------
def test_web_pane_checks_its_arguments(plugin: Path) -> None:
    host = FakeHost()
    rt = runtime(host, plugin)
    with pytest.raises(ValueError, match="pane id"):
        rt.web_pane("Bad-Id", title="X")
    with pytest.raises(ValueError, match="title"):
        rt.web_pane("demo", title=" ")
    with pytest.raises(ValueError, match="placement"):
        rt.web_pane("demo", title="X", placement="top")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="web/ folder"):
        rt.web_pane("demo", title="X", entry="main.py")
    with pytest.raises(ValueError, match="web/ folder"):
        rt.web_pane("demo", title="X", entry="web/../main.py")
    with pytest.raises(ValueError, match="does not exist"):
        rt.web_pane("demo", title="X", entry="web/missing.html")
    pane = rt.web_pane("demo", title="Demo")
    assert isinstance(pane, api.WebSurface)
    assert pane.id == "webdemo.demo"
    with pytest.raises(ValueError, match="exists already"):
        rt.web_pane("demo", title="Again")
    assert host.ui.web.titles() == [("webdemo.demo", "Demo")]


def test_pane_messages_state_and_stop(plugin: Path) -> None:
    host = FakeHost()
    rt = runtime(host, plugin)
    pane = rt.web_pane("demo", title="Demo", placement="bottom")
    got: list[Any] = []
    sub = pane.on_message(got.append)
    impl: Any = pane
    impl._page_event(_msg("message", {"kind": "ping"}))
    assert got == [{"kind": "ping"}]

    def broken(_m: Any) -> None:
        raise ZeroDivisionError

    pane.on_message(broken)
    impl._page_event(_msg("message", 2))
    assert got == [{"kind": "ping"}, 2]
    assert [m for m, _e in host.reports] == ["webdemo.demo message handler failed"]
    sub.dispose()
    impl._page_event(_msg("message", 3))
    assert got == [{"kind": "ping"}, 2]

    impl._page_event(_msg("state", {"tab": 2}))  # u3k.setState
    assert pane.state == {"tab": 2}
    pane.set_state([1, 2])
    assert pane.state == [1, 2]
    with pytest.raises(TypeError):
        pane.set_state({1, 2})
    with pytest.raises(ValueError):
        pane.set_state("x" * (rules.MAX_STATE_BYTES + 1))
    with pytest.raises(TypeError):
        pane.post(object())
    pane.post({"no": "pages yet"})  # no window: nothing to do, no error
    assert not pane.visible

    impl._page_event(_msg("error", {"message": "boom", "source": "main.js", "line": 3}))
    assert host.log.lines[-1] == ("webdemo", "warning", "webdemo.demo page: boom (main.js:3)")

    assert host.ui.web_session() == {"webdemo.demo": [1, 2]}
    rt.dispose()
    assert host.ui.web.panes == {}
    impl._page_event(_msg("message", 4))  # a late message after the stop: dropped
    assert got == [{"kind": "ping"}, 2]
    assert host.ui.web_session() == {"webdemo.demo": [1, 2]}  # kept for the next start


def test_states_from_the_session(plugin: Path) -> None:
    host = FakeHost()
    host.ui.restore_web_session({"webdemo.demo": {"a": 1}, "other.x": 5, 3: "bad"})
    host.ui.restore_web_session("not a dict")
    rt = runtime(host, plugin)
    pane = rt.web_pane("demo", title="Demo")
    assert pane.state == {"a": 1}
    pane.set_state({"a": 2})
    host.ui.restore_web_session({"webdemo.demo": {"a": 1}})  # a live pane keeps its state
    assert pane.state == {"a": 2}
    assert host.ui.web_session() == {"webdemo.demo": {"a": 2}, "other.x": 5}


def test_toggle_starts_the_plugin_of_a_missing_pane(plugin: Path) -> None:
    host = FakeHost()
    frame: Any = SimpleNamespace()
    assert not host.ui.web.toggle(frame, "webdemo.demo")
    assert host.activated == ["webdemo"]
    toggled: list[Any] = []

    def activate() -> None:
        pane: Any = runtime(host, plugin).web_pane("demo", title="Demo")
        pane.toggle = toggled.append

    host.on_activate = activate
    assert host.ui.web.toggle(frame, "webdemo.demo")
    assert toggled == [frame]
    assert host.ui.web.toggle(frame, "webdemo.demo")  # running now: no second start
    assert host.activated == ["webdemo", "webdemo"]


def test_stopped_plugin_gets_no_pane(plugin: Path) -> None:
    host = FakeHost()
    rt = runtime(host, plugin)
    rt.dispose()
    with pytest.raises(RuntimeError):
        rt.web_pane("demo", title="Demo")


def test_api_limits_match_the_rules() -> None:
    assert api.MAX_MESSAGE_BYTES == rules.MAX_PAGE_MESSAGE_BYTES
    assert api.MAX_STATE_BYTES == rules.MAX_STATE_BYTES


def test_visibility_handlers_hear_changes_once_settled(
    plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost()
    rt = runtime(host, plugin)
    pane = rt.web_pane("demo", title="Demo")
    shown = {"now": False}
    monkeypatch.setattr(PaneSurface, "visible", property(lambda self: shown["now"]))
    impl: Any = pane
    heard: list[bool] = []
    with pytest.raises(TypeError, match="function"):
        pane.on_visible(None)  # type: ignore[arg-type]
    sub = pane.on_visible(heard.append)
    dispatcher: ManualDispatcher = host.app.dispatcher
    shown["now"] = True
    for _ in range(3):  # several events in one turn: one check
        impl._visibility_changed()
    assert heard == []  # not before things settled
    dispatcher.run_pending()
    assert heard == [True]
    impl._visibility_changed()  # no change: nothing
    dispatcher.run_pending()
    assert heard == [True]

    def broken(_v: bool) -> None:
        raise ZeroDivisionError

    pane.on_visible(broken)
    shown["now"] = False
    impl._visibility_changed()
    dispatcher.run_pending()
    assert heard == [True, False]
    assert [m for m, _e in host.reports] == ["webdemo.demo visibility handler failed"]
    sub.dispose()
    shown["now"] = True
    impl._visibility_changed()
    dispatcher.run_pending()
    assert heard == [True, False]
    rt.dispose()  # the plugin stops: nothing more
    impl._visibility_changed()
    dispatcher.run_pending()
    assert heard == [True, False]
