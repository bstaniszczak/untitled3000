"""Plugin environments, GUI side: runs :mod:`untitled3000.services.plugin_env` on the async
runtime for the plugin host and shows what happens (status bar, Plugins log).

* **env "plugin"** — after a plugin is installed or updated (and when the user retries) its
  private environment is created / synced in the background: the status bar shows uv's
  progress and "click to cancel". Until it is ready the plugin is *environment missing*:
  its commands, keys and menus are there, but it is not started; running one of its
  commands offers *Retry*. A failure (offline, a package that does not exist) is shown with
  a clickable "Retry" and written to the Plugins log; the plugin stays installed.
* **env "project"** — the packages must come from the project's environment. When such a
  plugin starts (and when the active window's project changes) the project's ``.venv`` is
  checked; missing packages are **never installed silently**: the user is asked to install
  them into the project's environment or to use a private environment of the plugin, and
  the answer is remembered per project (``<user data>/plugin_envs.json``; asked again when
  the plugin needs other packages).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from untitled3000.core import jsonstore
from untitled3000.core.async_bridge import run_async
from untitled3000.core.paths import cache_dir, is_wsl_path, path_key
from untitled3000.core.plugin_env import (
    ENVS_DIR,
    Choice,
    EnvSpec,
    missing_packages,
    remembered_choice,
)
from untitled3000.services.plugin_env import EnvError, EnvInfo, PluginEnvs, env_spec, find_uv

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost, PluginRecord

log = logging.getLogger(__name__)

MANAGER = "plugin-manager"
CHOICES_FILE = "plugin_envs.json"
NOTICE_TIMEOUT_S = 120.0

type Outcome = Literal["ready", "failed", "cancelled"]


@dataclass(slots=True)
class _Job:
    name: str
    title: str
    announce: bool = False  # an environment is built (status bar, log)
    quiet: bool = False  # no progress / "ready" in the status bar (restore, startup)
    task: asyncio.Task[Any] | None = None  # set on the loop thread
    cancelled: bool = False


class PluginEnvsUI:
    def __init__(self, host: PluginHost) -> None:
        self.host = host
        self.app = host.app
        self._service: PluginEnvs | None = None
        self.jobs: dict[str, _Job] = {}  # running creations by plugin name
        self.errors: dict[str, str] = {}  # the last failure by plugin name
        self.progress: dict[str, str] = {}  # the last progress line by plugin name
        self.project_envs: dict[tuple[str, str], EnvInfo] = {}  # (plugin, project key)
        self._checking: set[tuple[str, str]] = set()
        # checked this session without a usable environment (declined, failed): no automatic
        # re-check on every tab switch
        self._settled: set[tuple[str, str]] = set()
        self.listeners: list[Callable[[str, Outcome], None]] = []  # tests, the plugins list

    @property
    def service(self) -> PluginEnvs:
        if self._service is None:
            settings = self.app.settings
            self._service = PluginEnvs(
                cache_dir() / ENVS_DIR,
                uv=lambda: find_uv(str(settings.get("plugins.uv_path", "") or "") or None),
            )
        return self._service

    @service.setter
    def service(self, value: PluginEnvs) -> None:  # tests: a fake uv
        self._service = value

    # -- what a plugin needs ------------------------------------------------------------------
    def spec(self, rec: PluginRecord) -> EnvSpec:
        """The plugin's :class:`EnvSpec` (blocking: digests of its uv.lock / pyproject)."""
        m = rec.manifest
        if m is None or (not m.requires and not (rec.path / "uv.lock").is_file()):
            return EnvSpec(env=m.env if m is not None else "plugin")
        return env_spec(rec.path, m.requires, m.env)

    def missing(self, rec: PluginRecord) -> bool:
        """``env: "plugin"`` and its environment is not ready (checked on disk)."""
        spec = rec.env_spec
        if spec is None or not spec.needed or spec.env != "plugin":
            return False
        return not self.service.info(rec.name, spec).ready

    def environment(self, rec: PluginRecord, root: Path | None) -> EnvInfo:
        """What ``ctx.environment`` tells the plugin (``root``: the active project)."""
        spec = rec.env_spec
        if spec is None or not spec.needed:
            return EnvInfo()
        if spec.env == "plugin":
            return self.service.info(rec.name, spec)
        if root is None:
            return EnvInfo("project", False)
        key = path_key(root)
        if self.choice(rec, root) == "plugin":
            return self.service.info(rec.name, spec, private=True)
        return self.project_envs.get((rec.name, key), EnvInfo("project", False))

    # -- create / retry / cancel ----------------------------------------------------------------
    def busy(self, name: str) -> bool:
        return name in self.jobs

    def ensure(self, name: str, *, private: bool | None = None, quiet: bool = False) -> bool:
        """Create / sync plugin ``name``'s private environment in the background (nothing
        runs when it is up to date). ``private``: build it also for ``env: "project"``
        (the user chose a private one); default: for ``env: "plugin"``, or when a private
        one exists already (kept in sync)."""
        rec = self.host.records.get(name)
        if rec is None or rec.manifest is None or rec.env_spec is None or name in self.jobs:
            return False
        spec = rec.env_spec
        existing = self.service.existing(name)
        if not spec.needed and not existing:
            return False  # nothing to create, nothing to clean up
        if private is None:
            private = spec.env == "plugin" or bool(existing)
        info = self.service.info(name, spec, private=private)
        self.errors.pop(name, None)
        # only a build is announced; keeping an up-to-date environment is silent
        job = _Job(name, rec.title, spec.needed and private and not info.ready, quiet)
        self.jobs[name] = job
        if job.announce and not quiet:
            self._show_progress(job, "starting uv")
        dispatcher = self.app.dispatcher

        def progress(line: str) -> None:  # on the loop thread
            dispatcher.post_latest(("plugin-env", name), lambda: self._on_progress(job, line))

        async def work() -> tuple[Outcome, EnvInfo | str]:
            job.task = asyncio.current_task()
            if job.cancelled:
                return "cancelled", ""
            try:
                return "ready", await self.service.ensure(
                    name, rec.path, spec, progress, private=private
                )
            except asyncio.CancelledError:
                return "cancelled", ""
            except EnvError as e:
                return "failed", str(e)

        def done(result: tuple[Outcome, EnvInfo | str]) -> None:
            self._finished(job, *result)

        def failed(exc: BaseException) -> None:
            self._finished(job, "failed", f"{type(exc).__name__}: {exc}")

        run_async(self.app.runtime, dispatcher, work(), on_done=done, on_error=failed)
        return True

    def retry(self, name: str) -> bool:
        if name not in self.host.records:
            return False
        return self.ensure(name, private=self.wants_private(name))

    def wants_private(self, name: str) -> bool:
        rec = self.host.records.get(name)
        if rec is None or rec.env_spec is None:
            return False
        if rec.env_spec.env == "plugin":
            return True
        if self.service.existing(name):
            return True
        for plugins in self._choices().values():
            record = plugins.get(name) if isinstance(plugins, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(record, dict) and record.get("choice") == "plugin":  # pyright: ignore[reportUnknownMemberType]
                return True
        return False

    def cancel(self, name: str) -> bool:
        """Stop the creation of ``name``'s environment (uv is killed, the half-built folder
        deleted); the plugin stays installed, *environment missing*."""
        job = self.jobs.get(name)
        if job is None:
            return False
        job.cancelled = True
        task = job.task
        if task is not None:
            self.app.runtime.call_soon(task.cancel)
        self._status(f"Cancelling the Python environment of {job.title}…", 0)
        return True

    def cancel_all(self) -> None:
        for name in list(self.jobs):
            self.cancel(name)

    def remove(self, name: str) -> None:
        """Uninstall: drop every environment of the plugin (in the background)."""
        self.cancel(name)
        self.errors.pop(name, None)
        self.project_envs = {k: v for k, v in self.project_envs.items() if k[0] != name}
        run_async(
            self.app.runtime,
            self.app.dispatcher,
            self.service.remove(name),
            on_error=lambda e: log.warning("removing the environments of %s: %s", name, e),
        )

    def _on_progress(self, job: _Job, line: str) -> None:
        if self.jobs.get(job.name) is not job or job.cancelled:
            return
        self.progress[job.name] = line
        if not job.quiet:
            self._show_progress(job, line)

    def _show_progress(self, job: _Job, line: str) -> None:
        frame = self._frame()
        if frame is None:
            return
        text = f"Python environment of {job.title}: {line} — click to cancel"
        frame.set_status_action(text, lambda: self.cancel(job.name), timeout=0)

    def _finished(self, job: _Job, outcome: Outcome, value: EnvInfo | str) -> None:
        if self.jobs.get(job.name) is job:
            del self.jobs[job.name]
        self.progress.pop(job.name, None)
        name, title = job.name, job.title
        if outcome == "ready":
            assert isinstance(value, EnvInfo)
            if job.announce and not job.quiet:
                self.host.log.write(name, "info", f"Python environment ready: {value.path}")
                self._status(f"The Python environment of {title} is ready", 8)
            self.host.env_ready(name)
        elif outcome == "cancelled":
            self.errors[name] = "cancelled"
            self.host.log.write(name, "warning", "creating the Python environment was cancelled")
            self._status(
                f"Cancelled the Python environment of {title}: the plugin is installed but "
                "not started (Plugins: Retry Plugin Environment)",
                10,
            )
        else:
            message = str(value)
            self.errors[name] = message
            self.host.log.write(name, "error", f"Python environment: {message}")
            self.host.env_failed(name, message)
            frame = self._frame()
            if frame is not None:
                frame.set_status_action(
                    f"⚠ {title}: its Python environment could not be created: {message} "
                    "— click to retry",
                    lambda: self.retry(name),
                    timeout=NOTICE_TIMEOUT_S,
                )
        for fn in list(self.listeners):
            fn(name, outcome)

    def notice_missing(self, rec: PluginRecord) -> None:
        """A command of a plugin without its environment was run."""
        frame = self._frame()
        if frame is None:
            return
        if rec.name in self.jobs:
            line = self.progress.get(rec.name, "being created")
            frame.set_status_action(
                f"{rec.title} is not started yet: its Python environment is {line}… — "
                "click to cancel",
                lambda: self.cancel(rec.name),
                timeout=10,
            )
            return
        why = self.errors.get(rec.name)
        detail = f" ({why})" if why else ""
        frame.set_status_action(
            f"⚠ {rec.title} cannot start: its Python environment is missing{detail} — "
            "click to retry",
            lambda: self.retry(rec.name),
            timeout=NOTICE_TIMEOUT_S,
        )

    # -- env: "project" -------------------------------------------------------------------------
    def _choices_path(self) -> Path:
        return self.app.paths.data_dir / CHOICES_FILE

    def _choices(self) -> dict[str, dict[str, Any]]:
        data = jsonstore.load_json(self._choices_path())
        projects = data.get("projects") if isinstance(data, dict) else None
        return projects if isinstance(projects, dict) else {}  # pyright: ignore[reportUnknownVariableType]

    def choice(self, rec: PluginRecord, root: Path) -> Choice | None:
        m = rec.manifest
        if m is None:
            return None
        record = self._choices().get(path_key(root), {}).get(rec.name)
        return remembered_choice(record, m.requires)

    def remember(self, rec: PluginRecord, root: Path, choice: Choice) -> None:
        assert rec.manifest is not None
        projects = self._choices()
        projects.setdefault(path_key(root), {})[rec.name] = {
            "choice": choice,
            "requires": list(rec.manifest.requires),
            "project": str(root),
        }
        jsonstore.atomic_write_json(self._choices_path(), {"projects": projects})

    def check_project(self, name: str, root: Path | None) -> bool:
        """``env: "project"``: are the plugin's packages in ``root``'s environment? Missing
        ones → ask (or apply the remembered answer). Runs in the background; True when a
        check was started."""
        rec = self.host.records.get(name)
        spec = rec.env_spec if rec is not None else None
        if rec is None or spec is None or spec.env != "project" or not rec.manifest:
            return False
        if root is None or not rec.manifest.requires:
            return False
        if not self.app.trust.is_trusted(root):
            return False  # the project's interpreter runs only in a trusted folder
        key = (name, path_key(root))
        if key in self._checking or key in self.project_envs or key in self._settled:
            return False
        choice = self.choice(rec, root)
        if choice == "plugin":
            self.ensure(name, private=True)
            return True
        self._checking.add(key)

        async def look() -> tuple[str | None, list[str]]:
            python = await asyncio.get_running_loop().run_in_executor(None, _project_python, root)
            if python is None:
                return None, list(rec.manifest.requires) if rec.manifest else []
            installed = await self.service.installed(python)
            return python, missing_packages(
                rec.manifest.requires if rec.manifest else (), installed
            )

        def done(result: tuple[str | None, list[str]]) -> None:
            self._checking.discard(key)
            python, missing = result
            self._project_checked(rec, root, python, missing)

        def failed(exc: BaseException) -> None:
            self._checking.discard(key)
            self._settled.add(key)
            self.host.log.write(name, "warning", f"checking the project's environment: {exc}")

        run_async(self.app.runtime, self.app.dispatcher, look(), on_done=done, on_error=failed)
        return True

    def _project_checked(
        self, rec: PluginRecord, root: Path, python: str | None, missing: list[str]
    ) -> None:
        key = (rec.name, path_key(root))
        if python is not None and not missing:
            self.project_envs[key] = _project_info(python)
            return
        choice = self.choice(rec, root)
        if choice is None:
            from untitled3000.ui import dialogs

            answer = dialogs.ask_plugin_environment(
                self._frame(), rec.title, root, missing, has_env=python is not None
            )
            if answer == "later":
                self._settled.add(key)
                self.host.log.write(
                    rec.name, "warning", f"packages missing in {root}: {', '.join(missing)}"
                )
                self._status(
                    f"{rec.title}: packages missing in the project's environment "
                    f"({', '.join(missing)})",
                    10,
                )
                return
            choice = answer
            self.remember(rec, root, choice)
        if choice == "plugin" or python is None:
            self.ensure(rec.name, private=True)
            return
        self._install_into_project(rec, root, python, missing)

    def _install_into_project(
        self, rec: PluginRecord, root: Path, python: str, missing: list[str]
    ) -> None:
        names = ", ".join(missing)
        self._status(f"Installing {names} into the project's environment for {rec.title}…", 0)
        key = (rec.name, path_key(root))

        def done(_: None) -> None:
            self.project_envs[key] = _project_info(python)
            self.host.log.write(rec.name, "info", f"installed {names} into {python}")
            self._status(f"Installed {names} into the project's environment", 8)

        def failed(exc: BaseException) -> None:
            self.host.log.write(rec.name, "error", f"installing into {python}: {exc}")
            frame = self._frame()
            if frame is not None:
                frame.show_error(f"{rec.title}: installing {names} failed: {exc}")

        coro: Coroutine[Any, Any, None] = self.service.install_into(python, missing)
        run_async(self.app.runtime, self.app.dispatcher, coro, on_done=done, on_error=failed)

    # -- helpers ------------------------------------------------------------------------------
    def _frame(self) -> MainFrame | None:
        return self.app.active_window()

    def _status(self, text: str, timeout: float = 4.0) -> None:
        frame = self._frame()
        if frame is not None:
            frame.set_status_message(text, timeout=timeout)


def _project_python(root: Path) -> str | None:
    """The interpreter of the project's own environment (``.untitled/project.json``'s is
    not read here: its ``.venv`` / ``venv``), None without one or in WSL (blocking)."""
    if is_wsl_path(root):
        return None
    from untitled3000.services.lsp.servers import venv_python

    vp = venv_python(root)
    return str(vp) if vp is not None else None


def _project_info(python: str) -> EnvInfo:
    exe = Path(python)
    return EnvInfo("project", True, exe.parent.parent, exe, exe.parent)
