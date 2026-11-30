"""platform.redirection_guard: Windows' RedirectionGuard, inherited from the process that
started the editor (Inno Setup 6.7+ enables it), detected so the editor can say why
programs it starts cannot follow the user's junctions (a project .venv's uv launcher)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from untitled3000 import platform


def test_off_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "IS_WINDOWS", False)
    assert platform.redirection_guard() is False


@pytest.mark.skipif(not platform.IS_WINDOWS, reason="Windows RedirectionGuard")
def test_redirection_guard_is_inherited_and_detected(tmp_path: Path) -> None:
    """What Inno Setup 6.7+ does: enable the mitigation, then start a program — which
    inherits it, cannot drop it, and sees it through platform.redirection_guard()."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        textwrap.dedent(
            """
            import ctypes, subprocess, sys
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            set_policy = k32.SetProcessMitigationPolicy
            set_policy.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
            flags = wintypes.DWORD(1)  # EnforceRedirectionTrust
            if not k32.SetProcessMitigationPolicy(16, ctypes.byref(flags), 4):
                print("unsupported"); sys.exit(0)
            code = "from untitled3000 import platform; print(platform.redirection_guard())"
            sys.exit(subprocess.run([sys.argv[1], "-c", code]).returncode)
            """
        ),
        encoding="utf-8",
    )
    # the real interpreter: a venv's python.exe may reach it through uv's junction — which
    # is exactly what the guard blocks
    base = os.path.realpath(getattr(sys, "_base_executable", sys.executable))
    src = str(Path(platform.__file__).parents[2])
    env = {**os.environ, "PYTHONPATH": src}
    r = subprocess.run(
        [base, str(probe), base], capture_output=True, text=True, timeout=60, env=env
    )
    out = r.stdout.strip()
    if out == "unsupported":
        pytest.skip("this Windows has no RedirectionGuard")
    assert out == "True", r.stderr
