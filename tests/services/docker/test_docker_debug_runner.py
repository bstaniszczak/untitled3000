"""services/docker/debug: DockerDebugRunner against the fake docker (tests/fake_docker.py) —
the override and the compose calls, waiting for debugpy, the failures, restart / restore,
one-off runs. An opt-in real-engine end-to-end test is in tests/ui/test_docker_debug_ui.py."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.docker import docker_place
from untitled3000.core.docker_debug import DockerDebugError, DockerDebugSpec, override_path
from untitled3000.services.docker import DockerCli, DockerError
from untitled3000.services.docker.debug import (
    ContainerExited,
    DebugpyMissing,
    DockerDebugRunner,
)

FAKE = Path(__file__).resolve().parents[2] / "fake_docker.py"
LISTEN = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
    "   0: 00000000:162E 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0\n"
)
NOT_YET = "  sl  local_address rem_address   st\n"
PROBE = "cat /proc/net/tcp /proc/net/tcp6"
NAME = "u3k-debug-shop-web-t0k3n"


def _config(root: Path, **web: Any) -> str:
    svc = {
        "image": "shop-web",
        "working_dir": "/app",
        "command": ["python", "manage.py", "runserver", "0.0.0.0:8000"],
        "volumes": [{"type": "bind", "source": str(root), "target": "/app"}],
        "ports": [{"target": 8000, "published": "8000", "host_ip": "127.0.0.1"}],
    }
    svc.update(web)
    return json.dumps({"name": "shop", "services": {"web": svc}})


def _ps(state: str = "running", code: int = 0, ports: list[Any] | None = None) -> str:
    return (
        json.dumps(
            {
                "Name": "shop-web-1",
                "Service": "web",
                "State": state,
                "ExitCode": code,
                "Publishers": ports
                if ports is not None
                else [{"URL": "127.0.0.1", "TargetPort": 5678, "PublishedPort": 5678}],
            }
        )
        + "\n"
    )


def _runner(tmp_path: Path, responses: dict[str, Any]) -> DockerDebugRunner:
    root = tmp_path / "shop"
    root.mkdir(exist_ok=True)
    (root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    state = tmp_path / "docker-state.json"
    responses.setdefault("compose config --format json", {"stdout": _config(root)})
    state.write_text(
        json.dumps({"responses": responses, "calls": str(tmp_path / "calls.jsonl")}),
        encoding="utf-8",
    )
    cli = DockerCli(root, docker=[sys.executable, str(FAKE), str(state)])
    runner = DockerDebugRunner(cli, tmp_path / "cache")
    runner.token = lambda: "t0k3n"
    return runner


def _calls(tmp_path: Path) -> list[list[str]]:
    path = tmp_path / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["args"] for line in path.read_text(encoding="utf-8").splitlines()]


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_service_mode_writes_the_override_and_waits_for_debugpy(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {"stderr": " Container shop-web-1  Started\n"},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    lines: list[str] = []
    ups: list[int] = []
    target = _run(
        runner.start(
            DockerDebugSpec("web"), host_port=5678, emit=lines.append, on_up=lambda: ups.append(1)
        )
    )
    assert ups == [1]
    assert (target.host, target.port, target.mode, target.service) == (
        "127.0.0.1",
        5678,
        "service",
        "web",
    )
    assert target.command[-1] == "--noreload" and target.command[1:3] == ("-m", "debugpy")
    root = tmp_path / "shop"
    path = override_path(tmp_path / "cache", root, "web")
    assert target.override == path
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["services"]["web"]["command"] == list(target.command)
    assert doc["services"]["web"]["ports"][0]["host_ip"] == "127.0.0.1"
    up = next(c for c in _calls(tmp_path) if c[-3:] == ["up", "-d", "web"])
    assert up == ["compose", "-f", "compose.yaml", "-f", str(path), "up", "-d", "web"]
    assert not (root / "compose.override.yaml").exists()  # nothing written into the project
    assert any("Waiting for debugpy" in line for line in lines)
    assert any("--noreload" in note for note in target.notes)


def test_service_mode_keeps_the_users_extra_files(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    (tmp_path / "shop" / "compose.override.yaml").write_text("services: {}\n", encoding="utf-8")
    _run(runner.start(DockerDebugSpec("web"), host_port=5678))
    up = next(c for c in _calls(tmp_path) if c[-1] == "web" and "up" in c)
    assert up[:5] == ["compose", "-f", "compose.yaml", "-f", "compose.override.yaml"]


def test_override_keeps_the_project_json_compose_options(tmp_path: Path) -> None:
    """Compose files in another folder, an env file and a project name (project.json) stay
    on every call when the debug override is added — it joins the same compose project."""
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    root = tmp_path / "shop"
    (root / ".untitled").mkdir()
    (root / ".untitled" / "project.json").write_text(
        json.dumps(
            {
                "docker": {
                    "compose_files": ["../deploy/docker-compose.yml"],
                    "env_files": ["../deploy/web.env"],
                    "project_name": "stack",
                }
            }
        ),
        encoding="utf-8",
    )
    runner.needs_config = True  # made without project.json (the pane had not checked yet)
    _run(runner.configure())
    _run(runner.start(DockerDebugSpec("web"), host_port=5678))
    deploy = tmp_path / "deploy"
    override = override_path(tmp_path / "cache", root, "web")
    up = next(c for c in _calls(tmp_path) if c[-3:] == ["up", "-d", "web"])
    assert up == [
        "compose",
        "-f",
        str(deploy / "docker-compose.yml"),
        "-f",
        str(override),
        "--env-file",
        str(deploy / "web.env"),
        "-p",
        "stack",
        "up",
        "-d",
        "web",
    ]


def test_debugpy_missing_is_recognised(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stderr": 'service "web" is not running\n', "rc": 1},
            "compose ps --all --format json": {"stdout": _ps("exited", 1)},
            "compose logs --no-color --tail 40 web": {
                "stdout": "web-1  | /usr/local/bin/python: No module named debugpy\n"
            },
        },
    )
    with pytest.raises(DebugpyMissing, match='add "debugpy"'):
        _run(runner.start(DockerDebugSpec("web"), host_port=5678))


def test_install_debugpy_wraps_the_command(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    spec = DockerDebugSpec("web", install_debugpy=True)
    target = _run(runner.start(spec, host_port=5678))
    assert target.command[:2] == ("sh", "-c") and "pip install" in target.command[2]
    assert any("pip" in n for n in target.notes)


def test_a_crashing_container_reports_its_last_output(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"rc": 1, "stderr": "not running\n"},
            "compose ps --all --format json": {"stdout": _ps("exited", 2)},
            "compose logs --no-color --tail 40 web": {"stdout": "ImportError: no app\n"},
        },
    )
    with pytest.raises(ContainerExited, match=r"exit code 2\): ImportError: no app") as e:
        _run(runner.start(DockerDebugSpec("web"), host_port=5678))
    assert "ImportError" in e.value.logs


def test_waiting_gives_up_after_the_timeout(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stdout": NOT_YET},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    with pytest.raises(DockerError, match="did not start listening"):
        _run(runner.start(DockerDebugSpec("web"), host_port=5678, timeout=0.5))


def test_missing_cat_falls_back_to_python(tmp_path: Path) -> None:
    py = "python -c import os\nfor p in ('/proc/net/tcp', '/proc/net/tcp6'):\n"
    py += "    if os.path.exists(p): print(open(p).read())"
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {
                "rc": 126,
                "stderr": 'exec: "cat": executable file not found in $PATH\n',
            },
            f"compose exec -T web {py}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    assert _run(runner.start(DockerDebugSpec("web"), host_port=5678)).port == 5678


def test_unknown_service_and_unwrappable_command(tmp_path: Path) -> None:
    ups: list[int] = []
    runner = _runner(tmp_path, {})
    with pytest.raises(DockerError, match=r'no service "api".*web'):
        _run(runner.start(DockerDebugSpec("api"), host_port=5678, on_up=lambda: ups.append(1)))
    root = tmp_path / "shop"
    shell = _config(root, command=["sh", "-c", "python manage.py runserver"])
    runner = _runner(tmp_path, {"compose config --format json": {"stdout": shell}})
    with pytest.raises(DockerDebugError, match="shell"):
        _run(runner.start(DockerDebugSpec("web"), host_port=5678, on_up=lambda: ups.append(1)))
    assert ups == []  # never switched to debug mode: nothing to restore


def test_compose_published_port_wins(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    ports = [{"target": 5678, "published": "15678", "host_ip": "127.0.0.1"}]
    runner = _runner(
        tmp_path,
        {
            "compose config --format json": {"stdout": _config(root, ports=ports)},
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    target = _run(runner.start(DockerDebugSpec("web"), host_port=5678))
    assert target.port == 15678
    doc = json.loads(target.override.read_text(encoding="utf-8"))
    assert "ports" not in doc["services"]["web"]  # published by the compose file already


def test_restart_and_restore(tmp_path: Path) -> None:
    runner = _runner(
        tmp_path,
        {
            "compose up -d web": {},
            "compose restart web": {},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps()},
        },
    )
    _run(runner.start(DockerDebugSpec("web"), host_port=5678))
    _run(runner.restart_service("web"))
    _run(runner.restore("web"))
    calls = _calls(tmp_path)
    override = str(override_path(tmp_path / "cache", tmp_path / "shop", "web"))
    restart = next(c for c in calls if "restart" in c)
    assert restart == ["compose", "-f", "compose.yaml", "-f", override, "restart", "web"]
    assert calls[-1] == ["compose", "-f", "compose.yaml", "up", "-d", "web"]  # no override


def test_one_off_run_and_removal(tmp_path: Path) -> None:
    cmd = ["python", "-m", "debugpy", "--listen", "0.0.0.0:5678", "--wait-for-client", "-m",
           "pytest"]  # fmt: skip
    run = (
        f"compose run -d --name {NAME} --label untitled3000.debug=debugpy "
        f"-p 127.0.0.1:5679:5678 web {' '.join(cmd)}"
    )
    ps = json.dumps({"Name": NAME, "Service": "web", "State": "running"}) + "\n"
    runner = _runner(
        tmp_path,
        {
            run: {"stdout": NAME + "\n"},
            f"exec {NAME} {PROBE}": {"stdout": LISTEN},
            f"ps -a --filter name=^{NAME}$ --format json": {"stdout": ps},
            f"rm -f {NAME}": {"stdout": NAME + "\n"},
        },
    )
    spec = DockerDebugSpec("web", "run", tuple(cmd))
    target = _run(runner.start(spec, host_port=5679))
    assert (target.mode, target.container, target.host, target.port) == (
        "run",
        NAME,
        "127.0.0.1",
        5679,
    )
    _run(runner.remove(target))
    assert _calls(tmp_path)[-1] == ["rm", "-f", NAME]


def test_one_off_that_fails_is_removed(tmp_path: Path) -> None:
    cmd = ["python", "-m", "debugpy", "--listen", "0.0.0.0:5678", "app.py"]
    run = (
        f"compose run -d --name {NAME} --label untitled3000.debug=debugpy "
        f"-p 127.0.0.1:5679:5678 web {' '.join(cmd)}"
    )
    ps = json.dumps({"Name": NAME, "Service": "web", "State": "exited", "ExitCode": 1}) + "\n"
    runner = _runner(
        tmp_path,
        {
            run: {},
            f"exec {NAME} {PROBE}": {"rc": 1, "stderr": "is not running\n"},
            f"ps -a --filter name=^{NAME}$ --format json": {"stdout": ps},
            f"logs --tail 40 {NAME}": {"stderr": "No module named debugpy\n"},
            f"rm -f {NAME}": {},
        },
    )
    with pytest.raises(DebugpyMissing):
        _run(runner.start(DockerDebugSpec("web", "run", tuple(cmd)), host_port=5679))
    assert _calls(tmp_path)[-1] == ["rm", "-f", NAME]


def test_wsl_project_hands_the_override_over_as_a_mnt_path(tmp_path: Path) -> None:
    unc = r"\\wsl.localhost\Ubuntu-22.04\home\me\shop"
    cli = DockerCli(unc)
    assert cli.place == docker_place(unc)
    runner = DockerDebugRunner(cli, Path(r"C:\Users\me\AppData\Local\Untitled3000\Cache"))
    path = override_path(runner.cache, unc, "web")
    assert runner._cli_arg(path).startswith("/mnt/c/Users/me/AppData/Local/Untitled3000/Cache/")
    assert runner._cli_arg(path).endswith("/web.debug.json")
    host = DockerDebugRunner(DockerCli(tmp_path), tmp_path)
    assert host._cli_arg(tmp_path / "x.json") == str(tmp_path / "x.json")


def test_host_network_service_listens_on_loopback(tmp_path: Path) -> None:
    """Review B-8: with network_mode: host, debugpy on 0.0.0.0 would listen on every
    interface of the computer."""
    root = tmp_path / "shop"
    runner = _runner(
        tmp_path,
        {
            "compose config --format json": {
                "stdout": _config(root, network_mode="host", ports=[])
            },
            "compose up -d web": {},
            f"compose exec -T web {PROBE}": {"stdout": LISTEN},
            "compose ps --all --format json": {"stdout": _ps(ports=[])},
        },
    )
    target = _run(runner.start(DockerDebugSpec("web"), host_port=15678))
    assert (target.host, target.port) == ("127.0.0.1", 5678)
    assert "127.0.0.1:5678" in target.command
    assert any("network_mode: host" in n for n in target.notes)
    doc = json.loads(target.override.read_text(encoding="utf-8"))  # type: ignore[union-attr]
    assert "ports" not in doc["services"]["web"]


def test_host_network_refuses_a_command_listening_everywhere(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    runner = _runner(
        tmp_path,
        {"compose config --format json": {"stdout": _config(root, network_mode="host")}},
    )
    spec = DockerDebugSpec(
        "web", command=("python", "-m", "debugpy", "--listen", "0.0.0.0:5678", "app.py")
    )
    with pytest.raises(DockerError, match="network_mode: host"):
        _run(runner.start(spec, host_port=5678))
    assert not any("up" in c for c in _calls(tmp_path))


def test_restart_and_restore_refuse_an_option_as_service(tmp_path: Path) -> None:
    runner = _runner(tmp_path, {})
    with pytest.raises(DockerError, match="not a compose service name"):
        _run(runner.restore("--privileged"))
    with pytest.raises(DockerError, match="not a compose service name"):
        _run(runner.restart_service("-H"))
    assert _calls(tmp_path) == []
