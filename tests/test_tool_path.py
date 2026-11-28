"""platform.extend_tool_path: user tool folders reach a GUI app started with a minimal
PATH (macOS Finder / Dock, desktop launchers)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from untitled3000 import platform


@pytest.mark.skipif(platform.IS_WINDOWS, reason="no-op on Windows")
def test_appends_existing_dirs_once(tmp_path: Path) -> None:
    have = tmp_path / "have"
    have.mkdir()
    already = tmp_path / "already"
    already.mkdir()
    env = {"PATH": os.pathsep.join(["/usr/bin", str(already)])}
    added = platform.extend_tool_path((str(have), str(already), str(tmp_path / "none")), env)
    assert added == [str(have)]
    assert env["PATH"].split(os.pathsep) == ["/usr/bin", str(already), str(have)]
    assert platform.extend_tool_path((str(have),), env) == []  # idempotent


def test_windows_is_a_no_op(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform, "IS_WINDOWS", True)
    env = {"PATH": "x"}
    assert platform.extend_tool_path((str(tmp_path),), env) == []
    assert env == {"PATH": "x"}
