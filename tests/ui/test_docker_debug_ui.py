"""GUI tests of debugging in a container (ui/docker_debug + the debugger bridge).

With the fake docker (tests/fake_docker.py) and the fake debug adapter: the service is
started with the generated override, the debugger attaches, breakpoints outside the bind
mounts are reported, Stop offers to run the service normally again, Restart restarts the
service, a missing debugpy offers a one-off install, templates go into launch.json, library
frames without a local file open read-only.

Opt-in (``U3K_TEST_DOCKER=1`` and ``U3K_TEST_DOCKER_E2E=1``, marker ``docker_integration``):
the sample project (tests/fixtures/docker_sample, copied to a temp folder, own compose
project name) is built and run on the real engine — a breakpoint in ``with_vat`` is hit
through an HTTP request and the frame maps back to the editor's file; everything is removed
afterwards (``down --rmi local -v``).
"""

from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pytest

from tests.fake_docker import read_lines
from tests.ui.conftest import pump, wait_project
from untitled3000.core.docker_debug import NOT_MOUNTED
from untitled3000.core.launch import LaunchConfig
from untitled3000.ui.docker_debug import dialogs

FAKE_DOCKER = Path(__file__).resolve().parents[1] / "fake_docker.py"
SAMPLE = Path(__file__).resolve().parents[1] / "fixtures" / "docker_sample"
TIMEOUT = 30.0
PROBE = "cat /proc/net/tcp /proc/net/tcp6"
LISTEN = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
    "   0: 00000000:162E 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0\n"
)
PS = (
    json.dumps(
        {
            "Name": "shop-web-1",
            "Service": "web",
            "State": "running",
            "Publishers": [{"URL": "127.0.0.1", "TargetPort": 5678, "PublishedPort": 5678}],
        }
    )
    + "\n"
)


# ------------------------------------------------------------------------------- helpers
def _project(frame: Any, tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    shutil.copytree(SAMPLE, root)
    frame.workspace.load(root)
    wait_project(frame)
    return frame.project_root


def _compose_config(root: Path) -> str:
    """``docker compose config --format json`` of the sample, as Compose v2.39 prints it."""
    web = {
        "build": {"context": str(root)},
        "working_dir": "/app",
        "command": ["python", "manage.py", "runserver", "0.0.0.0:8000"],
        "volumes": [{"type": "bind", "source": str(root), "target": "/app", "bind": {}}],
        "ports": [{"target": 8000, "published": "8000", "host_ip": "127.0.0.1"}],
    }
    worker = {**web, "command": ["python", "-c", "import time; time.sleep(3600)"], "ports": []}
    return json.dumps({"name": "shop", "services": {"web": web, "worker": worker}})


def _fake_docker(frame: Any, tmp_path: Path, root: Path, **responses: Any) -> Path:
    state = tmp_path / "docker-state.json"
    base: dict[str, Any] = {
        "compose config --format json": {"stdout": _compose_config(root)},
        "compose up -d web": {},
        "compose restart web": {},
        f"compose exec -T web {PROBE}": {"stdout": LISTEN},
        "compose ps --all --format json": {"stdout": PS},
    }
    base.update(responses)
    _write_state(state, base, tmp_path)
    frame.ext.get("docker_debug").docker_command = (sys.executable, str(FAKE_DOCKER), str(state))
    return state


def _write_state(state: Path, responses: dict[str, Any], tmp_path: Path) -> None:
    state.write_text(
        json.dumps({"responses": responses, "calls": str(tmp_path / "calls.jsonl")}),
        encoding="utf-8",
    )


def _calls(tmp_path: Path) -> list[list[str]]:
    # complete lines only: a fake docker may be writing one right now
    return [json.loads(line)["args"] for line in read_lines(tmp_path / "calls.jsonl")]


def _fake_attach(tmp_path: Path, name: str = "Docker: web", **docker: Any) -> LaunchConfig:
    """A Docker configuration on the fake debug adapter (it ignores "connect")."""
    from untitled3000.services.dap.adapters import register_adapter

    helpers = Path(__file__).resolve().parents[1] / "services" / "dap" / "dap_helpers.py"
    spec = importlib.util.spec_from_file_location("u3k_dap_helpers", helpers)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    register_adapter(mod.FakeAdapter())
    cfg = tmp_path / "fake.json"
    cfg.write_text(json.dumps({"log": str(tmp_path / "fake.jsonl")}), encoding="utf-8")
    return LaunchConfig(
        name,
        type="fake",
        request="attach",
        port=5678,
        extra={
            "fake_config": str(cfg),
            "pathMappings": [{"localRoot": "${workspaceFolder}", "remoteRoot": "/app"}],
            "docker": {"service": "web", **docker},
        },
    )


def _console(frame: Any) -> str:
    return frame.debug.panes.console.out.GetText()


def _up_calls(tmp_path: Path) -> list[list[str]]:
    return [c for c in _calls(tmp_path) if c[-3:] == ["up", "-d", "web"]]


# ------------------------------------------------------------------------ fake docker
def test_service_debug_session_attach_warn_stop_restore(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(u3k, tmp_path)
    _fake_docker(u3k, tmp_path, root)
    dbg = u3k.debug
    dbg.store.add(str(root / "catalog" / "pricing.py"), 2)
    outside = tmp_path / "elsewhere.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    dbg.store.add(str(outside), 0)
    dbg._launch(_fake_attach(tmp_path), None)
    assert pump(lambda: dbg.stopped, timeout=TIMEOUT)
    # the Debug Console writes its output in batches (ui/debug/console.py)
    expected = ("debugpy listens on 127.0.0.1:5678", f"{outside}: {NOT_MOUNTED}", "--noreload")
    assert pump(lambda: all(e in _console(u3k) for e in expected), timeout=TIMEOUT)
    text = _console(u3k)
    assert "debugpy listens on 127.0.0.1:5678" in text
    assert f"{outside}: {NOT_MOUNTED}" in text  # outside every localRoot
    assert "pricing.py: " + NOT_MOUNTED not in text
    assert "--noreload" in text  # the note about Django's autoreloader
    (up,) = _up_calls(tmp_path)
    assert up[up.index("-f") + 1] == "compose.yaml" and up[-4].endswith("web.debug.json")
    override = json.loads(Path(up[-4]).read_text(encoding="utf-8"))
    assert override["services"]["web"]["ports"][0]["host_ip"] == "127.0.0.1"
    assert u3k.context_keys()["docker_debug_service"] is True

    asked: list[str] = []

    def restore(_parent: Any, service: str) -> bool:
        asked.append(service)
        return True

    monkeypatch.setattr(dialogs, "ask_restore", restore)
    assert u3k.run_command("debug.stop")
    assert pump(lambda: dbg.sstate == "terminated", timeout=TIMEOUT)
    assert pump(lambda: len(_up_calls(tmp_path)) == 2, timeout=TIMEOUT)
    assert asked == ["web"]
    assert _up_calls(tmp_path)[-1] == ["compose", "-f", "compose.yaml", "up", "-d", "web"]
    assert pump(lambda: not u3k.context_keys()["docker_debug_service"], timeout=TIMEOUT)


def test_restart_restarts_the_service_and_attaches_again(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(u3k, tmp_path)
    _fake_docker(u3k, tmp_path, root)
    dbg = u3k.debug
    dbg.store.add(str(root / "catalog" / "pricing.py"), 2)
    dbg._launch(_fake_attach(tmp_path), None)
    assert pump(lambda: dbg.stopped, timeout=TIMEOUT)
    sid = dbg.sid
    monkeypatch.setattr(dialogs, "ask_restore", lambda *_: pytest.fail("not after a restart"))
    assert u3k.run_command("debug.restart")
    assert pump(lambda: dbg.stopped and dbg.sid != sid, timeout=TIMEOUT)
    assert any(c[-2:] == ["restart", "web"] for c in _calls(tmp_path))
    sid = dbg.sid
    assert u3k.run_command("docker.restart_debug_service")  # the same from the command
    assert pump(lambda: dbg.stopped and dbg.sid != sid, timeout=TIMEOUT)
    assert sum(c[-2:] == ["restart", "web"] for c in _calls(tmp_path)) == 2


def test_missing_debugpy_offers_a_one_off_install(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(u3k, tmp_path)
    working = {
        f"compose exec -T web {PROBE}": {"stdout": LISTEN},
        "compose ps --all --format json": {"stdout": PS},
    }
    state = _fake_docker(
        u3k,
        tmp_path,
        root,
        **{
            f"compose exec -T web {PROBE}": {"rc": 1, "stderr": 'service "web" is not running\n'},
            "compose ps --all --format json": {"stdout": PS.replace("running", "exited")},
            "compose logs --no-color --tail 40 web": {
                "stdout": "web-1  | /usr/local/bin/python: No module named debugpy\n"
            },
        },
    )
    offered: list[str] = []

    def install(_parent: Any, service: str) -> bool:
        offered.append(service)
        responses = json.loads(state.read_text(encoding="utf-8"))["responses"]
        _write_state(state, {**responses, **working}, tmp_path)  # the next start works
        return True

    monkeypatch.setattr(dialogs, "ask_install_debugpy", install)
    monkeypatch.setattr(u3k, "show_error", lambda msg: None)
    dbg = u3k.debug
    dbg.store.add(str(root / "catalog" / "pricing.py"), 2)
    dbg._launch(_fake_attach(tmp_path), None)
    assert pump(lambda: offered == ["web"], timeout=TIMEOUT)
    assert pump(lambda: dbg.stopped, timeout=TIMEOUT)
    path = Path(_up_calls(tmp_path)[-1][-4])
    command = json.loads(path.read_text(encoding="utf-8"))["services"]["web"]["command"]
    assert command[:2] == ["sh", "-c"] and "pip install" in command[2]
    assert command[4:7] == ["python", "-m", "debugpy"]


def test_stop_while_the_container_starts(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    _fake_docker(
        u3k,
        tmp_path,
        root,
        **{f"compose exec -T web {PROBE}": {"stdout": "  sl  local_address\n"}},
    )
    dbg = u3k.debug
    dbg._launch(_fake_attach(tmp_path), None)
    ctl = u3k.ext.get("docker_debug")
    assert ctl.preparing
    assert pump(lambda: any("exec" in c for c in _calls(tmp_path)), timeout=TIMEOUT)
    assert u3k.run_command("debug.stop")
    assert pump(lambda: dbg.sstate == "terminated" and not ctl.preparing, timeout=TIMEOUT)
    assert pump(lambda: "stopped while the container was starting" in _console(u3k))
    assert u3k.context_keys()["docker_debug_service"] is True  # it may be in debug mode


def test_new_debug_config_from_a_template(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(u3k, tmp_path)
    _fake_docker(u3k, tmp_path, root)
    notes: list[str] = []
    monkeypatch.setattr(dialogs, "show_notes", lambda _p, _h, n: notes.extend(n))
    launch = root / ".untitled" / "launch.json"
    assert u3k.run_command("docker.new_debug_config", {"template": "django", "service": "web"})
    assert pump(lambda: u3k.find_view(launch) is not None, timeout=TIMEOUT)
    from untitled3000.core.launch import parse_launch

    lf = parse_launch(launch.read_text(encoding="utf-8"))
    assert not lf.errors
    cfg = lf.get("Docker: web (Django)")
    assert cfg is not None and cfg.request == "attach" and cfg.port == 5678
    assert cfg.extra["pathMappings"] == [{"localRoot": "${workspaceFolder}", "remoteRoot": "/app"}]
    assert cfg.extra["docker"]["command"][-3:] == ["runserver", "0.0.0.0:8000", "--noreload"]
    assert lf.get("Python: Current File") is not None  # the starter configurations stay
    assert any("--noreload" in n for n in notes)
    view = u3k.find_view(launch)
    assert '"Docker: web (Django)"' in view.GetCurLine()[0]  # the caret is on the new entry

    # the script template takes the active file, mapped into the container
    script = root / "catalog" / "pricing.py"
    u3k.open_file(script)
    assert pump(lambda: u3k.find_view(script) is not None)
    assert u3k.run_command("docker.new_debug_config", {"template": "script", "service": "web"})
    assert pump(
        lambda: "Docker: web (script)" in launch.read_text(encoding="utf-8"), timeout=TIMEOUT
    )
    lf = parse_launch(launch.read_text(encoding="utf-8"))
    run = lf.get("Docker: web (script)")
    assert run is not None and run.port == 5679
    assert run.extra["docker"]["command"][-1] == "/app/catalog/pricing.py"


def test_debug_service_with_its_own_command(u3k: Any, tmp_path: Path) -> None:
    root = _project(u3k, tmp_path)
    _fake_docker(u3k, tmp_path, root)
    ctl = u3k.ext.get("docker_debug")
    started: list[LaunchConfig] = []
    u3k.debug._launch = lambda cfg, _python, **_kw: started.append(cfg)  # type: ignore[method-assign]
    assert u3k.run_command("docker.debug_service", {"service": "web"})
    assert pump(lambda: bool(started), timeout=TIMEOUT)
    cfg = started[0]
    assert cfg.name == "Docker: web (debug)" and cfg.port == 5678
    assert cfg.extra["docker"]["command"][1:3] == ["-m", "debugpy"]
    assert any("--noreload" in n for n in ctl._pending_notes)


class _SourceStub:
    def __init__(self) -> None:
        self.asked: list[tuple[int, str | None]] = []

    def source(self, ref: int, path: str | None = None) -> concurrent.futures.Future[str]:
        self.asked.append((ref, path))
        f: concurrent.futures.Future[str] = concurrent.futures.Future()
        f.set_result("".join(f"line {i}\n" for i in range(40)))
        return f

    def shutdown(self) -> concurrent.futures.Future[None]:
        f: concurrent.futures.Future[None] = concurrent.futures.Future()
        f.set_result(None)
        return f


def test_library_frame_in_the_container_opens_read_only(u3k: Any, tmp_path: Path) -> None:
    from untitled3000.services.dap.models import Source, StackFrame

    _project(u3k, tmp_path)
    dbg = u3k.debug
    stub = _SourceStub()
    dbg._manager = stub
    try:
        lib = r"\usr\local\lib\python3.12\site-packages\django\core\handlers\base.py"
        frame = StackFrame(1, "_get_response", Source("base.py", lib, 7), 12, 0)
        dbg._reveal_frame(frame)
        title = "base.py (container, read-only)"
        assert pump(lambda: any(v.buffer.title == title for v in u3k.views()), timeout=5)
        view = next(v for v in u3k.views() if v.buffer.title == title)
        assert view.GetReadOnly() and view.GetLine(view.GetCurrentLine()) == "line 12\n"
        assert stub.asked == [(7, lib)]
        dbg._reveal_frame(StackFrame(2, "inner", Source("base.py", lib, 7), 3, 0))
        assert view.GetCurrentLine() == 3 and stub.asked == [(7, lib)]  # the same tab

        # a local copy of the container's site-packages (the LSP cache) wins
        copy = tmp_path / "sitepackages" / "django" / "db.py"
        copy.parent.mkdir(parents=True)
        copy.write_text("".join(f"db {i}\n" for i in range(30)), encoding="utf-8")
        seen: list[str] = []

        class Cache:
            def local_source(self, _root: Path | None, container_path: str) -> Path | None:
                seen.append(container_path)
                return copy if container_path.endswith("/django/db.py") else None

        # in place of the real provider (ui/docker_packages): only the contract matters here
        u3k.ext._services["docker_sitepackages"] = Cache()  # pyright: ignore[reportPrivateUsage]
        db = r"\usr\local\lib\python3.12\site-packages\django\db.py"
        dbg._reveal_frame(StackFrame(3, "q", Source("db.py", db, 9), 5, 0))
        assert pump(lambda: u3k.find_view(copy) is not None, timeout=5)
        assert seen == ["/usr/local/lib/python3.12/site-packages/django/db.py"]
        assert stub.asked == [(7, lib)]
    finally:
        dbg._manager = None


# ------------------------------------------------------------------- real engine (opt-in)
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wsl_distro() -> str | None:
    if sys.platform != "win32" or shutil.which("wsl.exe") is None:
        return None
    distro = os.environ.get("U3K_TEST_WSL_DISTRO", "Ubuntu-22.04")
    try:
        out = subprocess.run(
            ["wsl.exe", "-d", distro, "--", "sh", "-c", "command -v docker"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return distro if out.returncode == 0 and out.stdout.strip() else None


def _real_project(where: str, tmp_path: Path) -> tuple[Path, str | None]:
    name = f"u3ke2e{uuid.uuid4().hex[:8]}"  # also the compose project name
    if where == "windows":
        root = tmp_path / name
        shutil.copytree(SAMPLE, root)
        return root, None
    distro = _wsl_distro()
    if distro is None:
        pytest.skip("no WSL distribution with docker (U3K_TEST_WSL_DISTRO)")
    root = Path(rf"\\wsl.localhost\{distro}\tmp\{name}")
    shutil.copytree(SAMPLE, root)
    return root, distro


def _down(root: Path, distro: str | None) -> None:
    args = ["docker", "compose", "down", "--rmi", "local", "-v", "--remove-orphans"]
    if distro is None:
        subprocess.run(args, cwd=root, capture_output=True, timeout=300, check=False)
    else:
        linux = "/tmp/" + root.name
        subprocess.run(
            ["wsl.exe", "-d", distro, "--cd", linux, "--", *args],
            capture_output=True,
            timeout=300,
            check=False,
        )


@pytest.mark.docker_integration
@pytest.mark.parametrize("where", ["windows", "wsl"])
def test_real_docker_breakpoint_in_with_vat(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Opt-in: build + run the sample on the real engine, F5 on a "Django runserver"
    configuration made from the template, a breakpoint in catalog/pricing.py:with_vat hit by
    an HTTP request, the frame mapped back to the editor's file, a library frame shown from
    the container; Stop → run normally again; everything removed afterwards."""
    if os.environ.get("U3K_TEST_DOCKER") != "1" or os.environ.get("U3K_TEST_DOCKER_E2E") != "1":
        pytest.skip("set U3K_TEST_DOCKER=1 and U3K_TEST_DOCKER_E2E=1 (builds and runs images)")
    if where == "wsl" and sys.platform != "win32":
        pytest.skip("WSL projects exist on Windows only")
    root, distro = _real_project(where, tmp_path)
    (root / ".untitled").mkdir(exist_ok=True)
    (root / ".untitled" / "project.json").write_text('{"docker": {"service": "web"}}', "utf-8")
    web_port, debug_port = _free_port(), _free_port()
    # our temp copy only: the web port of the sample moved to a free one; no root-owned
    # __pycache__ in the bind mount (WSL: the user could not delete it)
    (root / "compose.override.yaml").write_text(
        "services:\n  web:\n"
        f'    ports: !override\n      - "127.0.0.1:{web_port}:8000"\n'
        '    environment:\n      PYTHONDONTWRITEBYTECODE: "1"\n',
        encoding="utf-8",
    )
    try:
        u3k.workspace.load(root)
        wait_project(u3k, timeout=30)
        root = u3k.project_root
        ctl = u3k.ext.get("docker_debug")
        setting = ctl.setting
        monkeypatch.setattr(
            ctl,
            "setting",
            lambda key, default: debug_port if key == "docker_port" else setting(key, default),
        )
        monkeypatch.setattr(dialogs, "show_notes", lambda *_: None)
        get = u3k.app.settings.get  # library frames are in the stack only without justMyCode
        monkeypatch.setattr(
            u3k.app.settings,
            "get",
            lambda key, default=None, **kw: (
                False if key == "debug.just_my_code" else get(key, default, **kw)
            ),
        )
        launch = root / ".untitled" / "launch.json"
        assert u3k.run_command("docker.new_debug_config", {"template": "django", "service": "web"})
        assert pump(lambda: u3k.find_view(launch) is not None, timeout=60)
        dbg = u3k.debug
        pricing = root / "catalog" / "pricing.py"
        dbg.store.add(str(pricing), 2)  # gross = cents * (1 + rate)
        assert u3k.run_command("debug.start", {"name": "Docker: web (Django)"})
        assert pump(lambda: dbg.sstate == "running", timeout=900), _console(u3k)
        assert pump(lambda: bool(dbg.store.all()[0].verified), timeout=30), _console(u3k)
        answer: list[str] = []
        url = f"http://127.0.0.1:{web_port}/price/100/"
        threading.Thread(
            target=lambda: answer.append(urllib.request.urlopen(url, timeout=120).read().decode()),
            daemon=True,
        ).start()
        assert pump(lambda: dbg.stopped and dbg.exec_mark is not None, timeout=60), _console(u3k)
        path, line = dbg.exec_mark
        assert os.path.normcase(path) == os.path.normcase(str(pricing)) and line == 2
        assert u3k.find_view(pricing) is not None  # the editor's own file opened
        cents = dbg.manager.evaluate("cents", dbg.frame_id).result(TIMEOUT)
        assert cents.result == "100"
        frames = dbg.frames[next(iter(dbg.frames))]
        lib = next(f for f in frames if f.source and f.source.source_reference > 0)
        dbg._reveal_frame(lib)  # Django's handler: only the container has it
        title = f"{lib.source.path.replace(chr(92), '/').rsplit('/', 1)[-1]} (container, read-only)"
        assert pump(lambda: any(v.buffer.title == title for v in u3k.views()), timeout=30)
        tab = next(v for v in u3k.views() if v.buffer.title == title)
        assert tab.GetReadOnly() and "def " in tab.GetText()  # Django's source, from debugpy
        # with the container's packages copied (the LSP cache) the same frame opens the copy
        packages = u3k.ext.get("docker_sitepackages").get()
        assert u3k.run_command("docker.refresh_python_packages")
        assert pump(
            lambda: (i := packages.known(root)) is not None and i.job is None and i.active,
            timeout=300,
        ), packages.known(root)
        dbg._reveal_frame(lib)
        where = lib.source.path.replace(chr(92), "/")
        cached = packages.local_source(root, where)
        assert cached is not None and cached.is_file(), (where, packages.path_mappings(root))
        assert pump(lambda: u3k.find_view(cached) is not None, timeout=30)
        assert u3k.run_command("debug.continue")
        assert pump(lambda: bool(answer), timeout=60)
        assert json.loads(answer[0]) == {"net": 100, "gross": 123}
        monkeypatch.setattr(dialogs, "ask_restore", lambda *_: True)
        assert u3k.run_command("debug.stop")
        assert pump(lambda: not ctl.context_keys()["docker_debug_service"], timeout=300)
    finally:
        _down(root, distro)
        shutil.rmtree(root, ignore_errors=True)
