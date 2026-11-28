"""Helpers for the forge tests: sync git for repository setup, fixtures, ``run``."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from untitled3000.services.git import GitRepo, GitRunner

GIT = shutil.which("git")
FIXTURES = Path(__file__).parent / "fixtures"


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def sh(cwd: Path, *args: str, input: bytes | None = None) -> str:
    assert GIT is not None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run(
        [GIT, *args], cwd=cwd, input=input, capture_output=True, check=False, creationflags=flags
    )
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace')}")
    return r.stdout.decode("utf-8", "replace")


def init_repo(path: Path, *, bare: bool = False) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    sh(path, "init", "-q", *(["--bare"] if bare else []), "-b", "main")
    if not bare:
        for k, v in (
            ("user.name", "Test User"),
            ("user.email", "test@example.com"),
            ("core.autocrlf", "false"),
            ("commit.gpgsign", "false"),
        ):
            sh(path, "config", k, v)
    return path


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def commit_all(repo: Path, message: str) -> str:
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", message)
    return sh(repo, "rev-parse", "HEAD").strip()


def isolated_git_env(tmp: Path) -> dict[str, str]:
    empty = tmp / "empty-gitconfig"
    empty.write_text("")
    return {
        "GIT_CONFIG_GLOBAL": str(empty),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }


def lines(n: int, prefix: str = "line") -> str:
    return "".join(f"{prefix} {i}\n" for i in range(1, n + 1))


@dataclass
class Scenario:
    """A local repository whose commits play the change request: ``base`` (main) and
    ``head`` (feature branch, checked out), ``src/app.py`` changed between them."""

    root: Path
    git: GitRepo
    base: str
    head: str
    patch: str  # the hunks of base..head for src/app.py (what the host's files API returns)


BASE_TEXT = lines(20)
# head: line 3 modified, two lines inserted after line 10, line 15 removed
HEAD_TEXT = (
    lines(2)
    + "line three\n"
    + "".join(f"line {i}\n" for i in range(4, 11))
    + "new a\nnew b\n"
    + "".join(f"line {i}\n" for i in range(11, 15))
    + "".join(f"line {i}\n" for i in range(16, 21))
)


def make_scenario(root: Path, remote_url: str) -> Scenario:
    if GIT is None:
        pytest.skip("git not found on PATH")
    init_repo(root)
    write(root / "src" / "app.py", BASE_TEXT)
    write(root / "README.md", "hello\n")
    base = commit_all(root, "base")
    sh(root, "switch", "-q", "-c", "feature/frob")
    write(root / "src" / "app.py", HEAD_TEXT)
    head = commit_all(root, "feature")
    sh(root, "remote", "add", "origin", remote_url)
    diff = sh(root, "diff", "--no-color", "-U3", base, head, "--", "src/app.py")
    patch = diff[diff.index("@@") :]
    git = GitRepo(GitRunner(), root, root / ".git", root / ".git")
    return Scenario(root, git, base, head, patch)
