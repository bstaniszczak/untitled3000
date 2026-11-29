"""The Django sample (tests/fixtures/docker_sample) behind the fake docker, for the
container-packages tests: :class:`DockerSampleEnv` copies the sample to a temp dir and
answers what ``services/docker/sitepackages.refresh`` asks (compose config / ps, image
inspect, the discovery script, ``docker create`` / ``cp`` / ``rm``); the archive ``docker
cp`` prints is built with :mod:`tarfile`."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import sys
import tarfile
from pathlib import Path
from typing import Any

from tests.fake_docker import read_lines
from untitled3000.core import docker_packages as dp
from untitled3000.services.docker import DockerCli
from untitled3000.services.docker import sitepackages as sp

FAKE = Path(__file__).resolve().parent / "fake_docker.py"
SAMPLE = Path(__file__).resolve().parent / "fixtures" / "docker_sample"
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


class DockerSampleEnv:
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

    def docker_argv(self) -> list[str]:
        """The fake docker with the current responses (write them first)."""
        self.state.write_text(
            json.dumps({"responses": self.responses, "calls": str(self.calls_file)}),
            encoding="utf-8",
        )
        return [sys.executable, str(FAKE), str(self.state)]

    def cli(self) -> DockerCli:
        return DockerCli(self.root, docker=self.docker_argv())

    def calls(self) -> list[list[str]]:
        # complete lines only: a fake docker may be writing one right now
        return [json.loads(line)["args"] for line in read_lines(self.calls_file)]

    def refresh(self, **kw: Any) -> sp.RefreshResult:
        return asyncio.run(sp.refresh(self.cli(), self.root, self.cache, "web", **kw))
