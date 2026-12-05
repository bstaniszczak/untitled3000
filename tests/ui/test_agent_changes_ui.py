"""The agent changes review in a real window (``gui``): the pane is registered, hidden and
lazy, the commands and context keys exist, the hooks are attached to the terminal and the
bridge, and a manual checkpoint + a changed file show up in the pane's model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump

pytestmark = pytest.mark.needs_webview


def test_pane_is_registered_hidden_and_does_nothing(u3k: Any) -> None:
    rv = u3k.ext.get("agent_changes")
    assert not u3k.panes.is_shown("agent_changes")
    assert not rv.pane.page.built
    assert u3k.app._agent_changes is None  # the store is not created for nothing
    keys = u3k.context_keys()
    assert keys["agent_changes_pane"] is False and keys["agent_diff"] is False
    assert keys["agent_has_changes"] is False
    for cid in (
        "agent.new_checkpoint",
        "agent.show_changes",
        "agent.open_diff",
        "agent.accept_file",
        "agent.revert_file",
        "agent.accept_all",
        "agent.revert_all",
        "agent.accept_hunk",
        "agent.revert_hunk",
    ):
        assert u3k.app.registry.get(cid) is not None, cid


def test_hooks_attach_to_the_terminal_and_the_bridge(u3k: Any) -> None:
    hooks = u3k.ext.get("agent_hooks")
    assert pump(lambda: u3k.ext.get("terminal").before_prompt == hooks.before_prompt, 5)
    assert hooks.open_diff in u3k.ext.get("claude_bridge").open_diff_listeners


def test_manual_checkpoint_then_a_change_is_listed(u3k: Any, tmp_path: Path) -> None:
    from tests.ui.conftest import wait_project

    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    u3k.open_folder(tmp_path)
    wait_project(u3k)
    u3k.run_command("agent.show_changes")
    assert u3k.panes.is_shown("agent_changes")
    rv = u3k.ext.get("agent_changes")
    u3k.run_command("agent.new_checkpoint")
    assert pump(lambda: rv.model.checkpoint is not None, 15)
    (tmp_path / "a.txt").write_text("two\n", encoding="utf-8")
    u3k.app.agent_changes.note_changed(tmp_path, tmp_path / "a.txt")
    rv.refresh_now()
    assert pump(lambda: [r.rel for r in rv.model.rows] == ["a.txt"], 15)
    assert u3k.context_keys()["agent_has_changes"] is True


def test_an_unwatched_project_is_scanned_when_the_pane_refreshes(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project whose tree sends no events (as on WSL / a network share): the refresh
    finds the changed file by its modification time and lists it."""
    import time

    from tests.ui.conftest import wait_project

    proj = tmp_path / "proj"  # not tmp_path: the test profile (U3K_HOME) lives there
    proj.mkdir()
    (proj / "a.txt").write_text("one\n", encoding="utf-8")
    u3k.open_folder(proj)
    wait_project(u3k)
    idx = u3k.app.index_of(proj)
    assert pump(lambda: idx.watch_started, 15)
    monkeypatch.setattr(type(idx), "tree_watched", property(lambda _self: False))
    hooks = u3k.ext.get("agent_hooks")
    monkeypatch.setattr(idx, "listeners", [])  # no tree events reach the review
    monkeypatch.setattr(hooks, "watch", lambda _root: None)
    monkeypatch.setattr(hooks, "connected", lambda _root: True)  # a Claude Code session
    u3k.run_command("agent.show_changes")
    rv = u3k.ext.get("agent_changes")
    u3k.run_command("agent.new_checkpoint")
    assert pump(lambda: rv.model.checkpoint is not None, 15)
    time.sleep(0.2)  # past the slack of the local clock
    (proj / "a.txt").write_text("two\n", encoding="utf-8")
    rv.refresh_now()
    assert pump(lambda: [r.rel for r in rv.model.rows] == ["a.txt"], 15)
    assert not rv.model.scan_incomplete
