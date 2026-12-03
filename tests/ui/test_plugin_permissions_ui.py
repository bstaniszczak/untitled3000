"""Plugin permissions in the real editor (Plugin API 1.6.0): the question before an install
and before an update that adds ``settings.write_any``, what ``plugins.json`` and the plugin
list show, and a granted plugin writing the editor's settings end to end. The decisions
themselves: ``tests/core/test_settings_access.py``; the service:
``tests/services/test_plugin_manager.py``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.plugin_helpers import GIT, PluginRepo, isolated_git_env
from tests.ui.conftest import pump, wait_project
from untitled3000.core import jsonc
from untitled3000.ui import dialogs

NAME = "sample_tools"
WRITE_ANY = "settings.write_any"


@pytest.fixture
def host(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    if GIT is None:
        pytest.skip("git not found")
    for k, v in isolated_git_env(tmp_path / "gitcfg").items():
        monkeypatch.setenv(k, v)
    h = u3k.app.plugins
    h.start(defer=False)
    yield h
    h.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


ANSWER = [True]  # what the patched confirmation answers


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every confirmation the editor shows (message and keyword arguments); it answers
    ``ANSWER[0]``."""
    seen: list[dict[str, Any]] = []

    def confirm(parent: Any, message: str, **kw: Any) -> bool:
        seen.append({"message": message, **kw})
        return ANSWER[0]

    monkeypatch.setattr(dialogs, "confirm", confirm)
    return seen


def _install(host: Any, url: str) -> None:
    assert host.manager.install(url)
    assert pump(lambda: not host.manager.busy, timeout=60)


def test_install_asks_for_the_permission_first(
    host: Any, tmp_path: Path, asked: list[dict[str, Any]]
) -> None:
    repo = PluginRepo(tmp_path / "remote", NAME)
    repo.publish("1.0.0", permissions=[WRITE_ANY])
    ANSWER[0] = False
    _install(host, repo.url)
    assert len(asked) == 1 and asked[0]["action"] == "Install"
    text = asked[0]["message"]
    assert text.startswith(f"The plugin {NAME} 1.0.0 asks for this permission:")
    assert WRITE_ANY in text and "change any of your settings" in text
    assert text.rstrip().endswith("Install it with this permission?")
    assert host.store.get(NAME) is None  # refused: nothing installed
    ANSWER[0] = True
    _install(host, repo.url)
    assert pump(lambda: host.store.get(NAME) is not None, timeout=60)
    assert host.store.get(NAME).permissions == (WRITE_ANY,)
    from untitled3000.ui.commands.plugin_cmds import _describe

    assert "may change any setting" in _describe(host.records[NAME], host)


def test_an_update_that_adds_the_permission_says_so_before_updating(
    host: Any, tmp_path: Path, asked: list[dict[str, Any]]
) -> None:
    repo = PluginRepo(tmp_path / "remote", NAME)
    repo.publish("1.0.0")
    ANSWER[0] = True
    _install(host, repo.url)
    assert asked == []  # nothing to ask
    repo.publish("1.1.0", permissions=[WRITE_ANY])
    ANSWER[0] = False
    host.manager.update([NAME])
    assert pump(lambda: not host.manager.busy and len(asked) == 1, timeout=60)
    assert asked[0]["action"] == "Update"
    text = asked[0]["message"]
    assert text.startswith("The update of") and "(1.0.0 → 1.1.0) adds a permission" in text
    assert host.records[NAME].version == "1.0.0"  # not updated
    ANSWER[0] = True
    host.manager.update([NAME])
    assert pump(lambda: host.records[NAME].version == "1.1.0", timeout=60)
    assert host.store.get(NAME).permissions == (WRITE_ANY,)


def test_a_granted_plugin_writes_the_editors_settings(
    host: Any, u3k: Any, tmp_path: Path, asked: list[dict[str, Any]]
) -> None:
    repo = PluginRepo(tmp_path / "remote", NAME)
    repo.publish("1.0.0", permissions=[WRITE_ANY])
    ANSWER[0] = True
    _install(host, repo.url)
    assert host.activate(NAME)
    rt = host.records[NAME].runtime
    schema = rt.settings.schema()
    assert any(i.key == "editor.font_size" for i in schema)
    pending = rt.settings.set("editor.font_size", 17)
    assert pump(lambda: pending.done, timeout=10) and pending.result() is None
    user = u3k.app.paths.user_settings
    assert jsonc.loads(user.read_text(encoding="utf-8"))["editor"]["font_size"] == 17
    assert u3k.app.settings.get("editor.font_size") == 17
    assert rt.settings.inspect("editor.font_size").user == 17
    with pytest.raises(TypeError):
        rt.settings.set("editor.font_size", "big")
    with pytest.raises(ValueError, match="not a setting"):
        rt.settings.set("editor.no_such_key", 1)
    # an untrusted project: a machine-scoped setting is refused, others are written
    root = tmp_path / "proj"
    (root / ".untitled").mkdir(parents=True)
    u3k.open_folder(root)
    wait_project(u3k)
    # the fixture trusts tmp_path, which contains the project: stop that
    u3k.app.trust.store.untrust(root)
    assert not u3k.app.trust.is_trusted(root)
    with pytest.raises(ValueError, match="not trusted"):
        rt.settings.set("git.path", "C:/evil/git.exe", scope="project")
    done = rt.settings.set("editor.tab_size", 2, scope="project")
    assert pump(lambda: done.done, timeout=10) and done.result() is None
    # back to the default
    gone = rt.settings.unset("editor.font_size")
    assert pump(lambda: gone.done, timeout=10)
    assert "font_size" not in jsonc.loads(user.read_text(encoding="utf-8")).get("editor", {})


def test_a_plugin_without_the_permission_cannot_write_other_settings(host: Any) -> None:
    assert host.activate("line_tools")
    rt = host.records["line_tools"].runtime
    with pytest.raises(ValueError, match=r"settings\.write_any"):
        rt.settings.set("editor.font_size", 20)
    with pytest.raises(ValueError, match="own settings"):
        rt.settings.inspect("editor.font_size")
    assert rt.settings.schema()  # reading the schema needs no permission
