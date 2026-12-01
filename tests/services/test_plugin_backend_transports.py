"""Plugin backends with ``env: "project"`` (services/plugin_backend_transports.py): the
project's Python on this machine (a real backend process), inside WSL (the launch built
against a fake distribution; a real one when running — ``wsl_integration``) and in a Docker
container (the fake docker; a real engine with ``U3K_TEST_DOCKER=1`` —
``docker_integration``)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.plugin_backend import COMPLETE_MARKER, BackendRequest, copy_target
from untitled3000.core.wsl import wsl_command
from untitled3000.services import process
from untitled3000.services.plugin_backend import (
    BackendKey,
    Launch,
    PluginBackend,
    StartError,
    runner_dir,
)
from untitled3000.services.plugin_backend_transports import (
    PYTHON_PROBE,
    REMOTE_ENV,
    copy_files,
    docker_launch,
    files_hash,
    project_launch,
    tar_bytes,
    wsl_launch,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "plugin_fixtures" / "backend_demo"
FAKE_DOCKER = ROOT / "fake_docker.py"
REQ = BackendRequest("main", "backend.server", "project", ("x",), True)
CONTAINER = "c0ffee000001"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# -- the copy ------------------------------------------------------------------------------------
def test_copy_holds_the_runner_and_only_the_backend_package(tmp_path: Path) -> None:
    plugin = tmp_path / "plug"
    shutil.copytree(FIXTURE, plugin)
    (plugin / "backend" / "__pycache__").mkdir(exist_ok=True)
    (plugin / "backend" / "__pycache__" / "server.cpython-315.pyc").write_bytes(b"x")
    files = copy_files(plugin, "backend.server")
    names = [rel for rel, _src in files]
    assert names == [
        "backend_runtime/__init__.py",
        "backend_runtime/__main__.py",
        "plugin/backend/__init__.py",
        "plugin/backend/server.py",
    ]  # not main.py / plugin.json, no caches
    digest = files_hash(files)
    (plugin / "backend" / "server.py").write_text("# changed\n", encoding="utf-8")
    assert files_hash(copy_files(plugin, "backend.server")) != digest
    with tarfile.open(fileobj=io.BytesIO(tar_bytes(files))) as tar:
        members = tar.getnames()
    assert members == [*names, COMPLETE_MARKER]  # the marker last
    (plugin / "solo.py").write_text("def setup(server): pass\n", encoding="utf-8")
    assert [r for r, _ in copy_files(plugin, "solo")][-1] == "plugin/solo.py"
    with pytest.raises(StartError, match="missing"):
        copy_files(plugin, "nothing.here")


# -- this machine --------------------------------------------------------------------------------
def _project(tmp_path: Path, config: dict[str, Any] | None = None) -> Path:
    root = tmp_path / "proj"
    (root / ".untitled").mkdir(parents=True)
    if config is not None:
        (root / ".untitled" / "project.json").write_text(json.dumps(config), encoding="utf-8")
    return root


def test_local_project_python_end_to_end(tmp_path: Path) -> None:
    """project.json "python" → a real backend in that interpreter, in the project folder."""
    root = _project(tmp_path, {"python": sys.executable})
    rt = AsyncRuntime("test-transport").start()
    try:

        async def resolve() -> Launch:
            return await project_launch(root, FIXTURE, "backend_demo", REQ)

        b = PluginBackend(BackendKey("backend_demo", "main", str(root)), REQ, resolve, rt)
        got = rt.submit(b.request("args")).result(30)
        assert got["args"] == ["x"] and Path(got["cwd"]) == root
        assert Path(rt.submit(b.request("python")).result(30)).samefile(sys.executable)
        f = b.close()
        assert f is not None
        f.result(30)
    finally:
        rt.shutdown()


def test_local_venv_and_no_python(tmp_path: Path) -> None:
    root = _project(tmp_path)
    with pytest.raises(StartError, match="no project Python"):
        run(project_launch(root, FIXTURE, "backend_demo", REQ))
    with pytest.raises(StartError, match="no project is open"):
        run(project_launch(None, FIXTURE, "backend_demo", REQ))
    bin_dir = root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    bin_dir.mkdir(parents=True)
    exe = bin_dir / ("python.exe" if os.name == "nt" else "python")
    exe.write_text("", encoding="utf-8")
    launch = run(project_launch(root, FIXTURE, "backend_demo", REQ))
    assert launch.argv[0] == str(exe) and launch.cwd == str(root)
    assert launch.argv[1] == str(runner_dir())
    assert launch.paths is not None and launch.paths.kind == "local"
    assert launch.paths.to_local("app.py") == str(root / "app.py")


# -- WSL (the launch; no distribution needed) ---------------------------------------------------
class FakeDistro:
    """The files of a distribution as ``wsl_launch`` looks at them, and the mount probe."""

    def __init__(self, files: set[str], dirs: set[str] = frozenset(), reachable: bool = True):  # type: ignore[assignment]
        self.files = set(files)
        self.dirs = set(dirs)
        self.reachable = reachable
        self.probes: list[tuple[str, ...]] = []

    def kind(self, path: str) -> str | None:
        return "dir" if path in self.dirs else "file" if path in self.files else None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake_run(argv: Any, **_kw: Any) -> process.CompletedProcess:
            self.probes.append(tuple(argv))
            return process.CompletedProcess(tuple(argv), 0 if self.reachable else 1, b"", b"")

        monkeypatch.setattr(process, "run", fake_run)


def test_wsl_through_mnt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    distro = FakeDistro({"/home/me/p/.venv/bin/python"})
    distro.install(monkeypatch)
    plugin = Path("C:\\Users\\me\\plugins\\backend_demo")
    runner = Path("C:\\u3k\\api\\backend_runtime")
    launch = run(
        wsl_launch(
            "Ubuntu", "/home/me/p", plugin, "backend_demo", REQ, None,
            wsl_exe="wsl.exe", kind=distro.kind, copy_root=tmp_path, runner=runner,
        )
    )  # fmt: skip
    inner = [
        "/home/me/p/.venv/bin/python", "/mnt/c/u3k/api/backend_runtime",
        "--plugin-dir", "/mnt/c/Users/me/plugins/backend_demo",
        "--module", "backend.server", "--name", "main", "--", "x",
    ]  # fmt: skip
    assert list(launch.argv) == wsl_command(
        "wsl.exe", "Ubuntu", "/home/me/p", inner, env=REMOTE_ENV
    )
    assert launch.cwd is None and launch.env is None
    paths = launch.paths
    assert paths is not None and (paths.kind, paths.distro, paths.cwd) == (
        "wsl",
        "Ubuntu",
        "/home/me/p",
    )
    assert distro.probes and distro.probes[0][-2:] == (
        "/mnt/c/u3k/api/backend_runtime",
        "/mnt/c/Users/me/plugins/backend_demo",
    )
    assert not any(tmp_path.iterdir())  # nothing copied


def test_wsl_copies_when_the_drive_is_not_mounted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    distro = FakeDistro(set(), reachable=False)
    distro.install(monkeypatch)
    copy_root = tmp_path / "distro-root"
    copy_root.mkdir()

    def launch() -> Launch:
        return run(
            wsl_launch(
                "Ubuntu", "/srv/p", FIXTURE, "backend_demo", REQ, "python3",
                wsl_exe="wsl.exe", kind=distro.kind, copy_root=copy_root,
            )
        )  # fmt: skip

    first = launch()
    target = copy_target("backend_demo", files_hash(copy_files(FIXTURE, REQ.module)))
    dest = copy_root.joinpath(*target.strip("/").split("/"))
    assert (dest / COMPLETE_MARKER).is_file()
    assert (dest / "backend_runtime" / "__main__.py").is_file()
    assert (dest / "plugin" / "backend" / "server.py").is_file()
    assert not (dest / "plugin" / "main.py").exists()
    inner = list(first.argv[first.argv.index("/srv/p") + 1 :])
    assert inner[:4] == ["python3", f"{target}/backend_runtime", "--plugin-dir", f"{target}/plugin"]
    stamp = (dest / COMPLETE_MARKER).stat().st_mtime_ns
    launch()  # same content: not copied again
    assert (dest / COMPLETE_MARKER).stat().st_mtime_ns == stamp


def test_wsl_python_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    distro = FakeDistro(set())
    distro.install(monkeypatch)

    def launch(configured: Any) -> Any:
        return run(
            wsl_launch(
                "Ubuntu", "/home/me/p", FIXTURE, "backend_demo", REQ, configured,
                wsl_exe="wsl.exe", kind=distro.kind, copy_root=tmp_path,
            )
        )  # fmt: skip

    with pytest.raises(StartError, match="no project Python in Ubuntu"):
        launch(None)
    with pytest.raises(StartError, match="not found in Ubuntu"):
        launch("/opt/missing/python")


# -- Docker (the fake docker) --------------------------------------------------------------------
def _fake_docker(tmp_path: Path, responses: dict[str, Any]) -> list[str]:
    state = tmp_path / "docker-state.json"
    state.write_text(
        json.dumps({"responses": responses, "calls": str(tmp_path / "calls.jsonl")}),
        encoding="utf-8",
    )
    return [sys.executable, str(FAKE_DOCKER), str(state)]


def _calls(tmp_path: Path) -> list[list[str]]:
    path = tmp_path / "calls.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line)["args"] for line in lines]


def _compose(root: Path, services: tuple[str, ...] = ("web",)) -> str:
    binds = [{"type": "bind", "source": str(root), "target": "/app"}]
    return json.dumps({"name": "shop", "services": {s: {"volumes": binds} for s in services}})


@pytest.mark.parametrize("copied", [False, True])
def test_docker_copies_once_and_execs(tmp_path: Path, copied: bool) -> None:
    root = _project(tmp_path, {"docker": {"service": "web"}})
    (root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    target = copy_target("backend_demo", files_hash(copy_files(FIXTURE, REQ.module)))
    docker = _fake_docker(
        tmp_path,
        {
            "compose config --format json": {"stdout": _compose(root)},
            "compose ps -q web": {"stdout": CONTAINER + "\n"},
            f"exec {CONTAINER} test -f {target}/{COMPLETE_MARKER}": {"rc": 0 if copied else 1},
            f"exec {CONTAINER} mkdir -p {target}": {},
            f"cp - {CONTAINER}:{target}": {},
            f"exec {CONTAINER} sh -c {PYTHON_PROBE}": {"stdout": "/usr/local/bin/python3\n"},
        },
    )
    launch = run(project_launch(root, FIXTURE, "backend_demo", REQ, docker=docker))
    tail = [
        "exec", "-i", "-w", "/app",
        "-e", "PYTHONIOENCODING=utf-8", "-e", "PYTHONUNBUFFERED=1", CONTAINER,
        "/usr/local/bin/python3", f"{target}/backend_runtime",
        "--plugin-dir", f"{target}/plugin", "--module", "backend.server", "--name", "main",
        "--", "x",
    ]  # fmt: skip
    assert list(launch.argv) == [*docker, *tail]
    assert "Docker web" in launch.where
    paths = launch.paths
    assert paths is not None and paths.kind == "docker" and paths.cwd == "/app"
    assert paths.to_local("/app/pkg/x.py") == str(root / "pkg" / "x.py")
    assert paths.to_local("pkg/x.py") == str(root / "pkg" / "x.py")
    assert paths.to_remote(str(root / "pkg" / "x.py")) == "/app/pkg/x.py"
    assert paths.to_local("/usr/lib/python3/os.py") is None
    made = [" ".join(c[:2]) for c in _calls(tmp_path)]
    assert ("cp -" in made) is not copied
    assert ("exec " + CONTAINER in made) and made.count("compose ps") == 1


def test_docker_errors(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    docker = _fake_docker(
        tmp_path, {"compose config --format json": {"stdout": _compose(root, ("web", "db"))}}
    )
    with pytest.raises(StartError, match=r'"docker": {"service"'):
        run(project_launch(root, FIXTURE, "backend_demo", REQ, docker=docker))
    docker = _fake_docker(
        tmp_path,
        {
            "compose config --format json": {"stdout": _compose(root)},
            "compose ps -q web": {"stdout": ""},
        },
    )
    with pytest.raises(StartError, match="not running"):
        run(docker_launch(root, FIXTURE, "backend_demo", REQ, docker=docker))


def test_a_venv_beats_a_compose_file(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    bin_dir = root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    bin_dir.mkdir(parents=True)
    exe = bin_dir / ("python.exe" if os.name == "nt" else "python")
    exe.write_text("", encoding="utf-8")
    docker = _fake_docker(tmp_path, {})
    launch = run(project_launch(root, FIXTURE, "backend_demo", REQ, docker=docker))
    assert launch.argv[0] == str(exe)
    assert _calls(tmp_path) == []


# -- real WSL / Docker (opt-in) -------------------------------------------------------------------
def _echo_through(resolve: Any) -> Any:
    rt = AsyncRuntime("test-transport-real").start()
    try:
        b = PluginBackend(BackendKey("backend_demo", "main"), REQ, resolve, rt)
        try:
            return rt.submit(b.request("echo", {"t": "zażółć"})).result(120)
        finally:
            f = b.close()
            if f is not None:
                f.result(30)
    finally:
        rt.shutdown()


@pytest.fixture
def wsl_project() -> Iterator[tuple[str, str]]:
    from tests.wsl_helpers import need_distro, sh

    distro = need_distro()
    if sh(
        distro, 'python3 -c "import sys; assert sys.version_info >= (3, 10)"', check=False
    ).returncode:
        pytest.skip(f"no python3 >= 3.10 in {distro}")
    root = f"/tmp/u3k-test-{secrets.token_hex(4)}"
    sh(
        distro,
        'mkdir -p "$1/.untitled" && printf \'{"python": "python3"}\' > "$1/.untitled/project.json"',
        root,
    )
    yield distro, root
    sh(distro, 'rm -rf "$1" /tmp/u3k-plugins/backend_demo', root, check=False)


@pytest.mark.wsl_integration
def test_real_wsl_backend(wsl_project: tuple[str, str]) -> None:
    from untitled3000.core.paths import wsl_path

    distro, root = wsl_project

    async def resolve() -> Launch:
        return await project_launch(wsl_path(distro, root), FIXTURE, "backend_demo", REQ)

    assert _echo_through(resolve) == {"t": "zażółć"}


@pytest.mark.docker_integration
def test_real_docker_backend(tmp_path: Path) -> None:
    if os.environ.get("U3K_TEST_DOCKER") != "1" or shutil.which("docker") is None:
        pytest.skip("set U3K_TEST_DOCKER=1 (and have docker) to run against the real engine")
    root = _project(tmp_path, {"docker": {"service": "py"}})
    name = f"u3k-backend-{secrets.token_hex(4)}"
    (root / "compose.yaml").write_text(
        "services:\n  py:\n    image: python:3.12-alpine\n    command: sleep 600\n"
        "    volumes: ['.:/work']\n    working_dir: /work\n",
        encoding="utf-8",
    )
    up = ["docker", "compose", "-p", name, "up", "-d"]
    subprocess.run(up, cwd=root, check=True, timeout=600)
    try:
        (root / ".untitled" / "project.json").write_text(
            json.dumps({"docker": {"service": "py", "project_name": name}}), encoding="utf-8"
        )

        async def resolve() -> Launch:
            return await project_launch(root, FIXTURE, "backend_demo", REQ)

        assert _echo_through(resolve) == {"t": "zażółć"}
        assert _echo_through(resolve) == {"t": "zażółć"}  # the copy is reused
    finally:
        down = ["docker", "compose", "-p", name, "down", "-v", "--timeout", "1"]
        subprocess.run(down, cwd=root, check=False, timeout=300)
