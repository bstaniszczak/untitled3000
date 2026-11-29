"""Opt-in tests against the **real** Docker engine (``U3K_TEST_DOCKER=1``, marker
``docker_integration``): a temporary copy of our own sample project
(tests/fixtures/docker_sample) is built and run under a unique compose project name
(``u3k-test-<random>``) and removed afterwards (``compose down --rmi local -v``). Never
touches other containers, images or anyone's project.

The WSL variant copies the sample into ``/tmp/u3k-test-<random>`` inside a running
distribution that has docker (Docker Desktop's WSL integration) and drives it through the
``\\\\wsl.localhost`` path, the way the editor does."""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.docker import ContainerMapper, parse_event
from untitled3000.core.docker_pane import EVENTS_ARGS, operation
from untitled3000.core.terminal_profiles import (
    SHELL_FALLBACK,
    ComposeLaunch,
    Profile,
    compose_command,
    compose_workdir,
    plan_launch,
)
from untitled3000.services.docker import DockerCli

pytestmark = pytest.mark.docker_integration

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "docker_sample"
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
#: empties the bind-mounted copy from inside a container (root-owned files included)
WIPE = "rm -rf /app/* /app/.[!.]* 2>/dev/null; true"


def _opt_in() -> None:
    if os.environ.get("U3K_TEST_DOCKER") != "1":
        pytest.skip("set U3K_TEST_DOCKER=1 to build and run the sample on the real engine")


def run[T](coro: Any) -> Any:
    return asyncio.run(coro)


async def _collect(cli: DockerCli, args: list[str], timeout: float) -> list[str]:
    out: list[str] = []

    async def go() -> None:
        async for batch in cli.stream(args, merge_stderr=True, check=True):
            out.extend(batch)

    await asyncio.wait_for(go(), timeout)
    return out


def _exec_no_tty(args: list[str]) -> list[str]:
    """compose_command's ``exec`` / ``run`` without a TTY (a test has no terminal)."""
    i = args.index("exec") if "exec" in args else args.index("run")
    return [*args[: i + 1], "-T", *args[i + 1 :]]


@pytest.fixture
def project(tmp_path: Path) -> Iterator[DockerCli]:
    _opt_in()
    root = tmp_path / "shop"
    shutil.copytree(SAMPLE, root)
    name = f"u3k-test-{secrets.token_hex(4)}"
    cli = DockerCli(root, env={"COMPOSE_PROJECT_NAME": name})
    info = run(cli.detect())
    if not info.ok:
        pytest.skip(f"Docker is not usable here: {info.problem}")
    try:
        yield cli
    finally:
        # on Linux the containers (root) leave root-owned __pycache__ in the bind mount
        run(
            cli.compose(
                "run", "--rm", "--no-deps", "-T", "web", "sh", "-c", WIPE, timeout=120, check=False
            )
        )
        run(
            cli.compose(
                "down", "--rmi", "local", "-v", "--remove-orphans", timeout=180, check=False
            )
        )


def test_sample_project_on_the_real_engine(project: DockerCli) -> None:
    cli = project
    # rebuild = what the pane's Rebuild All runs, its output streamed (compose: on stderr)
    out = run(_collect(cli, cli.compose_args(*operation("rebuild").args), 600))
    assert any("Started" in line or "Running" in line for line in out), out[-20:]
    cfg = run(cli.config())
    assert cfg.service_names == ["web", "worker"]
    states = {c.service: c for c in run(cli.ps())}
    assert states["web"].running and states["worker"].running
    assert states["web"].ports and states["web"].ports[0].host_ip == "127.0.0.1"

    async def events_after_stop() -> list[str]:
        seen: list[str] = []

        async def watch() -> None:
            async for batch in cli.stream(cli.compose_args(*EVENTS_ARGS)):
                for line in batch:
                    ev = parse_event(line)
                    if ev is not None and ev.changes_state:
                        seen.append(f"{ev.service}:{ev.verb}")
                        if ev.verb in ("die", "stop"):
                            return

        task = asyncio.create_task(watch())
        await asyncio.sleep(1.5)
        await cli.compose("stop", "-t", "1", "worker", timeout=60)
        await asyncio.wait_for(task, 30)
        return seen

    seen = run(events_after_stop())
    assert any(s.startswith("worker:") for s in seen), seen
    worker = next(c for c in run(cli.ps()) if c.service == "worker")
    assert not worker.running

    logs = run(cli.compose("logs", "--tail", "20", "--no-color", "worker")).stdout.decode()
    assert "worker up" in logs

    # the shell / command of the compose terminal: -w from the bind mount, bash available
    web = cfg.service("web")
    assert web is not None
    mapper = ContainerMapper.for_service(web, cli.place)
    workdir = compose_workdir(mapper, Path(cli.root) / "catalog", web.working_dir)
    assert workdir == "/app/catalog"
    pwd = compose_command(cli.compose_args(), "web", ["pwd"], workdir=workdir)
    assert run(cli.run(_exec_no_tty(pwd), timeout=60)).stdout.decode().strip() == "/app/catalog"
    probe = [
        *SHELL_FALLBACK[:2],
        SHELL_FALLBACK[2].replace("exec bash", "exec bash -c 'echo bash'"),
    ]
    shell = compose_command(cli.compose_args(), "web", probe)
    assert run(cli.run(_exec_no_tty(shell), timeout=60)).stdout.decode().strip() == "bash"
    # tests in a new container of a stopped service (compose run --rm)
    tests = compose_command(
        cli.compose_args(), "worker", ["pytest", "-q"], workdir="/app", mode="run"
    )
    out = run(cli.run(_exec_no_tty(tests), timeout=180, check=False))
    assert b"passed" in out.stdout, out.stdout[-500:] + out.stderr[-500:]


# == inside WSL ==============================================================================
def _wsl_distro_with_docker() -> str | None:
    if sys.platform != "win32":
        return None
    from untitled3000.core.wsl import INTERNAL_DISTROS, parse_distro_list
    from untitled3000.services.wsl import find_wsl

    exe = find_wsl()
    if exe is None:
        return None
    try:
        out = subprocess.run(
            [exe, "-l", "--running", "-q"], capture_output=True, timeout=10, creationflags=_FLAGS
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for name in parse_distro_list(out.stdout):
        if name.casefold() in INTERNAL_DISTROS:
            continue
        probe = subprocess.run(
            [exe, "-d", name, "--exec", "docker", "compose", "version", "--short"],
            capture_output=True,
            timeout=30,
            creationflags=_FLAGS,
        )
        if probe.returncode == 0:
            return name
    return None


def test_sample_project_inside_wsl(tmp_path: Path) -> None:
    _opt_in()
    distro = _wsl_distro_with_docker()
    if distro is None:
        pytest.skip("no running WSL distribution with docker compose")
    from untitled3000.core.paths import wsl_path
    from untitled3000.services.wsl import find_wsl

    exe = find_wsl()
    assert exe is not None
    tag = secrets.token_hex(4)
    linux = f"/tmp/u3k-test-{tag}/shop"
    staged = tmp_path / "shop"
    shutil.copytree(SAMPLE, staged)
    src = "/mnt/" + staged.drive[0].lower() + staged.as_posix()[2:]
    subprocess.run(
        [
            exe,
            "-d",
            distro,
            "--exec",
            "sh",
            "-c",
            f'mkdir -p "{linux}" && cp -r "{src}/." "{linux}"',
        ],
        check=True,
        timeout=60,
        creationflags=_FLAGS,
    )
    root = wsl_path(distro, linux)
    name = f"u3k-test-{tag}"
    cli = DockerCli(root, env={"COMPOSE_PROJECT_NAME": name})
    try:
        assert cli.place.in_wsl and cli.place.distro == distro
        info = run(cli.detect())
        assert info.ok, info.problem
        out = run(_collect(cli, cli.compose_args(*operation("start", "web").args), 600))
        assert out, "no output from compose up"
        cfg = run(cli.config())
        web = cfg.service("web")
        assert web is not None and web.binds[0].source == linux  # Linux paths in WSL
        mapper = ContainerMapper.for_service(web, cli.place)
        assert compose_workdir(mapper, Path(root) / "catalog") == "/app/catalog"
        assert any(c.service == "web" and c.running for c in run(cli.ps()))
        # the terminal's launch for a WSL project: the distribution's docker, login shell
        args = compose_command(cli.compose_args(), "web", ["pwd"], workdir="/app/catalog")
        plan = plan_launch(
            Profile("compose", "Compose", "compose"),
            terminal_id="t1",
            project_root=Path(root),
            folder=Path(root) / "catalog",
            base_env=dict(os.environ),
            is_windows=True,
            compose=ComposeLaunch("web", tuple(_exec_no_tty(args))),
        )
        assert plan.target.kind == "wsl"
        env = {**plan.spec.env}
        # COMPOSE_PROJECT_NAME has to reach the distribution: through WSLENV
        env["COMPOSE_PROJECT_NAME"] = name
        env["WSLENV"] = (env.get("WSLENV", "") + ":COMPOSE_PROJECT_NAME/u").strip(":")
        argv = [exe, *plan.spec.argv[1:]]
        got = subprocess.run(argv, env=env, capture_output=True, timeout=120, creationflags=_FLAGS)
        assert got.stdout.decode().strip().endswith("/app/catalog"), got.stderr.decode()[-500:]
    finally:
        # the containers run as root and wrote __pycache__ into the bind mount: remove the
        # copy's content from inside (our own image, before it is removed)
        run(
            cli.compose(
                "run", "--rm", "--no-deps", "-T", "web", "sh", "-c", WIPE, timeout=120, check=False
            )
        )
        run(
            cli.compose(
                "down", "--rmi", "local", "-v", "--remove-orphans", timeout=180, check=False
            )
        )
        subprocess.run(
            [exe, "-d", distro, "--exec", "rm", "-rf", f"/tmp/u3k-test-{tag}"],
            timeout=60,
            creationflags=_FLAGS,
        )


SPLIT = Path(__file__).resolve().parents[2] / "fixtures" / "docker_split"


def _split_cli(root: Path, name: str) -> DockerCli:
    from untitled3000.services.docker import configured_cli

    project = {
        "docker": {
            "compose_files": ["../deploy/docker-compose.yml"],
            "env_files": ["../deploy/web.env"],
            "project_name": name,
        }
    }
    return configured_cli(root, project=project)


def test_compose_file_in_a_sibling_folder_maps_the_project(tmp_path: Path) -> None:
    """Opt-in, read-only for the engine (``compose config``: nothing is built or started):
    the compose file lives next to the code folder (a deployment repository) and mounts it;
    the bind source is the project, so the editor's files map into the container."""
    _opt_in()
    base = tmp_path / "split"
    shutil.copytree(SPLIT / "deploy", base / "deploy")
    shutil.copytree(SAMPLE, base / "shop")
    root = base / "shop"
    cli = _split_cli(root, f"u3k-test-{secrets.token_hex(4)}")
    info = run(cli.detect())
    if not info.ok:
        pytest.skip(f"Docker is not usable here: {info.problem}")
    cfg = run(cli.config())
    web = cfg.service("web")
    assert web is not None and cfg.name == cli.options.project_name
    mapper = ContainerMapper.for_service(web, cli.place)
    assert mapper.to_container(root / "catalog" / "views.py") == "/app/catalog/views.py"


def test_compose_file_in_a_sibling_folder_inside_wsl(tmp_path: Path) -> None:
    _opt_in()
    distro = _wsl_distro_with_docker()
    if distro is None:
        pytest.skip("no running WSL distribution with docker compose")
    from untitled3000.core.paths import wsl_path
    from untitled3000.services.wsl import find_wsl

    exe = find_wsl()
    assert exe is not None
    tag = secrets.token_hex(4)
    linux = f"/tmp/u3k-test-{tag}"
    staged = tmp_path / "split"
    shutil.copytree(SPLIT / "deploy", staged / "deploy")
    shutil.copytree(SAMPLE, staged / "shop")
    src = "/mnt/" + staged.drive[0].lower() + staged.as_posix()[2:]
    copy = f'mkdir -p "{linux}" && cp -r "{src}/." "{linux}"'
    subprocess.run(
        [exe, "-d", distro, "--exec", "sh", "-c", copy],
        check=True,
        timeout=60,
        creationflags=_FLAGS,
    )
    try:
        root = wsl_path(distro, linux + "/shop")
        cli = _split_cli(root, f"u3k-test-{tag}")
        assert cli.compose_files == (f"{linux}/deploy/docker-compose.yml",)
        cfg = run(cli.config())
        web = cfg.service("web")
        assert web is not None and web.binds[0].source == linux + "/shop"
        mapper = ContainerMapper.for_service(web, cli.place)
        assert mapper.to_container(Path(root) / "catalog" / "views.py") == "/app/catalog/views.py"
    finally:
        subprocess.run(
            [exe, "-d", distro, "--exec", "rm", "-rf", linux], timeout=60, creationflags=_FLAGS
        )
