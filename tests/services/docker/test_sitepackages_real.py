"""Opt-in end to end (``U3K_TEST_DOCKER=1``, marker ``docker_integration``): the Django sample
built on the real Docker engine under a unique compose project name, its ``web`` packages
copied, and the real basedpyright pointed at the copy.

Goal: ``from django.http import JsonResponse`` in ``catalog/views.py`` has no unresolved
import, and go to definition on ``JsonResponse`` opens the copied Django file — with the
overlay sent to a running server (no restart), and with a ``[tool.basedpyright]`` section
in ``pyproject.toml`` (which takes over the settings basedpyright reads from a config file:
``pythonPlatform`` there, our ``extraPaths`` still apply).

Works on a temp copy of tests/fixtures/docker_sample only; ``down --rmi local -v`` at the
end removes the containers, network and the images it built (nothing else is touched).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import docker_packages as dp
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.services.docker import DockerCli
from untitled3000.services.docker import sitepackages as sp
from untitled3000.services.lsp.events import DiagnosticsEvent, LspEvent
from untitled3000.services.lsp.manager import LspManager
from untitled3000.services.lsp.servers import ServerSpec, resolve_command
from untitled3000.services.lsp.uris import path_to_uri, uri_to_path

pytestmark = pytest.mark.docker_integration

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "docker_sample"
TIMEOUT = 60
SPEC = ServerSpec(
    "basedpyright",
    ("basedpyright-langserver", "--stdio"),
    ("python",),
    settings={"basedpyright": {"analysis": {"typeCheckingMode": "standard"}}},
)


class Events:
    def __init__(self) -> None:
        self.items: list[LspEvent] = []
        self.cond = threading.Condition()

    def __call__(self, ev: LspEvent) -> None:
        with self.cond:
            self.items.append(ev)
            self.cond.notify_all()

    def wait(self, pred: Callable[[LspEvent], bool], timeout: float = TIMEOUT) -> LspEvent:
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                hit = next((e for e in reversed(self.items) if pred(e)), None)
                if hit is not None:
                    return hit
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError("timed out waiting for an LSP event")
                self.cond.wait(left)


def _target(locs: list[Any]) -> Path:
    assert locs, "no definition"
    path = uri_to_path(locs[0]["uri"])
    assert path is not None
    return Path(path).resolve()


def _diags(
    events: Events, uri: str, pred: Callable[[DiagnosticsEvent], bool] = lambda e: True
) -> DiagnosticsEvent:
    ev = events.wait(lambda e: isinstance(e, DiagnosticsEvent) and e.uri == uri and pred(e))
    assert isinstance(ev, DiagnosticsEvent)
    return ev


def missing_imports(ev: DiagnosticsEvent) -> list[str]:
    return [d["message"] for d in ev.diagnostics if d.get("code") in dp.MISSING_IMPORT_CODES]


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[DockerCli, Path]]:
    if os.environ.get("U3K_TEST_DOCKER") != "1":
        pytest.skip("set U3K_TEST_DOCKER=1 to build the sample on the real Docker engine")
    root = tmp_path_factory.mktemp("docker") / "shop"
    shutil.copytree(SAMPLE, root)
    name = f"u3ktest{uuid.uuid4().hex[:10]}"
    cli = DockerCli(root, env={"COMPOSE_PROJECT_NAME": name})
    info = asyncio.run(cli.detect())
    if not info.ok:
        pytest.skip(f"Docker is not usable: {info.problem}")
    try:
        asyncio.run(cli.compose("build", "web", timeout=900))
        yield cli, root
    finally:
        asyncio.run(cli.compose("down", "--rmi", "local", "-v", timeout=300, check=False))


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("docker-lsp-test").start()
    yield rt
    rt.shutdown()


def _copy(cli: DockerCli, root: Path, cache: sp.PackagesCache) -> sp.RefreshResult:
    t0 = time.perf_counter()
    res = asyncio.run(sp.refresh(cli, root, cache, "web"))
    m = res.manifest
    print(
        f"\ncopied {m.files} files, {dp.human_size(m.bytes)} in {time.perf_counter() - t0:.1f} s"
        f" from {m.source}; skipped {m.skipped}; python {m.python} on {m.platform}"
    )
    return res


def _definition(m: LspManager, uri: str, text: str) -> list[Any]:
    line = text.splitlines().index("from django.http import JsonResponse")
    col = len("from django.http import J")
    return m.definition(uri, {"line": line, "character": col}).result(TIMEOUT)


def test_container_packages_resolve_django(
    built: tuple[DockerCli, Path], runtime: AsyncRuntime, tmp_path: Path
) -> None:
    cli, root = built
    if resolve_command(SPEC.command, root) is None:
        pytest.skip("basedpyright-langserver not installed")
    cache = sp.PackagesCache(tmp_path / "cache" / dp.CACHE_DIR_NAME)
    res = _copy(cli, root, cache)
    response_py = res.copy_dir / "0" / "django" / "http" / "response.py"
    assert response_py.is_file() and res.manifest.python.startswith("3.12")
    assert not list((res.copy_dir / "0").rglob("*.pyc"))
    overlay = dp.lsp_overlay(res.copy_dir, res.manifest)

    events = Events()
    m = LspManager(runtime, root, [SPEC], events)
    try:
        views = root / "catalog" / "views.py"
        uri, text = path_to_uri(views), views.read_text(encoding="utf-8")
        m.open(uri, "python", text)
        host_has_django = not missing_imports(_diags(events, uri))
        m.set_overlay(dp.OVERLAY_NAME, overlay)  # to the running server: no restart
        if not host_has_django:  # (the usual case: Django only in the image)
            _diags(events, uri, lambda e: not missing_imports(e))
        assert _target(_definition(m, uri, text)) == response_py.resolve()
    finally:
        m.stop().result(TIMEOUT)

    # a project configuration file with pythonPlatform: extraPaths from the editor still apply
    (root / "pyproject.toml").write_text(
        '[tool.basedpyright]\npythonPlatform = "Linux"\npythonVersion = "3.12"\n', "utf-8"
    )
    events = Events()
    m = LspManager(runtime, root, [SPEC], events)
    try:
        m.set_overlay(dp.OVERLAY_NAME, overlay)
        m.open(uri, "python", text)
        ev = _diags(events, uri)
        assert not missing_imports(ev), ev.diagnostics
        assert _target(_definition(m, uri, text)) == response_py.resolve()
    finally:
        m.stop().result(TIMEOUT)
        (root / "pyproject.toml").unlink()


def test_refresh_from_the_running_service_and_pip_install(
    built: tuple[DockerCli, Path], tmp_path: Path
) -> None:
    """A package ``pip install``\\ ed into the running container (no rebuild) arrives with a
    manual refresh, which copies from that container."""
    cli, root = built
    cache = sp.PackagesCache(tmp_path / "cache" / dp.CACHE_DIR_NAME)
    asyncio.run(cli.compose("up", "-d", "--no-deps", "web", timeout=300))
    try:
        stub = "/usr/local/lib/python3.12/site-packages/u3k_marker.py"
        asyncio.run(cli.compose("exec", "-T", "web", "sh", "-c", f"echo 'X = 1' > {stub}"))
        res = _copy(cli, root, cache)
        assert res.manifest.source.startswith("container ")
        assert (res.copy_dir / "0" / "u3k_marker.py").read_text(encoding="utf-8").strip() == "X = 1"
    finally:
        asyncio.run(cli.compose("stop", "web", timeout=120, check=False))


def test_wsl_project(runtime: AsyncRuntime, tmp_path: Path) -> None:
    """A project inside WSL: docker runs in the distribution (its compose sees Linux paths),
    the archive comes through wsl.exe, the cache and basedpyright stay on Windows."""
    if os.environ.get("U3K_TEST_DOCKER") != "1":
        pytest.skip("set U3K_TEST_DOCKER=1 to build the sample on the real Docker engine")
    if os.name != "nt":
        pytest.skip("WSL projects exist on Windows only")
    from tests.wsl_helpers import need_distro, sh, temp_dir

    distro = need_distro()
    if sh(distro, "command -v docker", check=False).returncode != 0:
        pytest.skip(f"no docker inside {distro} (Docker Desktop: Resources → WSL integration)")
    if resolve_command(SPEC.command, tmp_path) is None:
        pytest.skip("basedpyright-langserver not installed")
    with temp_dir(distro) as d:
        shutil.copytree(SAMPLE, d.path("shop"))
        root = d.path("shop")
        name = f"u3ktest{uuid.uuid4().hex[:10]}"
        cli = DockerCli(root, env={"COMPOSE_PROJECT_NAME": name})
        assert cli.place.in_wsl and cli.place.cwd == f"{d.linux}/shop"
        try:
            asyncio.run(cli.compose("build", "web", timeout=900))
            cache = sp.PackagesCache(tmp_path / "cache" / dp.CACHE_DIR_NAME)
            res = _copy(cli, root, cache)
            response_py = res.copy_dir / "0" / "django" / "http" / "response.py"
            assert response_py.is_file() and not str(res.copy_dir).startswith("\\\\")
            events = Events()
            m = LspManager(runtime, root, [SPEC], events)
            try:
                m.set_overlay(dp.OVERLAY_NAME, dp.lsp_overlay(res.copy_dir, res.manifest))
                views = root / "catalog" / "views.py"
                uri, text = path_to_uri(views), views.read_text(encoding="utf-8")
                m.open(uri, "python", text)
                ev = _diags(events, uri)
                assert not missing_imports(ev), ev.diagnostics
                assert _target(_definition(m, uri, text)) == response_py.resolve()
            finally:
                m.stop().result(TIMEOUT)
        finally:
            asyncio.run(cli.compose("down", "--rmi", "local", "-v", timeout=300, check=False))
