"""GitRunner in a folder that is not trusted: the repository's own configuration and hooks
never start a program (core.git_safety), in a trusted folder they work as before.

Real git, temporary repositories; every vector writes a marker file when its program runs.
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest
from git_helpers import commit_all, run, sh, write

from untitled3000.services.git import GitRepo, GitRunner


def untrusted() -> GitRunner:
    return GitRunner(trust=lambda path: None)


def trusted() -> GitRunner:
    return GitRunner(trust=lambda path: path)


def marker_cmd(marker: Path) -> str:
    """A shell command (git runs configured commands through sh) that leaves ``marker``."""
    return f"touch '{marker.as_posix()}'"


def hook(repo: Path, name: str, marker: Path) -> None:
    p = repo / ".git" / "hooks" / name
    p.write_text(f"#!/bin/sh\n{marker_cmd(marker)}\nexit 0\n", newline="\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def open_repo(path: Path, runner: GitRunner) -> GitRepo:
    return GitRepo(runner, path, path / ".git", path / ".git")


def dirty_stat(path: Path) -> None:
    """Same content, newer time: git has to hash the file again (clean filter, fsmonitor)."""
    t = time.time() + 5
    os.utime(path, (t, t))


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "marker"


def test_fsmonitor_never_runs_untrusted(repo_path: Path, marker: Path) -> None:
    script = write(repo_path.parent / "fsmon.sh", f"#!/bin/sh\n{marker_cmd(marker)}\nexit 1\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    sh(repo_path, "config", "core.fsmonitor", script.as_posix())
    run(open_repo(repo_path, untrusted()).status())
    assert not marker.exists()
    run(open_repo(repo_path, trusted()).status())
    assert marker.exists()  # the vector is real: git runs it when the folder is trusted


def test_clean_and_smudge_filters_never_run_untrusted(repo_path: Path, marker: Path) -> None:
    write(repo_path / ".gitattributes", "a.txt filter=x\n")
    commit_all(repo_path, "attributes")
    sh(repo_path, "config", "filter.x.clean", f"{marker_cmd(marker)}; cat")
    sh(repo_path, "config", "filter.x.smudge", f"{marker_cmd(marker)}; cat")
    sh(repo_path, "config", "filter.x.required", "true")
    dirty_stat(repo_path / "a.txt")
    repo = open_repo(repo_path, untrusted())
    st = run(repo.status())
    assert not marker.exists()
    assert not any(e.path == "a.txt" for e in st.entries)  # required filter did not fail
    assert run(repo.show("HEAD", repo_path / "a.txt", filters=True))
    assert not marker.exists()
    run(open_repo(repo_path, trusted()).show("HEAD", repo_path / "a.txt", filters=True))
    assert marker.exists()


def test_textconv_never_runs_in_blame_untrusted(repo_path: Path, marker: Path) -> None:
    write(repo_path / ".gitattributes", "a.txt diff=x\n")
    commit_all(repo_path, "attributes")
    conv = write(repo_path.parent / "conv.sh", f'#!/bin/sh\n{marker_cmd(marker)}\ncat "$1"\n')
    conv.chmod(conv.stat().st_mode | stat.S_IXUSR)
    sh(repo_path, "config", "diff.x.textconv", conv.as_posix())
    lines = run(open_repo(repo_path, untrusted()).blame(repo_path / "a.txt"))
    assert lines and not marker.exists()
    run(open_repo(repo_path, trusted()).blame(repo_path / "a.txt"))
    assert marker.exists()


def test_hooks_never_run_untrusted(repo_path: Path, marker: Path) -> None:
    hook(repo_path, "post-index-change", marker)
    hook(repo_path, "pre-commit", marker)
    write(repo_path / "new.txt", "new\n")
    repo = open_repo(repo_path, untrusted())
    run(repo.stage())
    run(repo.commit("untrusted commit"))
    assert not marker.exists()
    write(repo_path / "new2.txt", "new\n")
    run(open_repo(repo_path, trusted()).stage())
    assert marker.exists()


def test_local_remote_is_refused_untrusted(repo_path: Path, tmp_path: Path, marker: Path) -> None:
    remote = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", str(remote))
    p = remote / "hooks" / "pre-receive"
    p.write_text(f"#!/bin/sh\n{marker_cmd(marker)}\nexit 0\n", newline="\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    sh(repo_path, "remote", "add", "origin", remote.as_posix())
    with pytest.raises(Exception, match="not allowed"):
        run(untrusted().run(["push", "origin", "main"], cwd=repo_path, write=True))
    assert not marker.exists()


def test_config_listing_is_reused_and_forgotten(repo_path: Path) -> None:
    r = untrusted()
    run(r.run(["status"], cwd=repo_path))
    run(r.run(["status"], cwd=repo_path))
    listed = [c for c in r.log.entries() if "config" in c.argv and "--show-scope" in c.argv]
    assert len(listed) == 1
    r.forget_trust()
    run(r.run(["status"], cwd=repo_path))
    listed = [c for c in r.log.entries() if "config" in c.argv and "--show-scope" in c.argv]
    assert len(listed) == 2


def test_trusted_runner_adds_nothing(repo_path: Path) -> None:
    r = trusted()
    out = run(r.run(["status"], cwd=repo_path))
    assert out.argv[-1] == "status"
    assert not [c for c in r.log.entries() if "--show-scope" in c.argv]
