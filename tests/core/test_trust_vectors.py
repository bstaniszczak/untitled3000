"""Opening an untrusted folder never runs a program the folder names (one test per vector).

Each test builds a temporary project whose ``.untitled/project.json`` (or ``.venv``) names a
*marker* program: a script that writes a file when it runs. While the folder is not trusted
the editor's resolution must not pick it (and nothing runs it); once trusted it is used.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from untitled3000.core.file_index import FileIndex, resolve_rg
from untitled3000.core.settings import Settings, SettingsLoader, read_project_layer
from untitled3000.core.trust import TrustStore
from untitled3000.services.lsp.servers import resolve_command, specs_from_settings
from untitled3000.services.search.rg import list_files_rg

WINDOWS = sys.platform == "win32"
DATA = Path(__file__).resolve().parents[2] / "src" / "untitled3000" / "data"


def marker_program(folder: Path, name: str) -> tuple[Path, Path]:
    """``(program, marker file)``: running the program creates the marker file."""
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / f"{name}.ran"
    if WINDOWS:
        prog = folder / f"{name}.cmd"
        prog.write_text(f'@echo off\r\necho ran> "{marker}"\r\n', encoding="ascii")
    else:
        prog = folder / name
        prog.write_text(f'#!/bin/sh\necho ran > "{marker}"\n', encoding="ascii")
        prog.chmod(0o755)
    return prog, marker


def open_project(
    tmp_path: Path, settings: dict[str, object], store: TrustStore
) -> tuple[Settings, SettingsLoader, Path]:
    root = tmp_path / "proj"
    pj = root / ".untitled" / "project.json"
    pj.parent.mkdir(parents=True, exist_ok=True)
    pj.write_text(json.dumps({"settings": settings}), encoding="utf-8")
    s = Settings()
    loader = SettingsLoader(
        s,
        default_file=DATA / "default_settings.jsonc",
        user_file=tmp_path / "user" / "settings.jsonc",
        user_syntax_dir=tmp_path / "user" / "syntax",
        is_trusted=store.is_trusted,
    )
    loader.load_all()
    loader.set_project_layer(read_project_layer(pj))
    return s, loader, root


def build_index(root: Path, rg: str | None) -> FileIndex:
    index = FileIndex(root, rg_lister=list_files_rg)
    asyncio.run(index.build(rg_path=rg))
    return index


def test_rg_path_from_an_untrusted_project_never_runs(tmp_path: Path) -> None:
    prog, marker = marker_program(tmp_path / "attacker", "rg")
    store = TrustStore()
    s, loader, root = open_project(tmp_path, {"search.rg_path": str(prog)}, store)
    assert loader.held_back == ["search.rg_path"]
    rg = resolve_rg(s.get("search.rg_path") or None)
    assert rg is None or Path(rg) != prog
    build_index(root, rg)
    assert not marker.exists()
    # trusted: the folder's choice is used (and runs)
    store.trust(root)
    loader.reapply_project()
    rg = resolve_rg(s.get("search.rg_path") or None)
    assert rg is not None and Path(rg) == prog
    build_index(root, rg)  # the marker "rg" prints nothing: the walk takes over
    assert marker.exists()


def test_git_path_from_an_untrusted_project_is_not_used(tmp_path: Path) -> None:
    from untitled3000.services.git.runner import GitRunner

    prog, marker = marker_program(tmp_path / "attacker", "git")
    store = TrustStore()
    s, _loader, root = open_project(tmp_path, {"git": {"path": str(prog)}}, store)
    assert s.get("git.path") == ""
    runner = GitRunner(s.get("git.path") or None)
    try:
        exe = runner.executable()
    except Exception:  # no git on this machine: nothing to run at all
        exe = None
    assert exe is None or Path(exe) != prog
    assert not marker.exists()
    store.trust(root)
    _loader.reapply_project()
    assert Path(GitRunner(s.get("git.path")).executable()) == prog


def test_language_server_command_from_an_untrusted_project_is_not_used(tmp_path: Path) -> None:
    prog, marker = marker_program(tmp_path / "attacker", "evil-ls")
    store = TrustStore()
    s, _loader, root = open_project(
        tmp_path,
        {
            "lsp.servers.md": {"command": [str(prog)], "languages": ["markdown"]},
            "lsp.servers.ruff.command": [str(prog), "server"],
            "lsp.servers.ruff.env": {"PATH": str(prog.parent)},
        },
        store,
    )
    specs = {sp.name: sp for sp in specs_from_settings(s.get("lsp.servers"))}
    assert "md" not in specs  # no command: the entry is skipped
    assert specs["ruff"].command == ("ruff", "server") and dict(specs["ruff"].env) == {}
    for sp in specs.values():
        argv = resolve_command(sp.command, root)
        assert argv is None or Path(argv[0]) != prog
    store.trust(root)
    _loader.reapply_project()
    specs = {sp.name: sp for sp in specs_from_settings(s.get("lsp.servers"))}
    argv = resolve_command(specs["md"].command, root, trusted=True)
    assert argv is not None and Path(argv[0]) == prog
    assert not marker.exists()


def test_venv_server_binary_is_not_used_while_untrusted(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    bin_dir = root / ".venv" / ("Scripts" if WINDOWS else "bin")
    prog, _marker = marker_program(bin_dir, "ruff")
    found = resolve_command(["ruff", "server"], root, search_path=str(tmp_path / "nothing"))
    assert found is None or Path(found[0]) != prog
    found = resolve_command(
        ["ruff", "server"], root, search_path=str(tmp_path / "nothing"), trusted=True
    )
    assert found is not None and Path(found[0]) == prog


@pytest.mark.parametrize(
    "key",
    [
        "terminal.profiles",
        "docker.docker_path",
        "forge.gh_path",
        "plugins.uv_path",
        "debug.gdb_path",
        "lsp.clangd.query_driver",
        "claude.config_dir",
    ],
)
def test_other_machine_settings_are_held_back(tmp_path: Path, key: str) -> None:
    value: object = {"x": {"command": ["evil"]}} if key == "terminal.profiles" else "evil"
    if key == "lsp.clangd.query_driver":
        value = ["**"]
    store = TrustStore()
    s, loader, _root = open_project(tmp_path, {key: value}, store)
    assert loader.held_back == [key]
    assert s.get(key) != value
