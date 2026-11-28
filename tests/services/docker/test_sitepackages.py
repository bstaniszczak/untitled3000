"""services/docker/sitepackages: copying a service's packages with the fake docker.

The sample project (tests/fixtures/docker_sample: Django, services ``web`` + ``worker``,
code bind-mounted at ``/app``) is copied to a temp dir; docker is ``tests/fake_docker.py``,
the archive ``docker cp`` would print is built here with :mod:`tarfile`.
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import docker_packages as dp
from untitled3000.core.docker_packages import PackagesError, ProjectState
from untitled3000.platform import IS_WINDOWS
from untitled3000.services.docker import DockerCli, DockerError
from untitled3000.services.docker import sitepackages as sp

FAKE = Path(__file__).resolve().parents[2] / "fake_docker.py"
SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "docker_sample"
SITE = "/usr/local/lib/python3.12/site-packages"
IMAGE = "sha256:36b42da15077b0ec96da6cd59a5ae212355f77d7ffe26a7de5ec1be2120852e9"
NEW_IMAGE = "sha256:9f00ba11aa22b0ec96da6cd59a5ae212355f77d7ffe26a7de5ec1be2120852e9"
OLD_IMAGE = "sha256:0123456789abb0ec96da6cd59a5ae212355f77d7ffe26a7de5ec1be2120852e9"
WEB_ID = "c0ffee000001"


def compose_config(source: str) -> str:
    binds = [{"type": "bind", "source": source, "target": "/app"}]
    svc = {"build": {"context": source}, "working_dir": "/app", "volumes": binds}
    return json.dumps({"name": "shop", "services": {"web": svc, "worker": dict(svc)}})


FACTS = {
    "version": [3, 12, 16],
    "version_text": "3.12.16",
    "platform": "linux",
    "machine": "x86_64",
    "executable": "/usr/local/bin/python3",
    "prefix": "/usr/local",
    "stdlib": ["/usr/local/lib/python3.12"],
    "site": [SITE],
    "entries": [
        {"path": "/app", "real": "/app"},
        {"path": "/usr/local/lib/python3.12", "real": "/usr/local/lib/python3.12"},
        {"path": SITE, "real": SITE, "files": 4, "bytes": 69},
    ],
}

DJANGO_RESPONSE = b"class JsonResponse(HttpResponse):\n    pass\n"


def site_tar(path: Path, *, extra: dict[str, bytes] | None = None) -> Path:
    """What ``docker cp <ctr>:<SITE> -`` prints: everything under ``site-packages/``."""
    files = {
        "django/__init__.py": b"VERSION = (6, 1, 3)\n",
        "django/http/__init__.py": b"from django.http.response import JsonResponse\n",
        "django/http/response.py": DJANGO_RESPONSE,
        "django/http/__pycache__/response.cpython-312.pyc": b"\x00bytecode",
        "debugpy/x.pyc": b"\x00",
        "six.py": b"# six\n",
        **(extra or {}),
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        top = tarfile.TarInfo("site-packages")
        top.type = tarfile.DIRTYPE
        tf.addfile(top)
        for name, data in files.items():
            info = tarfile.TarInfo(f"site-packages/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("site-packages/link.py")
        link.type = tarfile.SYMTYPE
        link.linkname = "six.py"
        tf.addfile(link)
        hard = tarfile.TarInfo("site-packages/six_copy.py")
        hard.type = tarfile.LNKTYPE
        hard.linkname = "site-packages/six.py"
        tf.addfile(hard)
    path.write_bytes(buf.getvalue())
    return path


class Env:
    """A temp copy of the sample, a fake docker state file and a cache folder."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.root = tmp_path / "shop"
        shutil.copytree(SAMPLE, self.root)
        self.cache = sp.PackagesCache(tmp_path / "cache" / dp.CACHE_DIR_NAME)
        self.state = tmp_path / "docker-state.json"
        self.calls_file = tmp_path / "calls.jsonl"
        self.responses: dict[str, Any] = {}
        self.tar = site_tar(tmp_path / "site.tar")
        self.set_image(IMAGE)
        self.responses["compose config --format json"] = {"stdout": compose_config(str(self.root))}
        self.responses["compose ps --all --format json"] = {"stdout": ""}
        self.discover_by("run")
        self.responses[f"create --label {sp.CONTAINER_LABEL} {IMAGE} true"] = {"stdout": "tmp123\n"}
        self.responses["rm -f tmp123"] = {"stdout": "tmp123\n"}
        self.responses[f"cp tmp123:{SITE} -"] = {"stdout_file": str(self.tar)}

    def set_image(self, image: str | None) -> None:
        key = "image inspect --format {{.Id}} shop-web"
        if image is None:
            self.responses[key] = {"stderr": "Error: No such image: shop-web\n", "rc": 1}
        else:
            self.responses[key] = {"stdout": image + "\n"}
            self.responses[f"create --label {sp.CONTAINER_LABEL} {image} true"] = {
                "stdout": "tmp123\n"
            }

    def discover_by(self, how: str, python: str = "python3", **resp: Any) -> None:
        if how == "run":
            run = "compose run --rm --no-deps -T --entrypoint"
            key = f"{run} {python} web -c {dp.DISCOVER_SCRIPT} /app"
        else:
            key = f"compose exec -T web {python} -c {dp.DISCOVER_SCRIPT} /app"
        self.responses[key] = resp or {"stdout": "entrypoint banner\n" + json.dumps(FACTS) + "\n"}

    def running(self, image: str) -> None:
        ps = {"Name": "shop-web-1", "Service": "web", "State": "running", "ID": WEB_ID}
        self.responses["compose ps --all --format json"] = {"stdout": json.dumps(ps) + "\n"}
        self.responses[f"inspect --format {{{{.Image}}}} {WEB_ID}"] = {"stdout": image + "\n"}
        self.responses[f"cp {WEB_ID}:{SITE} -"] = {"stdout_file": str(self.tar)}
        self.discover_by("exec")

    def cli(self) -> DockerCli:
        self.state.write_text(
            json.dumps({"responses": self.responses, "calls": str(self.calls_file)}),
            encoding="utf-8",
        )
        return DockerCli(self.root, docker=[sys.executable, str(FAKE), str(self.state)])

    def calls(self) -> list[list[str]]:
        if not self.calls_file.exists():
            return []
        lines = self.calls_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["args"] for line in lines]

    def refresh(self, **kw: Any) -> sp.RefreshResult:
        return asyncio.run(sp.refresh(self.cli(), self.root, self.cache, "web", **kw))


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
