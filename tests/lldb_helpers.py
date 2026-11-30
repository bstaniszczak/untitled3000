"""Shared by the tests that debug a native program with lldb-dap
(``tests/services/dap/test_dap_lldb.py``, ``tests/ui/test_debug_cpp_ui.py``)."""

from __future__ import annotations

import subprocess
import sys
from functools import cache

import pytest

DEV_TOOLS_SECURITY = "/usr/sbin/DevToolsSecurity"


@cache
def macos_debugging_disabled() -> str | None:
    """macOS: what ``DevToolsSecurity -status`` says when Developer Mode is off (then a
    debugger may not control another process: lldb-dap's launch / attach hang until the
    tests time out), else None. Asked once per test session; elsewhere always None."""
    if sys.platform != "darwin":
        return None
    try:
        r = subprocess.run(
            [DEV_TOOLS_SECURITY, "-status"], capture_output=True, text=True, timeout=10
        )
    except OSError, subprocess.SubprocessError:
        return None  # can't tell: run the tests
    status = " ".join((r.stdout + r.stderr).split())
    return status if "disabled" in status.lower() else None


def skip_unless_debugging_allowed() -> None:
    """Skip the test where the OS does not let a debugger control a process."""
    status = macos_debugging_disabled()
    if status is not None:
        pytest.skip(
            f"macOS Developer Mode is off ({DEV_TOOLS_SECURITY} -status: {status!r}), so"
            " lldb-dap cannot launch or attach to a program under the debugger"
            " (an administrator can turn it on: sudo DevToolsSecurity -enable)"
        )
