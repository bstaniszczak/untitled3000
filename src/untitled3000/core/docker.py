r"""Docker / docker compose: the pure part (no wx, no subprocesses).

Everything Docker-related goes through the ``docker`` CLI (``services/docker``); this module
parses what it prints and decides *where* it runs and how paths map:

* :func:`parse_compose_config` — ``docker compose config --format json`` → a
  :class:`ComposeProject` (services, bind mounts, published ports, working dir, command).
* :func:`parse_ps` — ``docker compose ps --all --format json`` (one JSON object per line in
  Compose v2.21+, a JSON array in older versions) → :class:`ContainerState` list.
* :class:`ContainerMapper` — editor path ↔ path inside a service's container, from the
  service's **bind mounts** (named volumes and code baked into the image have no host side).
  It is composed with the WSL :class:`~untitled3000.core.claude_target.PathMapper`: for a
  project inside WSL the compose ``source`` paths are Linux paths (``/home/me/proj``) and the
  editor's paths are UNC paths (``\\wsl.localhost\Ubuntu\home\me\proj``).
  :meth:`ContainerMapper.path_mappings` gives debugpy's ``pathMappings``.
* :func:`parse_event` — one line of ``docker compose events --json`` → :class:`ComposeEvent`
  (``changes_state``: re-query ``ps``).
* :func:`project_docker` — the ``"docker"`` object of ``.untitled/project.json`` (default
  service, compose files, profiles, test command); :func:`compose_file_present`.
* :class:`DockerPlace` / :func:`docker_place` / :func:`docker_argv` — where the CLI runs:
  on the host (Windows, Linux, macOS) or, for a project inside WSL, inside that
  distribution (``wsl.exe -d <distro> … docker …``, like git / glab), so relative paths,
  contexts and the user's ``docker`` group are right.

Measured shapes (Docker Desktop 28.4, Compose v2.39): a bind mount's ``source`` is an
absolute host path — ``C:\…`` on Windows, ``/…`` inside WSL / on Linux / macOS; ``ports``
entries carry ``target`` (int), ``published`` (str), ``protocol`` and an optional ``host_ip``;
``command`` is a list (or null).
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from untitled3000.core.claude_target import PathMapper, PathNotMappable
from untitled3000.core.paths import wsl_parts
from untitled3000.core.wsl import wsl_command

COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")


class ComposeError(ValueError):
    """Output of the docker CLI that could not be understood."""


@dataclass(frozen=True, slots=True)
class BindMount:
    source: str  # the host path as compose reports it (Windows path, or a Linux path in WSL)
    target: str  # absolute path inside the container
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class PortBinding:
    target: int  # container port
    published: str  # host port ("" = random / not published)
    protocol: str = "tcp"
    host_ip: str = ""  # "" = all host interfaces


@dataclass(frozen=True, slots=True)
class ComposeService:
    name: str
    image: str = ""
    build: bool = False  # the service has a build section (rebuild makes sense)
    working_dir: str = ""
    command: tuple[str, ...] = ()
    entrypoint: tuple[str, ...] = ()
    binds: tuple[BindMount, ...] = ()
    ports: tuple[PortBinding, ...] = ()
    profiles: tuple[str, ...] = ()
    # container paths of named volumes (no host side: code there cannot be mapped / debugged)
    volume_targets: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ComposeProject:
    name: str
    services: tuple[ComposeService, ...] = ()

    def service(self, name: str) -> ComposeService | None:
        return next((s for s in self.services if s.name == name), None)

    @property
    def service_names(self) -> list[str]:
        return [s.name for s in self.services]


@dataclass(frozen=True, slots=True)
class ContainerState:
    service: str
    name: str  # container name
    state: str  # running / exited / restarting / paused / created / dead
    status: str = ""  # human text, e.g. "Up 3 minutes (healthy)"
    health: str = ""  # healthy / unhealthy / starting / ""
    exit_code: int | None = None
    container_id: str = ""
    image: str = ""
    ports: tuple[PortBinding, ...] = ()

    @property
    def running(self) -> bool:
        return self.state == "running"


# ------------------------------------------------------------------------------- parsing
def _str_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        return tuple(str(v) for v in value)
    return ()


def _ports(raw: Any) -> tuple[PortBinding, ...]:
    out: list[PortBinding] = []
    for p in raw or ():
        if not isinstance(p, dict):
            continue
        try:
            target = int(p.get("target") or p.get("TargetPort") or 0)
        except (TypeError, ValueError):
            continue
        published = p.get("published", p.get("PublishedPort", ""))
        out.append(
            PortBinding(
                target=target,
                published="" if published in (None, 0) else str(published),
                protocol=str(p.get("protocol") or p.get("Protocol") or "tcp"),
                host_ip=str(p.get("host_ip") or p.get("URL") or ""),
            )
        )
    return tuple(out)


def parse_compose_config(text: str | bytes) -> ComposeProject:
    """``docker compose config --format json`` → :class:`ComposeProject` (services sorted by
    name)."""
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ComposeError(f"docker compose config: not JSON ({e})") from None
    if not isinstance(data, dict):
        raise ComposeError("docker compose config: expected an object")
    services: list[ComposeService] = []
    for name, svc in sorted((data.get("services") or {}).items()):
        if not isinstance(svc, dict):
            continue
        binds: list[BindMount] = []
        volumes: list[str] = []
        for v in svc.get("volumes") or ():
            if isinstance(v, dict) and v.get("type") == "bind" and v.get("source"):
                binds.append(
                    BindMount(
                        str(v["source"]), str(v.get("target") or ""), bool(v.get("read_only"))
                    )
                )
            elif isinstance(v, dict) and v.get("type") == "volume" and v.get("target"):
                volumes.append(str(v["target"]))
        services.append(
            ComposeService(
                name=str(name),
                image=str(svc.get("image") or ""),
                build=bool(svc.get("build")),
                working_dir=str(svc.get("working_dir") or ""),
                command=_str_list(svc.get("command")),
                entrypoint=_str_list(svc.get("entrypoint")),
                binds=tuple(binds),
                ports=_ports(svc.get("ports")),
                profiles=_str_list(svc.get("profiles")),
                volume_targets=tuple(volumes),
            )
        )
    return ComposeProject(str(data.get("name") or ""), tuple(services))


def parse_ps(text: str | bytes) -> list[ContainerState]:
    """``docker compose ps --all --format json``: one object per line (Compose ≥ 2.21) or one
    JSON array (older). Empty output = no containers."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = text.strip()
    if not text:
        return []
    items: list[Any]
    if text.startswith("["):
        try:
            items = json.loads(text)
        except ValueError as e:
            raise ComposeError(f"docker compose ps: not JSON ({e})") from None
    else:
        items = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except ValueError as e:
                raise ComposeError(f"docker compose ps: not JSON ({e})") from None
    out: list[ContainerState] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        code = it.get("ExitCode")
        out.append(
            ContainerState(
                service=str(it.get("Service") or ""),
                name=str(it.get("Name") or it.get("Names") or ""),
                state=str(it.get("State") or "").lower(),
                status=str(it.get("Status") or ""),
                health=str(it.get("Health") or "").lower(),
                exit_code=int(code) if isinstance(code, int) else None,
                container_id=str(it.get("ID") or ""),
                image=str(it.get("Image") or ""),
                ports=_ports(it.get("Publishers")),
            )
        )
    return sorted(out, key=lambda c: (c.service, c.name))


def find_compose_file(root: str | os.PathLike[str]) -> Path | None:
    """The compose file docker compose would pick in ``root`` (``compose.yaml`` first)."""
    for name in COMPOSE_FILES:
        p = Path(root) / name
        if p.is_file():
            return p
    return None


#: ``docker compose events`` actions after which ``ps`` shows something new.
STATE_ACTIONS = frozenset(
    {
        "create",
        "start",
        "restart",
        "die",
        "kill",
        "stop",
        "pause",
        "unpause",
        "destroy",
        "health_status",
        "oom",
        "rename",
        "update",
    }
)


@dataclass(frozen=True, slots=True)
class ComposeEvent:
    """One line of ``docker compose events --json`` (measured, Compose v2.39)::

    {"action": "kill", "attributes": {"image": "shop-web", "name": "shop-web-1", …},
     "id": "e522…", "service": "web", "time": "2026-11-28T22:39:06.83+01:00",
     "type": "container"}

    Health changes arrive as ``"action": "health_status: healthy"``."""

    type: str
    action: str
    service: str = ""
    container: str = ""  # container name (attributes.name)
    id: str = ""
    time: str = ""

    @property
    def verb(self) -> str:
        """The action without its detail (``"health_status: healthy"`` → ``health_status``)."""
        return self.action.split(":", 1)[0].strip()

    @property
    def detail(self) -> str:
        return self.action.split(":", 1)[1].strip() if ":" in self.action else ""

    @property
    def changes_state(self) -> bool:
        """Whether ``docker compose ps`` may show something new after this event."""
        return self.type == "container" and self.verb in STATE_ACTIONS


def parse_event(line: str | bytes) -> ComposeEvent | None:
    """One line of ``docker compose events --json``; ``None`` for anything else (warnings
    the CLI prints, blank lines)."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("action"):
        return None
    attrs = data.get("attributes")
    attrs = attrs if isinstance(attrs, dict) else {}
    return ComposeEvent(
        type=str(data.get("type") or ""),
        action=str(data.get("action") or ""),
        service=str(data.get("service") or ""),
        container=str(attrs.get("name") or ""),
        id=str(data.get("id") or ""),
        time=str(data.get("time") or ""),
    )


# ------------------------------------------------------------------------ project.json
@dataclass(frozen=True, slots=True)
class ProjectDocker:
    """The ``"docker"`` object of a project's ``.untitled/project.json``::

    "docker": {"service": "web", "compose_files": ["compose.yaml", "compose.dev.yaml"],
               "profiles": ["dev"], "test_command": "pytest -q"}

    ``service`` is the project's default service (shell, tests, debugging);
    ``compose_files`` (relative to the project) replace compose's own choice of file;
    ``profiles`` are compose profiles to enable; ``test_command`` is what "Docker: Run
    Tests" runs (empty = ``pytest``)."""

    service: str = ""
    compose_files: tuple[str, ...] = ()
    profiles: tuple[str, ...] = ()
    test_command: str = ""


def project_docker(project: Any) -> ProjectDocker:
    """``ProjectDocker`` from a project.json object (``ProjectConfig.raw``); anything
    malformed is ignored."""
    section = project.get("docker") if isinstance(project, dict) else None
    if not isinstance(section, dict):
        return ProjectDocker()

    def strs(v: Any) -> tuple[str, ...]:
        if isinstance(v, str):
            return (v,) if v.strip() else ()
        if isinstance(v, list):
            return tuple(str(x) for x in v if isinstance(x, str) and x.strip())
        return ()

    service = section.get("service")
    test = section.get("test_command")
    return ProjectDocker(
        service=service.strip() if isinstance(service, str) else "",
        compose_files=strs(section.get("compose_files")),
        profiles=strs(section.get("profiles")),
        test_command=test.strip() if isinstance(test, str) else "",
    )


def compose_file_present(
    root: str | os.PathLike[str],
    config: ProjectDocker | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Whether the project at ``root`` is a compose project: one of ``config``'s
    ``compose_files`` exists, ``COMPOSE_FILE`` is set (host projects only — it does not
    reach a WSL distribution), or :func:`find_compose_file` finds one. Reads the file
    system: not on the GUI thread for UNC paths."""
    if config is not None and config.compose_files:
        return any((Path(root) / f).is_file() for f in config.compose_files)
    if environ is not None and environ.get("COMPOSE_FILE") and wsl_parts(root) is None:
        return True
    return find_compose_file(root) is not None


def _dotenv_value(root: Path, key: str) -> str | None:
    """``key`` from the project's ``.env`` (compose reads ``COMPOSE_FILE`` there too)."""
    try:
        text = (root / ".env").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            return value
    return None


def default_compose_files(
    root: str | os.PathLike[str],
    *,
    env: dict[str, str] | None = None,
    separator: str | None = None,
) -> list[str]:
    """The files ``docker compose`` loads in ``root`` when no ``-f`` is given, as ``-f``
    arguments (relative to ``root`` unless configured as absolute paths).

    Adding an own ``-f`` (e.g. a generated override) switches compose's discovery off, so
    the caller passes these first: ``COMPOSE_FILE`` (environment, else the project's
    ``.env``; separated by ``COMPOSE_PATH_SEPARATOR``, default ``;`` on Windows and ``:``
    elsewhere — ``separator`` overrides it) wins; else the first of :data:`COMPOSE_FILES`
    plus its ``*.override.*`` file when one exists. Empty when there is no compose file."""
    base = Path(root)
    environ = os.environ if env is None else env
    listed = environ.get("COMPOSE_FILE") or _dotenv_value(base, "COMPOSE_FILE")
    if listed:
        sep = (
            separator
            or environ.get("COMPOSE_PATH_SEPARATOR")
            or _dotenv_value(base, "COMPOSE_PATH_SEPARATOR")
            or (";" if os.name == "nt" else ":")
        )
        return [f for f in (p.strip() for p in listed.split(sep)) if f]
    found = find_compose_file(base)
    if found is None:
        return []
    out = [found.name]
    stem = found.name.rsplit(".", 1)[0]
    for ext in ("yaml", "yml"):
        override = f"{stem}.override.{ext}"
        if (base / override).is_file():
            out.append(override)
            break
    return out


# --------------------------------------------------------------------------- placement
@dataclass(frozen=True, slots=True)
class DockerPlace:
    """Where the docker CLI runs for a project: the host, or a WSL distribution."""

    distro: str | None = None  # None = the host
    cwd: str = ""  # host path (host) or Linux path (WSL)

    @property
    def in_wsl(self) -> bool:
        return self.distro is not None

    @property
    def host_mapper(self) -> PathMapper:
        """Editor path ↔ the path the docker CLI (and compose ``source``) uses."""
        return PathMapper(self.distro)


def docker_place(project_root: str | os.PathLike[str]) -> DockerPlace:
    r"""``\\wsl.localhost\<distro>\…`` → inside that distribution; anything else → the host."""
    parts = wsl_parts(project_root)
    if parts is not None:
        return DockerPlace(parts[0], parts[1])
    return DockerPlace(None, os.fspath(project_root))


def docker_argv(
    place: DockerPlace,
    args: Sequence[str],
    *,
    docker: Sequence[str] = ("docker",),
    wsl_exe: str = "wsl.exe",
    env: dict[str, str] | None = None,
) -> tuple[list[str], str | None]:
    """``(argv, cwd)`` that runs ``docker <args>`` for ``place``; ``cwd`` is None for WSL
    (``wsl_command`` changes directory inside the distribution). ``docker`` is the command
    prefix on the host (tests use ``[python, fake_docker.py]``); inside WSL it is always the
    distribution's ``docker``."""
    if place.distro is None:
        return [*docker, *args], place.cwd or None
    return wsl_command(wsl_exe, place.distro, place.cwd, ["docker", *args], env=env), None


# ------------------------------------------------------------------------------ mapping
def _is_windows_path(p: str) -> bool:
    return (len(p) >= 2 and p[1] == ":") or p.startswith("\\\\")


def _split_under(path: str, root: str) -> str | None:
    """``path`` relative to ``root`` ("" = the root itself) in the CLI's spelling, ``None``
    when ``path`` is not inside ``root``. Windows paths compare case-insensitively."""
    if _is_windows_path(root):
        norm_p, norm_r = ntpath.normpath(path), ntpath.normpath(root).rstrip("\\")
        key_p, key_r = ntpath.normcase(norm_p), ntpath.normcase(norm_r)
        if key_p == key_r:
            return ""
        if key_p.startswith(key_r + "\\"):
            return norm_p[len(norm_r) + 1 :].replace("\\", "/")
        return None
    norm_p, norm_r = posixpath.normpath(path), posixpath.normpath(root).rstrip("/")
    if norm_p == (norm_r or "/"):
        return ""
    if norm_p.startswith(norm_r + "/"):
        return norm_p[len(norm_r) + 1 :]
    return None


@dataclass(frozen=True, slots=True)
class PathMapping:
    local_root: str  # editor path (as the editor shows it)
    remote_root: str  # container path
    source: str = ""  # the same folder as the docker CLI sees it (compose's bind source)

    def as_debugpy(self) -> dict[str, str]:
        return {"localRoot": self.local_root, "remoteRoot": self.remote_root}


@dataclass(frozen=True, slots=True)
class ContainerMapper:
    """Editor path ↔ container path for one service, from its bind mounts.

    ``host_mapper`` turns an editor path into the path the docker CLI uses (compose's bind
    ``source``): the identity on Windows / Linux / macOS, UNC (any spelling) → Linux for a
    project inside WSL. The most specific mount wins."""

    mappings: tuple[PathMapping, ...] = ()
    host_mapper: PathMapper = field(default_factory=PathMapper)

    @classmethod
    def for_service(cls, service: ComposeService, place: DockerPlace) -> ContainerMapper:
        host = place.host_mapper
        out: list[PathMapping] = []
        for b in service.binds:
            if not b.target.startswith("/"):
                continue
            try:
                local = str(host.to_host(b.source))
            except PathNotMappable:
                continue
            out.append(PathMapping(local, posixpath.normpath(b.target), b.source))
        out.sort(key=lambda m: len(m.source), reverse=True)
        return cls(tuple(out), host)

    @property
    def empty(self) -> bool:
        return not self.mappings

    def path_mappings(self) -> list[dict[str, str]]:
        """debugpy's ``pathMappings`` (most specific first)."""
        return [m.as_debugpy() for m in self.mappings]

    def to_container(self, path: str | os.PathLike[str]) -> str | None:
        """The container path of an editor path; ``None`` when no bind mount covers it."""
        try:
            cli_path = self.host_mapper.to_target(path)
        except PathNotMappable:
            return None
        for m in self.mappings:
            rest = _split_under(cli_path, m.source)
            if rest is not None:
                return posixpath.join(m.remote_root, rest) if rest else m.remote_root
        return None

    def to_editor(self, container_path: str) -> Path | None:
        """The editor path of a container path; ``None`` outside every bind mount."""
        p = posixpath.normpath(container_path)
        for m in sorted(self.mappings, key=lambda m: len(m.remote_root), reverse=True):
            rest = _split_under(p, m.remote_root)
            if rest is not None:
                base = Path(m.local_root)
                return base.joinpath(*rest.split("/")) if rest else base
        return None
