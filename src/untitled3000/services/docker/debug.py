"""Run a compose service (or a one-off container) under debugpy for the debugger to attach
(no wx; on the AsyncRuntime). The pure decisions are in :mod:`untitled3000.core.docker_debug`.

:class:`DockerDebugRunner` for one project:

* :meth:`~DockerDebugRunner.start` — ``"service"`` mode: write the override (user cache),
  ``docker compose -f <theirs…> -f <override> up -d <svc>``; ``"run"`` mode:
  ``docker compose … run -d --name u3k-debug-… -p 127.0.0.1:<h>:<c> <svc> <command>``.
  Then wait until debugpy **listens inside the container** (``/proc/net/tcp`` through
  ``exec``) — Docker Desktop's port proxy accepts host connections before that, so a host
  connect proves nothing. A container that exits meanwhile → :class:`DebugpyMissing` (its
  logs say so) or :class:`ContainerExited` with the last log lines.
* :meth:`~DockerDebugRunner.restart` — ``restart <svc>`` (or a new one-off) and wait again.
* :meth:`~DockerDebugRunner.restore` — the service without the override (``up -d <svc>``).
* :meth:`~DockerDebugRunner.remove` — a one-off container is removed (``rm -f``).

For a project inside WSL the CLI runs in the distribution (``DockerCli``), so the override
path is handed over as ``/mnt/<drive>/…`` (WSL's automount of the Windows cache folder).
Never edits a project file.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from untitled3000.core.docker import (
    ComposeProject,
    ComposeService,
    PortBinding,
    default_compose_files,
    parse_ps,
    valid_service_name,
)
from untitled3000.core.docker_debug import (
    ATTACH_HOST,
    HOST_NETWORK_NOTE,
    LISTENER_PROBE,
    LISTENER_PROBE_PY,
    DockerDebugSpec,
    debugpy_missing,
    exposed_listen,
    host_network,
    listen_host,
    listening,
    oneshot_args,
    oneshot_name,
    override_document,
    override_path,
    override_text,
    plan_port,
    published_port,
    with_debugpy_install,
    wrap_command,
)
from untitled3000.services.docker.cli import DockerCli, DockerError

log = logging.getLogger(__name__)

UP_TIMEOUT = 900.0  # s: `up -d` may build or pull the image first
POLL = 0.4  # s between listener checks
LOG_TAIL = 40


class DebugpyMissing(DockerError):
    """The container cannot import debugpy (add it to the image's requirements)."""


class ContainerExited(DockerError):
    """The debug container stopped before debugpy listened; ``logs``: its last lines."""

    def __init__(self, message: str, *, logs: str = "") -> None:
        super().__init__(message)
        self.logs = logs


@dataclass(frozen=True, slots=True)
class DebugTarget:
    """A running debug container the debugger can attach to."""

    service: str
    mode: str  # "service" | "run"
    host: str
    port: int
    container_port: int
    command: tuple[str, ...]
    override: Path | None = None  # "service" mode
    container: str = ""  # "run" mode: the one-off container's name
    notes: tuple[str, ...] = field(default=())


type Emit = Callable[[str], None]


def _quiet(_: str) -> None:
    pass


class DockerDebugRunner:
    """Debug containers of one project (``cli``: its :class:`DockerCli`; ``cache``: the user
    cache folder for overrides)."""

    def __init__(self, cli: DockerCli, cache: Path) -> None:
        self.cli = cli
        self.cache = cache
        self.token: Callable[[], str] = lambda: secrets.token_hex(3)  # one-off names (tests)
        #: ``cli`` lacks the project.json options: :meth:`configure` reads them first
        self.needs_config = False

    async def configure(self) -> DockerDebugRunner:
        """Read the project.json ``"docker"`` options (compose files — also outside the
        project —, project directory, env files, name, profiles) into ``cli`` if it was made
        without them; once per runner."""
        if self.needs_config:
            from untitled3000.services.docker.cli import project_cli

            self.cli = await project_cli(self.cli.root, docker=self.cli.docker, env=self.cli.env)
            self.needs_config = False
        return self

    # -- compose files ----------------------------------------------------------------------
    def base_files(self) -> list[str]:
        """The project's own compose files (blocking: reads the folder)."""
        files = list(self.cli.compose_files) or default_compose_files(self.cli.root)
        if not files:
            raise DockerError(f"no compose file in {self.cli.root}")
        return files

    def _cli_arg(self, path: Path) -> str:
        """``path`` (on this computer) as the docker CLI sees it (WSL: ``/mnt/c/…``)."""
        if not self.cli.place.in_wsl:
            return str(path)
        try:
            return self.cli.place.host_mapper.to_target(path)
        except ValueError as e:
            raise DockerError(f"the debug override is not reachable from WSL: {e}") from None

    def _with_files(self, files: list[str]) -> DockerCli:
        # keeps --project-directory / --env-file / -p: the override joins the same project
        return self.cli.with_compose_files(files)

    async def _files(self, override: Path | None) -> DockerCli:
        files = await asyncio.to_thread(self.base_files)
        if override is not None:
            files = [*files, self._cli_arg(override)]
        return self._with_files(files)

    # -- start ------------------------------------------------------------------------------
    async def start(
        self,
        spec: DockerDebugSpec,
        *,
        host_port: int,
        project: ComposeProject | None = None,
        emit: Emit = _quiet,
        timeout: float = 120.0,
        on_up: Callable[[], None] | None = None,
    ) -> DebugTarget:
        """Start ``spec`` and return once debugpy listens. ``host_port``: the configuration's
        ``connect`` port (the published port); ``on_up``: called right before the service is
        switched to debug mode (from then on it may need restoring). Raises
        :class:`DockerError` (incl. :class:`DebugpyMissing`, :class:`ContainerExited`) or
        :class:`DockerDebugError`."""
        if project is None:
            project = await self.cli.config()
        svc = project.service(spec.service)
        if svc is None:
            names = ", ".join(project.service_names) or "none"
            raise DockerError(f'no service "{spec.service}" in the compose project ({names})')
        notes: list[str] = []
        if spec.command:
            command = spec.command
        else:
            wrapped = wrap_command(svc.command, spec.port, host=listen_host(svc))
            command, notes = wrapped.argv, list(wrapped.notes)
        exposed = exposed_listen(command, svc)
        if exposed is not None:
            raise DockerError(
                f'"{svc.name}" uses network_mode: host and the command makes debugpy listen on '
                f"{exposed}: every computer that can reach this one could run code through it "
                f'— use "--listen 127.0.0.1:{spec.port}" in the configuration\'s command'
            )
        if host_network(svc):
            notes.append(HOST_NETWORK_NOTE)
            host_port = spec.port  # nothing is published: debugpy's own port
        if spec.install_debugpy:
            command = with_debugpy_install(command)
            notes.append("debugpy is installed into this container first (pip, one-off)")
        if spec.mode == "run":
            return await self._start_oneshot(
                project, svc, spec, command, host_port, notes, emit, timeout
            )
        plan = plan_port(svc, spec.port, host_port)
        notes += plan.warnings
        path = override_path(self.cache, self.cli.root, svc.name)
        text = override_text(override_document(svc.name, command, plan, spec.port))
        await asyncio.to_thread(_write, path, text)
        dcli = await self._files(path)
        emit(f"> docker compose … -f {path.name} up -d {svc.name}\n")
        if on_up is not None:
            on_up()
        await dcli.compose("up", "-d", svc.name, timeout=UP_TIMEOUT)
        published = await self._wait(dcli, svc.name, None, spec.port, emit, timeout)
        port = plan.port if plan.port is not None else published
        if port is None:
            raise DockerError(f'cannot find the port "{svc.name}" publishes {spec.port} on')
        return DebugTarget(
            svc.name,
            "service",
            plan.host,
            port,
            spec.port,
            tuple(command),
            override=path,
            notes=tuple(notes),
        )

    async def _start_oneshot(
        self,
        project: ComposeProject,
        svc: ComposeService,
        spec: DockerDebugSpec,
        command: tuple[str, ...],
        host_port: int,
        notes: list[str],
        emit: Emit,
        timeout: float,
    ) -> DebugTarget:
        name = oneshot_name(project.name, svc.name, self.token())
        dcli = await self._files(None)
        args = oneshot_args(
            svc.name, command, name=name, host_port=host_port, container_port=spec.port
        )
        emit(f"> docker compose run -d --name {name} … {svc.name} {' '.join(command)}\n")
        await dcli.compose(*args, timeout=UP_TIMEOUT)
        target = DebugTarget(
            svc.name,
            "run",
            ATTACH_HOST,
            host_port,
            spec.port,
            command,
            container=name,
            notes=tuple(notes),
        )
        try:
            await self._wait(dcli, svc.name, name, spec.port, emit, timeout)
        except BaseException:
            await self.remove(target)
            raise
        return target

    # -- waiting ----------------------------------------------------------------------------
    async def _probe(self, dcli: DockerCli, service: str, container: str | None) -> str | None:
        """``/proc/net/tcp*`` of the container; ``None`` when it cannot be read (yet)."""
        for probe in (LISTENER_PROBE, LISTENER_PROBE_PY):
            if container:
                args = ["exec", container, *probe]
            else:
                args = dcli.compose_args("exec", "-T", service, *probe)
            try:
                out = await dcli.run(args, timeout=15, check=False)
            except DockerError:
                return None
            text = out.stdout.decode("utf-8", "replace")
            if "local_address" in text:
                return text
            err = out.stderr.decode("utf-8", "replace")
            if "not found" not in err and "no such file" not in err.lower():
                return None  # not running (yet), or another problem: ask again later
        return None

    async def _state(
        self, dcli: DockerCli, service: str, container: str | None
    ) -> tuple[str, int | None, tuple[PortBinding, ...]]:
        """(state, exit code, published ports) of the debug container."""
        if container:
            out = await dcli.run(
                ["ps", "-a", "--filter", f"name=^{container}$", "--format", "json"],
                timeout=15,
                check=False,
            )
            items = parse_ps(out.stdout) if out.returncode == 0 else []
        else:
            items = [c for c in await dcli.ps() if c.service == service]
        if not items:
            return "missing", None, ()
        c = items[0]
        return c.state, c.exit_code, c.ports

    async def _logs(self, dcli: DockerCli, service: str, container: str | None) -> str:
        args = (
            ["logs", "--tail", str(LOG_TAIL), container]
            if container
            else dcli.compose_args("logs", "--no-color", "--tail", str(LOG_TAIL), service)
        )
        try:
            out = await dcli.run(args, timeout=15, check=False)
        except DockerError:
            return ""
        return (out.stdout + b"\n" + out.stderr).decode("utf-8", "replace").strip()

    async def _wait(
        self,
        dcli: DockerCli,
        service: str,
        container: str | None,
        port: int,
        emit: Emit,
        timeout: float,
    ) -> int | None:
        """Until debugpy listens on ``port`` in the container; the published host port of
        ``port`` (``None`` when unknown)."""
        emit(f"Waiting for debugpy in {container or service} (port {port})…\n")
        deadline = time.monotonic() + timeout
        delay = POLL
        while True:
            text = await self._probe(dcli, service, container)
            if text is not None and listening(text, port):
                return published_port((await self._state(dcli, service, container))[2], port)
            state, code, _ports = await self._state(dcli, service, container)
            if state in ("exited", "dead", "missing") or (state == "restarting" and code):
                logs = await self._logs(dcli, service, container)
                if debugpy_missing(logs):
                    raise DebugpyMissing(
                        f'debugpy is not installed in the "{service}" image: add "debugpy" to '
                        "its requirements and rebuild it"
                    )
                tail = logs.splitlines()[-1] if logs else ""
                raise ContainerExited(
                    f'the debug container of "{service}" stopped'
                    + (f" (exit code {code})" if code is not None else "")
                    + (f": {tail}" if tail else ""),
                    logs=logs,
                )
            if time.monotonic() > deadline:
                raise DockerError(
                    f"debugpy did not start listening on port {port} in {container or service} "
                    f"within {timeout:.0f} s"
                )
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, POLL * 4)  # each check spawns 2-3 docker processes

    # -- after ------------------------------------------------------------------------------
    async def restart_service(self, service: str, *, emit: Emit = _quiet) -> None:
        """Restart the service's container (its process starts again with the current code:
        Django runs with ``--noreload``). :meth:`start` afterwards waits for debugpy."""
        service = _service_arg(service)
        path = override_path(self.cache, self.cli.root, service)
        exists = await asyncio.to_thread(path.is_file)
        dcli = await self._files(path if exists else None)
        emit(f"> docker compose … restart {service}\n")
        await dcli.compose("restart", service, timeout=UP_TIMEOUT)

    async def restore(self, service: str, *, emit: Emit = _quiet) -> None:
        """Run ``service`` normally again: ``up -d`` with the project's own files only."""
        service = _service_arg(service)
        dcli = await self._files(None)
        emit(f"> docker compose up -d {service}\n")
        await dcli.compose("up", "-d", service, timeout=UP_TIMEOUT)

    async def remove(self, target: DebugTarget) -> None:
        """Remove a one-off debug container (no-op for a service)."""
        if not target.container:
            return
        try:
            await self.cli.run(["rm", "-f", target.container], timeout=30, check=False)
        except DockerError:
            log.debug("docker rm -f %s failed", target.container, exc_info=True)


def _service_arg(service: str) -> str:
    """``service`` for a docker command line; never something docker reads as an option."""
    if not valid_service_name(service):
        raise DockerError(f"not a compose service name: {service!r}")
    return service


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
