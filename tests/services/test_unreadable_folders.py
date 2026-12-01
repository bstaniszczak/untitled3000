"""FIND.10: folders the process cannot read must not hang or break Find in Files and the
project file index (the Goto Anything source): readable files are still found."""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from untitled3000.core.file_index import list_files, list_files_walk
from untitled3000.core.ignore import IgnoreRules
from untitled3000.services.search import SearchQuery, SearchScope, find_in_files
from untitled3000.services.search.rg import list_files_rg

DENIED = 12
TIMEOUT = 60.0  # generous: a hang is the failure, not slowness


def _deny(path: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["icacls", str(path), "/deny", "*S-1-1-0:(RD,X)"],
            check=True,
            capture_output=True,
        )
    else:
        path.chmod(0)


def _allow(path: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["icacls", str(path), "/remove:d", "*S-1-1-0"],
            check=False,
            capture_output=True,
        )
    else:
        path.chmod(stat.S_IRWXU)


@pytest.fixture
def tree(tmp_path: Path) -> Iterator[Path]:
    """``root`` with readable files and ``DENIED`` folders nobody can list; access is
    restored in teardown so the tmp cleanup works."""
    root = tmp_path / "proj"
    (root / "ok").mkdir(parents=True)
    (root / "ok" / "a.txt").write_text("needle in a\n", encoding="utf-8")
    (root / "b.txt").write_text("needle in b\n", encoding="utf-8")
    denied: list[Path] = []
    for i in range(DENIED):
        d = root / f"locked{i:02d}"
        (d / "inner").mkdir(parents=True)
        (d / "inner" / "secret.txt").write_text("needle secret\n", encoding="utf-8")
        denied.append(d)
    try:
        for d in denied:
            _deny(d)
        try:
            os.listdir(denied[0])
        except OSError:
            pass
        else:
            pytest.skip("this platform / account cannot deny access (admin / root?)")
        yield root
    finally:
        for d in denied:
            _allow(d)


EXPECTED = ["b.txt", "ok/a.txt"]


def test_walk_skips_unreadable_folders(tree: Path) -> None:
    rules = IgnoreRules.for_root(tree)
    assert sorted(list_files_walk(str(tree), rules)) == EXPECTED


@pytest.mark.parametrize("use_rg", [False, True])
def test_project_index_completes(tree: Path, use_rg: bool, request: pytest.FixtureRequest) -> None:
    rg = request.getfixturevalue("rg_exe") if use_rg else None
    rules = IgnoreRules.for_root(tree)

    async def go() -> tuple[list[str], str]:
        return await asyncio.wait_for(
            list_files(str(tree), rules, rg_path=rg, rg_lister=list_files_rg), TIMEOUT
        )

    paths, _backend = asyncio.run(go())
    assert sorted(paths) == EXPECTED


@pytest.mark.parametrize("use_rg", [False, True])
def test_find_in_files_finishes(tree: Path, use_rg: bool, request: pytest.FixtureRequest) -> None:
    rg = request.getfixturevalue("rg_exe") if use_rg else None
    scope = SearchScope.for_root(tree)
    hits: list[str] = []

    async def go() -> None:
        await asyncio.wait_for(
            find_in_files(
                SearchQuery("needle"),
                [scope],
                rg_path=rg,
                on_batch=lambda batch: hits.extend(m.rel for m in batch),
            ),
            TIMEOUT,
        )

    asyncio.run(go())
    assert sorted(hits) == EXPECTED
