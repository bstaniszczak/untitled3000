"""core/docker: compose config / ps parsing, where the CLI runs, editor ↔ container paths."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from untitled3000.core.docker import (
    PROJECT_DOCKER_KEYS,
    BindMount,
    ComposeError,
    ComposeOptions,
    ComposeService,
    ContainerMapper,
    DockerPlace,
    ProjectDocker,
    cli_path,
    compose_file_present,
    compose_options,
    default_compose_files,
    docker_argv,
    docker_place,
    editor_path,
    find_compose_file,
    missing_compose_files,
    parse_compose_config,
    parse_event,
    parse_ps,
    project_docker,
    wsl_home,
)

IS_WINDOWS = sys.platform == "win32"
SPLIT = Path(__file__).resolve().parents[1] / "fixtures" / "docker_split"


def _config(source: str, *, extra_binds: list[dict[str, object]] | None = None) -> str:
    """The shape Docker Desktop 28.4 / Compose v2.39 prints (measured)."""
    return json.dumps(
        {
            "name": "shop",
            "services": {
                "web": {
                    "build": {"context": "."},
                    "image": "shop-web",
                    "working_dir": "/app",
                    "command": ["python", "manage.py", "runserver", "0.0.0.0:8000"],
                    "volumes": [
                        {"type": "bind", "source": source, "target": "/app", "bind": {}},
                        {"type": "volume", "source": "data", "target": "/data", "volume": {}},
                        *(extra_binds or []),
                    ],
                    "ports": [
                        {"mode": "ingress", "target": 8000, "published": "8000", "protocol": "tcp"},
                        {
                            "mode": "ingress",
                            "host_ip": "127.0.0.1",
                            "target": 5678,
                            "published": "5678",
                            "protocol": "tcp",
                        },
                    ],
                },
                "db": {"image": "postgres:16", "command": None},
            },
        }
    )


def test_parse_compose_config() -> None:
    project = parse_compose_config(_config("/home/me/shop"))
    assert project.name == "shop" and project.service_names == ["db", "web"]
    web = project.service("web")
    assert web is not None and web.build and web.working_dir == "/app"
    assert web.command == ("python", "manage.py", "runserver", "0.0.0.0:8000")
    assert web.binds == (BindMount("/home/me/shop", "/app"),)  # the named volume has no host side
    assert [(p.target, p.published, p.host_ip) for p in web.ports] == [
        (8000, "8000", ""),
        (5678, "5678", "127.0.0.1"),
    ]
    db = project.service("db")
    assert db is not None and not db.build and db.command == () and db.binds == ()


def test_parse_compose_config_rejects_garbage() -> None:
    with pytest.raises(ComposeError):
        parse_compose_config("no json")
    with pytest.raises(ComposeError):
        parse_compose_config("[1]")


def test_parse_ps_lines_and_array() -> None:
    a = {
        "ID": "abc",
        "Name": "shop-web-1",
        "Service": "web",
        "State": "running",
        "Status": "Up 3 minutes (healthy)",
        "Health": "healthy",
        "ExitCode": 0,
        "Image": "shop-web",
        "Publishers": [
            {"URL": "127.0.0.1", "TargetPort": 5678, "PublishedPort": 5678, "Protocol": "tcp"}
        ],
    }
    b = {"ID": "def", "Name": "shop-db-1", "Service": "db", "State": "exited", "ExitCode": 1}
    lines = json.dumps(a) + "\n" + json.dumps(b) + "\n"
    for text in (lines, json.dumps([a, b]), lines.encode()):
        states = parse_ps(text)
        assert [s.service for s in states] == ["db", "web"]
        web = states[1]
        assert web.running and web.health == "healthy" and web.ports[0].published == "5678"
        assert not states[0].running and states[0].exit_code == 1
    assert parse_ps("") == [] and parse_ps("\n") == []
    with pytest.raises(ComposeError):
        parse_ps("{oops")


def test_find_compose_file(tmp_path: Path) -> None:
    assert find_compose_file(tmp_path) is None
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    assert find_compose_file(tmp_path) == tmp_path / "docker-compose.yml"
    (tmp_path / "compose.yaml").write_text("services: {}\n")
    assert find_compose_file(tmp_path) == tmp_path / "compose.yaml"


def test_place_and_argv_on_the_host(tmp_path: Path) -> None:
    place = docker_place(tmp_path)
    assert not place.in_wsl
    argv, cwd = docker_argv(place, ["compose", "ps"])
    assert argv == ["docker", "compose", "ps"] and cwd == str(tmp_path)


def test_place_and_argv_inside_wsl() -> None:
    place = docker_place(r"\\wsl.localhost\Ubuntu-22.04\home\me\shop")
    assert place == DockerPlace("Ubuntu-22.04", "/home/me/shop")
    argv, cwd = docker_argv(place, ["compose", "ps"], wsl_exe="wsl.exe")
    assert cwd is None
    assert argv[:4] == ["wsl.exe", "-d", "Ubuntu-22.04", "--cd"]
    assert argv[-4:] == ["/home/me/shop", "docker", "compose", "ps"]


def _web(source: str, *more: BindMount) -> ComposeService:
    return ComposeService("web", binds=(BindMount(source, "/app"), *more))


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows paths")
def test_mapper_windows_project() -> None:
    m = ContainerMapper.for_service(
        _web(r"D:\Work\Shop", BindMount(r"D:\Work\Shop\conf", "/etc/conf", True)),
        docker_place(r"D:\Work\Shop"),
    )
    # the most specific mount first
    assert m.path_mappings() == [
        {"localRoot": r"D:\Work\Shop\conf", "remoteRoot": "/etc/conf"},
        {"localRoot": r"D:\Work\Shop", "remoteRoot": "/app"},
    ]
    assert m.to_container(r"d:\work\shop\shop\Views.py") == "/app/shop/Views.py"
    assert m.to_container(r"D:\Work\Shop\conf\a.ini") == "/etc/conf/a.ini"
    assert m.to_container(r"D:\Work\Shop") == "/app"
    assert m.to_container(r"D:\Work\Shopping\x.py") is None  # a prefix, not a parent
    assert m.to_container(r"C:\elsewhere\x.py") is None
    assert m.to_editor("/app/shop/views.py") == Path(r"D:\Work\Shop\shop\views.py")
    assert m.to_editor("/usr/lib/python3.12/os.py") is None


@pytest.mark.skipif(not IS_WINDOWS, reason="UNC paths")
def test_mapper_wsl_project() -> None:
    """Inside WSL compose reports Linux sources; the editor works with UNC paths."""
    place = docker_place(r"\\wsl.localhost\Ubuntu-22.04\home\me\shop")
    m = ContainerMapper.for_service(_web("/home/me/shop"), place)
    unc = r"\\wsl.localhost\Ubuntu-22.04\home\me\shop"
    assert m.path_mappings() == [{"localRoot": unc, "remoteRoot": "/app"}]
    assert m.to_container(unc + r"\shop\views.py") == "/app/shop/views.py"
    assert m.to_container(r"\\wsl$\Ubuntu-22.04\home\me\shop\a.py") == "/app/a.py"
    assert m.to_editor("/app/shop/views.py") == Path(unc + r"\shop\views.py")


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX paths")
def test_mapper_posix_project() -> None:
    m = ContainerMapper.for_service(_web("/home/me/shop"), docker_place("/home/me/shop"))
    assert m.path_mappings() == [{"localRoot": "/home/me/shop", "remoteRoot": "/app"}]
    assert m.to_container("/home/me/shop/shop/views.py") == "/app/shop/views.py"
    assert m.to_container("/home/me/Shop/x.py") is None  # case-sensitive here
    assert m.to_editor("/app/x.py") == Path("/home/me/shop/x.py")


def test_mapper_without_binds() -> None:
    m = ContainerMapper.for_service(ComposeService("db"), DockerPlace(None, "/x"))
    assert m.empty and m.path_mappings() == [] and m.to_container("/x/a.py") is None


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX paths")
def test_mapper_macos_project() -> None:
    """Docker Desktop for Mac reports the bind source as the /Users/… host path."""
    m = ContainerMapper.for_service(_web("/Users/me/shop"), docker_place("/Users/me/shop"))
    assert m.to_container("/Users/me/shop/catalog") == "/app/catalog"
    assert m.to_editor("/app/catalog/views.py") == Path("/Users/me/shop/catalog/views.py")


# ------------------------------------------------------------------- events / project.json
def test_parse_event_measured_shape() -> None:
    line = json.dumps(
        {
            "action": "kill",
            "attributes": {"image": "shop-worker", "name": "shop-worker-1", "signal": "15"},
            "id": "e5224ae83ef5",
            "service": "worker",
            "time": "2026-11-28T22:39:06.833522399+01:00",
            "type": "container",
        }
    )
    ev = parse_event(line)
    assert ev is not None
    assert (ev.type, ev.verb, ev.service, ev.container) == (
        "container",
        "kill",
        "worker",
        "shop-worker-1",
    )
    assert ev.changes_state
    health = parse_event(
        json.dumps({"action": "health_status: healthy", "service": "web", "type": "container"})
    )
    assert health is not None and health.verb == "health_status" and health.detail == "healthy"
    assert health.changes_state
    exec_ = parse_event(json.dumps({"action": "exec_create: sh", "type": "container"}))
    assert exec_ is not None and not exec_.changes_state
    image = parse_event(json.dumps({"action": "pull", "type": "image"}))
    assert image is not None and not image.changes_state


def test_parse_event_ignores_noise() -> None:
    assert parse_event("") is None
    assert parse_event("WARN[0000] something") is None
    assert parse_event("{not json") is None
    assert parse_event("[1, 2]") is None
    assert parse_event(b'{"type": "container"}') is None  # no action


def test_project_docker() -> None:
    assert project_docker(None) == ProjectDocker()
    assert project_docker({"docker": "web"}) == ProjectDocker()
    cfg = project_docker(
        {
            "docker": {
                "service": " web ",
                "compose_files": ["compose.yaml", 3, "", "dev.yaml"],
                "profiles": "dev",
                "test_command": "pytest -q",
            }
        }
    )
    assert cfg == ProjectDocker("web", ("compose.yaml", "dev.yaml"), ("dev",), "pytest -q")


def test_compose_file_present(tmp_path: Path) -> None:
    assert not compose_file_present(tmp_path)
    assert compose_file_present(tmp_path, environ={"COMPOSE_FILE": "x.yaml"})
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    assert compose_file_present(tmp_path)
    # configured files replace compose's own choice
    cfg = ProjectDocker(compose_files=("deploy/compose.dev.yaml",))
    assert not compose_file_present(tmp_path, cfg)
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "compose.dev.yaml").write_text("services: {}\n", encoding="utf-8")
    assert compose_file_present(tmp_path, cfg)


@pytest.mark.skipif(not IS_WINDOWS, reason="UNC paths are Windows paths")
def test_compose_file_env_does_not_reach_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    import untitled3000.core.docker as docker_mod

    monkeypatch.setattr(docker_mod, "find_compose_file", lambda root: None)
    root = r"\\wsl.localhost\Ubuntu-22.04\home\me\proj"
    assert not compose_file_present(root, environ={"COMPOSE_FILE": "x.yaml"})


def test_named_volume_targets_are_kept() -> None:
    web = parse_compose_config(_config("/home/me/shop")).service("web")
    assert web is not None and web.volume_targets == ("/data",)


def test_default_compose_files(tmp_path: Path) -> None:
    assert default_compose_files(tmp_path, env={}) == []
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    assert default_compose_files(tmp_path, env={}) == ["docker-compose.yml"]
    (tmp_path / "docker-compose.override.yml").write_text("services: {}\n", encoding="utf-8")
    assert default_compose_files(tmp_path, env={}) == [
        "docker-compose.yml",
        "docker-compose.override.yml",
    ]
    (tmp_path / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    assert default_compose_files(tmp_path, env={}) == ["compose.yaml"]  # its own override only
    (tmp_path / "compose.override.yaml").write_text("services: {}\n", encoding="utf-8")
    assert default_compose_files(tmp_path, env={}) == ["compose.yaml", "compose.override.yaml"]


def test_default_compose_files_from_compose_file_variable(tmp_path: Path) -> None:
    (tmp_path / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    env = {"COMPOSE_FILE": "a.yaml:b/c.yaml"}
    assert default_compose_files(tmp_path, env=env, separator=":") == ["a.yaml", "b/c.yaml"]
    env = {"COMPOSE_FILE": "a.yaml|b.yaml", "COMPOSE_PATH_SEPARATOR": "|"}
    assert default_compose_files(tmp_path, env=env) == ["a.yaml", "b.yaml"]
    (tmp_path / ".env").write_text(
        '# comment\nexport COMPOSE_FILE="x.yaml,y.yaml"\nCOMPOSE_PATH_SEPARATOR=,\n',
        encoding="utf-8",
    )
    assert default_compose_files(tmp_path, env={}) == ["x.yaml", "y.yaml"]


# ------------------------------------------- compose files outside the project (project.json)
def test_project_docker_separate_repository_keys() -> None:
    cfg = project_docker(
        {
            "docker": {
                "compose_files": "../deploy/docker-compose.yml",
                "project_directory": " ../deploy ",
                "env_files": ["../deploy/web.env", None],
                "project_name": "stack",
            }
        }
    )
    assert cfg.compose_files == ("../deploy/docker-compose.yml",)
    assert cfg.project_directory == "../deploy"
    assert cfg.env_files == ("../deploy/web.env",)
    assert cfg.project_name == "stack"
    assert {"compose_files", "project_directory", "env_files"} <= set(PROJECT_DOCKER_KEYS)


def test_compose_options_on_the_host(tmp_path: Path) -> None:
    root = tmp_path / "code" / "shop"
    home = str(tmp_path / "home")
    cfg = ProjectDocker(
        compose_files=("../../deploy/docker-compose.yml", "~/stacks/extra.yml"),
        project_directory="../../deploy",
        env_files=("../../deploy/web.env",),
        project_name="stack",
        profiles=("dev",),
    )
    opts = compose_options(cfg, docker_place(root), home=home)
    deploy = tmp_path / "deploy"
    extra = os.path.normpath(os.path.join(home, "stacks/extra.yml"))
    assert opts.files == (str(deploy / "docker-compose.yml"), extra)
    assert opts.project_directory == str(deploy)
    assert opts.args() == [
        "-f",
        str(deploy / "docker-compose.yml"),
        "-f",
        extra,
        "--project-directory",
        str(deploy),
        "--env-file",
        str(deploy / "web.env"),
        "-p",
        "stack",
        "--profile",
        "dev",
    ]
    assert ComposeOptions().args() == []
    absolute = str(tmp_path / "abs.yml")
    only = compose_options(ProjectDocker(compose_files=(absolute,)), docker_place(root))
    assert only.files == (absolute,) and only.problems == ()


@pytest.mark.skipif(not IS_WINDOWS, reason="UNC paths")
def test_compose_options_inside_wsl() -> None:
    place = docker_place(r"\\wsl.localhost\Ubuntu-22.04\home\me\projects\code\shop")
    cfg = ProjectDocker(
        compose_files=(
            "../../deploy/docker-compose.yml",
            "~/deploy/b.yml",
            "/srv/c.yml",
            r"\\wsl$\Ubuntu-22.04\home\me\d.yml",
            r"C:\stacks\e.yml",
            r"\\wsl.localhost\Debian\f.yml",
        ),
        env_files=("..\\..\\deploy\\web.env",),
    )
    opts = compose_options(cfg, place)
    assert opts.files == (
        "/home/me/projects/deploy/docker-compose.yml",
        "/home/me/deploy/b.yml",
        "/srv/c.yml",
        "/home/me/d.yml",
        "/mnt/c/stacks/e.yml",
    )
    assert opts.env_files == ("/home/me/projects/deploy/web.env",)
    assert len(opts.problems) == 1 and "Debian" in opts.problems[0]  # another distribution
    unc = Path(r"\\wsl.localhost\Ubuntu-22.04\home\me\d.yml")
    assert editor_path("/home/me/d.yml", place) == unc
    # ~ of a project outside /home/<user>: no guessing
    outside = docker_place(r"\\wsl.localhost\Ubuntu-22.04\srv\shop")
    with pytest.raises(ValueError, match="absolute path"):
        cli_path("~/x.yml", outside)


def test_wsl_home() -> None:
    assert wsl_home("/home/me/projects/x") == "/home/me"
    assert wsl_home("/root/x") == "/root"
    assert wsl_home("/srv/x") is None and wsl_home("/home") is None


def _split(tmp_path: Path) -> Path:
    """The fixture's shape: ``deploy/`` (compose) next to the code folder ``shop/``."""
    base = tmp_path / "split"
    shutil.copytree(SPLIT / "deploy", base / "deploy")
    (base / "shop").mkdir()
    return base / "shop"


def test_compose_files_in_a_sibling_folder(tmp_path: Path) -> None:
    root = _split(tmp_path)
    cfg = ProjectDocker(compose_files=("../deploy/docker-compose.yml",))
    assert compose_file_present(root, cfg)
    assert missing_compose_files(root, cfg) == []
    gone = ProjectDocker(compose_files=("../deploy/nope.yml",))
    assert not compose_file_present(root, gone)
    assert missing_compose_files(root, gone) == [str(root.parent / "deploy" / "nope.yml")]


def test_bind_mount_from_a_sibling_compose_maps_the_project(tmp_path: Path) -> None:
    """compose resolves ``../shop`` against the compose file's folder: the bind source is
    the project folder itself, so the mapping works although the compose file is elsewhere."""
    root = _split(tmp_path)
    m = ContainerMapper.for_service(_web(str(root)), docker_place(root))
    assert m.to_container(root / "catalog" / "views.py") == "/app/catalog/views.py"
    assert m.to_editor("/app/catalog/views.py") == root / "catalog" / "views.py"


def test_default_compose_files_of_a_wsl_project_ignore_the_windows_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review: COMPOSE_FILE from the editor's (Windows) environment and its ";" separator
    were applied to a project whose docker CLI runs inside WSL."""
    from untitled3000.core import docker

    monkeypatch.setenv("COMPOSE_FILE", "a.yml;b.yml")
    # no file system access to the distribution in a test
    monkeypatch.setattr(docker, "_dotenv_value", lambda base, key: None)
    monkeypatch.setattr(docker, "find_compose_file", lambda base: None)
    root = r"\\wsl.localhost\Ubuntu\home\me\shop"
    assert default_compose_files(root) == []
    assert default_compose_files(r"C:\shop") == (
        ["a.yml", "b.yml"] if os.name == "nt" else ["a.yml;b.yml"]
    )
    # an explicit environment (the distribution's) still counts, split on ":"
    assert default_compose_files(root, env={"COMPOSE_FILE": "a.yml:b.yml"}) == ["a.yml", "b.yml"]
