"""Plugin backends against the fixture plugin's real backend process (``plugin_fixtures/
backend_demo``): the runner, the protocol, timeouts / cancellation, progress, the stdout
guard, crashes and restarts, stopping (process tree killed). No wx: the service is driven
directly on a real AsyncRuntime; plugin callbacks are recorded instead of dispatched."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from untitled3000 import api
from untitled3000.api import backend as B
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.plugin_backend import BackendRequest
from untitled3000.services.plugin_backend import (
    BackendKey,
    Launch,
    PluginBackend,
    PluginBackends,
    StartError,
    backend_environ,
    local_launch,
    plugin_interpreter,
    project_interpreter,
    runner_dir,
)

FIXTURE = Path(__file__).resolve().parents[1] / "plugin_fixtures" / "backend_demo"
TIMEOUT = 30


def wait_until(pred: Callable[[], bool], timeout: float = TIMEOUT) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,  # bytes: tasklist speaks the console's code page
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout
        return f" {pid} ".encode() in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class Recorder:
    """Stands in for the GUI glue: plugin callbacks, the Plugins log, "given up"."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.logs: list[tuple[str, str]] = []
        self.gave_up: list[str] = []

    def call(self, what: str, fn: Callable[..., Any], *args: Any) -> None:
        with self.lock:
            self.calls.append((what, args))
        fn(*args)

    def log(self, level: str, message: str) -> None:
        with self.lock:
            self.logs.append((level, message))

    def give_up(self, _b: PluginBackend, message: str) -> None:
        self.gave_up.append(message)

    def log_text(self) -> str:
        with self.lock:
            return "\n".join(m for _l, m in self.logs)


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime("test-backends").start()
    yield rt
    rt.shutdown()


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


Factory = Callable[..., PluginBackend]


@pytest.fixture
def make(runtime: AsyncRuntime, rec: Recorder) -> Iterator[Factory]:
    made: list[PluginBackend] = []

    def factory(
        *,
        args: tuple[str, ...] = (),
        restart: bool = True,
        env: dict[str, str] | None = None,
        resolve: Callable[[], Any] | None = None,
        cwd: Path | None = None,
        name: str = "main",
    ) -> PluginBackend:
        req = BackendRequest(name, "backend.server", "plugin", args, restart)

        async def default_resolve() -> Launch:
            return local_launch(
                sys.executable, FIXTURE, req, cwd=cwd, base_env={**os.environ, **(env or {})}
            )

        b = PluginBackend(
            BackendKey("backend_demo", name),
            req,
            resolve or default_resolve,
            runtime,
            call=rec.call,
            log_fn=rec.log,
            on_gave_up=rec.give_up,
            grace=1.0,
        )
        made.append(b)
        return b

    yield factory
    for b in made:
        f = b.close()
        if f is not None:
            f.result(TIMEOUT)


def run(runtime: AsyncRuntime, coro: Any, timeout: float = TIMEOUT) -> Any:
    return runtime.submit(coro).result(timeout)


# -- the basics ----------------------------------------------------------------------------
def test_lazy_start_echo_and_ready_info(runtime: AsyncRuntime, make: Factory) -> None:
    b = make(args=("--x", "y z"), cwd=FIXTURE)
    states: list[str] = []
    b.on_state(states.append)
    assert b.state == "stopped" and not b.running
    assert run(runtime, b.request("echo", {"text": "zażółć"})) == {"text": "zażółć"}
    assert b.state == "ready"
    assert states == ["starting", "ready"]
    assert b.info["python"] == sys.version.split()[0]
    assert "echo" in b.info["methods"]
    got = run(runtime, b.request("args"))
    assert got["args"] == ["--x", "y z"] and got["name"] == "main"
    assert Path(got["cwd"]) == FIXTURE
    assert run(runtime, b.request("calls_so_far")) == 1  # the same process


def test_paths_of_a_local_backend(runtime: AsyncRuntime, make: Factory) -> None:
    b = make(cwd=FIXTURE)
    assert b.local_path("x.py") is None and b.remote_path(FIXTURE) is None  # not started
    run(runtime, b.request("echo", 1))
    assert b.local_path("backend/server.py") == FIXTURE / "backend" / "server.py"
    assert b.local_path(str(FIXTURE / "a" / ".." / "b.py")) == FIXTURE / "b.py"
    assert b.remote_path(FIXTURE / "b.py") == str(FIXTURE / "b.py")
    assert b.local_path("") is None
    with pytest.raises(TypeError):
        b.local_path(FIXTURE)  # type: ignore[arg-type]


def test_request_from_another_loop(runtime: AsyncRuntime, make: Factory) -> None:
    b = make()
    assert asyncio.run(b.request("echo", [1, 2])) == [1, 2]


def test_handler_errors(runtime: AsyncRuntime, make: Factory) -> None:
    b = make()
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("boom"))
    assert e.value.code == B.HANDLER_ERROR
    assert e.value.message == "ValueError: bad value"
    assert e.value.data["type"] == "ValueError"
    assert "raise ValueError" in e.value.data["traceback"]
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("custom_error"))
    assert (e.value.code, e.value.message, e.value.data) == (42, "custom", {"x": 1})
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("no_such_method"))
    assert e.value.code == B.METHOD_NOT_FOUND
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("not_json"))
    assert e.value.code == B.HANDLER_ERROR and "not JSON" in e.value.message
    assert run(runtime, b.request("echo", 5)) == 5  # still running


def test_bad_arguments(runtime: AsyncRuntime, make: Factory) -> None:
    b = make()
    with pytest.raises(ValueError, match="belong to the protocol"):
        run(runtime, b.request("$/shutdown"))
    with pytest.raises(TypeError):
        run(runtime, b.request(""))
    with pytest.raises(ValueError):
        run(runtime, b.request("echo", timeout=0))
    with pytest.raises(TypeError):
        run(runtime, b.request("echo", {1, 2}))  # not JSON
    assert run(runtime, b.request("echo", 1)) == 1


# -- timeouts, cancellation, progress -------------------------------------------------------
@pytest.mark.parametrize(
    ("method", "note"), [("slow", "slow_cancelled"), ("slow_sync", "slow_sync_cancelled")]
)
def test_timeout_cancels_in_the_backend(
    runtime: AsyncRuntime, make: Factory, method: str, note: str
) -> None:
    b = make()
    seen: list[Any] = []
    b.on_notification(note, seen.append)
    run(runtime, b.request("echo", 0))  # started (the timeout is not spent on starting)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        run(runtime, b.request(method, {"seconds": 20}, timeout=0.3))
    assert time.monotonic() - t0 < 5
    wait_until(lambda: seen == [{"seconds": 20}], 10)
    assert run(runtime, b.request("echo", "after")) == "after"


def test_cancelling_the_awaiting_task_cancels_the_request(
    runtime: AsyncRuntime, make: Factory
) -> None:
    b = make()
    seen: list[Any] = []
    b.on_notification("slow_cancelled", seen.append)
    run(runtime, b.request("echo", 0))
    fut = runtime.submit(b.request("slow", {"seconds": 20}))
    time.sleep(0.3)
    fut.cancel()
    wait_until(lambda: len(seen) == 1, 10)


def test_cancel_all(runtime: AsyncRuntime, make: Factory) -> None:
    b = make()
    run(runtime, b.request("echo", 0))
    futs = [runtime.submit(b.request("slow", {"seconds": 20})) for _ in range(3)]
    time.sleep(0.3)
    b.cancel_all()
    for f in futs:
        with pytest.raises(api.BackendError) as e:
            f.result(10)
        assert e.value.code == B.REQUEST_CANCELLED
    assert run(runtime, b.request("echo", 1)) == 1


@pytest.mark.parametrize("method", ["stream", "stream_sync"])
def test_progress_comes_before_the_result(
    runtime: AsyncRuntime, make: Factory, rec: Recorder, method: str
) -> None:
    b = make()
    got: list[Any] = []

    async def go() -> Any:
        result = await b.request(method, {"n": 50}, on_progress=got.append)
        got.append(("result", result))

    run(runtime, go())
    expected = [{"i": i} for i in range(50)] if method == "stream" else list(range(50))
    assert got == [*expected, ("result", 50)]
    assert all(what == "progress callback" for what, _ in rec.calls)


# -- stdout guard, notifications, log -------------------------------------------------------
def test_stdout_is_reserved_for_the_protocol(
    runtime: AsyncRuntime, make: Factory, rec: Recorder
) -> None:
    b = make()
    assert run(runtime, b.request("noisy")) == "still framed"
    for text in ("printed to stdout", "written to sys.stdout", "written to fd 1", "a log line"):
        wait_until(lambda text=text: text in rec.log_text(), 10)
    wait_until(lambda: "child stdout" in rec.log_text(), 10)
    assert run(runtime, b.request("echo", "ok")) == "ok"


def test_notify_starts_the_backend_and_notifications_arrive(
    runtime: AsyncRuntime, make: Factory
) -> None:
    b = make()
    pongs: list[Any] = []
    d = b.on_notification("pong", pongs.append)
    b.notify("ping", [1])
    wait_until(lambda: pongs == [[1]])
    d.dispose()
    b.notify("ping", [2])
    assert run(runtime, b.request("echo", 0)) == 0
    time.sleep(0.2)
    assert pongs == [[1]]


# -- failures ------------------------------------------------------------------------------
def test_resolve_failure_is_a_clear_start_error(runtime: AsyncRuntime, make: Factory) -> None:
    async def resolve() -> Launch:
        raise StartError("the plugin's Python environment is not ready")

    b = make(resolve=resolve)
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("echo", 1))
    assert e.value.code == B.START_FAILED
    assert "environment is not ready" in e.value.message
    assert b.state == "crashed" and not b.gave_up


def test_setup_failure(runtime: AsyncRuntime, make: Factory, rec: Recorder) -> None:
    b = make(env={"U3K_TEST_BACKEND_SETUP_FAIL": "1"})
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("echo", 1))
    assert e.value.code == B.START_FAILED
    assert "exited during startup (code 3)" in e.value.message
    assert "ImportError" in e.value.message
    assert b.state == "crashed"
    time.sleep(1.0)
    assert b.state == "crashed" and not b.running  # a failed start is not restarted by itself


def test_crash_restarts_then_gives_up(runtime: AsyncRuntime, make: Factory, rec: Recorder) -> None:
    b = make()
    states: list[str] = []
    b.on_state(states.append)
    pid1 = run(runtime, b.request("pid"))
    with pytest.raises(api.BackendCrashed) as e:
        run(runtime, b.request("crash", {"code": 7}))
    assert e.value.code == B.BACKEND_CRASHED
    assert "code 7" in e.value.message and "about to crash" in str(e.value.data)
    wait_until(lambda: b.state == "ready")  # restarted after 0.5 s, by itself
    pid2 = run(runtime, b.request("pid"))
    assert pid2 != pid1
    with pytest.raises(api.BackendCrashed):
        run(runtime, b.request("crash"))
    wait_until(lambda: b.state == "ready")
    with pytest.raises(api.BackendCrashed):
        run(runtime, b.request("crash"))
    wait_until(lambda: bool(rec.gave_up))
    assert b.gave_up and b.state == "crashed"
    assert states[:3] == ["starting", "ready", "crashed"]
    with pytest.raises(api.BackendCrashed, match="given up"):
        run(runtime, b.request("echo", 1))
    b.restart().result(TIMEOUT)  # Plugins: Restart Plugin Backend
    assert not b.gave_up
    assert run(runtime, b.request("echo", 2)) == 2


def test_no_restart_when_asked_not_to(runtime: AsyncRuntime, make: Factory) -> None:
    b = make(restart=False)
    run(runtime, b.request("echo", 1))
    with pytest.raises(api.BackendCrashed):
        run(runtime, b.request("crash"))
    time.sleep(1.0)
    assert b.state == "crashed" and not b.running
    assert run(runtime, b.request("echo", 3)) == 3  # the next request starts it again


# -- stopping ------------------------------------------------------------------------------
def test_stop_kills_the_process_tree(runtime: AsyncRuntime, make: Factory, rec: Recorder) -> None:
    b = make()
    pid = run(runtime, b.request("pid"))
    child = run(runtime, b.request("spawn_child"))
    assert alive(pid) and alive(child)
    pending = runtime.submit(b.request("slow", {"seconds": 30}))
    time.sleep(0.2)
    run(runtime, b.stop())
    assert b.state == "stopped" and not b.running
    with pytest.raises(api.BackendError) as e:
        pending.result(5)
    assert e.value.code == B.BACKEND_STOPPED
    wait_until(lambda: not alive(pid), 10)
    wait_until(lambda: not alive(child), 10)
    assert "shutting down" in rec.log_text()  # on_shutdown ran ($/shutdown, not a kill)
    assert run(runtime, b.request("echo", 1)) == 1  # a later request starts it again


def test_close_stops_and_refuses(runtime: AsyncRuntime, make: Factory) -> None:
    b = make()
    states: list[str] = []
    b.on_state(states.append)
    pid = run(runtime, b.request("pid"))
    f = b.close()
    assert f is not None
    f.result(TIMEOUT)
    assert b.close() is None
    wait_until(lambda: not alive(pid), 10)
    assert states == ["starting", "ready"]  # no callbacks after the plugin stopped
    with pytest.raises(api.BackendError) as e:
        run(runtime, b.request("echo", 1))
    assert e.value.code == B.BACKEND_STOPPED


def test_manager_close_all(runtime: AsyncRuntime, make: Factory) -> None:
    mgr = PluginBackends()
    a, b = make(name="a"), make(name="b")
    mgr.add(a)
    mgr.add(b)
    pids = [run(runtime, x.request("pid")) for x in (a, b)]
    assert mgr.get(BackendKey("backend_demo", "a")) is a
    assert mgr.of_plugin("backend_demo") == [a, b]
    mgr.close_all()
    assert mgr.all() == [] and a.closed and b.closed
    for pid in pids:
        wait_until(lambda pid=pid: not alive(pid), 10)


# -- launching -------------------------------------------------------------------------------
def test_local_launch_and_environment(tmp_path: Path) -> None:
    req = BackendRequest("main", "backend.server", "plugin", ("a",), True)
    venv = tmp_path / "venv"
    bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
    bin_dir.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    exe = bin_dir / ("python.exe" if os.name == "nt" else "python")
    exe.write_text("", encoding="utf-8")
    base = {"PATH": "/usr/bin", "PYTHONPATH": "/evil", "VIRTUAL_ENV": "/editor/.venv", "X": "1"}
    launch = local_launch(str(exe), tmp_path / "plug", req, cwd=tmp_path, base_env=base)
    assert launch.argv[:2] == (str(exe), str(runner_dir()))
    assert launch.argv[-2:] == ("--", "a")
    assert launch.cwd == str(tmp_path)
    env = dict(launch.env or {})
    assert "PYTHONPATH" not in env and env["X"] == "1"
    assert env["VIRTUAL_ENV"] == str(venv)
    assert env["PATH"].split(os.pathsep)[0] == str(bin_dir)
    assert env["PYTHONIOENCODING"] == "utf-8"
    plain = backend_environ("/usr/bin/python3", {"VIRTUAL_ENV": "/e", "Path": "/b"})
    assert "VIRTUAL_ENV" not in plain and plain["Path"] == "/b"


def test_runner_folder_is_runnable() -> None:
    d = runner_dir()
    assert (d / "__main__.py").is_file()
    assert d.name == "backend_runtime"


def test_project_interpreter(tmp_path: Path) -> None:
    with pytest.raises(StartError, match="no project is open"):
        project_interpreter(None)
    with pytest.raises(StartError, match="no project Python"):
        project_interpreter(tmp_path)
    venv = tmp_path / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    venv.mkdir(parents=True)
    exe = venv / ("python.exe" if os.name == "nt" else "python")
    exe.write_text("", encoding="utf-8")
    assert project_interpreter(tmp_path) == str(exe)
    with pytest.raises(StartError, match="not found"):
        project_interpreter(tmp_path, "envs/missing")
    assert project_interpreter(tmp_path, {"interpreter": ".venv"}) == str(exe)
    with pytest.raises(StartError, match="not on PATH"):
        project_interpreter(tmp_path, "no-such-python-here", search_path=str(tmp_path / "x"))


def test_plugin_interpreter(tmp_path: Path) -> None:
    with pytest.raises(StartError, match="not ready"):
        plugin_interpreter("plugin", False, None)
    assert plugin_interpreter("plugin", True, tmp_path / "python") == str(tmp_path / "python")
    assert plugin_interpreter("none", True, None) == sys.executable  # from source


def test_runner_is_stdlib_only_python_310() -> None:
    """The runner runs in a foreign Python: 3.10 syntax, nothing of the editor imported."""
    import ast
    import importlib

    for f in sorted(runner_dir().glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"), feature_version=(3, 10))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{f.name}: relative import"
                names = [node.module or ""]
            else:
                continue
            for n in names:
                assert n.split(".")[0] in sys.stdlib_module_names, f"{f.name} imports {n}"
    rt = importlib.import_module("untitled3000.api.backend_runtime.__main__")
    for code in ("METHOD_NOT_FOUND", "HANDLER_ERROR", "REQUEST_CANCELLED"):
        assert getattr(rt, code) == getattr(B, code)
