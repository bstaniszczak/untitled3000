"""Fixtures for the git service tests: real temporary repositories, isolated git config."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from git_helpers import GIT, TEXT_V1, commit_all, init_repo, isolated_env, write

from untitled3000.services.git import GitRepo, GitRunner


@pytest.fixture(scope="session", autouse=True)
def _git_isolation(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    if GIT is None:
        pytest.skip("git not found on PATH")
    with pytest.MonkeyPatch.context() as mp:
        for k, v in isolated_env(tmp_path_factory.mktemp("gitcfg")).items():
            mp.setenv(k, v)
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            mp.delenv(k, raising=False)
        yield


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "u3k-home"))


@pytest.fixture(scope="session")
def runner() -> GitRunner:
    return GitRunner()


@pytest.fixture(scope="session")
def template_repo(tmp_path_factory: pytest.TempPathFactory, _git_isolation: None) -> Path:
    """A small repository with two commits, copied per test by ``repo_path``."""
    root = init_repo(tmp_path_factory.mktemp("template") / "repo")
    write(root / "a.txt", TEXT_V1)
    write(root / "dir with space" / "zażółć.txt", "gęślą\njaźń\n")
    write(root / "crlf.txt", b"one\r\ntwo\r\nthree\r\n")
    write(root / "bin.dat", bytes(range(256)))
    write(root / "gone.txt", "to be deleted\n")
    commit_all(root, "first")
    write(root / "a.txt", TEXT_V1.replace("line 5\n", "line five\n"))
    commit_all(root, "second\n\nbody text")
    return root


@pytest.fixture
def repo_path(template_repo: Path, tmp_path: Path) -> Path:
    dst = tmp_path / "work"
    shutil.copytree(template_repo, dst)
    return dst


@pytest.fixture
def repo(repo_path: Path, runner: GitRunner) -> GitRepo:
    return GitRepo(runner, repo_path, repo_path / ".git", repo_path / ".git")


@pytest.fixture
def make_repo(tmp_path: Path) -> Callable[[str], Path]:
    def make(name: str = "fresh") -> Path:
        return init_repo(tmp_path / name)

    return make
