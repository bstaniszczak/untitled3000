"""Trusted folders in the GUI: the question at project open, Keep Restricted, the commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000.ui import dialogs


def make_project(tmp_path: Path, settings: dict[str, Any]) -> Path:
    root = tmp_path / "untrusted" / "proj"
    pj = root / ".untitled" / "project.json"
    pj.parent.mkdir(parents=True)
    pj.write_text(json.dumps({"settings": settings}), encoding="utf-8")
    return root


@pytest.fixture
def asked(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The trust question, answered "Keep Restricted"; tmp_path is not trusted."""
    u3k.app.trust.store.untrust(tmp_path)
    questions: list[Any] = []

    def ask(parent: Any, folder: str, reasons: list[str]) -> bool:
        questions.append((folder, reasons))
        return False

    monkeypatch.setattr(dialogs, "ask_trust_folder", ask)
    return questions


def test_untrusted_project_holds_back_and_asks_once(
    u3k: Any, tmp_path: Path, asked: list[Any]
) -> None:
    app = u3k.app
    rg = str(tmp_path / "attacker" / "rg.exe")
    root = make_project(tmp_path, {"search.rg_path": rg, "editor.tab_size": 3})
    u3k.workspace.load(root)
    wait_project(u3k)
    assert pump(lambda: len(asked) == 1)
    assert any("search.rg_path" in r for r in asked[0][1])
    assert app.settings.get("search.rg_path") == ""  # held back
    assert app.settings.get("editor.tab_size") == 3  # the rest applies
    assert app.settings_loader.held_back == ["search.rg_path"]
    assert pump(lambda: "Restricted" in u3k.status.GetStatusText(0), timeout=8)
    # the same needs after a project.json change: not asked again this session
    u3k.opener.config_changed(root)
    assert pump(lambda: False, timeout=0.3) is False
    assert len(asked) == 1
    # Project: Trust This Folder applies it and remembers the folder
    u3k.run_command("project.trust_folder", None, "menu")
    assert app.settings.get("search.rg_path") == rg
    assert app.trust.is_trusted(root / "sub")
    assert app.settings_loader.held_back == []
    # … and Stop Trusting holds it back again
    u3k.run_command("project.untrust_folder", None, "menu")
    assert app.settings.get("search.rg_path") == ""
    assert not app.trust.is_trusted(root)


def test_a_folder_without_programs_is_not_asked(u3k: Any, tmp_path: Path, asked: list[Any]) -> None:
    root = make_project(tmp_path, {"editor.tab_size": 2})
    u3k.workspace.load(root)
    wait_project(u3k)
    pump(lambda: False, timeout=0.3)
    assert asked == []
    assert u3k.app.settings.get("editor.tab_size") == 2
