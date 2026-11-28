"""platform.restore_child_environment: children of a frozen Linux build get the user's
LD_LIBRARY_PATH back."""

from __future__ import annotations

import os
import sys

import pytest

from untitled3000 import platform


@pytest.fixture
def frozen_linux(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(platform, "IS_LINUX", True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    return monkeypatch


def test_restores_the_saved_value(frozen_linux: pytest.MonkeyPatch) -> None:
    frozen_linux.setenv("LD_LIBRARY_PATH", "/app/_internal")
    frozen_linux.setenv("LD_LIBRARY_PATH_ORIG", "/opt/lib")
    platform.restore_child_environment()
    assert os.environ["LD_LIBRARY_PATH"] == "/opt/lib"
    assert "LD_LIBRARY_PATH_ORIG" not in os.environ


def test_removes_the_bundle_path_when_there_was_none(frozen_linux: pytest.MonkeyPatch) -> None:
    frozen_linux.setenv("LD_LIBRARY_PATH", "/app/_internal")
    frozen_linux.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    platform.restore_child_environment()
    assert "LD_LIBRARY_PATH" not in os.environ


def test_from_source_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "IS_LINUX", True)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/x")
    platform.restore_child_environment()
    assert os.environ["LD_LIBRARY_PATH"] == "/x"
