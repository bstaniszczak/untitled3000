"""The Docker pane in a real window against the **fake** docker (tests/fake_docker.py) and a
temporary copy of our own sample project (tests/fixtures/docker_sample) — never a real
engine, never anyone's real project.

Covered: nothing at startup; the states (no compose file, no CLI, engine down, no Compose
v2); services + live updates through `compose events`; hiding the pane / switching
projects stops the streams; operations stream their output and can be cancelled; live logs
(ANSI stripped, bounded); Open Shell / Run Tests open a terminal running `compose exec` /
`compose run --rm` with the right service and folder."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000.core.paths import normalize_path
from untitled3000.core.settings import deep_merge, parse_settings_object
from untitled3000.core.terminal_profiles import SHELL_FALLBACK

PY = sys.executable
FAKE = Path(__file__).resolve().parents[1] / "fake_docker.py"
SAMPLE = Path(__file__).resolve().parents[1] / "fixtures" / "docker_sample"
ANSI_NEVER = "compose --ansi never"

VERSION = json.dumps({"Client": {"Version": "28.4.0"}, "Server": {"Version": "28.4.0"}})


def config(root: Path) -> str:
    """`compose config --format json` of the sample project (shape measured on Compose
    v2.39) with its bind source at ``root``."""
    bind = [{"type": "bind", "source": str(root), "target": "/app", "bind": {}}]
    return json.dumps(
        {
            "name": "shop",
            "services": {
                "web": {
                    "build": {"context": str(root)},
                    "image": "shop-web",
                    "working_dir": "/app",
                    "command": ["python", "manage.py", "runserver", "0.0.0.0:8000"],
                    "volumes": bind,
                    "ports": [
                        {
                            "mode": "ingress",
                            "host_ip": "127.0.0.1",
                            "target": 8000,
                            "published": "8000",
                            "protocol": "tcp",
                        }
                    ],
                },
                "worker": {
                    "build": {"context": str(root)},
                    "image": "shop-worker",
                    "working_dir": "/app",
                    "volumes": bind,
                },
            },
        }
    )


def ps(web: str = "running", worker: str | None = "exited") -> str:
    rows = [
        {
            "Name": "shop-web-1",
            "Service": "web",
            "State": web,
            "Health": "",
            "ExitCode": 0,
            "Status": "Up 1 minute",
            "Publishers": [
                {"URL": "127.0.0.1", "TargetPort": 8000, "PublishedPort": 8000, "Protocol": "tcp"}
            ],
        }
    ]
    if worker:
        rows.append(
            {
                "Name": "shop-worker-1",
                "Service": "worker",
                "State": worker,
                "ExitCode": 137 if worker == "exited" else 0,
                "Publishers": [],
            }
        )
    return "".join(json.dumps(r) + "\n" for r in rows)


EVENT = json.dumps(
    {"action": "start", "type": "container", "service": "worker", "attributes": {"name": "w"}}
)


class Fake:
    """The fake docker's state file: responses by command key, every call recorded."""

    def __init__(self, tmp: Path) -> None:
        self.state = tmp / "docker-state.json"
        self.calls_file = tmp / "docker-calls.jsonl"
        self.responses: dict[str, Any] = {}

    @property
    def argv(self) -> list[str]:
        return [PY, str(FAKE), str(self.state)]

    def set(self, **responses: Any) -> None:
        self.responses.update({k.replace("_", " "): v for k, v in responses.items()})
        self.write()

    def put(self, key: str, value: Any) -> None:
        self.responses[key] = value
        self.write()

    def write(self) -> None:
        self.state.write_text(
            json.dumps({"responses": self.responses, "calls": str(self.calls_file)}),
            encoding="utf-8",
        )

    def calls(self) -> list[list[str]]:
        if not self.calls_file.exists():
            return []
        lines = self.calls_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line)["args"] for line in lines]

    def call_keys(self) -> list[str]:
        return [" ".join(c) for c in self.calls()]


def ready_docker(fake: Fake, root: Path, *, events: Any = None) -> None:
    fake.put("version --format json", {"stdout": VERSION})
    fake.put("compose version --short", {"stdout": "2.39.4\n"})
    fake.put("compose config --format json", {"stdout": config(root)})
    fake.put("compose ps --all --format json", {"stdout": ps()})
    fake.put(
        "compose events --json",
        events if events is not None else {"lines": ["noise"], "delay": 0.2, "forever": True},
    )


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    shutil.copytree(SAMPLE, root)
    return normalize_path(root)


@pytest.fixture
def fake(tmp_path: Path) -> Fake:
    f = Fake(tmp_path)
    f.write()
    return f


@pytest.fixture
def docker(u3k: Any, fake: Fake) -> Any:
    d = u3k.ext.get("docker")
    d.docker_command = fake.argv
    u3k.SetSize((1400, 900))
    return d


def open_project(u3k: Any, root: Path) -> None:
    u3k.open_folder(root)
    wait_project(u3k)


def show(u3k: Any, docker: Any) -> Any:
    if not docker.pane_shown():
        u3k.run_command("docker.toggle_pane")
    assert docker.pane_shown() and docker.pane.built
    st = docker.current()
    assert pump(lambda: st.state != "checking", timeout=15), st.state
    return st


def rows(docker: Any) -> list[tuple[str, str]]:
    lst = docker.pane.list
    return [(lst.GetItemText(i, 0), lst.GetItemText(i, 1)) for i in range(lst.GetItemCount())]


def settings(u3k: Any, data: dict[str, Any]) -> None:
    layer = u3k.app.settings.layer("user")
    u3k.app.settings.set_layer(
        "user", parse_settings_object(deep_merge(deep_merge({}, layer.general), data))
    )


# == startup and states ======================================================================
def test_nothing_runs_at_startup(u3k: Any, fake: Fake, sample: Path) -> None:
    d = u3k.ext.get("docker")
    d.docker_command = fake.argv
    open_project(u3k, sample)
    assert not u3k.panes.is_shown("docker") and not d.pane.built
    pump(lambda: False, timeout=0.3)
    assert fake.calls() == []  # no docker process until the pane is shown
    keys = u3k.context_keys()
    assert keys["docker_ready"] is False and keys["docker_focus"] is False
    bar = u3k.GetMenuBar()
    assert "Docker" in [bar.GetMenuLabelText(i) for i in range(bar.GetMenuCount())]


def test_no_compose_file(u3k: Any, docker: Any, fake: Fake, tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    open_project(u3k, plain)
    st = show(u3k, docker)
    assert st.state == "no_compose"
    assert "no compose file" in docker.pane.headline.GetLabel()
    assert docker.pane.message.IsShown() and not docker.pane.split.IsShown()
    assert fake.calls() == []  # decided without docker


def test_docker_missing(u3k: Any, docker: Any, sample: Path) -> None:
    docker.docker_command = ["definitely-not-a-docker-cli-u3k"]
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.state == "no_cli"
    assert "not found" in docker.pane.headline.GetLabel()
    assert "Docker Desktop" in docker.pane.details.GetLabel() or sys.platform != "win32"


def test_engine_down_then_refresh(u3k: Any, docker: Any, fake: Fake, sample: Path) -> None:
    down = json.dumps({"Client": {"Version": "28.4.0"}, "Server": None})
    fake.put(
        "version --format json",
        {"stdout": down, "stderr": "Cannot connect to the Docker daemon\n", "rc": 1},
    )
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.state == "no_engine"
    assert "not running" in docker.pane.headline.GetLabel()
    assert "Cannot connect" in docker.pane.details.GetLabel()
    # the user starts Docker Desktop and presses Refresh
    ready_docker(fake, sample)
    u3k.run_command("docker.refresh")
    assert pump(lambda: st.state == "ready", timeout=15)
    assert not docker.pane.message.IsShown()


def test_compose_v2_missing(u3k: Any, docker: Any, fake: Fake, sample: Path) -> None:
    fake.put("version --format json", {"stdout": VERSION})
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.state == "no_compose_v2"
    assert "Compose v2" in docker.pane.headline.GetLabel()


# == services and live updates ===============================================================
def test_services_live_updates_and_streams_stop(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    # the event arrives ~1 s after the stream started; until then only noise
    ready_docker(
        fake,
        sample,
        events={"lines": ["noise"] * 8 + [EVENT, "noise"], "delay": 0.12, "forever": True},
    )
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.state == "ready", (st.state, st.problem)
    assert rows(docker) == [("web", "running"), ("worker", "exited (137)")]
    assert docker.pane.list.GetItemText(0, 3) == "127.0.0.1:8000→8000"
    assert "Docker 28.4.0, Compose 2.39.4" in docker.pane.header.GetLabel()
    assert u3k.context_keys()["docker_ready"] is True
    assert pump(docker.events_live, timeout=5)
    fake.put("compose ps --all --format json", {"stdout": ps(worker="running")})
    # the container event re-queries ps
    assert pump(lambda: ("worker", "running") in rows(docker), timeout=10), rows(docker)
    # hiding the pane ends the events stream
    u3k.run_command("docker.toggle_pane")
    assert not docker.pane_shown()
    assert pump(lambda: not docker.events_live(), timeout=5)
    assert st.events is None
    # showing it again restarts it
    u3k.run_command("docker.toggle_pane")
    assert pump(docker.events_live, timeout=5)


def test_events_stream_restarts_with_backoff(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    ready_docker(fake, sample, events={"stderr": "engine went away\n", "rc": 1})
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.ready
    assert pump(lambda: st.events_timer is not None, timeout=10)  # waiting to restart
    assert st.backoff.current == 1.0
    assert pump(lambda: st.backoff.current >= 2.0, timeout=10)  # failed again: longer
    assert sum(1 for k in fake.call_keys() if k == "compose events --json") >= 2


def test_project_switch_stops_streams(
    u3k: Any, docker: Any, fake: Fake, sample: Path, tmp_path: Path
) -> None:
    ready_docker(fake, sample)
    fake.put(
        "compose logs -f --tail 500 --no-color web",
        {"lines": ["hello"], "delay": 0.2, "forever": True},
    )
    open_project(u3k, sample)
    st = show(u3k, docker)
    docker.show_logs("web")
    stream = st.logs["web"]
    assert pump(lambda: stream.live and len(stream.buffer) > 0, timeout=10)
    assert pump(docker.events_live, timeout=5)
    other = tmp_path / "other"
    other.mkdir()
    u3k.workspace.switch(other)
    wait_project(u3k)
    assert pump(lambda: not stream.live and st.events is None, timeout=5)
    assert stream.status == "stopped (project switched)"
    assert docker.pane.st is not st
    if docker.pane_shown():  # the other project's own pane layout decides
        assert pump(lambda: docker.current().state == "no_compose", timeout=10)
    else:
        assert docker.current().state == "checking"  # not checked while hidden
    u3k.workspace.switch(sample)
    wait_project(u3k)
    assert docker.pane.st is st and "web" in docker.pane.logs  # the log text is kept
    assert pump(docker.events_live, timeout=5)


# == operations ==============================================================================
def test_operation_streams_output_and_can_be_cancelled(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    ready_docker(fake, sample)
    fake.put(
        f"{ANSI_NEVER} up -d --build web",
        {
            "lines": ["#1 [web internal] load build definition", "\x1b[32m#2 building\x1b[0m"],
            "delay": 0.1,
            "forever": True,
        },
    )
    fake.put(f"{ANSI_NEVER} stop worker", {"stderr": " Container shop-worker-1  Stopped\n"})
    open_project(u3k, sample)
    show(u3k, docker)
    u3k.run_command("docker.rebuild_service", {"service": "web"})
    out = docker.pane.output
    assert pump(lambda: "#2 building" in out.text(), timeout=10), out.text()
    assert "\x1b" not in out.text()
    assert out.text().startswith("$ docker compose up -d --build web")
    assert docker.operation_running() and docker.pane.buttons["cancel"].IsEnabled()
    # one operation at a time
    u3k.run_command("docker.stop_service", {"service": "worker"})
    assert "still running" in u3k.status.GetStatusText(0)
    u3k.run_command("docker.cancel_operation")
    assert not docker.operation_running()
    assert "■ Rebuilding web: cancelled" in out.text()
    u3k.run_command("docker.stop_service", {"service": "worker"})
    assert pump(lambda: "✔ Stopping worker: done" in out.text(), timeout=10), out.text()
    assert "Container shop-worker-1  Stopped" in out.text()  # compose's stderr is shown


def test_failed_operation_and_all_services(u3k: Any, docker: Any, fake: Fake, sample: Path) -> None:
    ready_docker(fake, sample)
    fake.put(f"{ANSI_NEVER} pull --ignore-buildable", {"stderr": "pull access denied\n", "rc": 18})
    open_project(u3k, sample)
    show(u3k, docker)
    u3k.run_command("docker.pull_all")
    out = docker.pane.output
    assert pump(lambda: "✖ Pulling all services failed (exit code 18)" in out.text(), timeout=10)
    assert "pull access denied" in out.text()


def test_rebuild_tells_the_container_packages(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    """A finished rebuild / pull means a new image: the container packages (LSP) are
    checked; a stop is not a new image."""
    ready_docker(fake, sample)
    fake.put(f"{ANSI_NEVER} up -d --build web", {"stdout": "built\n"})
    fake.put(f"{ANSI_NEVER} stop worker", {"stdout": "stopped\n"})
    seen: list[Path] = []

    class Packages:
        def image_changed(self, root: Path) -> None:
            seen.append(root)

    if u3k.ext.has("docker_sitepackages"):
        u3k.ext._services.pop("docker_sitepackages")
    u3k.ext.provide("docker_sitepackages", Packages())
    open_project(u3k, sample)
    show(u3k, docker)
    out = docker.pane.output
    u3k.run_command("docker.stop_service", {"service": "worker"})
    assert pump(lambda: "✔ Stopping worker: done" in out.text(), timeout=10), out.text()
    assert seen == []
    u3k.run_command("docker.rebuild_service", {"service": "web"})
    assert pump(lambda: "✔ Rebuilding web: done" in out.text(), timeout=10), out.text()
    assert seen == [sample]


# == logs ====================================================================================
def test_logs_are_live_plain_and_bounded(u3k: Any, docker: Any, fake: Fake, sample: Path) -> None:
    settings(u3k, {"docker": {"max_lines": 100, "log_tail": 50}})
    ready_docker(fake, sample)
    many = [f"\x1b[36mweb-1  |\x1b[0m line {i}" for i in range(150)]
    fake.put(
        "compose logs -f --tail 50 --no-color web",
        {"lines": [*many, "web-1  | tick"], "delay": 0.002, "forever": True},
    )
    open_project(u3k, sample)
    st = show(u3k, docker)
    u3k.run_command("docker.show_logs", {"service": "web"})
    stream = st.logs["web"]
    assert pump(lambda: stream.buffer.dropped > 50, timeout=15)
    view = docker.pane.logs["web"]
    assert pump(lambda: "tick" in view.text(), timeout=10)
    assert len(stream.buffer) == 100 and "\x1b" not in view.text()
    assert view.GetLineCount() <= 101
    assert view.GetReadOnly()
    # closing the tab ends the stream
    idx = docker.pane.notebook.GetPageIndex(view)
    docker.pane.notebook.DeletePage(idx)
    docker.pane.logs.pop("web")
    docker.close_log("web")
    assert pump(lambda: not stream.live, timeout=5)
    assert "web" not in st.logs


# == terminals ===============================================================================
def _terminal_settings(u3k: Any) -> None:
    settings(
        u3k,
        {"terminal": {"start_on_show": False, "close_on_exit": "never"}},
    )


def _needs_webview() -> None:
    from untitled3000.ui.preview import webview_available

    if not webview_available():
        pytest.skip("no web view runtime for the terminal")


def test_open_shell_runs_compose_exec_in_the_current_folder(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    _needs_webview()
    _terminal_settings(u3k)
    ready_docker(fake, sample)
    key = " ".join(["compose", "exec", "-w", "/app/catalog", "web", *SHELL_FALLBACK])
    fake.put(key, {"stdout": "shell in web\n"})
    open_project(u3k, sample)
    show(u3k, docker)
    u3k.open_file(sample / "catalog" / "views.py")
    assert pump(lambda: u3k.find_view(sample / "catalog" / "views.py") is not None)
    u3k.run_command("docker.open_shell", {"service": "web"})
    term = u3k.ext.get("terminal")
    t = term.current()
    assert t is not None
    assert pump(lambda: t.state == "exited", timeout=20), (t.state, t.error)
    assert "shell in web" in t.process.transcript
    assert t.label == "web (compose)" and t.compose.mode == "exec"
    assert t.target.kind in ("windows", "posix")
    assert Path(t.process.cwd) == sample  # the compose project


def test_run_tests_follows_project_json_and_runs_a_new_container(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    _needs_webview()
    _terminal_settings(u3k)
    (sample / ".untitled").mkdir()
    (sample / ".untitled" / "project.json").write_text(
        json.dumps({"docker": {"service": "worker", "test_command": "pytest -q tests"}}),
        encoding="utf-8",
    )
    ready_docker(fake, sample)  # worker: exited → compose run --rm
    fake.put("compose run --rm -w /app worker pytest -q tests", {"stdout": "3 passed\n"})
    open_project(u3k, sample)
    u3k.run_command("docker.run_tests")  # checks Docker by itself (the pane is hidden)
    term = u3k.ext.get("terminal")
    assert pump(lambda: term.current() is not None, timeout=15)
    t = term.current()
    assert pump(lambda: t.state == "exited", timeout=20), (t.state, t.error)
    assert "3 passed" in t.process.transcript
    assert t.label == "worker: pytest -q tests" and t.compose.mode == "run"
    assert t.id in term.terminals  # kept open: the output stays readable


def test_compose_profile_from_the_terminal_picker(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    """The compose profile is an ordinary terminal profile: New Terminal… → Compose Shell."""
    _needs_webview()
    _terminal_settings(u3k)
    ready_docker(fake, sample)
    # web runs: exec, in the project folder (no file open)
    key = " ".join(["compose", "exec", "-w", "/app", "web", *SHELL_FALLBACK])
    fake.put(key, {"stdout": "picked\n"})
    open_project(u3k, sample)
    term = u3k.ext.get("terminal")
    t = term.new_terminal("compose")
    assert pump(lambda: t.state == "exited", timeout=20), (t.state, t.error)
    assert "picked" in t.process.transcript and t.compose.service == "web"


def test_compose_profile_without_a_compose_file_fails_readably(
    u3k: Any, docker: Any, tmp_path: Path
) -> None:
    _needs_webview()
    _terminal_settings(u3k)
    plain = tmp_path / "plain"
    plain.mkdir()
    open_project(u3k, plain)
    t = u3k.ext.get("terminal").new_terminal("compose")
    assert pump(lambda: t.state == "failed", timeout=15)
    assert "no compose file" in (t.error or "")


SPLIT = Path(__file__).resolve().parents[1] / "fixtures" / "docker_split"


def _split_project(tmp_path: Path, docker_cfg: dict[str, Any]) -> Path:
    """The fixture's shape: ``deploy/`` (compose + env file) next to the code ``shop/``."""
    base = tmp_path / "split"
    shutil.copytree(SPLIT / "deploy", base / "deploy")
    shutil.copytree(SAMPLE, base / "shop")
    root = normalize_path(base / "shop")
    (root / ".untitled").mkdir()
    (root / ".untitled" / "project.json").write_text(
        json.dumps({"docker": docker_cfg}), encoding="utf-8"
    )
    return root


def _compose_head(call: list[str]) -> list[str]:
    """compose's own options of a recorded call (before the subcommand)."""
    out: list[str] = []
    rest = call[1:]
    while len(rest) >= 2 and rest[0].startswith("-"):
        out += rest[:2]
        rest = rest[2:]
    return out


def test_compose_files_in_a_separate_folder(
    u3k: Any, docker: Any, fake: Fake, tmp_path: Path
) -> None:
    """The compose file (and an env file) live next to the project, as in a separate
    deployment repository; every compose call names them, the bind mount maps the project."""
    root = _split_project(
        tmp_path,
        {
            "compose_files": ["../deploy/docker-compose.yml"],
            "env_files": ["../deploy/web.env"],
            "project_name": "stack",
            "service": "web",
        },
    )
    ready_docker(fake, root)
    open_project(u3k, root)
    st = show(u3k, docker)
    assert st.state == "ready", st.problem
    deploy = root.parent / "deploy"
    compose = [c for c in fake.calls() if c[:1] == ["compose"] and "version" not in c]
    assert compose
    for call in compose:
        assert _compose_head(call) == [
            "-f",
            str(deploy / "docker-compose.yml"),
            "--env-file",
            str(deploy / "web.env"),
            "-p",
            "stack",
        ]
    from untitled3000.core.docker import ContainerMapper

    web = st.project.service("web")
    mapper = ContainerMapper.for_service(web, st.cli.place)
    assert mapper.to_container(root / "catalog" / "views.py") == "/app/catalog/views.py"


def test_configured_compose_file_missing_is_explained(
    u3k: Any, docker: Any, fake: Fake, tmp_path: Path
) -> None:
    root = _split_project(tmp_path, {"compose_files": ["../elsewhere/compose.yaml"]})
    open_project(u3k, root)
    st = show(u3k, docker)
    assert st.state == "no_compose"
    assert "was not found" in docker.pane.headline.GetLabel()
    assert "elsewhere" in docker.pane.details.GetLabel()
    assert fake.calls() == []


def test_project_json_changes_apply_at_once(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    """Saving .untitled/project.json in the editor (or changing it on disk) re-reads the
    Docker options right away: Run Tests then uses the new service."""
    ready_docker(fake, sample)
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.ready and st.config.service == ""
    cfg = sample / ".untitled" / "project.json"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text(json.dumps({"docker": {"service": "worker"}}), encoding="utf-8")
    u3k.app.on_file_saved(cfg)  # what saving the tab does
    assert pump(lambda: st.ready and st.config.service == "worker", timeout=15)
    # changed outside the editor: the file watcher reports it
    cfg.write_text(json.dumps({"docker": {"service": "web", "test_command": "pytest -x"}}), "utf-8")
    assert pump(lambda: st.ready and st.config.test_command == "pytest -x", timeout=20)
    assert st.config.service == "web"


def test_configure_project_creates_project_json_from_compose(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    from untitled3000.core import jsonc

    ready_docker(fake, sample)
    open_project(u3k, sample)
    cfg = sample / ".untitled" / "project.json"
    assert not cfg.exists()
    u3k.run_command("docker.configure_project")
    assert pump(lambda: u3k.find_view(cfg) is not None, timeout=15)
    text = cfg.read_text(encoding="utf-8")
    assert "services in the compose file: web, worker" in text
    data = jsonc.loads(text)
    # web and worker both build: the first candidate; the sample has pytest.ini
    assert data == {"docker": {"service": "web", "test_command": "pytest"}}
    assert "\r\n" not in text
    # it exists now: the command only opens it, never overwrites
    cfg.write_text('{"docker": {"service": "worker"}}', encoding="utf-8")
    u3k.run_command("docker.configure_project")
    pump(lambda: False, timeout=0.5)
    assert cfg.read_text(encoding="utf-8") == '{"docker": {"service": "worker"}}'


def _status(u3k: Any) -> str:
    from untitled3000.ui.main_frame import SB_MESSAGE

    return u3k.status.GetStatusText(SB_MESSAGE)


def _caret_line(view: Any) -> str:
    return view.GetLine(view.GetCurrentLine())


MINE = '// my project\n{\n    "name": "shop", // the title\n    "exclude": ["dist"]\n}\n'


def test_configure_project_adds_the_docker_section_on_disk(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    """project.json without "docker", not open: the section is added on disk (the user's
    comments and indentation kept), the file opens at it and applies at once."""
    from untitled3000.core import jsonc

    ready_docker(fake, sample)
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert st.ready and st.config.service == ""
    cfg = sample / ".untitled" / "project.json"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_bytes(MINE.replace("\n", "\r\n").encode())
    u3k.run_command("docker.configure_project")
    assert pump(lambda: u3k.find_view(cfg) is not None, timeout=15)
    raw = cfg.read_bytes().decode()
    assert raw.startswith('// my project\r\n{\r\n    "name": "shop", // the title\r\n')
    assert "\n" not in raw.replace("\r\n", "")  # its line endings
    assert '\r\n    "docker": {\r\n        // services in the compose file: web, worker' in raw
    data = jsonc.loads(raw)
    assert data["name"] == "shop" and data["docker"] == {"service": "web", "test_command": "pytest"}
    view = u3k.find_view(cfg)
    assert pump(lambda: _caret_line(view).lstrip().startswith('"docker": {'))
    assert pump(lambda: st.ready and st.config.service == "web", timeout=15)  # applied
    # again: it has the section now — only opened there, never changed
    view.GotoPos(0)
    u3k.run_command("docker.configure_project")
    assert pump(lambda: _caret_line(view).lstrip().startswith('"docker": {'))
    assert cfg.read_bytes().decode() == raw


def test_configure_project_edits_the_open_file_as_one_undo_step(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    from untitled3000.core import jsonc

    ready_docker(fake, sample)
    open_project(u3k, sample)
    cfg = sample / ".untitled" / "project.json"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_bytes(MINE.encode())
    u3k.open_file(cfg)
    assert pump(lambda: u3k.find_view(cfg) is not None, timeout=10)
    view = u3k.find_view(cfg)
    view.GotoPos(0)
    view.AddText("// unsaved\n")  # the tab's text counts, not the disk
    before = view.GetText()
    u3k.run_command("docker.configure_project")
    assert pump(lambda: '"docker": {' in view.GetText(), timeout=15)
    text = view.GetText()
    assert text.startswith("// unsaved\n// my project\n")
    assert jsonc.loads(text)["docker"] == {"service": "web", "test_command": "pytest"}
    assert _caret_line(view).lstrip().startswith('"docker": {')
    assert cfg.read_bytes() == MINE.encode()  # the disk waits for Save
    assert view.GetModify() and "save" in _status(u3k)
    view.Undo()
    assert view.GetText() == before


def test_configure_project_leaves_a_broken_file_alone(
    u3k: Any, docker: Any, fake: Fake, sample: Path
) -> None:
    ready_docker(fake, sample)
    open_project(u3k, sample)
    cfg = sample / ".untitled" / "project.json"
    cfg.parent.mkdir(exist_ok=True)
    broken = '{\n  "name": "shop"\n  "exclude": []\n}\n'
    cfg.write_bytes(broken.encode())
    u3k.run_command("docker.configure_project")
    assert pump(lambda: u3k.find_view(cfg) is not None, timeout=15)
    view = u3k.find_view(cfg)
    assert pump(lambda: view.GetCurrentLine() == 2)  # at the error
    assert "syntax error" in _status(u3k)
    assert cfg.read_bytes() == broken.encode()
    assert view.GetText() == broken


def test_open_project_settings_without_docker(u3k: Any, tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    open_project(u3k, plain)
    cfg = normalize_path(plain) / ".untitled" / "project.json"
    u3k.run_command("project.open_settings")
    assert pump(lambda: u3k.find_view(cfg) is not None, timeout=15)
    text = cfg.read_text(encoding="utf-8")
    assert '// "exclude"' in text and '// "docker"' in text


def test_window_close_stops_everything(u3k: Any, docker: Any, fake: Fake, sample: Path) -> None:
    ready_docker(fake, sample)
    open_project(u3k, sample)
    st = show(u3k, docker)
    assert pump(docker.events_live, timeout=5)
    docker.close()
    assert docker.closed and st.events is None
