"""Plugin environments in the real editor (``ui/plugins/envs.py``) with a fake uv
(``tests/fake_uv.py``): created after the install with progress, *environment missing* →
Retry, cancel, update re-syncs only on changed requirements, uninstall removes it, restoring
plugins listed in ``plugins.json`` but missing on disk, and ``env: "project"`` asking before
it touches a project's environment."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.plugin_helpers import GIT, PluginRepo, isolated_git_env
from tests.ui.conftest import pump
from untitled3000.core.paths import cache_dir
from untitled3000.core.plugin_store import InstalledPlugin
from untitled3000.services.plugin_env import PluginEnvs
from untitled3000.services.plugin_manager import force_rmtree
from untitled3000.ui import dialogs

FAKE_UV = Path(__file__).resolve().parents[1] / "fake_uv.py"
NAME = "needs_pkgs"


@pytest.fixture
def uv_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "uv-calls.jsonl"
    monkeypatch.setenv("FAKE_UV_LOG", str(log))
    monkeypatch.delenv("FAKE_UV_FAIL", raising=False)
    monkeypatch.delenv("FAKE_UV_SLEEP", raising=False)
    return log


def uv_calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(ln)["argv"] for ln in log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def host(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uv_log: Path) -> Any:
    if GIT is None:
        pytest.skip("git not found")
    for k, v in isolated_git_env(tmp_path / "gitcfg").items():
        monkeypatch.setenv(k, v)
    h = u3k.app.plugins
    h.start(defer=False)
    h.envs.service = PluginEnvs(
        cache_dir() / "plugin-envs",  # U3K_HOME/cache: a temporary folder
        uv=lambda: [sys.executable, str(FAKE_UV)],
        env={"UV_CACHE_DIR": str(tmp_path / "uv-cache")},
    )
    u3k.rebuild_menus()
    yield h
    h.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins") or m == "fakepkg"]:
        del sys.modules[mod]


@pytest.fixture
def repo(tmp_path: Path) -> PluginRepo:
    r = PluginRepo(tmp_path / "remote", NAME)
    r.publish("1.0.0")
    return r


def status(frame: Any) -> str:
    return frame.status.GetStatusText(0)


def click_status(frame: Any) -> None:
    rect = frame.status.GetFieldRect(0)
    evt = wx.MouseEvent(wx.wxEVT_LEFT_UP)
    evt.SetPosition(rect.GetTopLeft() + wx.Point(5, 5))
    frame._on_status_click(evt)


def install(host: Any, url: str) -> None:
    mgr = host.manager
    assert mgr.install(url)
    assert pump(lambda: not mgr.busy, timeout=30)


def settle(host: Any, timeout: float = 30) -> bool:
    return pump(lambda: not host.envs.jobs and not host.manager.busy, timeout=timeout)


def show_environment(u3k: Any) -> str:
    view = u3k.new_file()
    assert u3k.run_command("needs_pkgs.show_environment")
    return view.GetText()


def env_dirs() -> list[str]:
    root = cache_dir() / "plugin-envs" / NAME
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


# -- install → environment → running ------------------------------------------------------------
def test_install_creates_the_environment_then_the_plugin_runs(
    host: Any, u3k: Any, repo: PluginRepo, uv_log: Path
) -> None:
    seen: list[str] = []
    host.envs.listeners.append(lambda name, outcome: seen.append(outcome))
    install(host, repo.url)
    rec = host.records[NAME]
    # installed and contributed, but not started before its environment is ready
    assert "needs_pkgs.show_environment" in u3k.app.registry
    assert rec.state == "env_missing" or seen == ["ready"]
    assert settle(host), status(u3k)
    assert seen == ["ready"] and rec.state == "inactive"
    assert "Python environment of Needs Packages is ready" in status(u3k)
    calls = uv_calls(uv_log)
    assert [c[0] for c in calls] == ["venv", "pip"] and calls[1][:2] == ["pip", "install"]
    # ctx.environment + the in-process import of its package
    assert show_environment(u3k) == "plugin True True fake"
    assert rec.state == "active"
    site = host.envs.environment(rec, None).site_packages
    assert site is not None and str(site) in sys.path
    host.disable(NAME)  # stopped: its site-packages leaves sys.path
    assert str(site) not in sys.path


def test_offline_environment_missing_then_retry(
    host: Any, u3k: Any, repo: PluginRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_UV_FAIL", "pip install")
    install(host, repo.url)
    assert settle(host)
    rec = host.records[NAME]
    assert rec.state == "env_missing"
    assert "Failed to fetch" in rec.error and env_dirs() == []
    assert status(u3k).startswith(
        "⚠ Needs Packages: its Python environment could not be created: installing the "
        "packages failed: error: Failed to fetch"
    )
    assert "Retry when you are online" in status(u3k) and "click to retry" in status(u3k)
    assert "Failed to fetch" in host.log.text()
    # its command does not start it; the notice offers Retry again
    view = u3k.new_file()
    assert u3k.run_command("needs_pkgs.show_environment")
    assert view.GetText() == "" and rec.state == "env_missing"
    assert "cannot start: its Python environment is missing" in status(u3k)
    # back online: clicking the notice retries
    monkeypatch.delenv("FAKE_UV_FAIL")
    click_status(u3k)
    assert settle(host)
    assert rec.state == "inactive" and NAME not in host.envs.errors
    assert show_environment(u3k) == "plugin True True fake"


def test_retry_from_the_plugin_list_command(
    host: Any, u3k: Any, repo: PluginRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_UV_FAIL", "venv")
    install(host, repo.url)
    assert settle(host) and host.records[NAME].state == "env_missing"
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert u3k.run_command("plugins.retry_environment", {"name": NAME})
    assert settle(host) and host.records[NAME].state == "inactive"


def test_cancel_leaves_the_plugin_installed_without_environment(
    host: Any, u3k: Any, repo: PluginRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_UV_SLEEP", "30")
    install(host, repo.url)
    envs = host.envs
    assert pump(lambda: "Resolving" in envs.progress.get(NAME, ""), timeout=20), status(u3k)
    assert "click to cancel" in status(u3k)
    click_status(u3k)  # the progress message cancels
    assert settle(host, timeout=20)
    rec = host.records[NAME]
    assert rec.state == "env_missing" and envs.errors[NAME] == "cancelled"
    assert env_dirs() == []
    assert "Cancelled the Python environment of Needs Packages" in status(u3k)
    assert (u3k.app.paths.plugins_dir / NAME / "plugin.json").is_file()  # still installed


def test_update_resyncs_only_when_requires_change(
    host: Any, u3k: Any, repo: PluginRepo, uv_log: Path
) -> None:
    install(host, repo.url)
    assert settle(host)
    first = env_dirs()
    n = len(uv_calls(uv_log))
    repo.publish("1.1.0")  # same requires
    host.manager.update([NAME])
    assert settle(host) and host.store.get(NAME).ref == "v1.1.0"
    assert len(uv_calls(uv_log)) == n and env_dirs() == first  # nothing ran
    repo.publish("1.2.0", requires=["fakepkg>=2", "otherpkg"])
    host.manager.update([NAME])
    assert settle(host) and host.store.get(NAME).ref == "v1.2.0"
    assert len(uv_calls(uv_log)) == n + 2
    assert len(env_dirs()) == 1 and env_dirs() != first  # the old one removed
    assert host.records[NAME].state == "inactive"


def test_uninstall_removes_the_environment(
    host: Any, u3k: Any, repo: PluginRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(host, repo.url)
    assert settle(host) and env_dirs()
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    assert u3k.run_command("plugins.uninstall", {"name": NAME})
    assert pump(lambda: NAME not in host.records and not env_dirs(), timeout=20)


def test_uninstall_never_activates_and_a_failure_reloads_the_plugin(
    host: Any, u3k: Any, repo: PluginRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    install(host, repo.url)
    assert settle(host)
    gate = asyncio.Event()
    service = host.manager.service

    async def slow_remove(name: str, *, to_trash: Any) -> None:
        await gate.wait()
        raise OSError(32, "The file is in use")

    monkeypatch.setattr(service, "remove", slow_remove)
    assert host.manager.uninstall(NAME)
    rec = host.records[NAME]
    assert rec.state == "disabled" and not host.activate(NAME)  # deleted meanwhile
    assert not host.manager.uninstall(NAME)  # one operation at a time
    u3k.app.runtime.loop.call_soon_threadsafe(gate.set)
    assert pump(lambda: not host.manager.busy, timeout=20)
    assert host.records[NAME] is rec and rec.state == "inactive"  # read again from disk
    assert host.store.get(NAME) is not None


# -- restore ------------------------------------------------------------------------------------
def test_restore_installs_listed_plugins_missing_on_disk(
    host: Any, u3k: Any, repo: PluginRepo, tmp_path: Path
) -> None:
    install(host, repo.url)
    assert settle(host)
    host.manager.pin(NAME, True)
    # a new machine: plugins.json came along, the plugin folder and the cache did not
    # force_rmtree: git's object files are read-only on Windows
    force_rmtree(u3k.app.paths.plugins_dir / NAME)
    force_rmtree(cache_dir() / "plugin-envs" / NAME)
    nowhere = (tmp_path / "nowhere").as_uri()
    host.store.put(InstalledPlugin("gone", nowhere, "v1.0.0", "tag", source="git"))
    host.store.save()
    assert [e.name for e in host.manager.missing_on_disk()] == ["gone", NAME]
    results: list[tuple[int, list[str]]] = []
    assert host.manager.restore_missing(then=lambda n, failed: results.append((n, failed)))
    assert pump(lambda: bool(results), timeout=30)
    assert results == [(1, ["gone"])]
    assert "Restored 1 plugin; 1 could not be restored (gone)" in status(u3k)
    assert settle(host)
    entry = host.store.get(NAME)
    assert entry.ref == "v1.0.0" and entry.pinned  # its recorded version and pin
    assert (u3k.app.paths.plugins_dir / NAME / "plugin.json").is_file() and env_dirs()
    assert host.records[NAME].state == "inactive"
    assert show_environment(u3k) == "plugin True True fake"
    assert "restoring from" in host.log.text()
    assert [e.name for e in host.manager.missing_on_disk()] == ["gone"]  # kept, not dropped


@pytest.mark.parametrize("accept", [True, False])
def test_restore_asks_before_installing_a_moved_tag(
    host: Any, u3k: Any, repo: PluginRepo, monkeypatch: pytest.MonkeyPatch, accept: bool
) -> None:
    from tests.plugin_helpers import sh

    install(host, repo.url)
    assert settle(host)
    old = host.store.get(NAME).commit
    force_rmtree(u3k.app.paths.plugins_dir / NAME)
    new = repo.publish("1.0.0", tag=None, edit={"extra.txt": "changed"})
    sh(repo.work, "tag", "-f", "v1.0.0")
    sh(repo.work, "push", "-q", "-f", "origin", "refs/tags/v1.0.0")
    asked: list[str] = []

    def confirm(_parent: Any, message: str, *, action: str) -> bool:
        asked.append(message)
        return accept

    monkeypatch.setattr(dialogs, "confirm", confirm)
    results: list[tuple[int, list[str]]] = []
    assert host.manager.restore_missing(then=lambda n, failed: results.append((n, failed)))
    assert pump(lambda: bool(results), timeout=30)
    assert results == [(0, [NAME])]
    assert len(asked) == 1 and old[:10] in asked[0] and new[:10] in asked[0]
    if accept:
        assert pump(lambda: host.store.get(NAME).commit == new, timeout=30)
        assert (u3k.app.paths.plugins_dir / NAME / "extra.txt").is_file()
        assert "changed code accepted" in host.log.text()
    else:
        assert not (u3k.app.paths.plugins_dir / NAME).exists()
        assert host.store.get(NAME).commit == old  # still listed, at the recorded commit
        assert "changed code refused" in host.log.text()


# -- env: "project" -------------------------------------------------------------------------------
def test_env_project_asks_before_touching_the_project(
    host: Any, u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uv_log: Path
) -> None:
    r = PluginRepo(tmp_path / "remote-project", NAME)
    r.publish("1.0.0", env="project")
    project = tmp_path / "project"
    project.mkdir()
    exe = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    venv_python = project / ".venv" / exe
    venv_python.parent.mkdir(parents=True)
    venv_python.write_bytes(b"")
    (project / ".venv" / "pyvenv.cfg").write_text("", encoding="utf-8")
    u3k.project_root = project
    install(host, r.url)
    assert settle(host) and env_dirs() == []  # no private environment for env "project"
    rec = host.records[NAME]
    asked: list[tuple[str, list[str], bool]] = []

    def ask(parent: Any, plugin: str, root: Path, missing: list[str], *, has_env: bool) -> str:
        asked.append((plugin, missing, has_env))
        return "project"

    monkeypatch.setattr(dialogs, "ask_plugin_environment", ask)
    assert show_environment(u3k) == "project False False -"  # started; not checked yet
    assert pump(lambda: any(k[0] == NAME for k in host.envs.project_envs), timeout=20)
    assert asked == [("Needs Packages", ["fakepkg>=1"], True)]
    installs = [c for c in uv_calls(uv_log) if c[:2] == ["pip", "install"]]
    assert installs and installs[-1][installs[-1].index("--python") + 1] == str(venv_python)
    choices_file = u3k.app.paths.data_dir / "plugin_envs.json"
    choices = json.loads(choices_file.read_text(encoding="utf-8"))
    (saved,) = choices["projects"].values()
    assert saved[NAME]["choice"] == "project" and saved[NAME]["requires"] == ["fakepkg>=1"]
    env = host.envs.environment(rec, project)
    assert env.kind == "project" and env.ready and env.python == venv_python
    # remembered: the next check (packages present now) asks nothing
    host.envs.project_envs.clear()
    monkeypatch.setattr(dialogs, "ask_plugin_environment", lambda *a, **k: pytest.fail("asked"))
    assert host.envs.check_project(NAME, project)
    assert pump(lambda: bool(host.envs.project_envs), timeout=20)


def test_env_project_private_choice(
    host: Any, u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = PluginRepo(tmp_path / "remote-project", NAME)
    r.publish("1.0.0", env="project")
    project = tmp_path / "no-venv-project"
    project.mkdir()
    u3k.project_root = project
    install(host, r.url)
    assert settle(host)
    answers: list[bool] = []

    def ask(parent: Any, plugin: str, root: Path, missing: list[str], *, has_env: bool) -> str:
        answers.append(has_env)
        return "plugin"

    monkeypatch.setattr(dialogs, "ask_plugin_environment", ask)
    show_environment(u3k)
    assert pump(lambda: bool(env_dirs()) and not host.envs.jobs, timeout=30)
    assert answers == [False]  # no .venv: only a private environment is offered
    env = host.envs.environment(host.records[NAME], project)
    assert env.kind == "plugin" and env.ready
