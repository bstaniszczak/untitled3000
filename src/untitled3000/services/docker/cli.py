"""The docker CLI for one project (no wx; run on the AsyncRuntime).

:class:`DockerCli` runs ``docker …`` / ``docker compose …`` **where the project lives**
(:func:`~untitled3000.core.docker.docker_place`): on the host for Windows / Linux / macOS
projects, inside the distribution for a project inside WSL. Everything else in Docker
support (pane, debugging, terminal profile, LSP cache) goes through it, so placement,
timeouts and error texts are the same everywhere.

* :meth:`DockerCli.detect` — is a docker CLI there, does the engine answer, which Compose.
* :meth:`DockerCli.run` / :meth:`DockerCli.compose` — run to completion (raises
  :class:`DockerError` with the CLI's message on a non-zero exit unless ``check=False``).
* :meth:`DockerCli.config` / :meth:`DockerCli.ps` — parsed compose config / containers.
* :meth:`DockerCli.stream` — a long-running command (``logs -f``, ``events``, ``build``)
  as batches of decoded lines; leaving the ``async for`` (or cancelling) kills the tree.
* :meth:`DockerCli.stream_bytes` — the same for binary output (``cp <ctr>:<path> -`` = a tar
  archive on stdout), raw chunks.

Never starts, stops or changes anything by itself — callers decide.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from dataclasses import dataclass

from untitled3000.core.docker import (
    ComposeProject,
    ContainerState,
    DockerPlace,
    docker_argv,
    docker_place,
    parse_compose_config,
    parse_ps,
)
from untitled3000.services import process
from untitled3000.services.wsl import find_wsl

DEFAULT_TIMEOUT = 30.0
DETECT_TIMEOUT = 15.0


class DockerError(RuntimeError):
    """A docker command failed; ``str(e)`` is a one-line, user-presentable reason."""

    def __init__(self, message: str, *, returncode: int | None = None, stderr: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


@dataclass(frozen=True, slots=True)
class DockerInfo:
    cli: bool  # a docker CLI was found where the project lives
    engine: bool = False  # the engine answered (`docker version` has a Server part)
    client_version: str = ""
    server_version: str = ""
    compose_version: str = ""  # "" = no Compose v2 plugin
    problem: str = ""  # why not usable (for the pane / status), "" when fine

    @property
    def ok(self) -> bool:
        return self.cli and self.engine and bool(self.compose_version)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:300]
    return ""


class DockerCli:
    """docker for the project at ``root`` (``env``: extra environment for every command)."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        docker: Sequence[str] | None = None,
        env: Mapping[str, str] | None = None,
        compose_files: Sequence[str] = (),
        profiles: Sequence[str] = (),
    ) -> None:
        self.root = os.fspath(root)
        self.place: DockerPlace = docker_place(root)
        self.docker: tuple[str, ...] = tuple(docker or ("docker",))
        self.env = dict(env or {})
        self.compose_files = tuple(compose_files)  # extra -f files (settings / overrides)
        self.profiles = tuple(profiles)

    # -- argv ------------------------------------------------------------------------------
    def compose_args(self, *args: str) -> list[str]:
        """``compose [-f …] [--profile …] <args>`` (``-f`` only when files are configured —
        otherwise compose picks ``compose.yaml`` / ``docker-compose.yml`` itself)."""
        head: list[str] = ["compose"]
        for f in self.compose_files:
            head += ["-f", f]
        for p in self.profiles:
            head += ["--profile", p]
        return [*head, *args]

    def argv(self, args: Sequence[str]) -> tuple[list[str], str | None]:
        """``(argv, cwd)`` for ``docker <args>`` at this project's place."""
        wsl_exe = (find_wsl() or "wsl.exe") if self.place.in_wsl else "wsl.exe"
        env = self.env if self.place.in_wsl else None
        return docker_argv(self.place, args, docker=self.docker, wsl_exe=wsl_exe, env=env)

    def _env(self) -> dict[str, str] | None:
        if self.place.in_wsl or not self.env:
            return None
        return {**os.environ, **self.env}

    # -- running ---------------------------------------------------------------------------
    async def run(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = DEFAULT_TIMEOUT,
        input: bytes | None = None,
        check: bool = True,
    ) -> process.CompletedProcess:
        argv, cwd = self.argv(args)
        if not self.place.in_wsl and shutil.which(argv[0]) is None:
            raise DockerError("docker not found — is Docker installed?")
        try:
            out = await process.run(argv, cwd=cwd, env=self._env(), input=input, timeout=timeout)
        except TimeoutError:
            raise DockerError(f"docker {' '.join(args[:2])} timed out") from None
        except OSError as e:
            raise DockerError(f"docker could not start: {e}") from None
        if check and out.returncode != 0:
            err = out.stderr.decode("utf-8", "replace")
            reason = _first_line(err) or _first_line(out.stdout.decode("utf-8", "replace"))
            raise DockerError(
                f"docker {' '.join(args[:2])} failed: {reason or f'exit code {out.returncode}'}",
                returncode=out.returncode,
                stderr=err,
            )
        return out

    async def compose(
        self, *args: str, timeout: float | None = DEFAULT_TIMEOUT, check: bool = True
    ) -> process.CompletedProcess:
        return await self.run(self.compose_args(*args), timeout=timeout, check=check)

    async def stream(self, args: Sequence[str]) -> AsyncIterator[list[str]]:
        """Batches of output lines (stdout and stderr merged in arrival order is not
        guaranteed: stderr goes to the same pipe only for commands that print there)."""
        argv, cwd = self.argv(args)
        async with process.running(argv, cwd=cwd, env=self._env(), stderr=False) as proc:
            assert proc.stdout is not None
            async for batch in process.iter_lines(proc.stdout):
                yield [b.decode("utf-8", "replace") for b in batch]

    async def stream_bytes(
        self, args: Sequence[str], *, chunk_size: int = 1 << 16
    ) -> AsyncGenerator[bytes]:
        """Raw stdout chunks of ``docker <args>`` (binary: ``cp <ctr>:<path> -`` writes a tar
        archive), stderr collected on the side. After the last chunk a non-zero exit raises
        :class:`DockerError` with the CLI's first stderr line. Leaving the ``async for``
        early (or cancelling) kills the process tree."""
        argv, cwd = self.argv(args)
        if not self.place.in_wsl and shutil.which(argv[0]) is None:
            raise DockerError("docker not found — is Docker installed?")
        try:
            async with process.running(argv, cwd=cwd, env=self._env()) as proc:
                assert proc.stdout is not None and proc.stderr is not None
                err_task = asyncio.ensure_future(proc.stderr.read())  # never let it fill up
                try:
                    while True:
                        chunk = await proc.stdout.read(chunk_size)
                        if not chunk:
                            break
                        yield chunk
                    err = (await err_task).decode("utf-8", "replace")
                    rc = await proc.wait()
                finally:
                    err_task.cancel()
        except OSError as e:
            raise DockerError(f"docker could not start: {e}") from None
        if rc != 0:
            reason = _first_line(err) or f"exit code {rc}"
            raise DockerError(
                f"docker {' '.join(args[:2])} failed: {reason}", returncode=rc, stderr=err
            )

    # -- queries ---------------------------------------------------------------------------
    async def detect(self) -> DockerInfo:
        """CLI present? engine running? Compose v2? Never raises."""
        try:
            out = await self.run(
                ["version", "--format", "json"], timeout=DETECT_TIMEOUT, check=False
            )
        except DockerError as e:
            return DockerInfo(cli=False, problem=str(e))
        client = server = ""
        try:
            data = json.loads(out.stdout or b"{}")
            client = str((data.get("Client") or {}).get("Version") or "")
            server = str((data.get("Server") or {}).get("Version") or "")
        except ValueError:
            pass
        if not client and out.returncode == 127:
            where = f" in WSL ({self.place.distro})" if self.place.in_wsl else ""
            return DockerInfo(cli=False, problem=f"docker not found{where}")
        if not server:
            reason = _first_line(out.stderr.decode("utf-8", "replace"))
            return DockerInfo(
                cli=True,
                client_version=client,
                problem=reason or "the Docker engine is not running",
            )
        try:
            comp = await self.run(
                ["compose", "version", "--short"], timeout=DETECT_TIMEOUT, check=False
            )
        except DockerError as e:
            return DockerInfo(True, True, client, server, problem=str(e))
        compose = comp.stdout.decode("utf-8", "replace").strip() if comp.returncode == 0 else ""
        return DockerInfo(
            True, True, client, server, compose, "" if compose else "docker compose (v2) is missing"
        )

    async def config(self) -> ComposeProject:
        out = await self.compose("config", "--format", "json")
        return parse_compose_config(out.stdout)

    async def ps(self) -> list[ContainerState]:
        out = await self.compose("ps", "--all", "--format", "json")
        return parse_ps(out.stdout)
