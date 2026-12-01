"""Debug sessions for plugins in the real editor (API 1.3.0, ``ctx.debug``): a plugin
runtime (``cad``) starts a session that the Debug UI shows, follows it (and the user's
sessions), gets its stops with frames and evaluates in the stopped frame — against the fake
adapter (fast) and real debugpy with a runner module on ``python_path`` (marker
``dap_integration``). The pure rules: tests/core/test_plugin_debug.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000 import api

pytestmark = pytest.mark.gui

HAS_DEBUGPY = importlib.util.find_spec("debugpy") is not None
TIMEOUT = 30.0


@pytest.fixture
def plugin(u3k: Any, tmp_path: Path) -> Iterator[Any]:
    """A running plugin ``cad`` (its runtime, as ``activate`` would get it)."""
    from untitled3000.ui.plugins.host import PluginRecord
    from untitled3000.ui.plugins.wx_api import PluginRuntime

    folder = tmp_path / "cad"
    folder.mkdir()
    rec = PluginRecord("cad", folder, builtin=False)
    rt = rec.runtime = PluginRuntime(u3k.app.plugins, rec)
    yield rt
    rt.dispose()


def _project(frame: Any, tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    cfg = root / ".untitled" / "project.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"python": sys.executable}), encoding="utf-8")
    frame.workspace.load(root)
    wait_project(frame)
    return frame.project_root


def _fake_adapter() -> None:
    from untitled3000.services.dap.adapters import register_adapter

    helpers = Path(__file__).resolve().parents[1] / "services" / "dap" / "dap_helpers.py"
    spec = importlib.util.spec_from_file_location("u3k_dap_helpers", helpers)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    register_adapter(mod.FakeAdapter())


def _fake(tmp_path: Path, root: Path, **cfg: Any) -> dict[str, Any]:
    _fake_adapter()
    path = tmp_path / "fake.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return {"type": "fake", "program": str(root / "prog.py"), "fake_config": str(path)}


def _wait(pending: api.Pending[Any], timeout: float = TIMEOUT) -> Any:
    assert pump(lambda: pending.done, timeout=timeout), pending
    return pending.result()


def _failure(pending: api.Pending[Any], timeout: float = TIMEOUT) -> BaseException:
    assert pump(lambda: pending.done, timeout=timeout), pending
    with pytest.raises(BaseException) as info:
        pending.result()
    return info.value


PROG = "".join(f"line{i}\n" for i in range(20))


# == the fake adapter ===========================================================================
def test_plugin_session_stops_evaluates_and_ends(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    root = _project(u3k, tmp_path, {"prog.py": PROG})
    dbg = u3k.debug
    dbg.store.add(str(root / "prog.py"), 4)
    seen: list[str] = []
    stops: list[api.StoppedEvent] = []
    continued: list[int] = []
    ended: list[str] = []

    def started(s: api.DebugSession) -> None:
        seen.append(f"started {s.name} by {s.started_by}")
        s.on_stopped(stops.append)  # before the first stop
        s.on_continued(lambda: continued.append(1))
        s.on_ended(lambda: ended.append(s.state))

    plugin.debug.on_session_started(started)
    plugin.debug.on_session_ended(lambda s: seen.append(f"ended {s.id}"))
    pending = plugin.debug.start(_fake(tmp_path, root), name="Model")
    session = _wait(pending)
    assert isinstance(session, api.DebugSession)
    assert seen == ["started Model by cad"]
    assert session.config["type"] == "fake" and session.config["name"] == "Model"
    assert session.project_root == root and session.started_by == "cad"
    assert [s.id for s in plugin.debug.sessions] == [session.id]
    # the editor's Debug UI shows it like its own
    assert pump(lambda: dbg.stopped, timeout=TIMEOUT)
    assert dbg.sname == "Model"
    assert dbg.state.last_config != "Model"  # not "the last used" of the project
    assert pump(lambda: len(stops) == 1, timeout=TIMEOUT)
    stop = stops[0]
    assert stop.reason == "breakpoint" and stop.thread_id == 1
    assert stop.frames and stop.frame_id == stop.frames[0].id
    assert stop.frames[0].line == 4 and stop.frames[0].path is not None
    assert session.state == "stopped" and session.last_stop == stop

    result = _wait(session.evaluate("a + 41"))
    assert result == api.EvalResult("42", "int", 0)
    err = _failure(session.evaluate("nope + 1"))
    assert isinstance(err, api.DebugError) and "nope" in str(err)
    scopes = _wait(session.scopes())
    assert scopes == [api.Scope("Locals", 1000)]
    variables = _wait(session.variables(scopes[0].variables_reference))
    assert api.Variable("a", "1", "int", 0) in variables
    frames = _wait(session.stack_trace())
    assert len(frames) > len(stop.frames)  # every frame, not only the first 20
    with pytest.raises(ValueError):
        session.evaluate("a", context="shell")  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValueError):
        session.variables(0)

    # a late on_stopped hears the current stop
    late: list[api.StoppedEvent] = []
    session.on_stopped(late.append)
    assert pump(lambda: late == [stop])

    # one session per window
    busy = _failure(plugin.debug.start(_fake(tmp_path, root), name="Second"))
    assert isinstance(busy, api.DebugError) and "stop it first" in str(busy)

    assert u3k.run_command("debug.continue")
    assert pump(lambda: continued == [1] and session.state != "stopped", timeout=TIMEOUT)
    assert pump(lambda: ended == ["ended"], timeout=TIMEOUT)
    assert session.state == "ended" and session.exit_code == 0
    assert seen[-1] == f"ended {session.id}"
    assert plugin.debug.sessions == []
    assert isinstance(_failure(session.evaluate("a")), api.DebugError)
    after: list[int] = []
    session.on_ended(lambda: after.append(1))  # ended already: called soon
    assert pump(lambda: after == [1])


def test_stop_ends_a_plugin_session_and_a_new_one_can_start(
    u3k: Any, tmp_path: Path, plugin: Any
) -> None:
    root = _project(u3k, tmp_path, {"prog.py": PROG})
    u3k.debug.store.add(str(root / "prog.py"), 2)
    first = _wait(plugin.debug.start(_fake(tmp_path, root)))
    assert first.name == "cad: debug"
    assert pump(lambda: first.state == "stopped", timeout=TIMEOUT)
    again: list[Any] = []

    def restart() -> None:  # a new session from on_ended
        again.append(plugin.debug.start(_fake(tmp_path, root), name="Again"))

    first.on_ended(restart)
    first.stop()
    assert pump(lambda: first.state == "ended", timeout=TIMEOUT)
    assert pump(lambda: bool(again))
    second = _wait(again[0])
    assert second.name == "Again" and second.id != first.id
    assert pump(lambda: u3k.debug.sname == "Again" and u3k.debug.alive)
    second.stop()
    assert pump(lambda: not u3k.debug.alive, timeout=TIMEOUT)


def test_plugins_follow_the_users_sessions(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    from untitled3000.core.launch import config_from_json

    root = _project(u3k, tmp_path, {"prog.py": PROG})
    u3k.debug.store.add(str(root / "prog.py"), 3)
    started: list[api.DebugSession] = []
    plugin.debug.on_session_started(started.append)
    raw = {"name": "Mine", **_fake(tmp_path, root)}
    u3k.debug._launch(config_from_json(raw), None)  # the user picked it
    assert pump(lambda: len(started) == 1, timeout=TIMEOUT)
    session = started[0]
    assert session.started_by is None and session.name == "Mine"
    assert session.config["fake_config"] == raw["fake_config"]
    assert pump(lambda: session.state == "stopped", timeout=TIMEOUT)
    assert pump(lambda: session.last_stop is not None, timeout=TIMEOUT)
    assert _wait(session.evaluate("text")).value == "'zażółć gęślą jaźń'"
    u3k.run_command("debug.stop")
    assert pump(lambda: session.state == "ended", timeout=TIMEOUT)


def test_bad_starts(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    root = _project(u3k, tmp_path, {"prog.py": PROG})
    with pytest.raises(TypeError):
        plugin.debug.start(["program", "x.py"])
    with pytest.raises(ValueError):
        plugin.debug.start({"program": "x.py", "type": "no-such-debugger"})
    with pytest.raises(ValueError):
        plugin.debug.start({"program": "${input:x}"})
    with pytest.raises(ValueError):
        plugin.debug.start({"program": "x.py"}, python_path=["relative"])
    with pytest.raises(ValueError, match="no window"):
        plugin.debug.start({"program": "x.py"}, project_root=tmp_path / "elsewhere")
    missing = plugin.debug.start(
        {"program": str(root / "prog.py"), "python": str(tmp_path / "no" / "python.exe")},
        project_root=root,
    )
    err = _failure(missing)
    assert isinstance(err, api.DebugError) and "interpreter not found" in str(err)
    assert not u3k.debug.alive
    plugin.dispose()
    with pytest.raises(RuntimeError):
        plugin.debug.start({"program": "x.py"})


# == real debugpy: a runner module of the plugin ================================================
RUNNER = '''\
"""The plugin's runner: show_object() for the script, then run it as __main__."""
import builtins
import runpy
import sys

shapes = []


def show_object(obj, name=None):
    shapes.append((name, obj))


builtins.show_object = show_object
script = sys.argv[1]
sys.argv = sys.argv[1:]
runpy.run_path(script, run_name="__main__")
'''

MODEL = """\
width = 10
height = 4
area = width * height
show_object(area, name="plate")
print("done", area)
"""


@pytest.mark.dap_integration
@pytest.mark.skipif(not HAS_DEBUGPY, reason="debugpy missing")
def test_debugpy_session_with_a_runner_module(u3k: Any, tmp_path: Path, plugin: Any) -> None:
    root = _project(u3k, tmp_path, {"model.py": MODEL})
    helper = plugin.path / "runtime"
    helper.mkdir()
    (helper / "cad_runner.py").write_text(RUNNER, encoding="utf-8")
    script = root / "model.py"
    u3k.debug.store.add(str(script), 4)  # print(...), 0-based
    stops: list[api.StoppedEvent] = []
    plugin.debug.on_session_started(lambda s: s.on_stopped(stops.append))
    pending = plugin.debug.start(
        {"type": "python", "module": "cad_runner", "args": [str(script)], "cwd": str(root)},
        name="CAD: model.py",
        python_path=[helper],
    )
    session = _wait(pending)
    assert session.config["env"]["PYTHONPATH"].startswith(str(helper))
    assert pump(lambda: bool(stops), timeout=TIMEOUT)
    stop = stops[0]
    top = next(f for f in stop.frames if f.id == stop.frame_id)
    assert top.path is not None and top.path.name == "model.py" and top.line == 4
    assert _wait(session.evaluate("area")).value == "40"
    assert _wait(session.evaluate("callable(show_object)")).value == "True"
    shown = _wait(session.evaluate("show_object.__globals__['shapes']", context="clipboard"))
    assert shown.value == "[('plate', 40)]"  # line 4 (0-based): after show_object
    scopes = _wait(session.scopes())
    names = {v.name for v in _wait(session.variables(scopes[0].variables_reference))}
    assert {"width", "height", "area"} <= names
    assert u3k.run_command("debug.continue")
    assert pump(lambda: session.state == "ended", timeout=TIMEOUT)
    assert session.exit_code == 0
    assert "done 40" in u3k.debug.panes.console.text()
