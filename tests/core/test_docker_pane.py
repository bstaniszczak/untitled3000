"""core/docker_pane: service rows, operations, explanations, back-off, log text."""

from __future__ import annotations

import pytest

from untitled3000.core.docker import (
    ComposeProject,
    ComposeService,
    ContainerState,
    PortBinding,
    parse_ps,
)
from untitled3000.core.docker_pane import (
    Backoff,
    LogBuffer,
    choose_mode,
    default_service,
    explain,
    logs_args,
    operation,
    parse_command,
    ports_label,
    service_rows,
    strip_ansi,
)

PROJECT = ComposeProject(
    "shop",
    (
        ComposeService("db", image="postgres:16"),
        ComposeService("web", build=True, working_dir="/app"),
        ComposeService("worker", build=True),
    ),
)

# measured: Compose v2.39 `ps --all --format json` (trimmed to the fields we read)
PS = (
    '{"ExitCode":0,"Health":"healthy","ID":"2f7f","Name":"shop-web-1","Service":"web",'
    '"State":"running","Status":"Up 7 seconds (healthy)","Publishers":[{"URL":"127.0.0.1",'
    '"TargetPort":8000,"PublishedPort":8000,"Protocol":"tcp"},{"URL":"","TargetPort":5678,'
    '"PublishedPort":0,"Protocol":"tcp"}]}\n'
    '{"ExitCode":137,"Health":"","ID":"e522","Name":"shop-worker-1","Service":"worker",'
    '"State":"exited","Status":"Exited (137) 3 seconds ago","Publishers":[]}\n'
    '{"ExitCode":0,"Health":"","ID":"aaaa","Name":"shop-old-1","Service":"old",'
    '"State":"exited","Status":"Exited (0)","Publishers":[]}\n'
)


def test_service_rows_from_config_and_ps() -> None:
    rows = service_rows(PROJECT, parse_ps(PS))
    assert [r.name for r in rows] == ["db", "web", "worker", "old"]
    db, web, worker, old = rows
    assert (db.state, db.tone, db.containers) == ("not created", "none", ())
    assert (web.state, web.health, web.tone, web.ports) == (
        "running",
        "healthy",
        "running",
        "127.0.0.1:8000→8000",
    )
    assert web.running and web.buildable and web.containers == ("shop-web-1",)
    assert (worker.state, worker.tone, worker.running) == ("exited (137)", "problem", False)
    assert (old.state, old.tone, old.in_config) == ("exited (0)", "stopped", False)


def test_service_rows_replicas_and_health() -> None:
    cs = [
        ContainerState("web", "w1", "running", health="healthy"),
        ContainerState("web", "w2", "exited", exit_code=0),
    ]
    (row,) = service_rows(ComposeProject("p", (ComposeService("web"),)), cs)
    assert (row.state, row.tone) == ("running 1/2", "problem")
    sick = [ContainerState("web", "w1", "running", health="unhealthy")]
    assert service_rows(None, sick)[0].tone == "problem"
    assert service_rows(None, [ContainerState("web", "w", "restarting")])[0].tone == "problem"
    assert service_rows(None, [ContainerState("web", "w", "created")])[0].tone == "stopped"
    both = [ContainerState("web", "a", "running"), ContainerState("web", "b", "running")]
    assert service_rows(None, both)[0].state == "running 2/2"


def test_ports_label() -> None:
    assert ports_label([]) == ""
    ports = [
        PortBinding(8000, "8000", "tcp", "0.0.0.0"),
        PortBinding(8000, "8000", "tcp", "::"),  # the IPv6 listing of the same port
        PortBinding(5353, "5353", "udp", ""),
        PortBinding(9000, "", "tcp", ""),
    ]
    assert ports_label(ports) == "8000→8000, 5353→5353/udp"


def test_operations() -> None:
    op = operation("rebuild", "web")
    assert op.args == ("--ansi", "never", "up", "-d", "--build", "web")
    assert op.label == "Rebuilding web" and op.target == "web"
    every = operation("pull")
    assert every.args == ("--ansi", "never", "pull", "--ignore-buildable")
    assert every.label == "Pulling all services"
    assert operation("start").args[2:] == ("up", "-d")
    assert operation("stop", "db").args[2:] == ("stop", "db")
    assert operation("restart").args[2:] == ("restart",)
    assert logs_args("web", 500) == ("logs", "-f", "--tail", "500", "--no-color", "web")


@pytest.mark.parametrize(
    ("state", "kw", "needle"),
    [
        ("no_compose", {}, "compose.yaml"),
        ("no_cli", {"platform": "windows"}, "Docker Desktop"),
        ("no_cli", {"platform": "windows"}, "docker.docker_path"),
        ("no_cli", {"distro": "Ubuntu-22.04"}, "WSL integration → turn on Ubuntu-22.04"),
        ("no_cli", {"platform": "macos"}, "Dock"),
        ("no_cli", {"platform": "linux"}, "docs.docker.com/engine/install"),
        ("no_engine", {"platform": "windows"}, "Start Docker Desktop"),
        ("no_engine", {"platform": "linux"}, "systemctl start docker"),
        ("no_engine", {"distro": "Ubuntu-22.04"}, "WSL integration"),
        ("no_engine", {"problem": "dial unix /var/run/docker.sock: permission denied"}, "group"),
        ("no_compose_v2", {}, "docker-compose-plugin"),
        ("error", {"problem": "boom"}, "boom"),
    ],
)
def test_explanations(state: str, kw: dict[str, str], needle: str) -> None:
    e = explain(state, **kw)  # pyright: ignore[reportArgumentType]
    assert needle in e.headline + "\n" + e.details


def test_explanations_name_the_distribution() -> None:
    e = explain("no_engine", distro="Debian", problem="Cannot connect to the Docker daemon")
    assert "inside WSL (Debian)" in e.headline and "Cannot connect" in e.details
    assert explain("ready").headline == ""


def test_backoff() -> None:
    b = Backoff(1, 8, stable=30)
    assert [b.next_delay(0.1) for _ in range(5)] == [1, 2, 4, 8, 8]
    assert b.next_delay(60) == 1  # it ran long enough: start over
    b.reset()
    assert b.next_delay(0) == 1


def test_strip_ansi() -> None:
    assert strip_ansi("\x1b[32mweb-1  |\x1b[0m GET / 200") == "web-1  | GET / 200"
    assert strip_ansi("\x1b]0;title\x07text") == "text"
    assert strip_ansi("10%\r50%\r100% done") == "100% done"
    assert strip_ansi("a\tb\x08c\x00") == "a\tbc"
    assert strip_ansi("\x1b[2K\x1b[1Gline") == "line"
    assert strip_ansi("trailing\r") == "trailing"


def test_log_buffer() -> None:
    buf = LogBuffer(3)
    assert buf.append(["a", "b"]) == 0
    assert buf.append(["c", "d", "e"]) == 2
    assert list(buf.lines) == ["c", "d", "e"] and buf.dropped == 2
    assert buf.text() == "c\nd\ne\n" and len(buf) == 3
    buf.clear()
    assert buf.text() == ""


def test_default_service() -> None:
    cs = parse_ps(PS)
    assert default_service(PROJECT, cs, "worker") == "worker"
    assert default_service(PROJECT, cs, "nope") == "web"  # the first running one
    assert default_service(PROJECT, []) == "db"
    one = ComposeProject("p", (ComposeService("app"),))
    assert default_service(one, []) == "app"
    assert default_service(None, []) is None


def test_choose_mode_and_parse_command() -> None:
    assert choose_mode("auto", True) == "exec" and choose_mode("auto", False) == "run"
    assert choose_mode("exec", False) == "exec" and choose_mode("run", True) == "run"
    assert parse_command("pytest -q 'tests/test a.py'") == ["pytest", "-q", "tests/test a.py"]
    with pytest.raises(ValueError):
        parse_command("echo 'unterminated")
    with pytest.raises(ValueError):
        parse_command("   ")
