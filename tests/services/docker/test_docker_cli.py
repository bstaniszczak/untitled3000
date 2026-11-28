"""services/docker: DockerCli against the fake docker (tests/fake_docker.py)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from untitled3000.services.docker import DockerCli, DockerError

FAKE = Path(__file__).resolve().parents[2] / "fake_docker.py"

VERSION = json.dumps({"Client": {"Version": "28.4.0"}, "Server": {"Version": "28.4.0"}})
CONFIG = json.dumps(
    {
        "name": "shop",
        "services": {
            "web": {
                "image": "shop-web",
                "volumes": [{"type": "bind", "source": "/src", "target": "/app"}],
            }
        },
    }
)
PS = json.dumps({"Name": "shop-web-1", "Service": "web", "State": "running"}) + "\n"


def fake(
    tmp_path: Path, responses: dict[str, Any], *, extra: dict[str, Any] | None = None
) -> DockerCli:
    state = tmp_path / "docker-state.json"
    state.write_text(
        json.dumps({"responses": responses, "calls": str(tmp_path / "calls.jsonl")}),
        encoding="utf-8",
    )
    return DockerCli(tmp_path, docker=[sys.executable, str(FAKE), str(state)], **(extra or {}))


def calls(tmp_path: Path) -> list[list[str]]:
    path = tmp_path / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["args"] for line in path.read_text(encoding="utf-8").splitlines()]


def run[T](coro: Any) -> Any:
    return asyncio.run(coro)


def test_detect_ok(tmp_path: Path) -> None:
    cli = fake(
        tmp_path,
        {
            "version --format json": {"stdout": VERSION},
            "compose version --short": {"stdout": "2.39.4-desktop.1\n"},
        },
    )
    info = run(cli.detect())
    assert (
        info.ok and info.server_version == "28.4.0" and info.compose_version == "2.39.4-desktop.1"
    )


def test_detect_engine_down(tmp_path: Path) -> None:
    down = json.dumps({"Client": {"Version": "28.4.0"}, "Server": None})
    msg = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.\n"
    cli = fake(tmp_path, {"version --format json": {"stdout": down, "stderr": msg, "rc": 1}})
    info = run(cli.detect())
    assert info.cli and not info.engine and not info.ok
    assert info.problem.startswith("Cannot connect to the Docker daemon")


def test_detect_without_compose(tmp_path: Path) -> None:
    cli = fake(tmp_path, {"version --format json": {"stdout": VERSION}})
    info = run(cli.detect())
    assert info.engine and not info.ok and "compose" in info.problem


def test_detect_without_docker(tmp_path: Path) -> None:
    cli = DockerCli(tmp_path, docker=["definitely-not-a-docker-cli-u3k"])
    info = run(cli.detect())
    assert not info.cli and "not found" in info.problem


def test_config_ps_and_compose_files(tmp_path: Path) -> None:
    cli = fake(
        tmp_path,
        {
            "compose config --format json": {"stdout": CONFIG},
            "compose ps --all --format json": {"stdout": PS},
        },
        extra={"compose_files": ["compose.yaml", "debug.override.yaml"], "profiles": ["dev"]},
    )
    project = run(cli.config())
    assert project.name == "shop" and project.service_names == ["web"]
    assert [c.name for c in run(cli.ps())] == ["shop-web-1"]
    assert calls(tmp_path)[0] == [
        "compose",
        "-f",
        "compose.yaml",
        "-f",
        "debug.override.yaml",
        "--profile",
        "dev",
        "config",
        "--format",
        "json",
    ]


def test_failure_carries_the_first_line(tmp_path: Path) -> None:
    cli = fake(tmp_path, {"compose up -d web": {"stderr": "no such service: web\nmore\n", "rc": 1}})
    with pytest.raises(DockerError) as e:
        run(cli.compose("up", "-d", "web"))
    assert str(e.value) == "docker compose up failed: no such service: web"
    assert e.value.returncode == 1
    out = run(cli.compose("up", "-d", "web", check=False))
    assert out.returncode == 1


def test_stream_and_kill_on_leave(tmp_path: Path) -> None:
    cli = fake(
        tmp_path,
        {"compose logs -f web": {"lines": ["one", "two", "three"], "delay": 0.01, "forever": True}},
    )

    async def take(n: int) -> list[str]:
        got: list[str] = []
        async for batch in cli.stream(cli.compose_args("logs", "-f", "web")):
            got += batch
            if len(got) >= n:
                break  # leaving the loop kills the (endless) process
        return got

    got = run(asyncio.wait_for(take(5), 20))
    assert got[:3] == ["one", "two", "three"] and all(x == "three" for x in got[3:])


def test_stream_bytes_is_binary_safe(tmp_path: Path) -> None:
    blob = bytes(range(256)) * 1000 + b"\r\n\x00\x1a end"  # CR LF, NUL, ^Z survive unchanged
    (tmp_path / "blob.bin").write_bytes(blob)
    cli = fake(tmp_path, {"cp c1:/x -": {"stdout_file": str(tmp_path / "blob.bin")}})

    async def read() -> bytes:
        return b"".join([c async for c in cli.stream_bytes(["cp", "c1:/x", "-"], chunk_size=4096)])

    assert run(read()) == blob


def test_stream_bytes_failure_carries_stderr(tmp_path: Path) -> None:
    msg = "Error response from daemon: Could not find the file /nope in container c1\n"
    cli = fake(tmp_path, {"cp c1:/nope -": {"stderr": msg, "rc": 1}})

    async def read() -> list[bytes]:
        return [c async for c in cli.stream_bytes(["cp", "c1:/nope", "-"])]

    with pytest.raises(DockerError) as e:
        run(read())
    assert str(e.value) == f"docker cp c1:/nope failed: {msg.strip()}" and e.value.returncode == 1


def test_stream_bytes_kills_on_leave(tmp_path: Path) -> None:
    cli = fake(tmp_path, {"logs -f c1": {"lines": ["x" * 100], "delay": 0.01, "forever": True}})

    async def take() -> int:
        n = 0
        async for chunk in cli.stream_bytes(["logs", "-f", "c1"]):
            n += len(chunk)
            if n > 1000:
                break  # the endless process is killed
        return n

    assert run(asyncio.wait_for(take(), 20)) > 1000


REAL_COMPOSE = """services:
  web:
    image: python:3.12-slim
    working_dir: /app
    volumes:
      - ./app:/app
    ports:
      - "127.0.0.1:5678:5678"
"""


@pytest.mark.docker_integration
def test_real_docker_detect_and_config(tmp_path: Path) -> None:
    """Opt-in (U3K_TEST_DOCKER=1): detect + compose config against the real engine — reads
    only, nothing is started or pulled."""
    import os

    if os.environ.get("U3K_TEST_DOCKER") != "1":
        pytest.skip("set U3K_TEST_DOCKER=1 to talk to the real Docker engine")
    (tmp_path / "app").mkdir()
    (tmp_path / "compose.yaml").write_text(REAL_COMPOSE, encoding="utf-8")
    cli = DockerCli(tmp_path)
    info = run(cli.detect())
    assert info.ok, info.problem
    web = run(cli.config()).service("web")
    assert web is not None and web.binds[0].target == "/app"
    assert web.ports[0].host_ip == "127.0.0.1"
