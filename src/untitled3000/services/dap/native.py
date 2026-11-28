"""Debug adapters for native programs (C, C++, anything with DWARF / PDB debug info).

* ``"type": "lldb-dap"`` — LLVM's ``lldb-dap`` (formerly ``lldb-vscode``) over stdio. Found
  via ``debug.lldb_dap_path`` / the launch key ``"debuggerPath"``, else ``PATH``, else the
  LLVM install folders (:func:`untitled3000.core.toolchain.llvm_bin_dirs`). Tested on
  Windows with LLVM 21 (see ``docs/dev/debugger.md`` → "C / C++").
* ``"type": "gdb"`` — GDB's built-in DAP server, ``gdb --interpreter=dap`` (GDB ≥ 14, built
  with Python). Found via ``debug.gdb_path`` / ``"debuggerPath"`` (e.g. a cross gdb such as
  ``xtensa-esp32-elf-gdb``), else ``gdb`` on ``PATH``. Declared and unit-tested only.

Launch configuration keys we interpret (everything else goes to the adapter unchanged, so
every adapter option works: ``initCommands``, ``sourceMap``, ``stopAtBeginningOfMainSubprogram``
…): ``program`` (``.exe`` is appended on Windows when only that exists), ``args``, ``cwd``,
``env`` (``null`` removes a variable: it is removed from the adapter's environment, which the
debuggee inherits), ``stopOnEntry``, ``debuggerPath``; attach: ``pid`` / ``processId`` (a
number or a numeric string such as ``"${input:pid}"``), gdb's ``target``
(``"localhost:3333"`` → ``target remote``).

**lldb-dap on Windows needs a Python DLL.** LLVM's Windows build links ``liblldb.dll``
against one CPython version (LLVM 21: ``python310.dll``). When that DLL is not on ``PATH``,
:class:`LldbDapAdapter` looks in ``debug.lldb_python_dir`` (only there, when set), then in the
usual CPython install folders, and puts the folder first on the adapter's ``PATH``; nothing
found → a :class:`~untitled3000.core.launch.LaunchError` that says what to install.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any

from untitled3000.core import toolchain
from untitled3000.core.launch import LaunchConfig, LaunchError
from untitled3000.services.dap.adapters import AdapterCommand, PreparedLaunch, ProjectContext
from untitled3000.services.dap.config import DebugSettings

# keys of LaunchConfig.extra that are ours, never sent to the adapter
_OWN_KEYS = frozenset({"debuggerPath", "processId", "pid"})


def _pid(config: LaunchConfig) -> int | None:
    raw = config.extra.get("pid", config.extra.get("processId"))
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise LaunchError('"pid" must be a process id (a number)', config=config.name)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    raise LaunchError(f'"pid" must be a process id (a number), not {raw!r}', config=config.name)


def program_path(program: str) -> str:
    """``program`` as given, or with ``.exe`` appended on Windows when only that exists."""
    if (
        toolchain.IS_WINDOWS
        and not os.path.exists(program)
        and not program.lower().endswith(".exe")
        and os.path.isfile(program + ".exe")
    ):
        return program + ".exe"
    return program


def adapter_env(config: LaunchConfig) -> dict[str, str]:
    """The adapter's environment: the editor's, minus the variables the configuration unsets
    (``"env": {"NAME": null}``) — the debuggee inherits the adapter's environment."""
    env = dict(os.environ)
    for k, v in config.env.items():
        if v is None:
            for key in [e for e in env if os.path.normcase(e) == os.path.normcase(k)]:
                del env[key]
    return env


def debuggee_env(config: LaunchConfig) -> dict[str, str]:
    """The variables the configuration sets (``null`` ones are handled by :func:`adapter_env`)."""
    return {k: v for k, v in config.env.items() if v is not None}


class _NativeAdapter:
    type: str
    adapter_id: str
    label: str
    names: tuple[str, ...]
    setting: str  # DebugSettings field with the configured path
    install_hint: str

    def find(self, config: LaunchConfig, settings: DebugSettings, project: ProjectContext) -> str:
        configured = config.extra.get("debuggerPath") or getattr(settings, self.setting)
        if configured is not None and not isinstance(configured, str):
            raise LaunchError('"debuggerPath" must be a string', config=config.name)
        exe = toolchain.find_program(
            self.names,
            configured=configured or None,
            root=project.root,
            extra_dirs=self.extra_dirs(),
            search_path=project.search_path,
        )
        if exe is None:
            if configured:
                msg = f"{self.label}: {configured} not found (debug.{self.setting} / debuggerPath)"
            else:
                msg = f"{self.names[0]} not found: {self.install_hint}"
            raise LaunchError(msg, config=config.name)
        return exe

    def extra_dirs(self) -> list[Path]:
        return []

    def _common(self, config: LaunchConfig) -> dict[str, Any]:
        return {"name": config.name, "type": self.type, "request": config.request}

    def _extra(self, config: LaunchConfig) -> dict[str, Any]:
        return {k: v for k, v in config.extra.items() if k not in _OWN_KEYS}

    def _launch_args(self, config: LaunchConfig, settings: DebugSettings) -> dict[str, Any]:
        if not config.program:
            raise LaunchError('needs "program" (the executable to debug)', config=config.name)
        program = program_path(config.program)
        if not os.path.isfile(program):
            raise LaunchError(
                f'program not found: {program} (build it first, or fix "program")',
                config=config.name,
            )
        args = {
            **self._common(config),
            "program": program,
            "args": list(config.args),
            "stopOnEntry": settings.stop_on_entry
            if config.stop_on_entry is None
            else config.stop_on_entry,
        }
        if config.cwd:
            args["cwd"] = config.cwd
        env = debuggee_env(config)
        if env:
            args["env"] = env
        return args

    def _attach_args(self, config: LaunchConfig) -> dict[str, Any]:
        args = self._common(config)
        pid = _pid(config)
        if pid is not None:
            args["pid"] = pid
        if config.program:
            args["program"] = program_path(config.program)
        return args


class LldbDapAdapter(_NativeAdapter):
    type = "lldb-dap"
    adapter_id = "lldb-dap"
    label = "C/C++ (lldb-dap)"
    names = ("lldb-dap", "lldb-vscode")  # lldb-vscode: LLVM ≤ 17
    setting = "lldb_dap_path"
    install_hint = "install LLVM (it ships lldb-dap) or set debug.lldb_dap_path"

    def extra_dirs(self) -> list[Path]:
        return toolchain.llvm_bin_dirs()

    def prepare(
        self, config: LaunchConfig, settings: DebugSettings, project: ProjectContext
    ) -> PreparedLaunch:
        exe = self.find(config, settings, project)
        env = adapter_env(config)
        notes = [f"adapter: {exe}"]
        if toolchain.IS_WINDOWS:
            notes += self._python_dll(exe, env, settings, project, config)
        if config.request == "attach":
            args = self._attach_args(config)
            if "pid" not in args and not config.extra.get("waitFor"):
                raise LaunchError(
                    'an lldb-dap "attach" needs "pid" (or "program" + "waitFor": true)',
                    config=config.name,
                )
        else:
            args = self._launch_args(config, settings)
        args.update(self._extra(config))
        command = AdapterCommand((exe,), env=env)
        return PreparedLaunch(command, config.request, args, None, tuple(notes))

    def _python_dll(
        self,
        exe: str,
        env: dict[str, str],
        settings: DebugSettings,
        project: ProjectContext,
        config: LaunchConfig,
    ) -> list[str]:
        dll = _python_dll_needed(str(Path(exe).parent))
        if dll is None:
            return []
        configured = settings.lldb_python_dir or None
        found, on_path = toolchain.find_dll_dir(
            dll, configured=configured, search_path=project.search_path, env=env
        )
        if found is None:
            version = f"3.{dll[7:-4]}"
            where = (
                f"{configured} has no {dll} (debug.lldb_python_dir)"
                if configured
                else f"{dll} was not found"
            )
            raise LaunchError(
                f"lldb-dap needs Python {version}: LLVM's lldb is built against {dll}, and "
                f"{where}. Install Python {version} (python.org, 64-bit), or set "
                f"debug.lldb_python_dir to a folder that has {dll}",
                config=config.name,
            )
        if on_path:
            return [f"{dll}: {found} (on PATH)"]
        path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
        env[path_key] = str(found) + os.pathsep + env.get(path_key, "")
        if (found / "Lib" / "os.py").is_file() and not env.get("PYTHONHOME"):
            env["PYTHONHOME"] = str(found)  # a regular install: lldb's Python finds its stdlib
        return [f"{dll}: {found} (added to the adapter's PATH)"]


@functools.lru_cache(maxsize=8)
def _python_dll_needed(lldb_dir: str) -> str | None:
    return toolchain.python_dll_needed(Path(lldb_dir))


class GdbAdapter(_NativeAdapter):
    type = "gdb"
    adapter_id = "gdb"
    label = "C/C++ (gdb)"
    names = ("gdb",)
    setting = "gdb_path"
    install_hint = "install GDB 14 or newer (built with Python) or set debug.gdb_path"

    def prepare(
        self, config: LaunchConfig, settings: DebugSettings, project: ProjectContext
    ) -> PreparedLaunch:
        exe = self.find(config, settings, project)
        env = adapter_env(config)
        if config.request == "attach":
            args = self._attach_args(config)
            if "pid" not in args and not config.extra.get("target"):
                raise LaunchError(
                    'a gdb "attach" needs "pid" or "target" (e.g. "localhost:3333")',
                    config=config.name,
                )
        else:
            args = self._launch_args(config, settings)
        args.update(self._extra(config))
        command = AdapterCommand((exe, "--interpreter=dap", "--quiet"), env=env)
        return PreparedLaunch(command, config.request, args, None, (f"adapter: {exe}",))


NATIVE_ADAPTERS: tuple[LldbDapAdapter, GdbAdapter] = (LldbDapAdapter(), GdbAdapter())


def native_types() -> tuple[str, ...]:
    return tuple(a.type for a in NATIVE_ADAPTERS)
