"""GUI end to end with a C++ program: clang++ builds it, lldb-dap debugs it through the
debugger UI (breakpoint margin, stop marks, panes, console, step, exit code), with the
launch.json "build" step. Marker ``dap_integration``; skipped without clang++ / lldb-dap
(and, on Windows, without the python310.dll LLVM's lldb needs — see
``tests/services/dap/test_dap_lldb.py``; on macOS, while Developer Mode is off)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.lldb_helpers import skip_unless_debugging_allowed
from tests.ui.conftest import pump
from untitled3000.core import toolchain
from untitled3000.core.settings import parse_settings_object
from untitled3000.ui.debug import gutter
from untitled3000.ui.editor.styling import MARGIN_DEBUG

pytestmark = pytest.mark.dap_integration

IS_WINDOWS = sys.platform == "win32"
TIMEOUT = 30.0
APP = """\
#include <cstdio>

static int scale(int v, int k) {
    int r = v * k;
    return r;
}

int main() {
    int total = 0;
    for (int i = 0; i < 4; ++i) {
        total += scale(i, 10);
    }
    std::printf("suma %d\\n", total);
    return 5;
}
"""


def _tools() -> tuple[str, str]:
    clang = toolchain.find_program("clang++", extra_dirs=toolchain.llvm_bin_dirs())
    lldb_dap = toolchain.find_program("lldb-dap", extra_dirs=toolchain.llvm_bin_dirs())
    if clang is None or lldb_dap is None:
        pytest.skip("clang++ / lldb-dap not installed")
    skip_unless_debugging_allowed()
    python_dir = ""
    dll = toolchain.python_dll_needed(Path(lldb_dap).parent) if IS_WINDOWS else None
    if dll is not None and toolchain.find_dll_dir(dll)[0] is None:
        extra = os.environ.get("U3K_TEST_LLDB_PYTHON_DIR")
        if not extra or not (Path(extra) / dll).is_file():
            pytest.skip(f"lldb-dap needs {dll} (set U3K_TEST_LLDB_PYTHON_DIR)")
        python_dir = extra
    return clang, python_dir


def _texts(tree: Any, item: Any = None) -> list[str]:
    item = item if item is not None else tree.GetRootItem()
    out: list[str] = []
    child, cookie = tree.GetFirstChild(item)
    while child.IsOk():
        out.append(tree.GetItemText(child))
        out += _texts(tree, child)
        child, cookie = tree.GetNextChild(item, cookie)
    return out


def test_build_and_debug_a_cpp_program(u3k, tmp_path: Path) -> None:
    clang, python_dir = _tools()
    root = tmp_path / "cppapp"
    root.mkdir()
    (root / "app.cpp").write_bytes(APP.encode("utf-8"))
    exe = "app.exe" if IS_WINDOWS else "app"
    launch = {
        "configurations": [
            {
                "name": "C++: app",
                "type": "lldb-dap",
                "request": "launch",
                "program": "${workspaceFolder}/app",
                "build": [clang, "-g", "-O0", "app.cpp", "-o", exe],
            }
        ]
    }
    (root / ".untitled").mkdir()
    (root / ".untitled" / "launch.json").write_text(json.dumps(launch), encoding="utf-8")
    u3k.app.settings.set_layer(
        "user", parse_settings_object({"debug": {"lldb_python_dir": python_dir}})
    )
    u3k.workspace.load(root)
    path = (root / "app.cpp").resolve()
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(path) is not None)
    view = u3k.find_view(path)
    assert view.GetMarginWidth(MARGIN_DEBUG) > 0
    view.GotoLine(3)  # int r = v * k;
    assert u3k.run_command("debug.toggle_breakpoint")
    dbg = u3k.debug
    assert u3k.run_command("debug.start", {"name": "C++: app"})
    assert pump(lambda: dbg.stopped, timeout=60)  # the build runs first (≈ 1-2 s)
    assert (root / exe).is_file()
    assert pump(lambda: dbg.exec_mark is not None and dbg.exec_mark[1] == 3)
    assert pump(lambda: gutter.ENABLED in gutter.markers_on(view, 3))
    console = dbg.panes.console
    assert "> " in console.text() and "Build finished" in console.text()
    stack = dbg.panes.stack
    assert pump(lambda: any("scale" in t for t in _texts(stack.tree)), timeout=10)
    variables = dbg.panes.variables
    assert pump(lambda: "v = 0" in _texts(variables.vt.tree), timeout=10)
    assert "k = 10" in _texts(variables.vt.tree)
    dbg.add_watch("v + k")
    assert pump(lambda: any("v + k = " in t for t in _texts(dbg.panes.watch.vt.tree)), timeout=10)
    assert u3k.run_command("debug.step_over")
    assert pump(lambda: dbg.stopped and dbg.exec_mark is not None and dbg.exec_mark[1] == 4)
    assert u3k.run_command("debug.remove_all_breakpoints")  # else it stops 3 more times
    assert u3k.run_command("debug.start")  # F5 while paused = continue
    assert pump(lambda: dbg.sstate == "terminated", timeout=TIMEOUT)
    text = console.text()
    assert "suma 60" in text
    assert "exit code 5" in text
