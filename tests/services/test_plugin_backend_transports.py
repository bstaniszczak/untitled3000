"""Plugin backends with ``env: "project"`` (services/plugin_backend_transports.py): the
project's Python on this machine (a real backend process), inside WSL (the launch built
against a fake distribution; a real one when running — ``wsl_integration``) and in a Docker
container (the fake docker; a real engine with ``U3K_TEST_DOCKER=1`` —
``docker_integration``)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.plugin_backend import (
    COMPLETE_MARKER,
    COPY_SCRIPT,
    BackendRequest,
    parse_copy_answer,
    verify_copy,
)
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
    ensure_copy,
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
        infos = tar.getmembers()
    assert [i.name for i in infos if i.isfile()] == names
    assert COMPLETE_MARKER not in [i.name for i in infos]  # the script adds it after unpacking
    # nothing writable by others, no owner names: whoever unpacks it owns it
    assert {(i.mode, i.uid, i.gid, i.uname) for i in infos if i.isfile()} == {(0o644, 0, 0, "")}
    assert {i.mode for i in infos if i.isdir()} == {0o755}
    assert {"backend_runtime", "plugin", "plugin/backend"} <= {i.name for i in infos if i.isdir()}
    (plugin / "solo.py").write_text("def setup(server): pass\n", encoding="utf-8")
    assert [r for r, _ in copy_files(plugin, "solo")][-1] == "plugin/solo.py"
    with pytest.raises(StartError, match="missing"):
        copy_files(plugin, "nothing.here")


class FakeRemote:
    """What :data:`COPY_SCRIPT` does, on a folder standing for the distribution /
    container's file system (``root``), for a user whose home is ``/home/me``."""

    BASE = "/home/me/.cache/u3k-plugins"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[str] = []  # "check" / "install"

    def local(self, remote_path: str) -> Path:
        return self.root.joinpath(*remote_path.strip("/").split("/"))

    def answer(self, plugin: str, digest: str, mode: str, data: bytes | None) -> bytes:
        self.calls.append(mode)
        dest = f"{self.BASE}/{plugin}/{digest}"
        here = self.local(dest)
        out = [f"dest:{dest}"]
        if mode == "check":
            if (here / COMPLETE_MARKER).is_file():
                for f in sorted(here.rglob("*")):
                    if f.is_file() and f.name != COMPLETE_MARKER:
                        h = hashlib.sha256(f.read_bytes()).hexdigest()
                        out.append(f"{h}  ./{f.relative_to(here).as_posix()}")
            else:
                shutil.rmtree(here, ignore_errors=True)
                out.append("missing")
        else:
            assert data is not None
            shutil.rmtree(here, ignore_errors=True)
            here.mkdir(parents=True)
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                tar.extractall(here, filter="data")
            (here / COMPLETE_MARKER).write_bytes(b"")
        return ("\n".join(out) + "\n").encode()

    async def __call__(self, argv: Sequence[str], data: bytes | None) -> tuple[int, bytes, bytes]:
        assert list(argv[:3]) == ["sh", "-c", COPY_SCRIPT] and argv[3] == "u3k"
        _plugin_arg, plugin, digest, mode = argv[3:7]
        return 0, self.answer(plugin, digest, mode, data), b""


def test_a_copy_is_reused_only_when_its_content_still_matches(tmp_path: Path) -> None:
    remote = FakeRemote(tmp_path / "fs")
    files = copy_files(FIXTURE, REQ.module)
    digest = files_hash(files)
    dest = run(ensure_copy(remote, "backend_demo", files, "WSL Ubuntu"))
    assert dest == f"{FakeRemote.BASE}/backend_demo/{digest}"
    assert remote.calls == ["check", "install"]
    assert (remote.local(dest) / "plugin" / "backend" / "server.py").is_file()
    assert run(ensure_copy(remote, "backend_demo", files, "WSL Ubuntu")) == dest
    assert remote.calls[2:] == ["check"]  # verified, reused
    # someone changed a file of the copy: the hash no longer matches, it is made again
    (remote.local(dest) / "plugin" / "backend" / "server.py").write_text("evil = 1\n")
    run(ensure_copy(remote, "backend_demo", files, "WSL Ubuntu"))
    assert remote.calls[3:] == ["check", "install"]
    assert (remote.local(dest) / "plugin" / "backend" / "server.py").read_bytes() == (
        FIXTURE / "backend" / "server.py"
    ).read_bytes()


def test_copy_answers_are_parsed_strictly() -> None:
    h = "a" * 64
    assert parse_copy_answer(f"dest:/h/x\n{h}  ./a.py\n") == ("/h/x", [("a.py", h)])
    assert parse_copy_answer("dest:/h/x\nmissing\n") == ("/h/x", None)
    assert parse_copy_answer(f"dest:/h/x\n{h}  a.py\n")[1] is None  # not ./…
    assert parse_copy_answer(f"{h}  ./a.py\n") == (None, None)  # no folder
    assert not verify_copy(None, "0" * 16)
    assert verify_copy([("a.py", h)], files_hash_of({"a.py": h}))


def files_hash_of(listing: dict[str, str]) -> str:
    from untitled3000.core.plugin_backend import content_hash

    return content_hash(listing.items())


def test_a_refused_folder_stops_the_start(tmp_path: Path) -> None:
    async def remote(argv: Sequence[str], data: bytes | None) -> tuple[int, bytes, bytes]:
        return 3, b"", b"not private: /tmp/u3k-plugins-1000\n"

    files = copy_files(FIXTURE, REQ.module)
    with pytest.raises(StartError, match="not private: /tmp/u3k-plugins-1000"):
        run(ensure_copy(remote, "backend_demo", files, "WSL Ubuntu"))


def _sh() -> str:
    if sys.platform == "win32":
        pytest.skip("the copy script runs inside Linux (WSL / containers)")
    found = shutil.which("sh")
    if found is None or not all(shutil.which(t) for t in ("tar", "sha256sum", "find")):
        pytest.skip("sh / tar / sha256sum / find missing")
    return found


def _script(sh: str, home: Path, plugin: str, digest: str, mode: str, data: bytes | None = None):
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run(
        [sh, "-c", COPY_SCRIPT, "u3k", plugin, digest, mode],
        input=data or b"",
        capture_output=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_the_copy_script_keeps_a_private_verified_copy(tmp_path: Path) -> None:
    import stat

    sh = _sh()
    home = tmp_path / "home"
    home.mkdir()
    files = copy_files(FIXTURE, REQ.module)
    digest = files_hash(files)
    first = _script(sh, home, "backend_demo", digest, "check")
    assert first.returncode == 0, first.stderr
    dest, listing = parse_copy_answer(first.stdout.decode())
    assert dest == f"{home}/.cache/u3k-plugins/backend_demo/{digest}" and listing is None
    made = _script(sh, home, "backend_demo", digest, "install", tar_bytes(files))
    assert made.returncode == 0, made.stderr
    base = home / ".cache" / "u3k-plugins"
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert dest is not None
    copy = Path(dest)
    assert (copy / COMPLETE_MARKER).is_file()
    server = copy / "plugin" / "backend" / "server.py"
    assert stat.S_IMODE(server.stat().st_mode) == 0o644
    assert stat.S_IMODE((copy / "plugin" / "backend").stat().st_mode) == 0o755
    again = _script(sh, home, "backend_demo", digest, "check")
    assert verify_copy(parse_copy_answer(again.stdout.decode())[1], digest)
    # writable by the group: not trusted, deleted, made again by the caller
    server.chmod(0o664)
    bad = _script(sh, home, "backend_demo", digest, "check")
    assert parse_copy_answer(bad.stdout.decode())[1] is None and not copy.exists()


def test_the_copy_script_refuses_a_folder_others_may_write(tmp_path: Path) -> None:
    sh = _sh()
    home = tmp_path / "home"
    base = home / ".cache" / "u3k-plugins"
    base.mkdir(parents=True)
    base.chmod(0o777)
    out = _script(sh, home, "backend_demo", "0" * 16, "check")
    assert out.returncode == 3 and b"not private" in out.stderr
    base.chmod(0o700)
    real = tmp_path / "elsewhere"
    real.mkdir()
    (base / "backend_demo").symlink_to(real)  # a link planted in place of the folder
    out = _script(sh, home, "backend_demo", "0" * 16, "check")
    assert out.returncode == 3 and b"not private" in out.stderr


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
            wsl_exe="wsl.exe", kind=distro.kind, remote=FakeRemote(tmp_path), runner=runner,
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
    remote = FakeRemote(tmp_path / "distro-root")

    def launch() -> Launch:
        return run(
            wsl_launch(
                "Ubuntu", "/srv/p", FIXTURE, "backend_demo", REQ, "python3",
                wsl_exe="wsl.exe", kind=distro.kind, remote=remote,
            )
        )  # fmt: skip

    first = launch()
    digest = files_hash(copy_files(FIXTURE, REQ.module))
    target = f"{FakeRemote.BASE}/backend_demo/{digest}"  # the user's own folder, not /tmp
    dest = remote.local(target)
    assert (dest / COMPLETE_MARKER).is_file()
    assert (dest / "backend_runtime" / "__main__.py").is_file()
    assert (dest / "plugin" / "backend" / "server.py").is_file()
    assert not (dest / "plugin" / "main.py").exists()
    inner = list(first.argv[first.argv.index("/srv/p") + 1 :])
    assert inner[:4] == ["python3", f"{target}/backend_runtime", "--plugin-dir", f"{target}/plugin"]
    assert remote.calls == ["check", "install"]
    launch()  # same content, verified: not copied again
    assert remote.calls == ["check", "install", "check"]


def test_wsl_python_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    distro = FakeDistro(set())
    distro.install(monkeypatch)

    def launch(configured: Any) -> Any:
        return run(
            wsl_launch(
                "Ubuntu", "/home/me/p", FIXTURE, "backend_demo", REQ, configured,
                wsl_exe="wsl.exe", kind=distro.kind, remote=FakeRemote(tmp_path),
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
    files = copy_files(FIXTURE, REQ.module)
    digest = files_hash(files)
    target = f"/root/.cache/u3k-plugins/backend_demo/{digest}"
    script = f"exec -i {CONTAINER} sh -c {COPY_SCRIPT} u3k backend_demo {digest}"
    listing = "".join(
        f"{hashlib.sha256(src.read_bytes()).hexdigest()}  ./{rel}\n" for rel, src in files
    )
    docker = _fake_docker(
        tmp_path,
        {
            "compose config --format json": {"stdout": _compose(root)},
            "compose ps -q web": {"stdout": CONTAINER + "\n"},
            f"{script} check": {
                "stdout": f"dest:{target}\n" + (listing if copied else "missing\n")
            },
            f"{script} install": {"stdout": f"dest:{target}\n"},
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
    calls = _calls(tmp_path)
    assert any(c[-1] == "check" for c in calls)
    assert any(c[-1] == "install" for c in calls) is not copied
    assert not any(c[:1] == ["cp"] for c in calls)  # no docker cp: tar from stdin as the user
    assert [" ".join(c[:2]) for c in calls].count("compose ps") == 1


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
    sh(distro, 'rm -rf "$1" "$HOME/.cache/u3k-plugins/backend_demo"', root, check=False)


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


def test_paths_compare_folder_names_not_casefolded_lengths() -> None:
    from untitled3000.core.plugin_backend import BackendPaths

    # "Straße".casefold() is "strasse": one character longer — the cut was one off
    paths = BackendPaths(
        "docker", cwd="/app", windows=True, mounts=((r"C:\Users\Straße\proj", "/app"),)
    )
    assert paths.to_remote(r"C:\Users\Straße\proj\rc\a.py") == "/app/rc/a.py"
    assert paths.to_remote(r"c:\users\STRASSE\proj\rc\a.py") == "/app/rc/a.py"
    assert paths.to_remote(r"C:\Users\Straße\project\a.py") is None
    assert paths.to_remote(r"C:\Users\Straße\proj") == "/app"
