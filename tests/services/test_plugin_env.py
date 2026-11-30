"""Plugin environments (``services/plugin_env.py``) with a fake uv (``tests/fake_uv.py``,
offline, quick); the real uv only with ``U3K_TEST_REAL_UV=1`` (it downloads a small package
from PyPI into a temporary uv cache)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import bundled
from untitled3000.core.plugin_env import MARKER, REQUIREMENTS_FILE, EnvSpec, env_key
from untitled3000.services import plugin_env as pe
from untitled3000.services.plugin_env import EnvError, PluginEnvs, env_spec, find_uv

FAKE_UV = Path(__file__).resolve().parents[1] / "fake_uv.py"
IS_WINDOWS = os.name == "nt"
EXE = ".exe" if IS_WINDOWS else ""


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@pytest.fixture
def uv_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "uv-calls.jsonl"
    monkeypatch.setenv("FAKE_UV_LOG", str(log))
    monkeypatch.delenv("FAKE_UV_FAIL", raising=False)
    monkeypatch.delenv("FAKE_UV_SLEEP", raising=False)
    return log


def calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(ln)["argv"] for ln in log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def envs(tmp_path: Path, uv_log: Path) -> PluginEnvs:
    return PluginEnvs(
        tmp_path / "cache" / "plugin-envs",
        uv=lambda: [sys.executable, str(FAKE_UV)],
        env={"UV_CACHE_DIR": str(tmp_path / "uv-cache")},
    )


@pytest.fixture
def plugin(tmp_path: Path) -> Path:
    d = tmp_path / "plugins" / "sql"
    d.mkdir(parents=True)
    return d


def site_has(info: pe.EnvInfo, module: str) -> bool:
    assert info.site_packages is not None
    return (info.site_packages / module / "__init__.py").is_file()


# -- create / keep / re-sync / remove ----------------------------------------------------------
def test_create_then_keep_then_resync(envs: PluginEnvs, plugin: Path, uv_log: Path) -> None:
    spec = EnvSpec(("requests>=2.31", "sqlparse"))
    assert envs.info("sql", spec) == pe.EnvInfo(
        "plugin", False, key=env_key(spec, envs.version), mode="requires"
    )
    lines: list[str] = []
    info = run(envs.ensure("sql", plugin, spec, lines.append))
    assert info.ready and info.kind == "plugin" and info.mode == "requires"
    assert info.path == envs.root / "sql" / env_key(spec, envs.version)
    assert info.python is not None and info.python.exists()
    assert info.bin_dir is not None and info.python.parent == info.bin_dir
    assert site_has(info, "requests") and site_has(info, "sqlparse")
    assert info.path is not None
    reqs = (info.path / REQUIREMENTS_FILE).read_text(encoding="utf-8")
    assert reqs == "requests>=2.31\nsqlparse\n"
    marker = json.loads((info.path / MARKER).read_text(encoding="utf-8"))
    assert marker["key"] == info.key and marker["requires"] == ["requests>=2.31", "sqlparse"]
    # progress: our phase, then uv's own lines
    assert lines[0] == "creating the virtual environment"
    assert any("Installed 2 packages" in ln for ln in lines), lines
    first = calls(uv_log)
    assert [c[:2] for c in first] == [["venv", str(info.path)], ["pip", "install"]]
    assert first[0][first[0].index("--python") + 1] == sys.executable  # the editor's Python
    assert envs.info("sql", spec) == info
    # unchanged (an update with the same requires, another order): nothing runs
    same = run(envs.ensure("sql", plugin, EnvSpec(("sqlparse", "requests>=2.31"))))
    assert same == info and calls(uv_log) == first
    # changed: a new environment, the old one removed after it is ready
    spec2 = EnvSpec(("requests>=2.32", "sqlparse"))
    new = run(envs.ensure("sql", plugin, spec2))
    assert new.ready and new.key != info.key
    assert sorted(envs.existing("sql")) == [new.key]
    # uninstall
    run(envs.remove("sql"))
    assert not (envs.root / "sql").exists()


def test_lock_mode_uses_uv_sync(envs: PluginEnvs, plugin: Path, uv_log: Path) -> None:
    (plugin / "pyproject.toml").write_text('[project]\nname = "sql"\n', encoding="utf-8")
    (plugin / "uv.lock").write_text(
        '[[package]]\nname = "psycopg"\nversion = "3.2"\n', encoding="utf-8"
    )
    spec = env_spec(plugin, ["psycopg>=3"], "plugin")
    assert spec.mode == "lock" and spec.lock_sha and spec.pyproject_sha
    info = run(envs.ensure("sql", plugin, spec))
    assert info.ready and info.mode == "lock" and site_has(info, "psycopg")
    sync = [c for c in calls(uv_log) if c[0] == "sync"]
    assert sync == [
        ["sync", "--frozen", "--no-dev", "--no-install-project", "--project", str(plugin)]
    ]
    log = [json.loads(ln) for ln in uv_log.read_text(encoding="utf-8").splitlines()]
    assert log[-1]["env"] == str(info.path)  # UV_PROJECT_ENVIRONMENT
    # a changed lock → a new environment
    (plugin / "uv.lock").write_text(
        '[[package]]\nname = "psycopg"\nversion = "3.3"\n', encoding="utf-8"
    )
    new = run(envs.ensure("sql", plugin, env_spec(plugin, ["psycopg>=3"], "plugin")))
    assert new.key != info.key and sorted(envs.existing("sql")) == [new.key]


def test_no_packages_no_environment(envs: PluginEnvs, plugin: Path, uv_log: Path) -> None:
    assert run(envs.ensure("sql", plugin, EnvSpec())) == pe.EnvInfo()
    assert calls(uv_log) == [] and not envs.root.exists()
    # a lock without pyproject.toml is ignored: requires mode (or nothing)
    (plugin / "uv.lock").write_text("", encoding="utf-8")
    assert env_spec(plugin, [], "plugin").mode == ""
    # requirements dropped by an update: the environment goes
    info = run(envs.ensure("sql", plugin, EnvSpec(("a",))))
    assert info.ready
    assert run(envs.ensure("sql", plugin, EnvSpec())) == pe.EnvInfo()
    assert envs.existing("sql") == {}


def test_env_project_has_no_private_environment_unless_chosen(
    envs: PluginEnvs, plugin: Path, uv_log: Path
) -> None:
    spec = EnvSpec(("a",), "project")
    assert run(envs.ensure("sql", plugin, spec, private=False)) == pe.EnvInfo()
    assert calls(uv_log) == []
    assert run(envs.ensure("sql", plugin, spec, private=True)).ready


def test_failure_is_readable_and_leaves_nothing(
    envs: PluginEnvs, plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_UV_FAIL", "pip install")
    with pytest.raises(EnvError) as e:
        run(envs.ensure("sql", plugin, EnvSpec(("requests",))))
    msg = str(e.value)
    assert msg.startswith("installing the packages failed: error: Failed to fetch")
    assert "dns error" in msg and "Retry when you are online" in msg
    assert envs.existing("sql") == {}  # the half-built folder is gone
    monkeypatch.setenv("FAKE_UV_FAIL", "venv")
    with pytest.raises(EnvError, match=r"^creating the environment failed"):
        run(envs.ensure("sql", plugin, EnvSpec(("requests",))))
    assert envs.existing("sql") == {}
    # retry once online
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert run(envs.ensure("sql", plugin, EnvSpec(("requests",)))).ready


def test_a_failed_update_keeps_the_working_environment(
    envs: PluginEnvs, plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = run(envs.ensure("sql", plugin, EnvSpec(("a",))))
    monkeypatch.setenv("FAKE_UV_FAIL", "pip install")
    with pytest.raises(EnvError):
        run(envs.ensure("sql", plugin, EnvSpec(("a", "b"))))
    assert envs.existing("sql") == {old.key: True}


def test_cancel_kills_uv_and_cleans_up(
    envs: PluginEnvs, plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_UV_SLEEP", "30")

    async def go() -> None:
        lines: list[str] = []
        task = asyncio.ensure_future(envs.ensure("sql", plugin, EnvSpec(("a",)), lines.append))
        for _ in range(200):  # until uv runs (its first line arrived)
            await asyncio.sleep(0.05)
            if any(ln.startswith("Resolving") for ln in lines):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(asyncio.wait_for(go(), 20))
    assert envs.existing("sql") == {}


def test_uv_missing(tmp_path: Path, plugin: Path) -> None:
    envs = PluginEnvs(tmp_path / "envs", uv=lambda: None)
    with pytest.raises(EnvError, match="uv was not found"):
        run(envs.ensure("sql", plugin, EnvSpec(("a",))))


# -- env: "project" ------------------------------------------------------------------------------
def test_installed_and_install_into(envs: PluginEnvs, tmp_path: Path, uv_log: Path) -> None:
    project_venv = tmp_path / "project" / ".venv"
    run(envs._run_uv(["venv", str(project_venv)], "venv", None, cwd=tmp_path))
    py = str(project_venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python"))
    assert run(envs.installed(py)) == []
    run(envs.install_into(py, ["Foo_Bar>=1", "baz"]))
    assert sorted(run(envs.installed(py))) == ["Foo_Bar", "baz"]
    assert not list(envs.root.glob(".tmp-*"))  # the requirements file is gone


# -- finding uv / the editor's Python ------------------------------------------------------------
def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    if not IS_WINDOWS:
        path.chmod(0o755)
    return path


def test_find_uv_bundled_then_setting_then_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert find_uv(None, search_path=str(empty)) is None  # from source: no bundle
    on_path = _exe(tmp_path / "path-bin" / f"uv{EXE}")
    found = find_uv(None, search_path=str(on_path.parent))
    assert found is not None and Path(found[0]).parent == on_path.parent
    mine = _exe(tmp_path / "mine" / f"uv{EXE}")
    assert find_uv(str(mine), search_path=str(on_path.parent)) == [str(mine)]
    # a setting that names nothing: PATH
    found = find_uv(str(tmp_path / "nope" / "uv"), search_path=str(on_path.parent))
    assert found is not None and Path(found[0]).parent == on_path.parent
    # the bundle wins over both
    tools = tmp_path / "tools"
    bundled_uv = _exe(tools / bundled.layout()["uv"][0])
    assert find_uv(str(mine), tools=tools, search_path=str(on_path.parent)) == [str(bundled_uv)]


def test_editor_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert pe.editor_python() == sys.executable  # from source: the running interpreter
    monkeypatch.setattr(pe, "is_frozen", lambda: True)
    tools = tmp_path / "tools"
    py = _exe(tools / bundled.layout()["python"][0])
    manifest = {"tools": {"python": {"version": "3.12.9"}}}
    (tools / bundled.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    version = pe.python_version()
    # the bundled Python is another version: ask uv for the editor's
    assert pe.editor_python(tools) == (str(py) if version == "3.12" else version)
    manifest["tools"]["python"]["version"] = f"{version}.1"
    (tools / bundled.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    assert pe.editor_python(tools) == str(py)


def test_uv_environment_is_isolated(envs: PluginEnvs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere")
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", "/elsewhere")
    env = envs._env()
    assert "VIRTUAL_ENV" not in env and "UV_PROJECT_ENVIRONMENT" not in env
    assert env["UV_PYTHON_INSTALL_DIR"] == str(envs.root / ".python")
    assert env["UV_CACHE_DIR"].endswith("uv-cache")


# -- the real uv (opt-in) -------------------------------------------------------------------------
def test_real_uv_creates_an_environment(tmp_path: Path, plugin: Path) -> None:
    if os.environ.get("U3K_TEST_REAL_UV") != "1":
        pytest.skip("set U3K_TEST_REAL_UV=1 to build an environment with the real uv (network)")
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not on PATH")
    envs = PluginEnvs(
        tmp_path / "plugin-envs",
        uv=lambda: [uv],
        env={"UV_CACHE_DIR": str(tmp_path / "uv-cache")},  # never the user's uv cache
    )
    lines: list[str] = []
    info = run(envs.ensure("sql", plugin, EnvSpec(("six",)), lines.append))
    assert info.ready and info.python is not None and info.python.is_file()
    assert info.site_packages is not None and (info.site_packages / "six.py").is_file()
    assert "six" in [n.lower() for n in run(envs.installed(str(info.python)))]
    run(envs.remove("sql"))
    assert envs.existing("sql") == {}


def test_real_uv_syncs_a_locked_plugin(tmp_path: Path, plugin: Path) -> None:
    if os.environ.get("U3K_TEST_REAL_UV") != "1":
        pytest.skip("set U3K_TEST_REAL_UV=1 to build an environment with the real uv (network)")
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not on PATH")
    cache = {"UV_CACHE_DIR": str(tmp_path / "uv-cache")}  # never the user's uv cache
    (plugin / "pyproject.toml").write_text(
        '[project]\nname = "sql"\nversion = "1.0.0"\nrequires-python = ">=3.12"\n'
        'dependencies = ["six"]\n',
        encoding="utf-8",
    )
    drop = ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    env = {k: v for k, v in os.environ.items() if k not in drop} | cache
    subprocess.run([uv, "lock"], cwd=plugin, env=env, check=True, capture_output=True)
    envs = PluginEnvs(tmp_path / "plugin-envs", uv=lambda: [uv], env=cache)
    info = run(envs.ensure("sql", plugin, env_spec(plugin, [], "plugin")))
    assert info.ready and info.mode == "lock"
    assert info.site_packages is not None and (info.site_packages / "six.py").is_file()
    assert not (plugin / ".venv").exists()  # nothing written into the plugin's folder
