"""Plugin backends (API 1.2.0), the pure part: restart policy, the runner's command line,
``ctx.backend(...)`` arguments against ``plugin.json``, the project's interpreter.

The process side (``api/backend_runtime``), the protocol and the lifecycle are described in
``docs/dev/plugin-backends.md``; ``services/plugin_backend.py`` runs it. Test vectors:
``tests/vectors/plugin_backend/``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from untitled3000.core.plugin_manifest import NAME_RE, BackendContribution

# protocol (JSON-RPC 2.0 notifications besides the plugin's own methods)
READY = "$/ready"  # backend → editor: setup() returned
PROGRESS = "$/progress"  # backend → editor: {"id": request id, "value": …}
SHUTDOWN = "$/shutdown"  # editor → backend: stop now
CANCEL = "$/cancelRequest"  # editor → backend: {"id": request id}

# lifecycle
MAX_CRASHES = 3  # crashes within CRASH_WINDOW_S before the backend is given up
CRASH_WINDOW_S = 60.0
RESTART_BACKOFF_S = 0.5  # the first restart's delay, doubled for each recent crash
STOP_GRACE_S = 2.0  # after $/shutdown, before the process tree is killed

ENVS = ("plugin", "project")


@dataclass(frozen=True, slots=True)
class CrashDecision:
    """What to do after a crash: ``crashes`` = the crash times still counted (oldest first,
    this one included); ``delay`` = restart after that many seconds, None = give up."""

    crashes: tuple[float, ...]
    delay: float | None


def after_crash(
    crashes: Sequence[float],
    now: float,
    *,
    max_crashes: int = MAX_CRASHES,
    window: float = CRASH_WINDOW_S,
    backoff: float = RESTART_BACKOFF_S,
) -> CrashDecision:
    """A crash at ``now`` after the earlier ``crashes``: crashes older than ``window``
    seconds are forgotten; the ``max_crashes``-th within the window gives up, earlier ones
    restart after ``backoff * 2 ** (n - 1)`` seconds (n = crashes counted)."""
    kept = (*(t for t in crashes if now - t <= window), now)
    if len(kept) >= max_crashes:
        return CrashDecision(kept, None)
    return CrashDecision(kept, backoff * 2 ** (len(kept) - 1))


def runner_argv(
    python: Sequence[str],
    runner: str,
    *,
    plugin_dir: str,
    module: str,
    name: str,
    args: Sequence[str] = (),
) -> list[str]:
    """The command line that starts a backend: ``python`` (an interpreter, or a prefix such
    as ``wsl.exe -d Ubuntu -- python3``), the runner folder, then its options."""
    out = [*python, runner, "--plugin-dir", plugin_dir, "--module", module, "--name", name]
    if args:
        out += ["--", *args]
    return out


class BackendArgsError(ValueError):
    """``ctx.backend(...)`` was called with arguments that cannot work."""


@dataclass(frozen=True, slots=True)
class BackendRequest:
    """What ``ctx.backend(...)`` asks for, checked (:func:`check_backend`)."""

    name: str
    module: str
    env: str
    args: tuple[str, ...]
    restart: bool


def check_backend(
    name: Any,
    module: Any,
    env: Any,
    args: Any,
    restart: Any,
    declared: Collection[BackendContribution] = (),
) -> BackendRequest:
    """``ctx.backend(name, module=…, env=…, args=…, restart=…)`` against the backends the
    plugin's ``plugin.json`` declares; raises :class:`BackendArgsError` (``TypeError`` for a
    value of the wrong type) with a message for the plugin author."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise BackendArgsError(
            f"backend name {name!r}: use lower case letters, digits and _ (starting with a letter)"
        )
    if env not in ENVS:
        raise BackendArgsError(f'env must be "plugin" or "project", not {env!r}')
    if isinstance(args, str) or not all(isinstance(a, str) for a in args):
        raise TypeError("args must be a list of strings")
    if not isinstance(restart, bool):
        raise TypeError(f"restart must be a bool, not {type(restart).__name__}")
    decl = next((b for b in declared if b.name == name), None)
    if module is None:
        if decl is None:
            raise BackendArgsError(
                f"backend {name!r}: give module=… (plugin.json declares no backend of that name)"
            )
        module = decl.module
    if not isinstance(module, str) or not all(p.isidentifier() for p in module.split(".")):
        raise BackendArgsError(f"module {module!r} must be a module name like 'backend.server'")
    if decl is not None:
        if module != decl.module:
            raise BackendArgsError(
                f"backend {name!r}: plugin.json declares module {decl.module!r}, not {module!r}"
            )
        if env not in decl.envs:
            raise BackendArgsError(
                f"backend {name!r}: plugin.json allows env {' / '.join(decl.envs)}, not {env!r}"
            )
    return BackendRequest(name, module, env, tuple(args), restart)


# -- the project's interpreter ---------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PythonChoice:
    """Where the project's Python is: ``path`` (a file), or ``command`` (a name to look up
    on PATH); ``error`` (``"not_found"``: the configured one does not exist,
    ``"no_project_python"``: nothing configured and no ``.venv`` / ``venv``); ``source``:
    ``"config"`` or ``"venv"``."""

    path: str | None = None
    command: str | None = None
    source: str = ""
    error: str | None = None


def _pure(windows: bool) -> type[PurePath]:
    return PureWindowsPath if windows else PurePosixPath


def venv_python_path(venv: str, *, windows: bool) -> str:
    """The interpreter inside a virtual environment folder."""
    P = _pure(windows)
    return str(P(venv) / "Scripts" / "python.exe") if windows else str(P(venv) / "bin" / "python")


def python_candidates(root: str, configured: Any, *, windows: bool) -> list[str]:
    """The paths :func:`project_python` asks about (whether each is a file or a folder)."""
    P = _pure(windows)
    if isinstance(configured, dict):
        configured = configured.get("interpreter")  # pyright: ignore[reportUnknownMemberType]
    out: list[str] = []
    if isinstance(configured, str) and configured.strip():
        p = P(configured.strip())
        p = p if p.is_absolute() else P(root) / p
        out += [str(p), venv_python_path(str(p), windows=windows)]
    for name in (".venv", "venv"):
        out.append(venv_python_path(str(P(root) / name), windows=windows))
    return out


def project_python(
    root: str,
    configured: Any,
    *,
    files: Collection[str],
    dirs: Collection[str],
    windows: bool,
) -> PythonChoice:
    """The project interpreter for ``env: "project"``: ``project.json`` ``"python"``
    (``configured``: a path to an interpreter or a venv folder — relative to ``root`` — or
    a command name, or ``{"interpreter": …}``), else ``<root>/.venv``, else ``<root>/venv``.
    Never anything else (no ``PATH`` fallback: a backend must not run in a Python the
    project did not choose). ``files`` / ``dirs``: the paths that exist."""
    P = _pure(windows)
    if isinstance(configured, dict):
        configured = configured.get("interpreter")  # pyright: ignore[reportUnknownMemberType]
    if isinstance(configured, str) and configured.strip():
        value = configured.strip()
        has_dir = "/" in value or (windows and ("\\" in value or ":" in value))
        p = P(value)
        if has_dir or str(P(root) / value) in dirs:
            if not p.is_absolute():
                p = P(root) / p
            if str(p) in dirs:
                exe = venv_python_path(str(p), windows=windows)
                return PythonChoice(exe, source="config") if exe in files else _missing()
            return PythonChoice(str(p), source="config") if str(p) in files else _missing()
        return PythonChoice(command=value, source="config")
    for name in (".venv", "venv"):
        exe = venv_python_path(str(P(root) / name), windows=windows)
        if exe in files:
            return PythonChoice(exe, source="venv")
    return PythonChoice(error="no_project_python")


def _missing() -> PythonChoice:
    return PythonChoice(error="not_found", source="config")


# -- transports (env "project": a WSL distribution, a Docker container) -----------------------
COPY_ROOT = "/tmp/u3k-plugins"  # where the runner + a backend's package are copied
COMPLETE_MARKER = ".complete"  # written last: a copy without it is incomplete


def backend_transport(
    *,
    in_wsl: bool,
    python_configured: bool,
    docker_service: str,
    has_venv: bool,
    compose_present: bool,
) -> str | None:
    """Where an ``env: "project"`` backend runs: ``"local"``, ``"wsl"`` (the project is
    inside a WSL distribution) or ``"docker"`` (in a container of the project's compose
    setup); None = no project Python. In order: ``project.json`` ``"python"`` (this machine
    / the distribution) → ``project.json`` ``"docker": {"service": …}`` → a ``.venv`` /
    ``venv`` in the project → a compose file → none."""
    here = "wsl" if in_wsl else "local"
    if python_configured:
        return here
    if docker_service:
        return "docker"
    if has_venv:
        return here
    if compose_present:
        return "docker"
    return None


def content_hash(files: Iterable[tuple[str, str]]) -> str:
    """The name of a copy of the runner + a backend package: 16 hex digits of SHA-256 over
    the sorted ``(relative POSIX path, SHA-256 hex of the content)`` pairs — another content
    gives another folder, so a copy is made again only when something changed."""
    h = hashlib.sha256()
    for path, digest in sorted(files):
        h.update(f"{path}\0{digest}\n".encode())
    return h.hexdigest()[:16]


def copy_target(plugin: str, digest: str) -> str:
    """The folder of a copy inside a distribution / container:
    ``/tmp/u3k-plugins/<plugin>/<hash>`` (``backend_runtime/``, ``plugin/<package>``,
    :data:`COMPLETE_MARKER`)."""
    return f"{COPY_ROOT}/{plugin}/{digest}"
