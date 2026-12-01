"""Debug sessions for plugins (Plugin API 1.3.0, ``ctx.debug``): the pure rules.

``ui/plugins/debug.py`` starts sessions in a window's debugger (``ui/debug/bridge.py``) and
follows every session — the user's too — for the plugins; what needs no wx lives here:

* :func:`session_config` — a plugin's launch configuration (a ``launch.json`` entry as a
  mapping) checked and completed: JSON data, a ``name`` (``name=`` wins, else the
  configuration's, else ``"<plugin>: debug"``), no ``${input:…}`` (a plugin passes values
  itself), and ``python_path`` folded into ``env.PYTHONPATH``.
* :func:`merge_python_path` — the plugin's folders in front of ``PYTHONPATH``: the
  configuration's ``env`` value, else the editor's environment's.
* :func:`config_json` — a running session's configuration as a mapping again (sessions
  the user started from ``launch.json``).
* :func:`plugin_state` — the debugger's session states (``initializing`` … ``terminated``)
  as the plugins see them: ``"running"``, ``"stopped"``, ``"ended"``.
* :func:`stop_frame` — which frame of a stop's stack is "the" frame: the top one with a
  source file (the one the editor shows), else the top one.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import PurePath
from typing import Any, Literal

from untitled3000.core.launch import LaunchConfig

__all__ = [
    "EVAL_CONTEXTS",
    "PluginState",
    "check_eval_context",
    "check_python_path",
    "config_json",
    "merge_python_path",
    "plugin_state",
    "session_config",
    "stop_frame",
]

type PluginState = Literal["running", "stopped", "ended"]

EVAL_CONTEXTS: tuple[str, ...] = ("repl", "watch", "hover", "clipboard", "variables")
"""DAP ``evaluate`` contexts a plugin may ask for (debugpy shortens long values except in
``"clipboard"``)."""

_INPUT = "${input:"


def _json(value: Any, where: str) -> Any:
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as e:
        raise TypeError(f"{where} must be JSON data: {e}") from None


def check_python_path(value: Any) -> tuple[str, ...]:
    """``python_path``: absolute folders (``str`` / ``Path``), in order."""
    if value is None:
        return ()
    if isinstance(value, str | PurePath):
        value = [value]
    if not isinstance(value, Sequence):
        raise TypeError("python_path must be a list of folders")
    out: list[str] = []
    for item in value:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(item, str | PurePath) or not str(item).strip():
            raise TypeError(f"python_path: not a folder: {item!r}")
        s = os.fspath(item)  # pyright: ignore[reportUnknownArgumentType]
        if not os.path.isabs(s):
            raise ValueError(f"python_path: {s!r} is not an absolute path")
        if s not in out:
            out.append(s)
    return tuple(out)


def merge_python_path(paths: Sequence[str], current: str | None, *, sep: str = os.pathsep) -> str:
    """``paths`` in front of ``current`` (``PYTHONPATH``; None / "" = none), without
    duplicates."""
    out: list[str] = []
    for p in [*paths, *(current or "").split(sep)]:
        if p and p not in out:
            out.append(p)
    return sep.join(out)


def session_config(
    config: Any,
    *,
    plugin: str,
    name: str | None = None,
    python_path: Sequence[str] = (),
    base_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """A plugin's launch configuration, checked and completed (see the module docstring).
    ``TypeError`` / ``ValueError`` for bad input; the debugger's own checks
    (``core.launch.config_from_json``) follow."""
    if not isinstance(config, Mapping):
        raise TypeError("config must be a mapping (a launch.json configuration)")
    if not all(isinstance(k, str) for k in config):  # pyright: ignore[reportUnknownVariableType]
        raise TypeError("config keys must be strings")
    raw: dict[str, Any] = _json(dict(config), "config")  # pyright: ignore[reportUnknownArgumentType]
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name must be a non-empty string")
        raw["name"] = name
    elif not isinstance(raw.get("name"), str) or not raw["name"].strip():
        raw["name"] = f"{plugin}: debug"
    if _INPUT in json.dumps(raw):
        raise ValueError("${input:…} is for launch.json: put the value into the configuration")
    if python_path:
        if raw.get("request", "launch") != "launch" or "docker" in raw:
            raise ValueError("python_path is for local launches (not attach / docker)")
        env = raw.get("env")
        if env is None:
            env = raw["env"] = {}
        if not isinstance(env, dict):
            raise TypeError('"env" must be an object of strings')
        key = next((k for k in env if k.upper() == "PYTHONPATH"), "PYTHONPATH")  # pyright: ignore[reportUnknownVariableType]
        if key in env:
            current = env[key]
        else:
            base = os.environ if base_env is None else base_env
            current = next((v for k, v in base.items() if k.upper() == "PYTHONPATH"), None)
        if current is not None and not isinstance(current, str):
            raise TypeError('"env" must be an object of strings')
        env[key] = merge_python_path(python_path, current)
    return raw


def config_json(config: LaunchConfig) -> dict[str, Any]:
    """``config`` as a ``launch.json`` entry (unresolved ``${…}`` stay as written)."""
    out: dict[str, Any] = {"name": config.name, "type": config.type, "request": config.request}
    for key, value in (
        ("program", config.program),
        ("module", config.module),
        ("cwd", config.cwd),
        ("python", config.python),
        ("justMyCode", config.just_my_code),
        ("stopOnEntry", config.stop_on_entry),
    ):
        if value is not None:
            out[key] = value
    if config.args:
        out["args"] = list(config.args)
    if config.env:
        out["env"] = dict(config.env)
    if config.django:
        out["django"] = True
    if config.pytest:
        out["pytest"] = True
    if config.request == "attach" and config.port is not None:
        out["connect"] = {"host": config.host, "port": config.port}
    if config.build is not None:
        out["build"] = config.build if isinstance(config.build, str) else list(config.build)
    out.update(_json(dict(config.extra), "extra"))
    return out


def plugin_state(dap_state: str, previous: PluginState = "running") -> PluginState:
    """The plugin-facing state for the debugger's ``SessionState``: ``initializing`` /
    ``running`` → ``"running"``, ``stopped`` → ``"stopped"``, ``terminated`` → ``"ended"``;
    ``exited`` (the program ended, the adapter not yet) keeps ``previous``."""
    if dap_state == "stopped":
        return "stopped"
    if dap_state == "terminated":
        return "ended"
    if dap_state == "exited":
        return previous
    return "running"


def stop_frame[F](frames: Sequence[F], path_of: Any) -> F | None:
    """The frame a stop is "at": the first with a source file (``path_of(frame)`` not
    None), else the first; None without frames."""
    for f in frames:
        if path_of(f) is not None:
            return f
    return frames[0] if frames else None


def check_eval_context(value: Any) -> str:
    if value not in EVAL_CONTEXTS:
        raise ValueError(f"context must be one of {', '.join(EVAL_CONTEXTS)}")
    return str(value)
