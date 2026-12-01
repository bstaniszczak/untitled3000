r"""Debugging Python inside a docker compose container: the pure part (no wx, no I/O
besides :func:`cache_root` reading the environment).

The debugger itself is the M4 DAP client attaching to ``python -m debugpy --listen
0.0.0.0:5678 …`` running in the container. This module decides *what* runs there and how
the editor finds it:

* **launch.json** — an ``"attach"`` configuration with ``connect`` (``127.0.0.1`` + the
  published port), ``pathMappings`` (from the service's bind mounts, through
  :class:`~untitled3000.core.docker.ContainerMapper`) and a ``"docker"`` block
  (:class:`DockerDebugSpec`: service, ``"service"`` / ``"run"`` mode, the command, the
  container port). The block is ours; it is removed before debugpy sees the configuration.
* **Templates** (:data:`TEMPLATES`): Django ``runserver`` (``--noreload``: Marcin's
  "variant 1"), the service's own command, pytest and a script in a one-off container.
* **Commands**: :func:`wrap_command` puts debugpy in front of a Python command line;
  :func:`with_debugpy_install` makes the container ``pip install debugpy`` first (a one-off
  for images without it).
* **The override** (:func:`override_document`): ``command`` + ``ports``
  (``127.0.0.1:<host>:<container>`` — never all interfaces: debugpy runs any code it is
  sent) + a label, written as JSON (JSON is YAML; no YAML library) to the user cache
  (:func:`override_path`), never into the project.
* **Checks**: :func:`unmapped_files` (breakpoint files under no ``localRoot`` — Windows,
  WSL UNC in any spelling, POSIX), :func:`listening` (``/proc/net/tcp`` of the container:
  Docker Desktop's port proxy accepts connections before anything listens inside, so a
  connect test on the host proves nothing), :func:`debugpy_missing` (container logs).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import ntpath
import os
import posixpath
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from untitled3000.core.docker import (
    ComposeService,
    ContainerMapper,
    DockerPlace,
    PortBinding,
    valid_service_name,
)
from untitled3000.core.paths import cache_dir, path_key, wsl_parts

DEBUGPY_PORT = 5678  # debugpy's port inside the container (and the default host port)
LISTEN_HOST = "0.0.0.0"  # inside: the published port arrives from the bridge network
LOOPBACK = "127.0.0.1"  # inside a container on the host's network: its own loopback only
ATTACH_HOST = "127.0.0.1"  # outside: never publish (or connect) on all interfaces
DOCKER_KEY = "docker"  # the launch.json block of a Docker debug configuration
DEBUG_LABEL = "untitled3000.debug"
NOT_MOUNTED = "this breakpoint can't bind: the file is not mounted into the container"
HOST_NETWORK_NOTE = (
    "the service uses network_mode: host — debugpy listens on 127.0.0.1 of the computer "
    "running the containers (not on every interface), the debugger connects there"
)
NORELOAD_NOTE = (
    "Django's autoreloader is off (--noreload): restart the debug service after changing code"
)
_SYSTEM_TARGETS = ("/var/run/", "/run/", "/dev/", "/proc/", "/sys/")

type DebugMode = Literal["service", "run"]


class DockerDebugError(ValueError):
    """A Docker debug configuration that cannot work; ``str(e)`` is user-presentable."""


# ---------------------------------------------------------------------------- the spec
@dataclass(frozen=True, slots=True)
class DockerDebugSpec:
    """The ``"docker"`` block of a launch configuration.

    ``mode``: ``"service"`` runs the compose service with a generated override
    (``up -d``; it keeps running after a detach), ``"run"`` a one-off container
    (``compose run``: pytest, a script; removed when the session ends). ``command`` is what
    runs in the container, debugpy included; empty = the service's own command, wrapped
    (:func:`wrap_command`)."""

    service: str
    mode: DebugMode = "service"
    command: tuple[str, ...] = ()
    port: int = DEBUGPY_PORT  # debugpy's port inside the container
    install_debugpy: bool = False  # pip install debugpy in the container first (one-off)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"service": self.service, "mode": self.mode}
        if self.command:
            out["command"] = list(self.command)
        if self.port != DEBUGPY_PORT:
            out["port"] = self.port
        if self.install_debugpy:
            out["installDebugpy"] = True
        return out


def spec_from_extra(extra: Mapping[str, Any]) -> DockerDebugSpec | None:
    """The ``"docker"`` block of a configuration's pass-through keys; ``None`` without one.
    Raises :class:`DockerDebugError` for a malformed block."""
    raw = extra.get(DOCKER_KEY)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise DockerDebugError('"docker" must be an object: {"service": "web", …}')
    service = raw.get("service")
    if not isinstance(service, str) or not service.strip():
        raise DockerDebugError('"docker" needs the compose "service" to run')
    if not valid_service_name(service.strip()):
        raise DockerDebugError(f'"docker" "service" {service.strip()!r} is not a service name')
    mode = raw.get("mode", "service")
    if mode not in ("service", "run"):
        raise DockerDebugError('"docker" "mode" must be "service" or "run"')
    command = raw.get("command", [])
    if isinstance(command, str):
        raise DockerDebugError('"docker" "command" must be a list of strings, e.g. ["python", …]')
    if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
        raise DockerDebugError('"docker" "command" must be a list of strings')
    port = raw.get("port", DEBUGPY_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise DockerDebugError('"docker" "port" must be a port number')
    install = raw.get("installDebugpy", False)
    if not isinstance(install, bool):
        raise DockerDebugError('"docker" "installDebugpy" must be true or false')
    if mode == "run" and not command:
        raise DockerDebugError('"docker" with "mode": "run" needs the "command" to run')
    return DockerDebugSpec(service.strip(), mode, tuple(command), port, install)


def without_docker(extra: Mapping[str, Any]) -> dict[str, Any]:
    """The pass-through keys without our ``"docker"`` block (what debugpy gets)."""
    return {k: v for k, v in extra.items() if k != DOCKER_KEY}


# ---------------------------------------------------------------------------- commands
@dataclass(frozen=True, slots=True)
class WrappedCommand:
    argv: tuple[str, ...]
    notes: tuple[str, ...] = ()  # what was changed and why (shown to the user)


_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?$")
_PY_FLAGS_WITH_VALUE = frozenset({"-W", "-X"})
_SHELLS = frozenset({"sh", "bash", "ash", "dash", "zsh"})
# console scripts that are a module of the same package: run them as `python -m <module>`
_MODULE_SCRIPTS = {
    "pytest": "pytest",
    "py.test": "pytest",
    "celery": "celery",
    "uvicorn": "uvicorn",
    "flask": "flask",
    "django-admin": "django",
}


def debugpy_args(
    port: int = DEBUGPY_PORT, *, wait: bool = False, host: str = LISTEN_HOST
) -> list[str]:
    """``-m debugpy --listen <host>:<port> [--wait-for-client]`` (after ``python``)."""
    return ["-m", "debugpy", "--listen", f"{host}:{port}"] + (["--wait-for-client"] if wait else [])


def host_network(service: ComposeService) -> bool:
    """The service shares this computer's network (``network_mode: host``): ports are not
    published, and what listens on ``0.0.0.0`` inside listens on every interface of the
    computer."""
    return service.network_mode == "host"


def listen_host(service: ComposeService) -> str:
    """Where debugpy listens inside ``service``: ``0.0.0.0`` (the published port arrives
    through the bridge network), ``127.0.0.1`` with ``network_mode: host`` — on all
    interfaces it would be reachable from the whole network, and debugpy runs any code it
    is sent."""
    return LOOPBACK if host_network(service) else LISTEN_HOST


_LOOPBACK_IPS = ("127.", "::1", "[::1]", "localhost")
_ALL_IPS = ("", "0.0.0.0", "::", "[::]")


def is_loopback(host: str) -> bool:
    return host.startswith(_LOOPBACK_IPS)


def exposed_listen(argv: Sequence[str], service: ComposeService) -> str | None:
    """The address a command's ``debugpy --listen`` binds on this computer's network when
    that is reachable from other computers: only with ``network_mode: host`` (else the
    container's own network is behind the published port). ``None`` when it is fine."""
    if not host_network(service):
        return None
    for a, b in itertools.pairwise(argv):
        if a == "--listen":
            host = b.rpartition(":")[0] if ":" in b else LOOPBACK  # "5678" = localhost
            return None if is_loopback(host) else (host or LISTEN_HOST)
    return None


def _runs_debugpy(argv: Sequence[str]) -> bool:
    return any(a == "-m" and b == "debugpy" for a, b in itertools.pairwise(argv))


def _is_runserver(target: Sequence[str]) -> bool:
    if "runserver" not in target:
        return False
    first = target[0] if target else ""
    return posixpath.basename(first) == "manage.py" or list(target[:2]) == ["-m", "django"]


def wrap_command(
    command: Sequence[str],
    port: int = DEBUGPY_PORT,
    *,
    wait: bool = False,
    host: str = LISTEN_HOST,
) -> WrappedCommand:
    """``command`` (a compose ``command`` list) started under debugpy.

    ``python [flags] <script | -m mod | -c code> …`` gets ``-m debugpy --listen …`` after
    the flags; ``pytest`` / ``celery`` / ``uvicorn`` / ``flask`` / ``django-admin`` become
    ``python -m <module>``; Django ``runserver`` gets ``--noreload`` (the debugger follows
    one process; restart the service after code changes); uvicorn loses ``--reload``.
    A command that already runs debugpy is returned unchanged. Raises
    :class:`DockerDebugError` for anything else (a shell line, gunicorn, no command)."""
    argv = list(command)
    if not argv:
        raise DockerDebugError(
            "the service has no command in the compose file (its image's CMD runs): "
            "pick a template and put the command there"
        )
    if _runs_debugpy(argv):
        return WrappedCommand(tuple(argv), ("the command already runs debugpy",))
    exe = posixpath.basename(argv[0])
    notes: list[str] = []
    if exe in _SHELLS:
        raise DockerDebugError(
            f"the command runs through a shell ({' '.join(argv[:2])} …): pick a template and "
            "put the Python command there"
        )
    if _PYTHON.match(exe):
        i = 1
        while i < len(argv) and argv[i].startswith("-") and argv[i] not in ("-m", "-c", "-"):
            i += 2 if argv[i] in _PY_FLAGS_WITH_VALUE else 1
        head, target = argv[:i], argv[i:]
        if not target or target == ["-"]:
            raise DockerDebugError("the command starts an interactive Python: nothing to debug")
    elif exe in _MODULE_SCRIPTS:
        module = _MODULE_SCRIPTS[exe]
        head, target = ["python"], ["-m", module, *argv[1:]]
        notes.append(f"{exe} runs as python -m {module} (debugpy starts it)")
    else:
        hint = " (it forks worker processes)" if exe == "gunicorn" else ""
        raise DockerDebugError(
            f"cannot start {argv[0]!r} under debugpy{hint}: pick a template (Django runserver, "
            "a script) and put a Python command there"
        )
    if _is_runserver(target) and "--noreload" not in target:
        target.append("--noreload")
        notes.append(NORELOAD_NOTE)
    if exe == "uvicorn" and "--reload" in target:
        target.remove("--reload")
        notes.append("uvicorn's --reload is off: restart the debug service after changing code")
    argv = (*head, *debugpy_args(port, wait=wait, host=host), *target)
    return WrappedCommand(argv, tuple(notes))


_INSTALL = '"$1" -m pip install --quiet --disable-pip-version-check debugpy && exec "$@"'


def with_debugpy_install(argv: Sequence[str]) -> tuple[str, ...]:
    """``argv`` run after ``<python> -m pip install debugpy`` in the container (a one-off:
    the image stays as it is; the next container from it needs the install again)."""
    if not argv:
        raise DockerDebugError("no command to run")
    return ("sh", "-c", _INSTALL, "sh", *argv)


def debugpy_missing(logs: str) -> bool:
    """The container's output says debugpy cannot be imported."""
    return "No module named debugpy" in logs or "No module named 'debugpy'" in logs


# ------------------------------------------------------------------------------ ports
@dataclass(frozen=True, slots=True)
class PortPlan:
    """Where the editor connects and whether the override must publish the port."""

    host: str
    port: int | None  # None: compose publishes it on a random port (read it from `ps`)
    publish: bool  # the override adds 127.0.0.1:<port>:<container port>
    warnings: tuple[str, ...] = ()


def plan_port(service: ComposeService, container_port: int, host_port: int) -> PortPlan:
    """Use the compose file's own publication of ``container_port`` when there is one (warn
    when other computers can reach it: all interfaces or a non-loopback address), else
    publish it on ``127.0.0.1:<host_port>``. With ``network_mode: host`` nothing is
    published: debugpy listens on ``127.0.0.1:<container_port>`` (:func:`listen_host`)."""
    if host_network(service):
        return PortPlan(ATTACH_HOST, container_port, False)
    for p in service.ports:
        if p.target != container_port or p.protocol not in ("tcp", ""):
            continue
        wide = p.host_ip in _ALL_IPS
        warnings: tuple[str, ...] = ()
        published = p.published.split("-", 1)[0]
        shown = p.published or "<random>"
        if wide:
            warnings = (
                f"the compose file publishes the debug port {container_port} on all network "
                f"interfaces: anyone who can reach this computer can run code through "
                f'debugpy — publish it as "127.0.0.1:{shown}:{container_port}"',
            )
        elif not is_loopback(p.host_ip):
            warnings = (
                f"the compose file publishes the debug port {container_port} on {p.host_ip}: "
                f"other computers on that network can run code through debugpy — publish it "
                f'as "127.0.0.1:{shown}:{container_port}"',
            )
        return PortPlan(
            ATTACH_HOST if wide else p.host_ip,
            int(published) if published.isdigit() else None,
            False,
            warnings,
        )
    return PortPlan(ATTACH_HOST, host_port, True)


def published_port(
    ports: Iterable[PortBinding], container_port: int, *, host: str = ATTACH_HOST
) -> int | None:
    """The host port a running container publishes ``container_port`` on (``ps``
    ``Publishers``); prefers one bound to ``host``."""
    best: int | None = None
    for p in ports:
        if p.target != container_port or not p.published.isdigit() or p.published == "0":
            continue
        if p.host_ip in (host, ""):
            return int(p.published)
        best = best or int(p.published)
    return best


# --------------------------------------------------------------------------- override
def override_document(
    service: str, command: Sequence[str], plan: PortPlan, container_port: int
) -> dict[str, Any]:
    """The compose override that runs ``service`` in debug mode (``-f <theirs> -f <this>``):
    ``command`` replaced, the debug port published on 127.0.0.1 only, a label."""
    svc: dict[str, Any] = {"command": list(command), "labels": {DEBUG_LABEL: "debugpy"}}
    if plan.publish:
        if plan.port is None:
            raise DockerDebugError("no host port for the debugger")
        svc["ports"] = [
            {
                "target": container_port,
                "published": str(plan.port),
                "host_ip": ATTACH_HOST,
                "protocol": "tcp",
            }
        ]
    return {
        "x-untitled3000": (
            "Generated by Untitled 3000 (Docker: Run Service in Debug Mode); not part of the "
            "project and safe to delete. It is regenerated on every start."
        ),
        "services": {service: svc},
    }


def override_text(doc: Mapping[str, Any]) -> str:
    """The override as JSON (a YAML document compose reads like any compose file)."""
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def cache_root() -> Path:
    """The user cache (``U3K_HOME/cache`` in tests): :func:`untitled3000.core.paths.cache_dir`,
    shared with the container packages for the language servers."""
    return cache_dir()


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-.") or "x"


def override_path(cache: Path, project_root: str | os.PathLike[str], service: str) -> Path:
    """``<cache>/docker-debug/<folder>-<hash>/<service>.debug.json`` (one per project and
    service; the hash keeps two folders with the same name apart)."""
    key = hashlib.sha1(path_key(project_root).encode("utf-8")).hexdigest()[:10]
    base = re.split(r"[\\/]", os.fspath(project_root).rstrip("\\/"))[-1]  # any host's spelling
    name = _slug(base or "project")
    return cache / "docker-debug" / f"{name}-{key}" / f"{_slug(service)}.debug.json"


def oneshot_name(project: str, service: str, token: str) -> str:
    """A container name for a one-off debug run (``[a-zA-Z0-9][a-zA-Z0-9_.-]*``)."""
    return f"u3k-debug-{_slug(project or 'project')}-{_slug(service)}-{_slug(token)}"


def oneshot_args(
    service: str, command: Sequence[str], *, name: str, host_port: int, container_port: int
) -> list[str]:
    """``compose run`` arguments of a one-off debug container (detached; removed by the
    editor when the session ends, so its logs stay readable when it fails)."""
    return [
        "run",
        "-d",
        "--name",
        name,
        "--label",
        f"{DEBUG_LABEL}=debugpy",
        "-p",
        f"{ATTACH_HOST}:{host_port}:{container_port}",
        service,
        *command,
    ]


# --------------------------------------------------------------------------- listener
LISTENER_PROBE = ("cat", "/proc/net/tcp", "/proc/net/tcp6")
LISTENER_PROBE_PY = (
    "python",
    "-c",
    "import os\nfor p in ('/proc/net/tcp', '/proc/net/tcp6'):\n"
    "    if os.path.exists(p): print(open(p).read())",
)


def listening(proc_net_tcp: str, port: int) -> bool:
    """``/proc/net/tcp`` (and ``tcp6``) text has a socket listening on ``port``."""
    want = f"{port:04X}"
    for line in proc_net_tcp.splitlines():
        parts = line.split()
        if (
            len(parts) > 3
            and ":" in parts[1]
            and parts[1].rpartition(":")[2].upper() == want
            and parts[3] == "0A"  # TCP_LISTEN
        ):
            return True
    return False


# ---------------------------------------------------------------------------- mapping
def _windowsy(p: str) -> bool:
    return (len(p) >= 2 and p[1] == ":") or p.startswith(("\\\\", "//"))


def _posix_rel(path: str, root: str) -> str | None:
    p, r = posixpath.normpath(path), posixpath.normpath(root).rstrip("/")
    if p == (r or "/"):
        return ""
    if p.startswith(r + "/"):
        return p[len(r) + 1 :]
    return None


def relative_to(path: str, root: str) -> str | None:
    r"""``path`` relative to ``root`` with ``/`` ("" = the root), ``None`` outside it.
    Windows paths compare case-insensitively; WSL UNC paths (``\\wsl.localhost\…``,
    ``\\wsl$\…``, any slashes) by distribution + Linux path; POSIX paths exactly."""
    wp, wr = wsl_parts(path), wsl_parts(root)
    if wp is not None or wr is not None:
        if wp is None or wr is None or wp[0].casefold() != wr[0].casefold():
            return None
        return _posix_rel(wp[1], wr[1])
    if _windowsy(root) or _windowsy(path):
        np_, nr = ntpath.normpath(path), ntpath.normpath(root).rstrip("\\")
        kp, kr = ntpath.normcase(np_), ntpath.normcase(nr)
        if kp == kr:
            return ""
        if kp.startswith(kr + "\\"):
            return np_[len(nr) + 1 :].replace("\\", "/")
        return None
    return _posix_rel(path, root)


def workspace_relative(local_root: str, project_root: str | None) -> str:
    """``local_root`` as ``${workspaceFolder}[/sub]`` when inside the project (the
    configuration then survives moving the project), else unchanged."""
    if project_root:
        rest = relative_to(local_root, project_root)
        if rest is not None:
            return "${workspaceFolder}" + (f"/{rest}" if rest else "")
    return local_root


def is_mapped(path: str, mappings: Sequence[Mapping[str, Any]]) -> bool:
    for m in mappings:
        root = m.get("localRoot") if isinstance(m, Mapping) else None
        if isinstance(root, str) and root and relative_to(path, root) is not None:
            return True
    return False


def unmapped_files(files: Iterable[str], mappings: Sequence[Mapping[str, Any]]) -> list[str]:
    """Files (with breakpoints) under no ``localRoot`` of the (resolved) ``pathMappings``:
    their breakpoints can never bind in the container."""
    return [f for f in files if not is_mapped(f, mappings)]


def container_path(client_path: str) -> str:
    r"""A container path as debugpy reports it to a Windows client (``\usr\lib\x.py``) →
    ``/usr/lib/x.py``; POSIX spellings unchanged."""
    if client_path.startswith("\\") and not client_path.startswith("\\\\"):
        return client_path.replace("\\", "/")
    return client_path


@dataclass(frozen=True, slots=True)
class MappingProposal:
    mappings: tuple[dict[str, str], ...]
    problems: tuple[str, ...] = ()  # why some code cannot be mapped (shown to the user)


def propose_mappings(
    service: ComposeService, place: DockerPlace, project_root: str | None
) -> MappingProposal:
    """``pathMappings`` for ``service`` from its bind mounts (most specific first; inside the
    project as ``${workspaceFolder}…``; for a WSL project the local roots are the editor's
    UNC paths) and what cannot be mapped: no bind mount at all, named volumes, a working
    folder outside every mount. Sockets / system paths (``/var/run/docker.sock``) are left
    out."""
    mapper = ContainerMapper.for_service(service, place)
    kept = [
        m
        for m in mapper.mappings
        if not m.remote_root.startswith(_SYSTEM_TARGETS) and not m.source.endswith(".sock")
    ]
    problems: list[str] = []
    if not kept:
        where = " or a named volume" if service.volume_targets else ""
        problems.append(
            f'service "{service.name}" has no bind mount: its code is baked into the image'
            f"{where}, so breakpoints cannot bind — mount the project, e.g. "
            '"volumes": [".:/app"]'
        )
    for target in service.volume_targets:
        problems.append(
            f"{target} is a named volume: its files have no copy on this computer, so "
            "breakpoints there cannot bind"
        )
    wd = service.working_dir
    if kept and wd and not any(_posix_rel(wd, m.remote_root) is not None for m in kept):
        problems.append(
            f"the working folder {wd} is not bind-mounted: the code that runs there may not "
            "be the editor's"
        )
    out = tuple(
        {"localRoot": workspace_relative(m.local_root, project_root), "remoteRoot": m.remote_root}
        for m in kept
    )
    return MappingProposal(out, tuple(problems))


# --------------------------------------------------------------------------- templates
@dataclass(frozen=True, slots=True)
class DockerTemplate:
    id: str
    label: str
    detail: str
    mode: DebugMode
    wait: bool = False  # --wait-for-client (one-shot runs: nothing happens before attach)


TEMPLATES: tuple[DockerTemplate, ...] = (
    DockerTemplate(
        "django",
        "Django runserver in a container",
        "the service runs manage.py runserver --noreload under debugpy (restart it after "
        "code changes)",
        "service",
    ),
    DockerTemplate(
        "service",
        "The service's own command under debugpy",
        "its compose command with debugpy in front",
        "service",
    ),
    DockerTemplate(
        "pytest",
        "pytest in a one-off container",
        "python -m debugpy --wait-for-client -m pytest, then attach",
        "run",
        wait=True,
    ),
    DockerTemplate(
        "script",
        "A script in a one-off container",
        "python -m debugpy --wait-for-client <script>, then attach",
        "run",
        wait=True,
    ),
)


def template(template_id: str) -> DockerTemplate:
    for t in TEMPLATES:
        if t.id == template_id:
            return t
    raise KeyError(template_id)


def _runserver_parts(command: Sequence[str]) -> tuple[str, str]:
    """``(manage.py path, address)`` from a service's ``runserver`` command (defaults
    ``manage.py`` / ``0.0.0.0:8000``)."""
    manage = next((c for c in command if posixpath.basename(c) == "manage.py"), "manage.py")
    addr = "0.0.0.0:8000"
    if "runserver" in command:
        i = list(command).index("runserver")
        rest = [c for c in command[i + 1 :] if not c.startswith("-")]
        if rest:
            addr = rest[0]
    return manage, addr


def template_command(
    tpl: DockerTemplate,
    service: ComposeService,
    *,
    port: int = DEBUGPY_PORT,
    script: str = "",
    pytest_args: Sequence[str] = (),
) -> WrappedCommand:
    """What runs in the container for ``tpl`` (``script``: its container path)."""
    host = listen_host(service)
    match tpl.id:
        case "django":
            manage, addr = _runserver_parts(service.command)
            debugpy = debugpy_args(port, host=host)
            argv = ("python", *debugpy, manage, "runserver", addr, "--noreload")
            return WrappedCommand(argv, (NORELOAD_NOTE,))
        case "service":
            return wrap_command(service.command, port, host=host)
        case "pytest":
            debugpy = debugpy_args(port, wait=True, host=host)
            return WrappedCommand(("python", *debugpy, "-m", "pytest", *pytest_args))
        case "script":
            debugpy = debugpy_args(port, wait=True, host=host)
            return WrappedCommand(("python", *debugpy, script or "main.py"))
    raise KeyError(tpl.id)


def default_host_port(mode: DebugMode, base: int = DEBUGPY_PORT) -> int:
    """The service keeps ``base``; one-off runs use ``base + 1`` so they can run while the
    service stays in debug mode."""
    return base if mode == "service" else base + 1


def unique_name(base: str, existing: Iterable[str]) -> str:
    taken = set(existing)
    if base not in taken:
        return base
    n = 2
    while f"{base} ({n})" in taken:
        n += 1
    return f"{base} ({n})"


@dataclass(frozen=True, slots=True)
class LaunchEntry:
    """A new launch.json configuration and what the user should know about it."""

    config: dict[str, Any]
    notes: tuple[str, ...] = ()
    comments: Mapping[str, str] = field(default_factory=dict)  # key → trailing // comment


def make_entry(
    tpl: DockerTemplate,
    service: ComposeService,
    proposal: MappingProposal,
    *,
    name: str,
    command: WrappedCommand,
    host: str = ATTACH_HOST,
    host_port: int,
    container_port: int = DEBUGPY_PORT,
) -> LaunchEntry:
    spec = DockerDebugSpec(service.name, tpl.mode, command.argv, container_port)
    config: dict[str, Any] = {
        "name": name,
        "type": "python",
        "request": "attach",
        "connect": {"host": host, "port": host_port},
        "pathMappings": list(proposal.mappings),
        "redirectOutput": True,
        DOCKER_KEY: spec.to_json(),
    }
    comments = {
        "connect": "debugpy's port as published on this computer (127.0.0.1 only)",
        "pathMappings": "editor folder ↔ container folder, from the service's bind mounts",
        "redirectOutput": "the program's output goes to the Debug Console",
        DOCKER_KEY: (
            "service: runs it with a generated compose override (up -d)"
            if tpl.mode == "service"
            else "run: a one-off container (compose run), removed when debugging ends"
        ),
    }
    return LaunchEntry(config, (*command.notes, *proposal.problems), comments)


def entry_jsonc(entry: LaunchEntry) -> str:
    """The configuration as JSONC source for ``jsonc_edit.append_to_list`` (``\\n`` starts
    a line at the entry's indentation; members indented by two more spaces)."""
    lines = ["{"]
    for key, raw in entry.config.items():  # JSONC: a trailing comma after the last one too
        value = json.dumps(raw, ensure_ascii=False)
        note = entry.comments.get(key)
        lines.append(f"  {json.dumps(key)}: {value}," + (f" // {note}" if note else ""))
    lines.append("}")
    return "\n".join(lines)


_LABELS = {"django": "Django", "service": "debug", "pytest": "pytest", "script": "script"}


def new_entry(
    tpl: DockerTemplate,
    service: ComposeService,
    place: DockerPlace,
    project_root: str | None,
    *,
    existing_names: Iterable[str] = (),
    port: int = DEBUGPY_PORT,
    script_file: str | None = None,
    pytest_args: Sequence[str] = (),
) -> LaunchEntry:
    """A complete launch.json configuration for ``tpl`` on ``service``: the command, the
    ``pathMappings`` proposal, ``connect`` (the compose file's own publication of ``port``
    for a service, else ``127.0.0.1`` + :func:`default_host_port`). ``script_file``: the
    editor path of the script (``"script"``; it must be bind-mounted). Raises
    :class:`DockerDebugError` when the command cannot be made."""
    proposal = propose_mappings(service, place, project_root)
    script = ""
    if tpl.id == "script":
        if not script_file:
            raise DockerDebugError("open the script to debug first")
        found = ContainerMapper.for_service(service, place).to_container(script_file)
        if found is None:
            raise DockerDebugError(
                f'{script_file} is not mounted into the "{service.name}" container'
            )
        script = found
    command = template_command(tpl, service, port=port, script=script, pytest_args=pytest_args)
    host, host_port = ATTACH_HOST, default_host_port(tpl.mode, port)
    warnings: tuple[str, ...] = ()
    if host_network(service):  # nothing is published: debugpy's own port on 127.0.0.1
        host_port = port
        warnings = (HOST_NETWORK_NOTE,)
    elif tpl.mode == "service":
        plan = plan_port(service, port, host_port)
        host, host_port, warnings = plan.host, plan.port or host_port, plan.warnings
    name = unique_name(f"Docker: {service.name} ({_LABELS.get(tpl.id, tpl.id)})", existing_names)
    entry = make_entry(
        tpl,
        service,
        proposal,
        name=name,
        command=command,
        host=host,
        host_port=host_port,
        container_port=port,
    )
    return replace(entry, notes=(*entry.notes, *warnings))
