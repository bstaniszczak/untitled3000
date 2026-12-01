"""Trusted folders (core/trust.py)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from untitled3000.core.trust import (
    SessionDecisions,
    TrustNeeds,
    TrustStore,
    real_path,
    venv_programs,
)

WINDOWS = sys.platform == "win32"


def test_store_round_trip(tmp_path: Path) -> None:
    f = tmp_path / "trusted_folders.json"
    store = TrustStore(f).load()
    assert store.items() == [] and not store.migrated
    assert store.trust(tmp_path / "a")
    assert not store.trust(tmp_path / "a")  # already there
    store.migrated = True
    store.save()
    data = json.loads(f.read_text(encoding="utf-8"))
    assert data["version"] == 1 and data["migrated"] is True
    again = TrustStore(f).load()
    assert again.migrated and again.items() == [str(tmp_path / "a")]


def test_broken_file_trusts_nothing(tmp_path: Path) -> None:
    f = tmp_path / "trusted_folders.json"
    f.write_text("{not json", encoding="utf-8")
    store = TrustStore(f).load()
    assert store.items() == [] and not store.migrated
    f.write_text('{"trusted": "C:/x", "migrated": "yes"}', encoding="utf-8")
    store = TrustStore(f).load()
    assert store.items() == [] and not store.migrated


def test_nested_folders_are_trusted(tmp_path: Path) -> None:
    store = TrustStore()
    store.trust(tmp_path / "work")
    assert store.is_trusted(tmp_path / "work")
    assert store.is_trusted(tmp_path / "work" / "sub" / "deeper")
    assert not store.is_trusted(tmp_path / "workshop")  # a prefix of the name is not a parent
    assert not store.is_trusted(tmp_path)
    store.trust(tmp_path / "work" / "sub")
    assert store.trusted_root(tmp_path / "work" / "sub" / "x") == str(tmp_path / "work" / "sub")


@pytest.mark.skipif(not WINDOWS, reason="Windows path rules")
def test_windows_paths_compare_case_insensitively() -> None:
    store = TrustStore()
    store.trust("C:\\Work\\Proj")
    assert store.is_trusted("c:\\work\\proj\\src")
    assert store.is_trusted("C:/WORK/PROJ")
    store.trust("D:\\")
    assert store.is_trusted("d:\\anything\\below")


@pytest.mark.skipif(not WINDOWS, reason="WSL paths are Windows paths")
def test_wsl_spellings_are_one_folder() -> None:
    store = TrustStore()
    store.trust("\\\\wsl$\\Ubuntu\\home\\me\\proj")
    assert store.is_trusted("\\\\wsl.localhost\\Ubuntu\\home\\me\\proj\\src")
    assert store.is_trusted("//wsl.localhost/ubuntu/home/me/proj")
    assert not store.is_trusted("\\\\wsl.localhost\\Debian\\home\\me\\proj")
    assert store.untrust("\\\\wsl.localhost\\Ubuntu\\home\\me\\proj") == [
        "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"
    ]


def test_symlinked_folder_counts_by_its_real_path(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        os.symlink(real, link, target_is_directory=True)
    except OSError:
        pytest.skip("no permission to create symbolic links")
    store = TrustStore()
    store.trust(real)
    assert not store.is_trusted(link)
    assert store.is_trusted(link, real=real_path(link))
    # trusting through the link stores the real folder too
    other = TrustStore()
    other.trust(link, real=real_path(link))
    assert other.is_trusted(real)


def test_untrust_removes_the_folder_and_its_trusted_parents(tmp_path: Path) -> None:
    store = TrustStore()
    store.trust(tmp_path / "a")
    store.trust(tmp_path / "a" / "b")
    store.trust(tmp_path / "c")
    removed = store.untrust(tmp_path / "a" / "b" / "x")
    assert sorted(removed) == sorted([str(tmp_path / "a"), str(tmp_path / "a" / "b")])
    assert store.items() == [str(tmp_path / "c")]
    assert store.untrust(tmp_path / "zzz") == []


def test_migration_runs_once(tmp_path: Path) -> None:
    store = TrustStore(tmp_path / "t.json").load()
    assert store.migrate([tmp_path / "p1", str(tmp_path / "p2"), ""])
    assert store.is_trusted(tmp_path / "p1") and store.is_trusted(tmp_path / "p2")
    assert not store.migrate([tmp_path / "p3"])  # done before
    assert not store.is_trusted(tmp_path / "p3")


def test_needs_and_session_decisions(tmp_path: Path) -> None:
    none = TrustNeeds()
    assert not none
    needs = TrustNeeds(settings=("search.rg_path",), programs=(".venv/Scripts/python.exe",))
    assert needs
    lines = needs.lines()
    assert any("search.rg_path" in x for x in lines)
    assert any(".venv/Scripts/python.exe" in x for x in lines)
    decisions = SessionDecisions()
    assert not decisions.should_ask(tmp_path, none)
    assert decisions.should_ask(tmp_path, needs)
    decisions.keep_restricted(tmp_path, needs)
    assert not decisions.should_ask(tmp_path, needs)
    more = needs.merged(TrustNeeds(project_keys=("python",)))
    assert decisions.should_ask(tmp_path, more)  # something new needs trust: ask again
    decisions.forget(tmp_path)
    assert decisions.should_ask(tmp_path, needs)


def test_venv_programs(tmp_path: Path) -> None:
    bin_dir = tmp_path / ".venv" / ("Scripts" if WINDOWS else "bin")
    bin_dir.mkdir(parents=True)
    (bin_dir / ("python.exe" if WINDOWS else "python")).write_bytes(b"")
    (bin_dir / ("ruff.cmd" if WINDOWS else "ruff")).write_bytes(b"")
    found = venv_programs(tmp_path, ["python", "ruff", "basedpyright-langserver"])
    sub = "Scripts" if WINDOWS else "bin"
    assert found == (
        f".venv/{sub}/{'python.exe' if WINDOWS else 'python'}",
        f".venv/{sub}/{'ruff.cmd' if WINDOWS else 'ruff'}",
    )
    assert venv_programs(tmp_path / "none", ["python"]) == ()
