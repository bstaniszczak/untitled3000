"""Fixtures for the agent changes review store: a project, local history, local state and
(for the git tests) an isolated git configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.services.git.git_helpers import GIT, isolated_env


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "u3k-home"))


@pytest.fixture
def git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Real git with none of the user's configuration (skipped without git)."""
    if GIT is None:
        pytest.skip("git not found on PATH")
    cfg = tmp_path / "gitcfg"
    cfg.mkdir()
    for k, v in isolated_env(cfg).items():
        monkeypatch.setenv(k, v)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)
