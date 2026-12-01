"""The pure rules of debug sessions for plugins (``core/plugin_debug.py``, Plugin API 1.3.0)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from untitled3000.core.launch import LaunchConfig, config_from_json
from untitled3000.core.plugin_debug import (
    check_eval_context,
    check_python_path,
    config_json,
    merge_python_path,
    plugin_state,
    session_config,
    stop_frame,
)

HELPER = os.path.abspath("cad_runtime")
OTHER = os.path.abspath("other")


def test_session_config_completes_the_name() -> None:
    raw = {"type": "python", "module": "runner", "args": ["model.py"]}
    assert session_config(raw, plugin="cad")["name"] == "cad: debug"
    assert session_config({**raw, "name": "Model"}, plugin="cad")["name"] == "Model"
    assert session_config({**raw, "name": "Model"}, plugin="cad", name="Other")["name"] == "Other"
    out = session_config(raw, plugin="cad")
    assert out is not raw and "name" not in raw  # a copy
    assert config_from_json(out).module == "runner"


@pytest.mark.parametrize(
    ("config", "kwargs", "error"),
    [
        (["not", "a", "mapping"], {}, TypeError),
        ({1: "x"}, {}, TypeError),
        ({"program": object()}, {}, TypeError),
        ({"program": float("nan")}, {}, TypeError),
        ({"program": "${input:file}"}, {}, ValueError),
        ({"program": "a.py"}, {"name": "  "}, ValueError),
        ({"request": "attach", "port": 5678}, {"python_path": [HELPER]}, ValueError),
        ({"program": "a.py", "docker": {}}, {"python_path": [HELPER]}, ValueError),
        ({"program": "a.py", "env": ["x"]}, {"python_path": [HELPER]}, TypeError),
    ],
)
def test_bad_configs(config: object, kwargs: dict[str, object], error: type[Exception]) -> None:
    with pytest.raises(error):
        session_config(config, plugin="cad", **kwargs)  # pyright: ignore[reportArgumentType]


def test_python_path_goes_in_front_of_pythonpath() -> None:
    sep = os.pathsep
    out = session_config({"module": "runner"}, plugin="cad", python_path=[HELPER], base_env={})
    assert out["env"] == {"PYTHONPATH": HELPER}
    out = session_config(
        {"module": "runner"},
        plugin="cad",
        python_path=[HELPER],
        base_env={"PYTHONPATH": OTHER},
    )
    assert out["env"]["PYTHONPATH"] == f"{HELPER}{sep}{OTHER}"
    out = session_config(  # the configuration's own value wins over the editor's
        {"module": "runner", "env": {"PythonPath": f"{OTHER}{sep}{HELPER}", "X": "1"}},
        plugin="cad",
        python_path=[HELPER],
        base_env={"PYTHONPATH": "/ignored"},
    )
    assert out["env"] == {"PythonPath": f"{HELPER}{sep}{OTHER}", "X": "1"}
    assert merge_python_path(["a", "b"], None, sep=";") == "a;b"
    assert merge_python_path(["a"], "a;;c", sep=";") == "a;c"


def test_check_python_path() -> None:
    assert check_python_path(None) == ()
    assert check_python_path(Path(HELPER)) == (HELPER,)
    assert check_python_path([HELPER, Path(HELPER), OTHER]) == (HELPER, OTHER)
    with pytest.raises(ValueError, match="absolute"):
        check_python_path(["relative"])
    with pytest.raises(TypeError):
        check_python_path([1])
    with pytest.raises(TypeError):
        check_python_path(42)


def test_config_json_round_trips() -> None:
    raw = {
        "name": "Run app",
        "type": "python",
        "request": "launch",
        "program": "${workspaceFolder}/app.py",
        "args": ["--debug"],
        "cwd": "${workspaceFolder}",
        "env": {"APP_ENV": "dev", "X": None},
        "justMyCode": False,
        "django": True,
        "build": ["make", "all"],
        "rules": [{"path": "x", "include": False}],
    }
    cfg = config_from_json(raw)
    assert config_json(cfg) == raw
    attach = config_from_json({"name": "A", "request": "attach", "connect": {"port": 5678}})
    assert config_json(attach)["connect"] == {"host": "localhost", "port": 5678}
    assert config_json(LaunchConfig("M", module="m"))["module"] == "m"


def test_plugin_state() -> None:
    assert plugin_state("initializing") == "running"
    assert plugin_state("running") == "running"
    assert plugin_state("stopped") == "stopped"
    assert plugin_state("exited", "running") == "running"
    assert plugin_state("exited", "stopped") == "stopped"
    assert plugin_state("terminated") == "ended"


def test_stop_frame_prefers_one_with_a_file() -> None:
    frames = [("native", None), ("script", "a.py"), ("lib", "b.py")]
    assert stop_frame(frames, lambda f: f[1]) == ("script", "a.py")
    assert stop_frame([("native", None)], lambda f: f[1]) == ("native", None)
    assert stop_frame([], lambda f: f) is None


def test_eval_contexts() -> None:
    assert check_eval_context("clipboard") == "clipboard"
    with pytest.raises(ValueError):
        check_eval_context("shell")
