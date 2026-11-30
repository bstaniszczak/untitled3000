"""End-to-end against the real lldb-dap with a program compiled by clang (skipped when
clang++ or lldb-dap is missing).

The programs are built once per module into a temp folder with ``clang++ -g -O0`` (on
Windows: the MSVC target, i.e. CodeView debug info in a PDB, what CMake + clang produce by
default). On Windows LLVM's lldb needs ``python310.dll`` (``docs/dev/debugger.md``): the
tests use the adapter's own lookup, then ``U3K_TEST_LLDB_PYTHON_DIR``, and skip when neither
finds it. On macOS the tests that run a program under the debugger skip when Developer Mode is
off (``DevToolsSecurity -status``: lldb-dap could not launch or attach, they would time out).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from dap_helpers import Recorder, wait_until
from tests.lldb_helpers import skip_unless_debugging_allowed

from untitled3000.core import toolchain
from untitled3000.core.breakpoints import BreakpointStore
from untitled3000.core.launch import LaunchConfig, LaunchError, LaunchVariables
from untitled3000.services.dap.config import DebugSettings
from untitled3000.services.dap.events import (
    BreakpointStatusEvent,
    ExitedEvent,
    OutputEvent,
    SessionStateEvent,
    StoppedEvent,
)
from untitled3000.services.dap.manager import DebugManager

IS_WINDOWS = sys.platform == "win32"
TIMEOUT = 30.0
EXE = ".exe" if IS_WINDOWS else ""

type MakeManager = Callable[..., DebugManager]

APP = """\
#include <cstdio>
#include <string>

struct Point {
    int x;
    int y;
};

static int scale(int v, int k) {
    int r = v * k;
    return r;
}

int main(int argc, char** argv) {
    std::string label = "zazolc";
    Point p{3, 4};
    int total = 0;
    for (int i = 0; i < 5; ++i) {
        total += scale(i, p.x);
    }
    std::printf("total=%d argc=%d %s\\n", total, argc, label.c_str());
    return total == 30 ? 7 : 1;
}
"""
# 0-based lines in APP
LINE_SCALE_BODY = 9  # int r = v * k;
LINE_LOOP_BODY = 18  # total += scale(i, p.x);
LINE_PRINTF = 20

WAITER = """\
#include <chrono>
#include <cstdio>
#include <thread>

int main() {
    volatile long counter = 0;
    for (int i = 0; i < 1200; ++i) {
        counter = counter + 1;
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    std::printf("done %ld\\n", counter);
    return 0;
}
"""
LINE_WAITER_BODY = 7  # counter = counter + 1;


def _python_dir(lldb_dap: str) -> str:
    """'' when lldb-dap finds its Python DLL by itself, else a folder that has it."""
    if not IS_WINDOWS:
        return ""
    dll = toolchain.python_dll_needed(Path(lldb_dap).parent)
    if dll is None:
        return ""
    found, _on_path = toolchain.find_dll_dir(dll)
    if found is not None:
        return ""
    extra = os.environ.get("U3K_TEST_LLDB_PYTHON_DIR")
    if extra and (Path(extra) / dll).is_file():
        return extra
    pytest.skip(f"lldb-dap needs {dll}, not found (set U3K_TEST_LLDB_PYTHON_DIR)")


@pytest.fixture(scope="module")
def tools(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, DebugSettings]:
    clang = shutil.which("clang++") or toolchain.find_program(
        "clang++", extra_dirs=toolchain.llvm_bin_dirs()
    )
    lldb_dap = toolchain.find_program("lldb-dap", extra_dirs=toolchain.llvm_bin_dirs())
    if clang is None or lldb_dap is None:
        pytest.skip("clang++ / lldb-dap not installed")
    root = tmp_path_factory.mktemp("cppdbg")
    for name, text in (("app.cpp", APP), ("waiter.cpp", WAITER)):
        (root / name).write_text(text, encoding="utf-8")
        out = root / (Path(name).stem + EXE)
        r = subprocess.run(
            [clang, "-g", "-O0", name, "-o", out.name],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if r.returncode != 0:
            pytest.skip(f"clang++ cannot build a test program: {r.stderr[-500:]}")
    settings = DebugSettings(
        adapter_timeout_s=TIMEOUT,
        request_timeout_s=TIMEOUT,
        lldb_python_dir=_python_dir(lldb_dap),
    )
    return root, settings


pytestmark = pytest.mark.dap_integration


@pytest.fixture
def debugging_allowed() -> None:
    """For the tests that stop a program in the debugger (not noDebug runs, not errors)."""
    skip_unless_debugging_allowed()


def _start(m: DebugManager, root: Path, store: BreakpointStore, config: LaunchConfig) -> int:
    m.set_all_breakpoints(store.snapshot())
    return m.start(config, LaunchVariables(str(root), None)).result(TIMEOUT)


def _output(rec: Recorder, sid: int) -> str:
    return "".join(e.output for e in rec.of(OutputEvent) if e.session_id == sid)


@pytest.mark.usefixtures("debugging_allowed")
def test_breakpoint_variables_evaluate_step_exit_code(
    make_manager: MakeManager, recorder: Recorder, tools: tuple[Path, DebugSettings]
) -> None:
    root, settings = tools
    src = str(root / "app.cpp")
    m = make_manager(settings=settings, root=root)
    store = BreakpointStore()
    bp = store.add(src, LINE_SCALE_BODY)
    t0 = time.perf_counter()
    cfg = LaunchConfig(
        "app", type="lldb-dap", program="${workspaceFolder}/app", args=("one", "two")
    )
    sid = _start(m, root, store, cfg)
    st = recorder.wait(BreakpointStatusEvent, lambda e: e.statuses[0].verified, TIMEOUT)
    assert st.statuses[0].id == bp.id and st.statuses[0].line == LINE_SCALE_BODY
    stopped = recorder.wait(StoppedEvent, timeout=TIMEOUT)
    t_stop = time.perf_counter() - t0
    assert stopped.reason == "breakpoint" and stopped.hit_breakpoint_ids == (bp.id,)

    page = m.stack_trace().result(TIMEOUT)
    top, caller = page.frames[0], page.frames[1]
    assert "scale" in top.name and top.line == LINE_SCALE_BODY
    assert top.path is not None and os.path.samefile(top.path, src)
    assert "main" in caller.name and caller.line == LINE_LOOP_BODY
    scopes = m.scopes(top.id).result(TIMEOUT)
    local = next(s for s in scopes if s.presentation_hint == "locals" or s.name == "Locals")
    variables = {v.name: v for v in m.variables(local.variables_reference).result(TIMEOUT)}
    assert variables["v"].value == "0" and variables["k"].value == "3"
    assert variables["v"].type == "int"
    r = m.evaluate("v * 10 + k", top.id, "watch").result(TIMEOUT)
    assert r.result.endswith("3") and r.type == "int"
    # the caller's frame: a struct with children, a std::string summary
    main_vars = {
        v.name: v
        for s in m.scopes(caller.id).result(TIMEOUT)
        if s.presentation_hint == "locals" or s.name == "Locals"
        for v in m.variables(s.variables_reference).result(TIMEOUT)
    }
    assert '"zazolc"' in main_vars["label"].value
    p_children = {
        c.name: c.value for c in m.variables(main_vars["p"].variables_reference).result(TIMEOUT)
    }
    assert p_children == {"x": "3", "y": "4"}
    # an lldb command in the debug console (backtick prefix)
    bt = m.evaluate("`bt 1", top.id, "repl").result(TIMEOUT)
    assert "scale" in bt.result

    t1 = time.perf_counter()
    m.next().result(TIMEOUT)
    assert recorder.wait(StoppedEvent, timeout=TIMEOUT).reason == "step"
    t_step = time.perf_counter() - t1
    assert m.stack_trace(levels=1).result(TIMEOUT).frames[0].line == LINE_SCALE_BODY + 1
    m.step_out().result(TIMEOUT)
    recorder.wait(StoppedEvent, timeout=TIMEOUT)
    assert "main" in m.stack_trace(levels=1).result(TIMEOUT).frames[0].name

    m.set_breakpoints(src, [])
    m.continue_().result(TIMEOUT)
    assert recorder.wait(ExitedEvent, timeout=TIMEOUT).exit_code == 7
    end = recorder.wait(SessionStateEvent, lambda e: e.state == "terminated", timeout=TIMEOUT)
    assert end.exit_code == 7 and not end.error
    assert "total=30 argc=3 zazolc" in _output(recorder, sid)
    print(f"\n[lldb-dap] stopped at breakpoint {t_stop:.2f}s, step {t_step * 1000:.0f} ms")


@pytest.mark.usefixtures("debugging_allowed")
def test_conditional_breakpoint_and_logpoint(
    make_manager: MakeManager, recorder: Recorder, tools: tuple[Path, DebugSettings]
) -> None:
    root, settings = tools
    src = str(root / "app.cpp")
    m = make_manager(settings=settings, root=root)
    store = BreakpointStore()
    store.add(src, LINE_SCALE_BODY, condition="v == 3")
    store.add(src, LINE_PRINTF, log_message="total is {total}")
    sid = _start(m, root, store, LaunchConfig("cond", type="lldb-dap", program=str(root / "app")))
    recorder.wait(StoppedEvent, timeout=TIMEOUT)
    top = m.stack_trace(levels=1).result(TIMEOUT).frames[0]
    assert m.evaluate("v", top.id, "watch").result(TIMEOUT).result.endswith("3")
    m.continue_().result(TIMEOUT)
    recorder.wait(SessionStateEvent, lambda e: e.state == "terminated", timeout=TIMEOUT)
    assert "total is 30" in _output(recorder, sid)


def test_run_without_debugging_ignores_breakpoints(
    make_manager: MakeManager, recorder: Recorder, tools: tuple[Path, DebugSettings]
) -> None:
    root, settings = tools
    m = make_manager(settings=settings, root=root)
    store = BreakpointStore()
    store.add(str(root / "app.cpp"), LINE_SCALE_BODY)
    cfg = LaunchConfig(
        "nodebug", type="lldb-dap", program=str(root / "app"), extra={"noDebug": True}
    )
    sid = _start(m, root, store, cfg)
    end = recorder.wait(SessionStateEvent, lambda e: e.state == "terminated", timeout=TIMEOUT)
    assert end.exit_code == 7
    assert not recorder.of(StoppedEvent)
    assert "total=30" in _output(recorder, sid)


@pytest.mark.usefixtures("debugging_allowed")
def test_stop_on_entry_and_terminate(
    make_manager: MakeManager, recorder: Recorder, tools: tuple[Path, DebugSettings]
) -> None:
    root, settings = tools
    m = make_manager(settings=settings, root=root)
    cfg = LaunchConfig(
        "entry", type="lldb-dap", program=str(root / ("waiter" + EXE)), stop_on_entry=True
    )
    _start(m, root, BreakpointStore(), cfg)
    stopped = recorder.wait(StoppedEvent, timeout=TIMEOUT)
    assert stopped.reason in ("entry", "exception", "breakpoint", "signal")
    info = m.active_session()
    assert info is not None and info.debuggee_pid
    pid = info.debuggee_pid
    m.terminate().result(TIMEOUT)
    recorder.wait(SessionStateEvent, lambda e: e.state == "terminated", timeout=TIMEOUT)
    wait_until(lambda: not _alive(pid), 10)


def _alive(pid: int) -> bool:
    if IS_WINDOWS:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@pytest.mark.usefixtures("debugging_allowed")
def test_attach_by_pid_then_detach(
    make_manager: MakeManager, recorder: Recorder, tools: tuple[Path, DebugSettings]
) -> None:
    root, settings = tools
    proc = subprocess.Popen([str(root / ("waiter" + EXE))], stdout=subprocess.DEVNULL)
    try:
        time.sleep(0.3)
        m = make_manager(settings=settings, root=root)
        store = BreakpointStore()
        store.add(str(root / "waiter.cpp"), LINE_WAITER_BODY)
        cfg = LaunchConfig(
            "attach",
            type="lldb-dap",
            request="attach",
            extra={"pid": "${input:pid}"},
        )
        m.set_all_breakpoints(store.snapshot())
        variables = LaunchVariables(str(root), None, inputs={"pid": str(proc.pid)})
        m.start(cfg, variables).result(TIMEOUT)
        stopped = recorder.wait(StoppedEvent, lambda e: e.reason == "breakpoint", timeout=TIMEOUT)
        assert stopped.hit_breakpoint_ids
        frame = m.stack_trace(levels=1).result(TIMEOUT).frames[0]
        assert frame.line == LINE_WAITER_BODY
        m.terminate().result(TIMEOUT)  # attach: disconnect, the program keeps running
        recorder.wait(SessionStateEvent, lambda e: e.state == "terminated", timeout=TIMEOUT)
        time.sleep(0.3)
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait(10)


def test_missing_program_is_a_readable_error(
    make_manager: MakeManager, tools: tuple[Path, DebugSettings]
) -> None:
    root, settings = tools
    m = make_manager(settings=settings, root=root)
    cfg = LaunchConfig("x", type="lldb-dap", program=str(root / "nope"))
    with pytest.raises(LaunchError, match="program not found"):
        m.start(cfg).result(TIMEOUT)
