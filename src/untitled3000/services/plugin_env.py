"""Plugin environments: create, sync and remove the private virtual environment of a plugin
that needs Python packages (``plugin.json`` ``requires`` / ``env``) — with uv.

:mod:`untitled3000.core.plugin_env` decides *what* (the environment's key, create / keep /
remove); this module runs it:

* **where** — ``<user cache>/plugin-envs/<plugin>/<key>/`` (a cache: deleting it only costs
  a rebuild); uv's own Python downloads (a frozen build whose Python is not on the machine)
  go to ``<user cache>/plugin-envs/.python``, never into the user's uv folders;
* **create** — ``uv venv <dir> --python <the editor's Python>`` (the running interpreter
  from source; in an installed build the bundled one when it is the same ``major.minor``,
  else that version, which uv finds or downloads), then ``uv pip install --python <venv> -r
  u3k-requirements.txt`` (``requires``) or ``uv sync --frozen --no-dev
  --no-install-project --project <plugin folder>`` with ``UV_PROJECT_ENVIRONMENT=<dir>``
  (a ``uv.lock`` + ``pyproject.toml`` in the plugin folder). The marker
  ``u3k-env.json`` is written last: only a complete environment is ever *ready*;
* **progress** — uv's output lines go to a callback as they come;
* **cancel** — cancelling the task kills uv (its whole process tree) and deletes the
  half-built folder;
* **errors** — :class:`EnvError` with uv's ``error:`` lines (offline, a package that does
  not exist …), nothing half-built left behind.

uv itself: :func:`find_uv` — the bundled uv first (the version the editor ships and was
tested with), then the setting ``plugins.uv_path``, then ``PATH`` (running from source:
``uv run`` puts uv there).

Everything here is ``async`` (AsyncRuntime loop; blocking file work in the executor);
wx-free.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import secrets
import shutil
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from untitled3000.core import bundled, programs
from untitled3000.core.paths import is_frozen
from untitled3000.core.plugin_env import (
    LOCK_FILE,
    MARKER,
    PYPROJECT_FILE,
    REQUIREMENTS_FILE,
    EnvKind,
    EnvMode,
    EnvSpec,
    env_key,
    plan_env,
    venv_layout,
)
from untitled3000.services import process

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
PYTHON_DIR = ".python"  # uv's Python downloads, inside the environments folder
TMP_PREFIX = ".tmp-"

type Progress = Callable[[str], None]
type UvLocator = Callable[[], Sequence[str] | None]

#: Variables of the editor's environment that would point uv at another environment.
_DROP_ENV = (
    "VIRTUAL_ENV",
    "UV_PROJECT_ENVIRONMENT",
    "UV_PYTHON",
    "UV_SYSTEM_PYTHON",
    "CONDA_PREFIX",
    "PYTHONHOME",
    "PYTHONPATH",
)
_NETWORK_HINTS = ("failed to fetch", "dns error", "connect", "timed out", "network", "offline")


class EnvError(Exception):
    """Creating / syncing an environment failed; ``str()`` is a readable reason."""


@dataclass(frozen=True, slots=True)
class EnvInfo:
    """The environment of a plugin as the editor sees it.

    ``kind``: ``"none"`` (the plugin needs no packages), ``"plugin"`` (its private
    environment) or ``"project"`` (the project's). ``ready``: the environment is complete
    (``kind == "none"`` is always ready). The paths are None while it is not ready."""

    kind: Literal["none", "plugin", "project"] = "none"
    ready: bool = True
    path: Path | None = None
    python: Path | None = None
    bin_dir: Path | None = None
    site_packages: Path | None = None
    key: str = ""
    mode: EnvMode = ""


# -- uv and the editor's Python ------------------------------------------------------------------
def find_uv(
    setting: str | None = None, *, tools: Path | None = None, search_path: str | None = None
) -> list[str] | None:
    """The argv prefix that runs uv: the bundled uv, else ``plugins.uv_path`` (``setting``,
    when it names an existing file), else ``uv`` on ``PATH``; None when there is none."""
    argv = bundled.program("uv", tools)
    if argv is not None:
        return argv
    if setting:
        p = Path(os.path.expandvars(os.path.expanduser(setting)))
        if p.is_file():
            return [str(p)]
        found = programs.which(setting, path=search_path)
        if found:
            return [found]
        log.warning("plugins.uv_path: %s not found", setting)
    found = programs.which("uv", path=search_path)
    return [found] if found else None


def python_version() -> str:
    """The editor's Python ``major.minor`` — what plugin environments are made with."""
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def editor_python(tools: Path | None = None) -> str:
    """What ``uv venv --python`` gets: the running interpreter from source; in an installed
    build (a frozen executable is no interpreter) the bundled Python when it has the
    editor's ``major.minor``, else that version (uv finds or downloads it)."""
    version = python_version()
    if not is_frozen():
        return sys.executable
    exe = bundled.program("python", tools)
    have = bundled.versions(tools).get("python", "")
    if exe is not None and (have == version or have.startswith(version + ".")):
        return exe[0]
    return version


def file_sha(path: Path) -> str:
    """SHA-256 of a file, ``""`` when it does not exist (blocking)."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def env_spec(plugin_dir: Path, requires: Sequence[str], env: EnvKind) -> EnvSpec:
    """The :class:`EnvSpec` of an installed plugin (blocking: reads its ``uv.lock`` /
    ``pyproject.toml``)."""
    lock = file_sha(plugin_dir / LOCK_FILE)
    pyproject = file_sha(plugin_dir / PYPROJECT_FILE) if lock else ""
    return EnvSpec(tuple(requires), env, lock, pyproject)


def _rmtree(path: Path) -> None:
    def onexc(fn: Callable[..., object], p: str, exc: BaseException) -> None:
        if isinstance(exc, FileNotFoundError):
            return
        os.chmod(p, stat.S_IWRITE)
        fn(p)

    if path.exists():
        shutil.rmtree(path, onexc=onexc)


def _summary(lines: Sequence[str]) -> str:
    """uv's error, readable: its ``error:`` line and the causes after it."""
    text = [ln.strip() for ln in lines if ln.strip()]
    start = next((i for i, ln in enumerate(text) if ln.lower().startswith("error")), None)
    picked = text[start : start + 4] if start is not None else text[-3:]
    msg = " — ".join(picked) or "no output"
    if any(h in " ".join(picked).lower() for h in _NETWORK_HINTS):
        msg += " (no connection to the package index? Retry when you are online)"
    return msg


# -- the service ----------------------------------------------------------------------------------
class PluginEnvs:
    """Plugin environments under ``root`` (``<cache>/plugin-envs``). ``uv`` finds uv (called
    for every run, so a changed setting applies); ``python`` is what ``uv venv --python``
    gets (default :func:`editor_python`); ``env``: extra variables for uv (tests:
    ``UV_CACHE_DIR``, ``UV_OFFLINE`` …)."""

    def __init__(
        self,
        root: Path,
        *,
        uv: UvLocator,
        python: str | None = None,
        version: str | None = None,
        env: Mapping[str, str] | None = None,
        windows: bool = IS_WINDOWS,
    ) -> None:
        self.root = root
        self.uv = uv
        self.python = python
        self.version = version or python_version()
        self.extra_env = dict(env or {})
        self.windows = windows

    # -- what is on disk (blocking, cheap) ---------------------------------------------------
    def plugin_root(self, name: str) -> Path:
        return self.root / name

    def existing(self, name: str) -> dict[str, bool]:
        """The plugin's environment folders: key → ready."""
        try:
            dirs = [d for d in self.plugin_root(name).iterdir() if d.is_dir()]
        except OSError:
            return {}
        return {d.name: self._ready(d, d.name) for d in dirs if not d.name.startswith(".")}

    def _ready(self, path: Path, key: str) -> bool:
        try:
            data = json.loads((path / MARKER).read_text(encoding="utf-8"))
        except OSError, ValueError:
            return False
        lay = venv_layout(windows=self.windows, python=self.version)
        return isinstance(data, dict) and data.get("key") == key and (path / lay.python).exists()

    def info(self, name: str, spec: EnvSpec, *, private: bool = True) -> EnvInfo:
        """The plugin's private environment for ``spec`` (``kind="none"`` when it needs
        none or ``private`` is false)."""
        if not spec.needed or not private:
            return EnvInfo()
        key = env_key(spec, self.version)
        path = self.plugin_root(name) / key
        if not self._ready(path, key):
            return EnvInfo("plugin", False, key=key, mode=spec.mode)
        return self._paths(path, key, spec.mode)

    def _paths(self, path: Path, key: str, mode: EnvMode) -> EnvInfo:
        lay = venv_layout(windows=self.windows, python=self.version)
        return EnvInfo(
            "plugin",
            True,
            path,
            path / lay.python,
            path / lay.bin_dir,
            path / lay.site_packages,
            key,
            mode,
        )

    # -- running uv --------------------------------------------------------------------------
    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _DROP_ENV}
        env["UV_PYTHON_INSTALL_DIR"] = str(self.root / PYTHON_DIR)
        env["NO_COLOR"] = "1"
        env["UV_NO_PROGRESS"] = "1"
        env.update(self.extra_env)
        return env

    def _uv_argv(self) -> list[str]:
        argv = self.uv()
        if not argv:
            raise EnvError(
                "uv was not found: the editor's bundled uv is missing, the setting "
                "plugins.uv_path is not set and there is no uv on PATH"
            )
        return list(argv)

    async def _run_uv(
        self,
        args: Sequence[str],
        what: str,
        progress: Progress | None,
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
    ) -> str:
        """Run uv; its output lines go to ``progress``; stdout is returned. Raises
        :class:`EnvError` (non-zero exit) — and on cancellation uv's tree is killed."""
        argv = [*self._uv_argv(), *args]
        log.info("plugin env: %s", " ".join(argv))
        full_env = self._env()
        if env:
            full_env.update(env)
        lines: list[str] = []
        out: list[str] = []

        async def read(
            stream: asyncio.StreamReader | None, keep: list[str], report: Progress | None
        ) -> None:
            if stream is None:
                return
            async for batch in process.iter_lines(stream):
                for raw in batch:
                    line = raw.decode("utf-8", "replace").rstrip()
                    keep.append(line)
                    if line.strip() and report is not None:
                        report(line.strip())

        try:
            async with process.running(argv, cwd=cwd, env=full_env) as proc:
                # uv reports on stderr; stdout is the answer (pip list --format json)
                await asyncio.gather(
                    read(proc.stderr, lines, progress), read(proc.stdout, out, None)
                )
                rc = await proc.wait()
        except OSError as e:
            raise EnvError(f"{what}: cannot run uv ({argv[0]}): {e}") from None
        if rc != 0:
            raise EnvError(f"{what} failed: {_summary(lines + out)}")
        return "\n".join(out)

    async def _blocking[T](self, fn: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    # -- create / sync / remove -------------------------------------------------------------
    async def ensure(
        self,
        name: str,
        plugin_dir: Path,
        spec: EnvSpec,
        progress: Progress | None = None,
        *,
        private: bool = True,
    ) -> EnvInfo:
        """Make the plugin's environment match ``spec``: nothing to do when the ready
        environment of its key exists (an update that changed neither ``requires`` nor the
        lock), else build it; other (stale) environments of the plugin are removed."""
        existing = await self._blocking(self.existing, name)
        plan = plan_env(spec, self.version, existing, private=private)
        if plan.action != "create":
            await self._remove_keys(name, plan.remove)
            return self.info(name, spec, private=private)
        target = self.plugin_root(name) / plan.key
        await self._blocking(_rmtree, target)
        await self._blocking(lambda: target.parent.mkdir(parents=True, exist_ok=True))
        try:
            await self._build(target, plugin_dir, spec, progress)
        except BaseException:
            with contextlib.suppress(Exception):
                await asyncio.shield(self._blocking(_rmtree, target))
            raise
        await self._remove_keys(name, plan.remove)
        return self._paths(target, plan.key, spec.mode)

    async def _build(
        self, target: Path, plugin_dir: Path, spec: EnvSpec, progress: Progress | None
    ) -> None:
        if progress is not None:
            progress("creating the virtual environment")
        python = self.python or editor_python()
        cwd = target.parent
        await self._run_uv(
            ["venv", str(target), "--python", python, "--no-project"],
            "creating the environment",
            progress,
            cwd=cwd,
        )
        lay = venv_layout(windows=self.windows, python=self.version)
        venv_python = str(target / lay.python)
        if spec.mode == "lock":
            await self._run_uv(
                [
                    "sync",
                    "--frozen",
                    "--no-dev",
                    "--no-install-project",
                    "--project",
                    str(plugin_dir),
                ],
                "installing the locked packages (uv sync)",
                progress,
                cwd=cwd,
                env={"UV_PROJECT_ENVIRONMENT": str(target)},
            )
        else:
            reqs = target / REQUIREMENTS_FILE
            text = "".join(f"{r}\n" for r in spec.requires)
            await self._blocking(lambda: reqs.write_text(text, encoding="utf-8"))
            await self._run_uv(
                ["pip", "install", "--python", venv_python, "-r", str(reqs)],
                "installing the packages",
                progress,
                cwd=cwd,
            )
        marker = {
            "key": target.name,
            "mode": spec.mode,
            "python": self.version,
            "requires": list(spec.requires),
            "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        data = json.dumps(marker, indent=2) + "\n"
        await self._blocking(lambda: (target / MARKER).write_text(data, encoding="utf-8"))

    async def _remove_keys(self, name: str, keys: Sequence[str]) -> None:
        for key in keys:
            try:
                await self._blocking(_rmtree, self.plugin_root(name) / key)
            except OSError as e:  # e.g. Windows: a .pyd of it is loaded in-process
                log.warning("plugin env %s/%s not removed: %s", name, key, e)

    async def remove(self, name: str) -> None:
        """Delete every environment of the plugin (uninstall)."""
        root = self.plugin_root(name)
        try:
            await self._blocking(_rmtree, root)
        except OSError as e:
            log.warning("plugin envs of %s not removed: %s", name, e)

    # -- the project's environment (env: "project") -----------------------------------------
    async def installed(self, python: str) -> list[str]:
        """Distribution names installed in the environment of ``python``."""
        out = await self._run_uv(
            ["pip", "list", "--python", python, "--format", "json"],
            "listing the packages",
            None,
            cwd=Path(python).parent,
        )
        try:
            items = json.loads(out or "[]")
        except ValueError as e:
            raise EnvError(f"unexpected answer of uv pip list: {e}") from None
        return [str(i["name"]) for i in items if isinstance(i, dict) and "name" in i]

    async def install_into(
        self, python: str, requires: Sequence[str], progress: Progress | None = None
    ) -> None:
        """``uv pip install`` of ``requires`` into the environment of ``python`` — only after
        the user said so (a project's environment is never changed silently)."""
        self.root.mkdir(parents=True, exist_ok=True)
        reqs = self.root / f"{TMP_PREFIX}{secrets.token_hex(4)}.txt"
        text = "".join(f"{r}\n" for r in requires)
        await self._blocking(lambda: reqs.write_text(text, encoding="utf-8"))
        try:
            await self._run_uv(
                ["pip", "install", "--python", python, "-r", str(reqs)],
                "installing into the project's environment",
                progress,
                cwd=Path(python).parent,
            )
        finally:
            with contextlib.suppress(OSError):
                reqs.unlink()
