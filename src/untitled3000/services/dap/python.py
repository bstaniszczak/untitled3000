"""Which Python runs the debuggee, and the environment it gets.

Interpreter lookup (first hit wins; like the language servers, ``services/lsp/servers.py``):

1. the launch configuration's ``"python"`` (an executable, a command on PATH or a venv
   folder) — an error if it does not exist, never a silent fallback;
2. the project's ``.untitled/project.json`` ``"python"`` (same forms, or
   ``{"interpreter": …}``);
3. the project's virtual environment: ``<root>/.venv`` then ``<root>/venv``;
4. ``python`` on ``PATH`` (on Windows the Microsoft Store alias in ``WindowsApps`` is skipped:
   it opens the Store instead of running Python);
5. the Python **bundled** with an installed build (:mod:`untitled3000.core.bundled`), so
   Python files run and debug right after installing;
6. the editor's own interpreter (``sys.executable``) — not in an installed build, whose
   executable is the editor itself (an error then: a build without a bundled Python).

The debuggee does **not** need debugpy installed: the adapter runs from the editor's
environment and starts the debuggee through debugpy's launcher with ``"python"`` set to the
interpreter found here (see ``docs/dev/debugger.md``).

:func:`debuggee_env` computes the environment *changes* for the debuggee: the editor's own
virtual environment (when the editor runs from one, e.g. ``uv run``) is removed from
``PATH`` / ``VIRTUAL_ENV``, and the debuggee's venv (if any) is "activated" instead.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from untitled3000.core import bundled, programs
from untitled3000.core.launch import LaunchError
from untitled3000.core.paths import is_frozen
from untitled3000.services.lsp.servers import IS_WINDOWS, path_python, venv_python

type InterpreterSource = Literal["config", "project", "venv", "path", "bundled", "editor"]


@dataclass(frozen=True, slots=True)
class Interpreter:
    path: str
    source: InterpreterSource
    venv: str | None = None  # the virtual environment the interpreter belongs to


def _bin_name() -> str:
    return "Scripts" if IS_WINDOWS else "bin"


def _exe_name() -> str:
    return "python.exe" if IS_WINDOWS else "python"


def venv_of(exe: str | os.PathLike[str]) -> str | None:
    """The venv folder ``exe`` belongs to (``<venv>/Scripts/python.exe`` + ``pyvenv.cfg``)."""
    p = Path(exe)
    d = p.parent
    if d.name.lower() == _bin_name().lower() and (d.parent / "pyvenv.cfg").is_file():
        return str(d.parent)
    if (d / "pyvenv.cfg").is_file():  # some POSIX layouts / conda-like
        return str(d)
    return None


def _from_value(value: str, root: Path | None, search_path: str | None) -> str | None:
    """An interpreter given as executable path, venv folder or command name."""
    v = os.path.expandvars(os.path.expanduser(value.strip()))
    if not v:
        return None
    has_dir = os.sep in v or "/" in v or (IS_WINDOWS and ":" in v)
    if has_dir:
        p = Path(v)
        if not p.is_absolute() and root is not None:
            p = root / p
        p = Path(os.path.normpath(p))
        if p.is_dir():
            exe = p / _bin_name() / _exe_name()
            return str(exe) if exe.is_file() else None
        if p.is_file():
            return str(p)
        found = programs.which(str(p))
        return found
    # a bare name: a venv folder in the project (".venv", "venv") wins over a command on PATH
    if root is not None and (root / v).is_dir():
        exe = root / v / _bin_name() / _exe_name()
        return str(exe) if exe.is_file() else None
    return programs.which(v, path=search_path) if search_path is not None else programs.which(v)


def resolve_interpreter(
    root: Path | None,
    *,
    configured: str | None = None,
    project_python: Any = None,
    search_path: str | None = None,
    tools: Path | None = None,
) -> Interpreter:
    """See the module docstring. Raises :class:`~untitled3000.core.launch.LaunchError` when
    an explicitly configured interpreter does not exist. Blocking (file checks): call it off
    the GUI thread. ``search_path`` / ``tools`` override ``PATH`` / the bundle (tests)."""
    if configured:
        exe = _from_value(configured, root, search_path)
        if exe is None:
            raise LaunchError(f'"python": interpreter not found: {configured}')
        return Interpreter(exe, "config", venv_of(exe))
    proj = project_python
    if isinstance(proj, Mapping):
        proj = proj.get("interpreter")
    if isinstance(proj, str) and proj.strip():
        exe = _from_value(proj, root, search_path)
        if exe is None:
            raise LaunchError(f'project.json "python": interpreter not found: {proj}')
        return Interpreter(exe, "project", venv_of(exe))
    if root is not None:
        vp = venv_python(root)
        if vp is not None:
            return Interpreter(str(vp), "venv", venv_of(vp))
    exe = path_python(search_path)
    if exe is not None:
        return Interpreter(exe, "path", venv_of(exe))
    shipped = bundled.program("python", tools)
    if shipped is not None:
        return Interpreter(shipped[0], "bundled")
    if is_frozen():  # an installed build: sys.executable is the editor itself, not a Python
        raise LaunchError(
            'no Python interpreter found: set "python" in launch.json or put python on PATH'
        )
    return Interpreter(sys.executable, "editor", venv_of(sys.executable))


def _editor_venv() -> str | None:
    return sys.prefix if sys.prefix != sys.base_prefix else None


def debuggee_env(
    interpreter: Interpreter,
    base_env: Mapping[str, str] | None = None,
    *,
    editor_venv: str | Literal["detect"] | None = "detect",
) -> dict[str, str | None]:
    """Environment changes (``None`` = unset) that make the debuggee see its own venv
    instead of the editor's (``editor_venv``: the editor's venv, detected by default).
    Empty when nothing needs to change."""
    env = dict(os.environ if base_env is None else base_env)
    own = _editor_venv() if editor_venv == "detect" else editor_venv
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    parts = [p for p in env.get(path_key, "").split(os.pathsep) if p]
    changes: dict[str, str | None] = {}

    def same(a: str, b: str) -> bool:
        na, nb = os.path.normcase(os.path.normpath(a)), os.path.normcase(os.path.normpath(b))
        return na == nb

    new_parts = list(parts)
    if own and (interpreter.venv is None or not same(own, interpreter.venv)):
        own_bin = os.path.join(own, _bin_name())
        new_parts = [p for p in new_parts if not same(p, own_bin)]
        venv_var = next((k for k in env if k.upper() == "VIRTUAL_ENV"), None)
        if venv_var is not None and same(env[venv_var], own):
            changes["VIRTUAL_ENV"] = None
    if interpreter.venv is not None:
        vbin = os.path.join(interpreter.venv, _bin_name())
        new_parts = [vbin, *(p for p in new_parts if not same(p, vbin))]
        changes["VIRTUAL_ENV"] = interpreter.venv
    if new_parts != parts:
        changes["PATH"] = os.pathsep.join(new_parts)
    return changes
