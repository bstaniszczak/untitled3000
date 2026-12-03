"""Plugin backends (API 1.2.0), GUI side: ``ctx.backend(...)`` for the plugin host.

Creates the :class:`~untitled3000.services.plugin_backend.PluginBackend` handles (one per
plugin, name and the active window's project), tells them what to run (the plugin's
environment or the project's interpreter — :mod:`untitled3000.services.plugin_backend`),
and brings their output back to the GUI thread: plugin callbacks run guarded
(:meth:`PluginRuntime.guard`), stderr and errors go to the Plugins log, a backend given up
after repeated crashes is reported once in the status bar (*Plugins: Restart Plugin
Backend…* starts it again). A plugin that stops closes its backends (their processes are
stopped in the background); the editor waits for them when it exits.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.paths import path_key
from untitled3000.core.plugin_backend import MAX_CRASHES, BackendRequest, check_backend
from untitled3000.services.docker.cli import docker_command
from untitled3000.services.plugin_backend import (
    BackendKey,
    Launch,
    PluginBackend,
    PluginBackends,
    StartError,
    local_launch,
    local_paths,
    plugin_interpreter,
)
from untitled3000.services.plugin_backend_transports import project_launch

if TYPE_CHECKING:
    from untitled3000.ui.plugins.host import PluginHost, PluginRecord
    from untitled3000.ui.plugins.wx_runtime import PluginRuntime


class PluginBackendsUI:
    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self.app = host.app
        self.service = PluginBackends()

    # -- ctx.backend -----------------------------------------------------------------------
    def backend(
        self,
        rt: PluginRuntime,
        name: Any,
        *,
        module: Any,
        env: Any,
        args: Any,
        restart: Any,
    ) -> PluginBackend:
        rec = rt.record
        declared = rec.manifest.backends if rec.manifest is not None else ()
        raw_args = args if isinstance(args, str) else list(args)
        req = check_backend(name, module, env, raw_args, restart, declared)
        frame = self.app.active_window()
        root = frame.project_root if frame is not None else None
        key = BackendKey(rec.name, req.name, path_key(root) if root is not None else "")
        existing = self.service.get(key)
        if existing is not None:
            if existing.spec != req:
                raise ValueError(
                    f"backend {req.name!r} is running with other arguments "
                    f"({existing.spec.module}, env {existing.spec.env!r}); stop it first"
                )
            return existing
        dispatcher = self.app.dispatcher

        def call(what: str, fn: Callable[..., Any], *a: Any) -> None:
            dispatcher.post(lambda: rt.guard(what, fn, *a))

        def write_log(level: str, message: str) -> None:
            text = f"backend {req.name}: {message}"

            def write() -> None:
                self.host.log.write(rec.name, level, text)

            dispatcher.post(write)

        def gave_up(_b: PluginBackend, message: str) -> None:
            dispatcher.post(lambda: self._gave_up(rec, req.name, message))

        backend = PluginBackend(
            key,
            req,
            self._resolver(rec, req, root),
            self.app.runtime,
            call=call,
            log_fn=write_log,
            on_gave_up=gave_up,
            track=rt.subscriptions.add,
            # env "plugin" runs on this machine: its paths are known before it starts
            paths=local_paths(root or Path.home()) if req.env == "plugin" else None,
        )
        self.service.add(backend)

        def close() -> None:
            self.service.close(backend)

        rt.subscriptions.add(close)
        return backend

    def _resolver(
        self, rec: PluginRecord, req: BackendRequest, root: Path | None
    ) -> Callable[[], Any]:
        """``resolve()`` of a backend: what to run, decided when it starts (on the loop)."""
        spec = rec.env_spec
        envs = self.host.envs
        docker = docker_command(str(self.app.settings.get("docker.docker_path", "") or ""))
        trust = self.app.trust

        async def resolve() -> Launch:
            loop = asyncio.get_running_loop()
            if req.env == "plugin":
                if spec is None or not spec.needed:
                    kind, ready, python = "none", True, None
                else:
                    info = envs.service.info(rec.name, spec)  # disk checks only
                    kind, ready, python = info.kind, info.ready, info.python
                exe = await loop.run_in_executor(None, plugin_interpreter, kind, ready, python)
                return local_launch(exe, rec.path, req, cwd=root or Path.home())
            # this machine, the project's WSL distribution or its Docker container — the
            # project's own Python / containers: only in a trusted folder (ui/trust.py)
            if root is not None and not trust.is_trusted(root):
                raise StartError(
                    'env "project" runs in the Python of the project, which is not used '
                    "while this folder is not trusted (Project: Trust This Folder)"
                )
            return await project_launch(root, rec.path, rec.name, req, docker=docker)

        return resolve

    def _gave_up(self, rec: PluginRecord, name: str, message: str) -> None:
        frame = self.app.active_window()
        text = (
            f"Plugin {rec.title}: its backend {name!r} crashed {MAX_CRASHES} times within a "
            f"minute ({message}) — Plugins: Restart Plugin Backend… starts it again"
        )
        if frame is not None:
            frame.show_error(text)

    # -- the command --------------------------------------------------------------------------
    def backends(self, plugin: str | None = None) -> Sequence[PluginBackend]:
        return [b for b in self.service.all() if plugin is None or b.key.plugin == plugin]

    def shutdown(self) -> None:
        """The editor exits: stop every backend, waiting a little for them."""
        self.service.close_all()
