"""services/docker/sitepackages: copying a service's packages with the fake docker.

The sample project (tests/fixtures/docker_sample: Django, services ``web`` + ``worker``,
code bind-mounted at ``/app``) is copied to a temp dir; docker is ``tests/fake_docker.py``,
the archive ``docker cp`` would print is built here with :mod:`tarfile`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from tests.docker_helpers import (
    DJANGO_RESPONSE,
    IMAGE,
    NEW_IMAGE,
    OLD_IMAGE,
    SITE,
    WEB_ID,
    site_tar,
)
from tests.docker_helpers import DockerSampleEnv as Env

from untitled3000.core import docker_packages as dp
from untitled3000.core.docker_packages import PackagesError, ProjectState
from untitled3000.platform import IS_WINDOWS
from untitled3000.services.docker import DockerCli, DockerError
from untitled3000.services.docker import sitepackages as sp


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_refresh_from_a_new_container(env: Env) -> None:
    progress: list[tuple[int, int, int | None, int | None]] = []
    stages: list[str] = []
    res = env.refresh(progress=lambda *a: progress.append(a), stage=stages.append)
    m = res.manifest
    assert res.copy_dir == env.cache.project_dir(env.root) / "36b42da15077"
    assert m.name == "36b42da15077" and m.image_id == IMAGE and m.image_ref == "shop-web"
    assert m.source == "image" and m.python == "3.12.16" and m.platform == "linux"
    site = res.copy_dir / "0"
    assert (site / "django" / "http" / "response.py").read_bytes() == DJANGO_RESPONSE
    assert (site / "six_copy.py").read_bytes() == b"# six\n"  # the hard link, as a copy
    assert not (site / "django" / "http" / "__pycache__").exists()
    assert not (site / "debugpy" / "x.pyc").exists() and not (site / "link.py").exists()
    assert m.roots == (dp.CopiedRoot(SITE, SITE, "0", m.roots[0].files, m.roots[0].bytes),)
    assert m.files == 5 and m.skipped == 1  # the symlink
    assert progress[-1][:2] == (5, m.bytes) and progress[-1][2:] == (4, 69)  # measured total
    assert stages[0] == "reading the compose file" and any("copying" in s for s in stages)
    calls = [" ".join(c[:3]) for c in env.calls()]
    assert "rm -f tmp123" in calls  # the temporary container is removed
    assert not list(env.cache.project_dir(env.root).glob("*.partial"))
    assert env.cache.active(env.root, IMAGE) == (m, res.copy_dir)


def test_refresh_from_the_running_container(env: Env) -> None:
    env.running(IMAGE)
    res = env.refresh()
    assert res.manifest.source == "container shop-web-1"
    calls = env.calls()
    assert ["cp", f"{WEB_ID}:{SITE}", "-"] in calls
    assert not any(c[0] in ("create", "rm") for c in calls)
    assert not any(c[:2] == ["compose", "run"] for c in calls)


def test_a_container_of_an_older_image_is_not_the_source(env: Env) -> None:
    env.running(OLD_IMAGE)  # rebuilt, but the container was not recreated yet
    res = env.refresh()
    assert res.manifest.source == "image" and res.manifest.image_id == IMAGE
    assert any(c[:2] == ["compose", "run"] for c in env.calls())


def test_falls_back_to_python(env: Env) -> None:
    env.discover_by("run", "python3", stderr='exec: "python3": executable file not found\n', rc=127)
    env.discover_by("run", "python")
    assert env.refresh().manifest.python == "3.12.16"


def test_not_built_yet(env: Env) -> None:
    env.set_image(None)
    with pytest.raises(PackagesError, match="not built yet"):
        env.refresh()
    assert not env.cache.project_dir(env.root).exists()


def test_a_failed_copy_keeps_the_previous_one(env: Env) -> None:
    first = env.refresh()
    env.set_image(NEW_IMAGE)
    env.responses["cp tmp123:" + SITE + " -"] = {
        "stderr": "Error response from daemon: boom\n",
        "rc": 1,
    }
    with pytest.raises(DockerError, match="boom"):
        env.refresh()
    names = sorted(p.name for p in env.cache.project_dir(env.root).iterdir())
    assert names == [first.manifest.name]  # no partial copy left
    assert ["rm", "-f", "tmp123"] in env.calls()[-1:]


def test_refresh_again_and_pruning(env: Env) -> None:
    first = env.refresh()
    second = env.refresh()  # same image (manual refresh after pip install)
    assert second.manifest.name == "36b42da15077-2" and second.pruned == (first.manifest.name,)
    env.set_image(NEW_IMAGE)
    third = env.refresh(keep=2)
    assert third.manifest.name == "9f00ba11aa22" and third.pruned == ()
    env.set_image(OLD_IMAGE)
    fourth = env.refresh(keep=2)
    assert fourth.pruned == ("36b42da15077-2",)  # the oldest image beyond keep=2
    assert {m.name for m in env.cache.manifests(env.root)} == {"9f00ba11aa22", "0123456789ab"}


def test_cancel_removes_the_partial_copy(env: Env) -> None:
    big = {f"pkg/m{i}.py": b"x" * 2000 for i in range(400)}
    site_tar(env.tar, extra=big)
    env.responses[f"cp tmp123:{SITE} -"] = {
        "stdout_file": str(env.tar),
        "chunk": 4096,
        "delay": 0.01,
    }
    cli = env.cli()
    seen = asyncio.Event()

    async def go() -> None:
        def progress(files: int, *_: Any) -> None:
            if files > 5:
                loop.call_soon_threadsafe(seen.set)

        task = asyncio.ensure_future(sp.refresh(cli, env.root, env.cache, "web", progress=progress))
        await asyncio.wait_for(seen.wait(), 20)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(go())
    finally:
        loop.close()
    assert list(env.cache.project_dir(env.root).iterdir()) == []
    assert ["rm", "-f", "tmp123"] in env.calls()


def test_current_image(env: Env) -> None:
    assert asyncio.run(sp.current_image(env.cli(), "shop-web")) == IMAGE
    env.set_image(None)
    assert asyncio.run(sp.current_image(env.cli(), "shop-web")) is None
    env.responses["image inspect --format {{.Id}} shop-web"] = {
        "stderr": "Cannot connect to the Docker daemon\n",
        "rc": 1,
    }
    with pytest.raises(DockerError, match="Cannot connect"):
        asyncio.run(sp.current_image(env.cli(), "shop-web"))


def test_cache_state_size_and_clear(env: Env) -> None:
    cache = env.cache
    assert cache.read_state(env.root) == ProjectState()
    cache.write_state(env.root, ProjectState(enabled=True, service="web"))
    st = cache.read_state(env.root)
    assert st.enabled and st.service == "web" and st.root == str(env.root)
    res = env.refresh()
    assert cache.size(env.root) >= res.manifest.bytes > 0
    cache.clear(env.root)
    assert not cache.project_dir(env.root).exists() and cache.active(env.root) is None


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows path limits")
def test_deep_paths_on_windows(env: Env) -> None:
    deep = "/".join(["very_long_package_folder_name"] * 10) + "/module.py"
    site_tar(env.tar, extra={deep: b"x = 1\n"})
    res = env.refresh()
    target = res.copy_dir / "0" / Path(deep)
    assert len(str(target)) > 260
    assert Path(sp._long(target)).read_bytes() == b"x = 1\n"  # pyright: ignore[reportPrivateUsage]


def test_wsl_projects_run_docker_inside_the_distribution(tmp_path: Path) -> None:
    root = r"\\wsl.localhost\Ubuntu-22.04\home\me\shop"
    cli = DockerCli(root)
    argv, cwd = cli.argv(["cp", f"abc:{SITE}", "-"])
    assert cwd is None and "-d" in argv and argv[argv.index("-d") + 1] == "Ubuntu-22.04"
    assert argv[-4:] == ["docker", "cp", f"abc:{SITE}", "-"] and "/home/me/shop" in argv
    cache = sp.PackagesCache(tmp_path / "c")
    # the cache is on the editor's side (Windows) and the same for every UNC spelling
    if IS_WINDOWS:
        assert cache.project_dir(root) == cache.project_dir(r"\\wsl$\Ubuntu-22.04\home\me\shop")


def test_discover_refuses_an_option_as_service() -> None:
    from untitled3000.services.docker import DockerCli
    from untitled3000.services.docker.sitepackages import discover

    cli = DockerCli(Path("."), docker=["definitely-not-run"])
    with pytest.raises(PackagesError, match="not a compose service name"):
        asyncio.run(discover(cli, "--privileged", [], running=True))
