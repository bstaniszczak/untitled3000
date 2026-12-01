r"""core/docker_debug: debugpy commands, the compose override, ports, pathMappings proposals
and the breakpoint check for Windows (D:\…), WSL (\\wsl.localhost\… / \\wsl$\…), Linux and
macOS (/Users/…) projects, templates and launch.json entries. Pure: no docker, no I/O."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from untitled3000.core import jsonc
from untitled3000.core.docker import (
    BindMount,
    ComposeService,
    DockerPlace,
    PortBinding,
    docker_place,
)
from untitled3000.core.docker_debug import (
    ATTACH_HOST,
    DEBUGPY_PORT,
    NORELOAD_NOTE,
    DockerDebugError,
    DockerDebugSpec,
    PortPlan,
    container_path,
    debugpy_missing,
    default_host_port,
    entry_jsonc,
    listening,
    new_entry,
    oneshot_args,
    oneshot_name,
    override_document,
    override_path,
    override_text,
    plan_port,
    propose_mappings,
    published_port,
    relative_to,
    spec_from_extra,
    template,
    template_command,
    unique_name,
    unmapped_files,
    with_debugpy_install,
    without_docker,
    workspace_relative,
    wrap_command,
)
from untitled3000.core.jsonc_edit import append_to_list
from untitled3000.core.launch import LaunchVariables, parse_launch, resolve, starter_text

IS_WINDOWS = sys.platform == "win32"
DEBUGPY = ["-m", "debugpy", "--listen", "0.0.0.0:5678"]
UNC = r"\\wsl.localhost\Ubuntu-22.04\home\me\shop"


def _web(source: str, **kw: object) -> ComposeService:
    args: dict[str, object] = {
        "name": "web",
        "working_dir": "/app",
        "command": ("python", "manage.py", "runserver", "0.0.0.0:8000"),
        "binds": (BindMount(source, "/app"),),
    }
    args.update(kw)
    return ComposeService(**args)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------ spec
def test_spec_from_extra_and_back() -> None:
    assert spec_from_extra({"pathMappings": []}) is None
    spec = spec_from_extra({"docker": {"service": " web "}})
    assert spec is not None and spec == DockerDebugSpec("web")
    assert spec.to_json() == {"service": "web", "mode": "service"}
    full = {
        "service": "web",
        "mode": "run",
        "command": ["python", "-m", "pytest"],
        "port": 5690,
        "installDebugpy": True,
    }
    spec = spec_from_extra({"docker": full})
    assert spec is not None
    assert spec == DockerDebugSpec("web", "run", ("python", "-m", "pytest"), 5690, True)
    assert spec.to_json() == full
    assert without_docker({"docker": full, "pathMappings": [1]}) == {"pathMappings": [1]}


@pytest.mark.parametrize(
    "block",
    [
        "web",
        {},
        {"service": ""},
        {"service": "web", "mode": "exec"},
        {"service": "web", "command": "python app.py"},
        {"service": "web", "command": [1]},
        {"service": "web", "port": 0},
        {"service": "web", "port": True},
        {"service": "web", "installDebugpy": "yes"},
        {"service": "web", "mode": "run"},  # a one-off needs its command
    ],
)
def test_spec_from_extra_rejects(block: object) -> None:
    with pytest.raises(DockerDebugError):
        spec_from_extra({"docker": block})


# -------------------------------------------------------------------------- commands
def test_wrap_django_runserver_adds_noreload() -> None:
    w = wrap_command(["python", "manage.py", "runserver", "0.0.0.0:8000"])
    assert w.argv == ("python", *DEBUGPY, "manage.py", "runserver", "0.0.0.0:8000", "--noreload")
    assert NORELOAD_NOTE in w.notes
    w = wrap_command(["python", "-m", "django", "runserver", "--noreload"], 5690)
    assert w.argv == ("python", "-m", "debugpy", "--listen", "0.0.0.0:5690", "-m", "django",
                      "runserver", "--noreload")  # fmt: skip
    assert w.notes == ()


def test_wrap_keeps_python_flags_before_debugpy() -> None:
    w = wrap_command(["/usr/local/bin/python3.12", "-u", "-X", "dev", "-m", "app.main", "--v"])
    assert w.argv == ("/usr/local/bin/python3.12", "-u", "-X", "dev", *DEBUGPY,
                      "-m", "app.main", "--v")  # fmt: skip
    w = wrap_command(["python3", "-c", "print(1)"], wait=True)
    assert w.argv == ("python3", *DEBUGPY, "--wait-for-client", "-c", "print(1)")


def test_wrap_console_scripts_become_modules() -> None:
    w = wrap_command(["pytest", "-x", "tests"])
    assert w.argv == ("python", *DEBUGPY, "-m", "pytest", "-x", "tests")
    assert "python -m pytest" in w.notes[0]
    w = wrap_command(["uvicorn", "app:api", "--reload", "--host", "0.0.0.0"])
    assert w.argv == ("python", *DEBUGPY, "-m", "uvicorn", "app:api", "--host", "0.0.0.0")
    assert any("--reload" in n for n in w.notes)
    w = wrap_command(["django-admin", "runserver"])
    assert w.argv[-3:] == ("django", "runserver", "--noreload")


def test_wrap_leaves_debugpy_alone_and_refuses_the_rest() -> None:
    already = ["python", "-m", "debugpy", "--listen", "0.0.0.0:5678", "app.py"]
    assert wrap_command(already).argv == tuple(already)
    for bad in ([], ["sh", "-c", "python app.py"], ["gunicorn", "app:wsgi"], ["python"],
                ["node", "server.js"]):  # fmt: skip
        with pytest.raises(DockerDebugError):
            wrap_command(bad)
    with pytest.raises(DockerDebugError, match="forks"):
        wrap_command(["gunicorn", "app:wsgi"])


def test_with_debugpy_install_keeps_the_argv() -> None:
    argv = ("python", *DEBUGPY, "manage.py", "runserver", "--noreload")
    out = with_debugpy_install(argv)
    assert out[:2] == ("sh", "-c") and "pip install" in out[2] and 'exec "$@"' in out[2]
    assert out[3:] == ("sh", *argv)  # $0, then "$@" = the command, quoting intact


def test_debugpy_missing() -> None:
    assert debugpy_missing("/usr/local/bin/python: No module named debugpy\n")
    assert debugpy_missing("ModuleNotFoundError: No module named 'debugpy'")
    assert not debugpy_missing("Starting development server at http://0.0.0.0:8000/")


# ----------------------------------------------------------------------------- ports
def test_plan_port_publishes_on_loopback_only() -> None:
    svc = _web("/src", ports=(PortBinding(8000, "8000", host_ip="127.0.0.1"),))
    assert plan_port(svc, 5678, 5678) == PortPlan(ATTACH_HOST, 5678, True)


def test_plan_port_uses_and_warns_about_the_compose_publication() -> None:
    mine = _web("/src", ports=(PortBinding(5678, "15678", host_ip="127.0.0.1"),))
    assert plan_port(mine, 5678, 5678) == PortPlan("127.0.0.1", 15678, False)
    wide = _web("/src", ports=(PortBinding(5678, "5678"),))
    plan = plan_port(wide, 5678, 5678)
    assert (plan.host, plan.port, plan.publish) == (ATTACH_HOST, 5678, False)
    assert "all network interfaces" in plan.warnings[0]
    assert '"127.0.0.1:5678:5678"' in plan.warnings[0]
    rand = _web("/src", ports=(PortBinding(5678, ""),))
    assert plan_port(rand, 5678, 5678).port is None  # read from `ps` later


def test_published_port_prefers_loopback() -> None:
    ports = [PortBinding(8000, "8000"), PortBinding(5678, "5679", host_ip="::"),
             PortBinding(5678, "15678", host_ip="127.0.0.1")]  # fmt: skip
    assert published_port(ports, 5678) == 15678
    assert published_port(ports[:2], 5678) == 5679
    assert published_port(ports, 9999) is None


def test_default_host_port() -> None:
    assert default_host_port("service") == DEBUGPY_PORT
    assert default_host_port("run") == DEBUGPY_PORT + 1
    assert default_host_port("run", 6000) == 6001


# -------------------------------------------------------------------------- override
def test_override_document_is_json_compose_reads() -> None:
    cmd = ("python", *DEBUGPY, "manage.py", "runserver", "--noreload")
    doc = override_document("web", cmd, PortPlan(ATTACH_HOST, 5678, True), 5678)
    text = override_text(doc)
    back = json.loads(text)  # JSON is YAML: compose reads it as an override file
    web = back["services"]["web"]
    assert web["command"] == list(cmd)
    assert web["ports"] == [
        {"target": 5678, "published": "5678", "host_ip": "127.0.0.1", "protocol": "tcp"}
    ]
    assert web["labels"] == {"untitled3000.debug": "debugpy"}
    assert "0.0.0.0" not in json.dumps(web["ports"])  # never all interfaces
    assert back["x-untitled3000"].startswith("Generated by Untitled 3000")
    kept = override_document("web", cmd, PortPlan("127.0.0.1", 15678, False), 5678)
    assert "ports" not in kept["services"]["web"]  # the compose file publishes it already


def test_override_path_is_per_project_and_service(tmp_path: Path) -> None:
    a = override_path(tmp_path, r"D:\work\shop", "web")
    assert a.parent.parent == tmp_path / "docker-debug"
    assert a.name == "web.debug.json" and a.parent.name.startswith("shop-")
    assert override_path(tmp_path, r"D:\work\shop", "web") == a
    assert override_path(tmp_path, r"D:\other\shop", "web").parent != a.parent
    assert override_path(tmp_path, UNC, "web").parent.name.startswith("shop-")
    assert override_path(tmp_path, "/Users/me/shop", "web").name == "web.debug.json"


def test_oneshot_args_publish_on_loopback() -> None:
    name = oneshot_name("my shop", "web", "a1b2c3")
    assert name == "u3k-debug-my-shop-web-a1b2c3"
    args = oneshot_args("web", ["python", "-m", "pytest"], name=name, host_port=5679,
                        container_port=5678)  # fmt: skip
    assert args[:4] == ["run", "-d", "--name", name]
    assert args[args.index("-p") + 1] == "127.0.0.1:5679:5678"
    assert args[-4:] == ["web", "python", "-m", "pytest"]
    assert "--rm" not in args  # removed by the editor: its logs stay readable on failure


PROC_NET_TCP = """\
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:E12D 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1
   1: 00000000:162E 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2
   2: 0100007F:1F40 0100007F:89DF 01 00000000:00000000 03:00001753 00000000     0        0 0
  sl  local_address                         remote_address                        st tx_queue
   0: 00000000000000000000000000000000:1F41 00000000000000000000000000000000:0000 0A 0000
"""


def test_listening_reads_proc_net_tcp() -> None:
    assert listening(PROC_NET_TCP, 5678)  # 0x162E, state 0A = LISTEN
    assert not listening(PROC_NET_TCP, 8000)  # 0x1F40 is only a connection (01)
    assert listening(PROC_NET_TCP, 8001)  # tcp6
    assert not listening("", 5678)


# --------------------------------------------------------------------------- mapping
@pytest.mark.parametrize(
    ("path", "root", "rel"),
    [
        (r"D:\Work\Shop\catalog\pricing.py", r"d:\work\shop", "catalog/pricing.py"),
        (r"D:\work\shop", "D:/work/shop/", ""),
        (r"D:\work\shopping\x.py", r"D:\work\shop", None),
        (r"D:\work\shop\x.py", r"E:\work\shop", None),
        (UNC + r"\catalog\pricing.py", UNC, "catalog/pricing.py"),
        (r"\\wsl$\ubuntu-22.04\home\me\shop\a.py", UNC, "a.py"),  # another spelling
        (r"\\?\UNC\wsl.localhost\Ubuntu-22.04\home\me\shop\a.py", UNC, "a.py"),
        ("//wsl.localhost/Ubuntu-22.04/home/me/shop/a.py", UNC, "a.py"),
        (r"\\wsl.localhost\Debian\home\me\shop\a.py", UNC, None),  # another distribution
        (r"\\wsl.localhost\Ubuntu-22.04\home\me\Shop\a.py", UNC, None),  # Linux: case matters
        ("/home/me/shop/a/b.py", "/home/me/shop", "a/b.py"),
        ("/home/me/Shop/a.py", "/home/me/shop", None),
        ("/Users/me/Shop/app/views.py", "/Users/me/Shop", "app/views.py"),
        ("/Users/me/Shop2/x.py", "/Users/me/Shop", None),
    ],
)
def test_relative_to(path: str, root: str, rel: str | None) -> None:
    assert relative_to(path, root) == rel


def test_unmapped_files_across_platforms() -> None:
    files = [
        r"D:\work\shop\catalog\pricing.py",
        r"D:\work\tools\helper.py",
        UNC + r"\catalog\views.py",
        "/Users/me/shop/app.py",
        "/opt/other.py",
    ]
    mappings = [
        {"localRoot": r"d:\work\shop", "remoteRoot": "/app"},
        {"localRoot": r"\\wsl$\Ubuntu-22.04\home\me\shop", "remoteRoot": "/app"},
        {"localRoot": "/Users/me/shop", "remoteRoot": "/app"},
        {"remoteRoot": "/broken"},  # no localRoot: ignored
    ]
    assert unmapped_files(files, mappings) == [r"D:\work\tools\helper.py", "/opt/other.py"]
    assert unmapped_files(files[:1], []) == files[:1]  # no mapping: nothing can bind


def test_resolved_workspace_mappings_cover_the_project(tmp_path: Path) -> None:
    raw = json.dumps(
        {
            "configurations": [
                {
                    "name": "a",
                    "request": "attach",
                    "connect": {"port": 5678},
                    "pathMappings": [{"localRoot": "${workspaceFolder}/src", "remoteRoot": "/a"}],
                }
            ]
        }
    )
    cfg = parse_launch(raw).configs[0]
    root = str(tmp_path)
    got = resolve(cfg, LaunchVariables(workspace_folder=root)).extra["pathMappings"]
    assert unmapped_files([str(tmp_path / "src" / "m.py"), str(tmp_path / "x.py")], got) == [
        str(tmp_path / "x.py")
    ]


def test_workspace_relative_and_container_path() -> None:
    assert workspace_relative(r"D:\work\shop", r"D:\Work\Shop") == "${workspaceFolder}"
    assert workspace_relative(r"D:\work\shop\src", r"D:\work\shop") == "${workspaceFolder}/src"
    assert workspace_relative(r"D:\libs", r"D:\work\shop") == r"D:\libs"
    assert workspace_relative(UNC + r"\src", r"\\wsl$\Ubuntu-22.04\home\me\shop") == (
        "${workspaceFolder}/src"
    )
    assert workspace_relative("/Users/me/shop", None) == "/Users/me/shop"
    assert container_path(r"\usr\local\lib\python3.12\site-packages\django\db.py") == (
        "/usr/local/lib/python3.12/site-packages/django/db.py"
    )
    assert container_path("/usr/lib/x.py") == "/usr/lib/x.py"
    assert container_path(UNC) == UNC


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows host paths")
def test_propose_mappings_windows_project() -> None:
    svc = _web(r"D:\work\shop", binds=(BindMount(r"D:\work\shop", "/app"),
               BindMount(r"D:\work\shop\static", "/app/static"),
               BindMount("/var/run/docker.sock", "/var/run/docker.sock")))  # fmt: skip
    p = propose_mappings(svc, DockerPlace(None, r"D:\work\shop"), r"D:\work\shop")
    assert p.mappings == (
        {"localRoot": "${workspaceFolder}/static", "remoteRoot": "/app/static"},
        {"localRoot": "${workspaceFolder}", "remoteRoot": "/app"},
    )
    assert p.problems == ()


def test_propose_mappings_wsl_project_gives_unc_roots() -> None:
    svc = _web("/home/me/shop", binds=(BindMount("/home/me/shop", "/app"),
               BindMount("/home/me/libs", "/libs")))  # fmt: skip
    place = docker_place(UNC)
    assert place.distro == "Ubuntu-22.04"
    p = propose_mappings(svc, place, UNC)
    assert p.mappings == (
        {"localRoot": "${workspaceFolder}", "remoteRoot": "/app"},
        {"localRoot": r"\\wsl.localhost\Ubuntu-22.04\home\me\libs", "remoteRoot": "/libs"},
    )


@pytest.mark.skipif(IS_WINDOWS, reason="POSIX host paths (runs on Linux / macOS / in WSL)")
def test_propose_mappings_posix_and_macos_projects() -> None:
    for root in ("/home/me/shop", "/Users/me/shop"):
        p = propose_mappings(_web(root), docker_place(root), root)
        assert p.mappings == ({"localRoot": "${workspaceFolder}", "remoteRoot": "/app"},)


def test_propose_mappings_tells_what_cannot_be_mapped() -> None:
    baked = ComposeService("api", working_dir="/srv", volume_targets=("/data",))
    p = propose_mappings(baked, DockerPlace(None, "/x"), "/x")
    assert p.mappings == ()
    assert "no bind mount" in p.problems[0] and "named volume" in p.problems[0]
    assert "/data is a named volume" in p.problems[1]
    root = r"D:\x" if IS_WINDOWS else "/x"
    elsewhere = _web(root, binds=(BindMount(os.path.join(root, "config"), "/etc/app"),))
    p = propose_mappings(elsewhere, DockerPlace(None, root), root)
    assert p.mappings == ({"localRoot": "${workspaceFolder}/config", "remoteRoot": "/etc/app"},)
    assert "working folder /app is not bind-mounted" in p.problems[0]


# ------------------------------------------------------------------------- templates
def test_template_commands() -> None:
    svc = _web("/x", command=("python", "src/manage.py", "runserver", "0.0.0.0:9000"))
    django = template_command(template("django"), svc)
    assert django.argv == ("python", *DEBUGPY, "src/manage.py", "runserver", "0.0.0.0:9000",
                           "--noreload")  # fmt: skip
    plain = template_command(template("django"), _web("/x", command=()))
    assert plain.argv[-3:] == ("runserver", "0.0.0.0:8000", "--noreload")
    own = template_command(template("service"), svc, port=6000)
    assert own.argv[:5] == ("python", "-m", "debugpy", "--listen", "0.0.0.0:6000")
    pytest_cmd = template_command(template("pytest"), svc, pytest_args=["-k", "vat"])
    assert pytest_cmd.argv == ("python", *DEBUGPY, "--wait-for-client", "-m", "pytest", "-k",
                               "vat")  # fmt: skip
    script = template_command(template("script"), svc, script="/app/tools/run.py")
    assert script.argv[-2:] == ("--wait-for-client", "/app/tools/run.py")
    assert unique_name("Docker: web (Django)", ["Docker: web (Django)"]) == (
        "Docker: web (Django) (2)"
    )


def test_new_entry_and_launch_json_round_trip(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    svc = _web(str(root))
    entry = new_entry(template("django"), svc, docker_place(root), str(root))
    cfg = entry.config
    assert cfg["name"] == "Docker: web (Django)" and cfg["request"] == "attach"
    assert cfg["connect"] == {"host": "127.0.0.1", "port": 5678}
    assert cfg["pathMappings"] == [{"localRoot": "${workspaceFolder}", "remoteRoot": "/app"}]
    assert cfg["docker"]["mode"] == "service" and "--noreload" in cfg["docker"]["command"]
    assert NORELOAD_NOTE in entry.notes
    # into a fresh launch.json (the starter file) and back through the parser
    text, at = append_to_list(starter_text(root), ["configurations"], [entry_jsonc(entry)])
    assert text[at:].startswith("{")
    lf = parse_launch(text)
    assert not lf.errors
    got = lf.get("Docker: web (Django)")
    assert got is not None and got.port == 5678 and got.host == "127.0.0.1"
    spec = spec_from_extra(got.extra)
    assert (
        spec is not None
        and spec.service == "web"
        and spec.command == tuple(cfg["docker"]["command"])
    )
    assert jsonc.loads(text)["configurations"][-1]["pathMappings"] == cfg["pathMappings"]
    # a second one gets a new name; a pytest one-off uses the next port
    again = new_entry(template("django"), svc, docker_place(root), str(root),
                      existing_names=[c.name for c in lf.configs])  # fmt: skip
    assert again.config["name"] == "Docker: web (Django) (2)"
    tests = new_entry(template("pytest"), svc, docker_place(root), str(root))
    assert tests.config["connect"]["port"] == 5679 and tests.config["docker"]["mode"] == "run"


def test_new_entry_script_must_be_mounted(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    svc = _web(str(root))
    entry = new_entry(template("script"), svc, docker_place(root), str(root),
                      script_file=str(root / "tools" / "run.py"))  # fmt: skip
    assert entry.config["docker"]["command"][-1] == "/app/tools/run.py"
    with pytest.raises(DockerDebugError, match="not mounted"):
        new_entry(template("script"), svc, docker_place(root), str(root),
                  script_file=str(tmp_path / "elsewhere.py"))  # fmt: skip
    with pytest.raises(DockerDebugError, match="open the script"):
        new_entry(template("script"), svc, docker_place(root), str(root))


def test_new_entry_service_without_command_explains() -> None:
    with pytest.raises(DockerDebugError, match="no command"):
        new_entry(template("service"), _web("/x", command=()), DockerPlace(None, "/x"), "/x")


def test_new_entry_uses_the_compose_publication() -> None:
    svc = _web("/x", ports=(PortBinding(5678, "5678"),))
    entry = new_entry(template("django"), svc, DockerPlace(None, "/x"), "/x")
    assert entry.config["connect"] == {"host": "127.0.0.1", "port": 5678}
    assert any("all network interfaces" in n for n in entry.notes)


# ------------------------------------------------- network_mode: host, other addresses (B-8)
def test_parse_compose_config_reads_network_mode() -> None:
    from untitled3000.core.docker import parse_compose_config

    text = json.dumps({"name": "p", "services": {"web": {"network_mode": "host"}, "db": {}}})
    project = parse_compose_config(text)
    assert project.service("web").network_mode == "host"  # type: ignore[union-attr]
    assert project.service("db").network_mode == ""  # type: ignore[union-attr]


def test_host_network_listens_on_loopback_and_publishes_nothing() -> None:
    from untitled3000.core.docker_debug import exposed_listen, listen_host

    svc = _web("/src", network_mode="host", ports=(PortBinding(5678, "5678"),))
    assert listen_host(svc) == "127.0.0.1" and listen_host(_web("/src")) == "0.0.0.0"
    assert plan_port(svc, 5678, 15678) == PortPlan(ATTACH_HOST, 5678, False)
    cmd = template_command(template("django"), svc).argv
    assert cmd[1:4] == ("-m", "debugpy", "--listen") and cmd[4] == "127.0.0.1:5678"
    wrapped = wrap_command(svc.command, 5678, host="127.0.0.1").argv
    assert "127.0.0.1:5678" in wrapped
    # a hand-written command that listens on every interface of the computer
    assert exposed_listen(("python", "-m", "debugpy", "--listen", "0.0.0.0:5678"), svc)
    assert exposed_listen(("python", "-m", "debugpy", "--listen", "5678"), svc) is None
    assert exposed_listen(("python", "-m", "debugpy", "--listen", "127.0.0.1:5678"), svc) is None
    assert (
        exposed_listen(("python", "-m", "debugpy", "--listen", "0.0.0.0:5678"), _web("/s")) is None
    )


def test_new_entry_with_host_network(tmp_path: Path) -> None:
    svc = _web(str(tmp_path), network_mode="host")
    entry = new_entry(template("pytest"), svc, docker_place(tmp_path), str(tmp_path))
    assert entry.config["connect"] == {"host": "127.0.0.1", "port": 5678}  # not 5679
    assert "127.0.0.1:5678" in entry.config["docker"]["command"]
    assert any("network_mode: host" in n for n in entry.notes)


def test_plan_port_warns_about_a_non_loopback_address() -> None:
    lan = _web("/src", ports=(PortBinding(5678, "5678", host_ip="192.168.1.20"),))
    plan = plan_port(lan, 5678, 5678)
    assert (plan.host, plan.port, plan.publish) == ("192.168.1.20", 5678, False)
    assert "192.168.1.20" in plan.warnings[0] and "other computers" in plan.warnings[0]
    v6 = _web("/src", ports=(PortBinding(5678, "5678", host_ip="::1"),))
    assert plan_port(v6, 5678, 5678).warnings == ()


def test_service_names_that_docker_would_read_as_options_are_refused() -> None:
    """Review B-8: service names go where docker parses options (``up -d <service>``)."""
    from untitled3000.core.docker import parse_compose_config, valid_service_name

    for ok in ("web", "web-1", "a.b_c", "9lives"):
        assert valid_service_name(ok), ok
    for bad in ("-H", "--host=tcp://x", "", "a b", "-", ".x", "_x"):
        assert not valid_service_name(bad), bad
    text = json.dumps({"services": {"web": {}, "--privileged": {}}})
    assert parse_compose_config(text).service_names == ["web"]
    with pytest.raises(DockerDebugError, match="not a service name"):
        spec_from_extra({"docker": {"service": "--privileged"}})
