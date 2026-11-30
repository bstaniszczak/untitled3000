"""claude.enabled in a real window (ui/bridge/presence.py): the installation check (a fake
answer: tests/ui/conftest.FakeClaudeInstall — never the real PATH, WSL or claude) shows or
hides the editor's Claude submenu, the claude.* commands in the palette, the Claude Code
terminal profile in the pickers, *Terminal: New Claude Code* and the Claude status bar
fields; a running Claude Code keeps them; *Claude: Check Installation* reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import wx

from tests.ui.conftest import FakeClaudeInstall, pump, wait_project
from untitled3000.core.claude_target import TargetRegistry, make_target
from untitled3000.core.paths import normalize_path
from untitled3000.core.settings import parse_settings_object
from untitled3000.ui import editor_menu
from untitled3000.ui.bridge.presence import SERVICE, claude_shown

PY = "python"
PROFILES = {
    "py": {"name": "Py", "command": [PY]},
    "claude": {"name": "Claude Code", "kind": "claude", "command": ["claude"]},
    "compose": {"enabled": False},
    "wsl": {"enabled": False},
    "powershell": {"enabled": False},
    "shell": {"enabled": False},
}


def _settings(frame: Any, claude: dict[str, Any] | None = None, **terminal: Any) -> None:
    data: dict[str, Any] = {
        "terminal": {"start_on_show": False, "profiles": PROFILES, **terminal},
    }
    if claude is not None:
        data["claude"] = claude
    frame.app.settings.set_layer("user", parse_settings_object(data))


@pytest.fixture
def win(u3k: Any, tmp_path: Path, claude_install: FakeClaudeInstall) -> Any:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    _settings(u3k)
    u3k.open_folder(root)
    wait_project(u3k)
    u3k.open_file(root / "a.py")
    assert pump(lambda: u3k.active_view() is not None)
    p = presence(u3k)
    assert pump(lambda: p._timer is None and p.detection() is not None)  # settled
    return u3k


def presence(frame: Any) -> Any:
    return frame.ext.get(SERVICE)


def checked(frame: Any, fake: FakeClaudeInstall, start: int, timeout: float = 5.0) -> None:
    """Wait for one more (debounced) check than ``start`` answers (counted before the change
    that triggers it): its timer, then the answer ``fake.state`` on the GUI thread."""
    p = presence(frame)
    assert pump(
        lambda: len(fake.sites) > start and p._timer is None and p.found() == fake.state,
        timeout,
    )


def recheck(frame: Any, fake: FakeClaudeInstall, state: str) -> None:
    fake.state = state
    p = presence(frame)
    start = len(fake.sites)
    p.check()
    assert pump(lambda: len(fake.sites) > start)
    assert pump(lambda: p.found() == state)


def has_claude_menu_bar(win: Any) -> bool:
    bar = win.GetMenuBar()
    return bar.FindMenu("Claude") != wx.NOT_FOUND


def palette_ids(frame: Any) -> set[str]:
    ctx = frame.command_context("palette")
    return {c.id for c in frame.app.registry.palette_commands(ctx)}


def has_claude_submenu(frame: Any) -> bool:
    items = editor_menu.entries(frame, frame.active_view())
    return any(e is not None and e.children is not None and e.label == "Claude" for e in items)


def picker_ids(frame: Any) -> list[str]:
    return [p.id for p in frame.ext.get("terminal").picker_profiles()]


CLAUDE_PALETTE = {
    "claude.ask",
    "claude.run_preset",
    "claude.mention_selection",
    "claude.choose_target",
    "claude.cancel_waiting_prompt",
    "claude.show_status",
    "claude.restart_bridge",
    "claude.close_all_diffs",
    "terminal.new_claude",
}


# == auto ======================================================================================
def test_found_shows_everything(win: Any, claude_install: FakeClaudeInstall) -> None:
    assert pump(lambda: bool(claude_install.sites))  # the check ran after startup
    site = claude_install.sites[-1]
    assert (site.kind, site.programs, site.profile_id) == ("host", ("claude",), "claude")
    assert pump(lambda: presence(win).found() == "found")
    assert claude_shown(win) and win.context_keys()["claude_enabled"] is True
    assert has_claude_submenu(win)
    assert palette_ids(win) >= CLAUDE_PALETTE
    assert "claude.check_installation" in palette_ids(win)
    assert sorted(picker_ids(win)) == ["claude", "py"]


def test_missing_hides_menu_palette_profiles_and_status(
    win: Any, claude_install: FakeClaudeInstall
) -> None:
    recheck(win, claude_install, "missing")
    assert not claude_shown(win) and win.context_keys()["claude_enabled"] is False
    assert not has_claude_submenu(win)
    ids = palette_ids(win)
    assert not (CLAUDE_PALETTE & ids)
    assert "claude.check_installation" in ids  # the way back
    assert picker_ids(win) == ["py"]
    labels = [label for label, _fn in win.ext.get("terminal").profile_menu()]
    assert labels == ["New Py"]
    assert win.run_command("terminal.new_claude") is False  # nothing starts
    assert not win.ext.get("terminal").terminals
    assert win.ext.get("claude_actions").status_text() == ""
    assert win.ext.get("claude_bridge").status_text() == ""
    # the New Terminal… picker
    win.run_command("terminal.new")
    panel = win.palette
    assert pump(lambda: panel is not None and panel.IsShown())
    assert [it.text for it in panel.items] == ["Py"]
    panel.Hide()


def test_not_answered_yet_is_shown(u3k: Any, claude_install: FakeClaudeInstall) -> None:
    claude_install.state = "missing"
    p = presence(u3k)
    if p.detection() is None:  # before the first answer: nothing flickers away
        assert claude_shown(u3k)
    assert pump(lambda: p.detection() is not None)
    assert not claude_shown(u3k)


def test_a_running_claude_code_keeps_it_shown(win: Any, claude_install: FakeClaudeInstall) -> None:
    recheck(win, claude_install, "missing")
    root = win.project_root
    # a registry of our own: the real one would start the IDE bridge for the target
    targets = TargetRegistry()
    win.ext._services.pop("claude_targets", None)
    win.ext.provide("claude_targets", targets)
    target = make_target(root, "t9")
    targets.add(target)
    assert claude_shown(win) and has_claude_submenu(win)
    assert palette_ids(win) >= CLAUDE_PALETTE
    targets.remove("t9")
    assert not claude_shown(win)
    # a Claude Code terminal still starting (no target yet) counts too
    from untitled3000.ui.terminal.manager import Terminal

    term = win.ext.get("terminal")
    t = Terminal("t8", root, root, want_claude=True)
    term.terminals[t.id] = t
    try:
        assert claude_shown(win)
        t.state = "exited"
        assert not claude_shown(win)
    finally:
        del term.terminals[t.id]


# == the setting ===============================================================================
def test_true_always_shows_false_always_hides(win: Any, claude_install: FakeClaudeInstall) -> None:
    recheck(win, claude_install, "missing")
    n = len(claude_install.sites)
    _settings(win, claude={"enabled": True})
    assert claude_shown(win) and has_claude_submenu(win)
    assert "terminal.new_claude" in palette_ids(win)
    pump(lambda: False, timeout=0.6)
    assert len(claude_install.sites) == n  # true / false need no check
    recheck(win, claude_install, "found")
    _settings(win, claude={"enabled": False})
    assert not claude_shown(win) and not has_claude_submenu(win)
    assert picker_ids(win) == ["py"]
    assert not has_claude_menu_bar(win)  # the menu bar's Claude menu goes too
    _settings(win, claude={"enabled": True})
    assert has_claude_menu_bar(win)
    _settings(win, claude={"enabled": False})
    assert not has_claude_menu_bar(win)
    # back to auto: checked again
    claude_install.state = "missing"
    n = len(claude_install.sites)
    _settings(win)
    checked(win, claude_install, n)
    assert not claude_shown(win)


def test_profile_settings_change_rechecks(win: Any, claude_install: FakeClaudeInstall) -> None:
    recheck(win, claude_install, "found")
    claude_install.state = "missing"
    n = len(claude_install.sites)
    profiles = {**PROFILES, "work": {"name": "Work", "kind": "claude", "command": ["cw"]}}
    win.app.settings.set_layer(
        "user",
        parse_settings_object(
            {
                "terminal": {
                    "start_on_show": False,
                    "profiles": profiles,
                    "claude_profile": "work",
                }
            }
        ),
    )
    checked(win, claude_install, n)
    assert claude_install.sites[-1].programs == ("cw",)
    assert not claude_shown(win)
    # the hidden pickers drop every Claude Code profile
    assert picker_ids(win) == ["py"]


def test_project_switch_rechecks(
    win: Any, claude_install: FakeClaudeInstall, tmp_path: Path
) -> None:
    recheck(win, claude_install, "found")
    other = tmp_path / "other"
    other.mkdir()
    claude_install.state = "missing"
    n = len(claude_install.sites)
    win.workspace.switch(other)
    wait_project(win)
    checked(win, claude_install, n)
    assert presence(win).found() == "missing" and not claude_shown(win)
    assert normalize_path(other) == win.project_root


# == Claude: Check Installation ================================================================
def test_check_installation_reports_found(win: Any, claude_install: FakeClaudeInstall) -> None:
    assert win.run_command("claude.check_installation")
    assert pump(lambda: "Claude Code found" in win.status.GetStatusText(0))
    assert win.status.GetStatusText(0) == "Claude Code found: /fake/bin/claude"
    assert claude_install.forgotten  # the cached WSL answer is dropped first


def test_check_installation_reports_missing_with_the_hint(
    win: Any, claude_install: FakeClaudeInstall
) -> None:
    claude_install.state = "missing"
    assert win.run_command("claude.check_installation")
    assert pump(lambda: "not found" in win.status.GetStatusText(0))
    text = win.status.GetStatusText(0)
    assert text.startswith("Claude Code not found: claude is not on PATH — install Claude Code")
    assert "terminal.profiles.claude.command" in text
    assert not claude_shown(win)
    # and back: installed meanwhile
    claude_install.state = "found"
    assert win.run_command("claude.check_installation")
    assert pump(lambda: claude_shown(win))
