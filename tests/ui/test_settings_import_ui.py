"""Sublime import commands end to end on a fake Sublime installation (preview answered by
the test; never the real %APPDATA%\\Sublime Text)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.import_fixtures import make_install
from tests.ui.conftest import pump
from untitled3000.core import jsonc


@pytest.fixture
def fake_install(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from untitled3000.ui import settings_import

    data, app_dir = make_install(tmp_path / "fake-install")
    app = u3k.app
    app.paths.user_settings.write_text(
        jsonc.dumps({"import": {"source_data_dir": str(data), "source_install_dir": str(app_dir)}}),
        encoding="utf-8",
    )
    app.load_settings()
    calls: dict[str, Any] = {"review": [], "message": [], "answer": True}

    def review(parent: Any, text: str) -> bool:
        calls["review"].append(text)
        return calls["answer"]

    def message(parent: Any, text: str, *, error: bool = False) -> None:
        calls["message"].append((text, error))

    monkeypatch.setattr(settings_import, "review", review)
    monkeypatch.setattr(settings_import, "show_message", message)
    return calls


def test_import_all_previews_then_writes_and_reloads(
    u3k: Any, fake_install: dict[str, Any]
) -> None:
    app = u3k.app
    u3k.run_command("preferences.import_all")
    assert pump(lambda: fake_install["review"], timeout=10)
    text = fake_install["review"][0]
    assert "editor.font_size = 13" in text and "Key bindings" in text
    assert pump(lambda: app.settings.get("editor.font_size") == 13, timeout=10)
    assert app.settings.get("theme") == "sublime-fancy"
    assert pump(lambda: app.theme.name == "Fancy (Sublime)", timeout=5)
    assert app.keymap.keys_for("editor.add_next_occurrence") is not None
    assert any(b.keys == ("ctrl+alt+d",) for b in app.keymap.bindings())
    backups = list(app.paths.config_dir.glob("settings.jsonc.sublime-backup-*"))
    assert len(backups) == 1  # the settings file the fixture wrote


def test_cancel_writes_nothing(u3k: Any, fake_install: dict[str, Any]) -> None:
    app = u3k.app
    fake_install["answer"] = False
    before = app.paths.user_settings.read_text(encoding="utf-8")
    u3k.run_command("preferences.import_settings")
    assert pump(lambda: fake_install["review"], timeout=10)
    pump(lambda: False, timeout=0.3)
    assert app.paths.user_settings.read_text(encoding="utf-8") == before
    assert not (app.paths.config_dir / "themes").exists()


def test_import_color_scheme_with_an_argument(u3k: Any, fake_install: dict[str, Any]) -> None:
    app = u3k.app
    u3k.run_command("preferences.import_color_scheme", {"scheme": "Tiny.tmTheme"})
    assert pump(lambda: app.settings.get("theme") == "sublime-tiny", timeout=10)
    assert pump(lambda: app.theme.name == "Tiny (Sublime)", timeout=5)


def test_import_color_scheme_lists_the_schemes(u3k: Any, fake_install: dict[str, Any]) -> None:
    u3k.run_command("preferences.import_color_scheme")
    panel = u3k.quick_panel()
    try:
        assert pump(
            lambda: [it.text for it in panel.items] == ["Fancy", "My Scheme", "Tiny"], timeout=10
        )
        assert panel.items[2].payload == "Packages/Color Scheme - Test/Tiny.tmTheme"
        panel._accept()  # the first one: Fancy
        assert pump(lambda: fake_install["review"], timeout=10)
        assert "Theme Fancy" in fake_install["review"][0]
    finally:
        panel.dismiss()


def test_nothing_to_import_is_a_message(u3k: Any, fake_install: dict[str, Any]) -> None:
    u3k.run_command("preferences.import_keymap")
    assert pump(lambda: fake_install["review"], timeout=10)
    fake_install["review"].clear()
    pump(lambda: u3k.app.keymap.keys_for("palette.show_commands") == ("alt+shift+/",), timeout=5)
    u3k.run_command("preferences.import_keymap")
    assert pump(lambda: fake_install["message"], timeout=10)
    assert "Nothing to write" in fake_install["message"][0][0]
    assert fake_install["review"] == []


def test_missing_sublime_is_reported(
    u3k: Any, fake_install: dict[str, Any], tmp_path: Path
) -> None:
    app = u3k.app
    missing = tmp_path / "missing"
    app.paths.user_settings.write_text(
        jsonc.dumps(
            {"import": {"source_data_dir": str(missing), "source_install_dir": str(missing)}}
        ),
        encoding="utf-8",
    )
    app.load_settings()
    u3k.run_command("preferences.import_settings")
    assert pump(lambda: fake_install["message"], timeout=10)
    text, error = fake_install["message"][0]
    assert error and "not found" in text


def test_a_failing_import_is_reported(u3k: Any, fake_install: dict[str, Any]) -> None:
    app = u3k.app
    syntax_dir = app.paths.syntax_settings_dir
    syntax_dir.mkdir(parents=True, exist_ok=True)
    (syntax_dir / "python.jsonc").write_text("{ broken", encoding="utf-8")
    u3k.run_command("preferences.import_settings")
    assert pump(lambda: fake_install["message"], timeout=10)
    text, error = fake_install["message"][0]
    assert error and "fix your settings first" in text
    assert fake_install["review"] == []
