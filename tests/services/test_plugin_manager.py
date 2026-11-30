"""Plugin manager service against local bare repositories (file:// URLs — no network)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.plugin_helpers import GIT, PluginRepo, copy_fixture, isolated_git_env, zip_of

from untitled3000.core.plugin_store import InstalledPlugin
from untitled3000.services import plugin_manager as pm
from untitled3000.services.git import GitRunner
from untitled3000.services.plugin_manager import PluginInstallError, PluginManager


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if GIT is None:
        pytest.skip("git not found")
    for k, v in isolated_git_env(tmp_path / "gitcfg").items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "home"))


@pytest.fixture
def plugins_dir(tmp_path: Path) -> Path:
    return tmp_path / "home" / "data" / "plugins"


@pytest.fixture
def manager(plugins_dir: Path) -> PluginManager:
    return PluginManager(plugins_dir, GitRunner(), editor_version="0.0.1")


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[PluginRepo]:
    r = PluginRepo(tmp_path / "remote", "sample_tools")
    r.publish("1.0.0")
    r.publish("1.1.0")
    r.publish("2.0.0-rc.1")
    yield r


def leftovers(plugins_dir: Path) -> list[str]:
    return sorted(p.name for p in plugins_dir.iterdir()) if plugins_dir.exists() else []


def version_in(path: Path) -> str:
    return json.loads((path / "plugin.json").read_text(encoding="utf-8"))["version"]


def test_install_takes_the_newest_release_tag(
    manager: PluginManager, repo: PluginRepo, plugins_dir: Path
) -> None:
    assert run(manager.remote_tags(repo.url)) == ["v1.0.0", "v1.1.0", "v2.0.0-rc.1"]
    res = run(manager.install(repo.url))
    e = res.entry
    assert (e.name, e.ref, e.ref_kind, e.version, e.source) == (
        "sample_tools",
        "v1.1.0",
        "tag",
        "1.1.0",
        "git",
    )
    assert e.repo_url == repo.url and e.installed
    assert leftovers(plugins_dir) == ["sample_tools"]
    assert version_in(plugins_dir / "sample_tools") == "1.1.0"
    assert res.warnings == ()


def test_install_explicit_tag_and_branch(
    manager: PluginManager, repo: PluginRepo, plugins_dir: Path
) -> None:
    res = run(manager.install(repo.url, ref="v1.0.0"))
    assert res.entry.ref == "v1.0.0" and res.manifest.version == "1.0.0"
    with pytest.raises(PluginInstallError, match="already installed"):
        run(manager.install(repo.url, ref="v1.1.0"))
    assert leftovers(plugins_dir) == ["sample_tools"]
    repo.publish("3.0.0-dev", tag=None, branch="develop")
    res = run(manager.install(repo.url, ref="develop", kind="branch", replace_existing=True))
    assert (res.entry.ref, res.entry.ref_kind, res.manifest.version) == (
        "develop",
        "branch",
        "3.0.0-dev",
    )


def test_no_version_tags(manager: PluginManager, tmp_path: Path, plugins_dir: Path) -> None:
    r = PluginRepo(tmp_path / "remote", "sample_tools")
    r.publish("1.0.0", tag="latest")
    with pytest.raises(PluginInstallError, match="no version tags"):
        run(manager.install(r.url))
    assert leftovers(plugins_dir) == []


def test_bad_url(manager: PluginManager, tmp_path: Path, plugins_dir: Path) -> None:
    with pytest.raises(PluginInstallError, match="cannot read"):
        run(manager.install((tmp_path / "nothing.git").as_uri()))
    with pytest.raises(PluginInstallError, match="no URL"):
        run(manager.install("  "))
    assert leftovers(plugins_dir) == []


def test_invalid_manifest_leaves_nothing_behind(
    manager: PluginManager, tmp_path: Path, plugins_dir: Path
) -> None:
    r = PluginRepo(tmp_path / "remote", "bad_manifest")
    r.publish("1.0.0")  # a valid version, the rest stays broken
    with pytest.raises(PluginInstallError, match="invalid plugin") as e:
        run(manager.install(r.url))
    assert '"entry"' in str(e.value)
    assert leftovers(plugins_dir) == []  # the staging clone is gone too


def test_too_new_plugin_is_refused(
    manager: PluginManager, tmp_path: Path, plugins_dir: Path
) -> None:
    r = PluginRepo(tmp_path / "remote", "sample_tools")
    r.publish("1.0.0", min_editor_version="99.0.0")
    with pytest.raises(PluginInstallError, match=r"needs Untitled 3000 99\.0\.0"):
        run(manager.install(r.url))
    assert leftovers(plugins_dir) == []


def test_forbidden_imports_are_warnings(manager: PluginManager, tmp_path: Path) -> None:
    r = PluginRepo(tmp_path / "remote", "forbidden")
    r.publish("0.1.0")
    res = run(manager.install(r.url))
    assert any("untitled3000.core" in w for w in res.warnings)


def test_check_and_update(manager: PluginManager, repo: PluginRepo, plugins_dir: Path) -> None:
    entry = run(manager.install(repo.url)).entry
    assert run(manager.check(entry)) is None  # v1.1.0 is the newest release
    repo.publish("1.2.0", edit={"helpers.py": "def greet(g, n):\n    return 'v1.2'\n"})
    info = run(manager.check(entry))
    assert info is not None and (info.current, info.latest, info.kind) == (
        "v1.1.0",
        "v1.2.0",
        "tag",
    )
    res = run(manager.update(replace_enabled(entry, False), info.latest))
    assert res.entry.ref == "v1.2.0" and not res.entry.enabled  # keeps enabled state
    assert "v1.2" in (plugins_dir / "sample_tools" / "helpers.py").read_text(encoding="utf-8")
    assert leftovers(plugins_dir) == ["sample_tools"]
    assert run(manager.check(res.entry)) is None


def replace_enabled(e: InstalledPlugin, enabled: bool) -> InstalledPlugin:
    from dataclasses import replace

    return replace(e, enabled=enabled)


def test_broken_update_keeps_the_working_version(
    manager: PluginManager, repo: PluginRepo, plugins_dir: Path
) -> None:
    entry = run(manager.install(repo.url)).entry
    repo.publish("1.3.0", entry="gone:activate")
    with pytest.raises(PluginInstallError, match="entry module"):
        run(manager.update(entry))
    assert version_in(plugins_dir / "sample_tools") == "1.1.0"
    assert leftovers(plugins_dir) == ["sample_tools"]


def test_prerelease_pin_sees_prereleases(manager: PluginManager, repo: PluginRepo) -> None:
    entry = run(manager.install(repo.url, ref="v2.0.0-rc.1")).entry
    assert run(manager.check(entry)) is None
    repo.publish("2.0.0-rc.2")
    info = run(manager.check(entry))
    assert info is not None and info.latest == "v2.0.0-rc.2"


def test_branch_install_update_check(manager: PluginManager, repo: PluginRepo) -> None:
    entry = run(manager.install(repo.url, ref="main", kind="branch")).entry
    assert run(manager.check(entry)) is None
    repo.publish("1.5.0", tag=None)
    info = run(manager.check(entry))
    assert info is not None and info.kind == "branch" and info.current != info.latest
    res = run(manager.update(entry))
    assert res.manifest.version == "1.5.0" and res.entry.ref == "main"


def test_check_all_collects_errors(
    manager: PluginManager, repo: PluginRepo, tmp_path: Path
) -> None:
    good = run(manager.install(repo.url, ref="v1.0.0")).entry
    gone = InstalledPlugin(
        "gone", repo_url=(tmp_path / "x.git").as_uri(), ref="v1.0.0", ref_kind="tag", source="git"
    )
    local = InstalledPlugin("mine", source="local")
    updates, errors = run(manager.check_all([good, gone, local]))
    assert [u.name for u in updates] == ["sample_tools"]
    assert [n for n, _ in errors] == ["gone"]


def test_remove(manager: PluginManager, repo: PluginRepo, plugins_dir: Path) -> None:
    run(manager.install(repo.url))
    trashed: list[Path] = []

    def trash(p: Path) -> None:
        trashed.append(p)
        pm.force_rmtree(p)  # the clone has read-only git objects

    run(manager.remove("sample_tools", to_trash=trash))
    assert trashed == [plugins_dir / "sample_tools"] and leftovers(plugins_dir) == []
    run(manager.install(repo.url))
    run(manager.remove("sample_tools", to_trash=None))
    assert leftovers(plugins_dir) == []


# -- zip fallback ----------------------------------------------------------------------------
def test_direct_zip_url(manager: PluginManager, tmp_path: Path, plugins_dir: Path) -> None:
    src = copy_fixture("sample_tools", tmp_path / "src", version="1.4.0")
    archive = tmp_path / "sample.zip"
    archive.write_bytes(zip_of(src))
    res = run(manager.install(archive.as_uri()))
    assert (res.entry.source, res.entry.ref, res.manifest.version) == ("zip", "", "1.4.0")
    assert (plugins_dir / "sample_tools" / "main.py").is_file()
    assert run(manager.check(res.entry)) is None  # a plain archive has nothing to compare


def test_zip_fallback_without_git(plugins_dir: Path, tmp_path: Path) -> None:
    src = copy_fixture("sample_tools", tmp_path / "src", version="1.1.0")
    fetched: list[str] = []

    def fetch(url: str) -> bytes:
        fetched.append(url)
        if "api.github.com" in url:
            return json.dumps(
                [{"name": "v1.0.0"}, {"name": "v1.1.0"}, {"name": "nightly"}]
            ).encode()
        return zip_of(src, top="sample-1.1.0")

    no_git = GitRunner(str(tmp_path / "no-such-git.exe"))
    mgr = PluginManager(plugins_dir, no_git, editor_version="0.0.1", fetch=fetch)
    res = run(mgr.install("https://github.com/someone/sample-plugin"))
    assert fetched == [
        "https://api.github.com/repos/someone/sample-plugin/tags?per_page=100",
        "https://github.com/someone/sample-plugin/archive/refs/tags/v1.1.0.zip",
    ]
    assert (res.entry.source, res.entry.ref, res.entry.ref_kind) == ("zip", "v1.1.0", "tag")
    assert leftovers(plugins_dir) == ["sample_tools"]
    # the update check of a zip install uses the API too
    fetched.clear()
    assert run(mgr.check(res.entry)) is None
    assert fetched == ["https://api.github.com/repos/someone/sample-plugin/tags?per_page=100"]
    with pytest.raises(PluginInstallError, match="git was not found"):
        run(mgr.install("https://example.com/x.git"))


def test_unpack_zip_refuses_escaping_paths(tmp_path: Path) -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("top/plugin.json", "{}")
        zf.writestr("top/../../evil.txt", "x")
    with pytest.raises(PluginInstallError, match="unsafe"):
        pm.unpack_zip(buf.getvalue(), tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()
    with pytest.raises(PluginInstallError, match="not a zip"):
        pm.unpack_zip(b"nope", tmp_path / "out2")


def test_url_helpers() -> None:
    assert pm.hosted_repo("https://github.com/me/repo.git") == ("github.com", "me/repo")
    assert pm.hosted_repo("git@gitlab.com:group/sub/proj.git") == ("gitlab.com", "group/sub/proj")
    assert pm.hosted_repo("https://example.com/me/repo") is None
    assert (
        pm.archive_url("https://github.com/me/repo", "v1.0.0", "tag")
        == "https://github.com/me/repo/archive/refs/tags/v1.0.0.zip"
    )
    assert (
        pm.archive_url("https://github.com/me/repo", "dev", "branch")
        == "https://github.com/me/repo/archive/refs/heads/dev.zip"
    )
    assert (
        pm.archive_url("https://gitlab.com/g/proj", "v1.0.0", "tag")
        == "https://gitlab.com/g/proj/-/archive/v1.0.0/proj-v1.0.0.zip"
    )
    assert pm.tags_api_url("https://gitlab.com/g/proj") == (
        "https://gitlab.com/api/v4/projects/g%2Fproj/repository/tags?per_page=100"
    )
    assert pm.parse_install_spec("https://x/y") == ("https://x/y", None, None)
    assert pm.parse_install_spec(" https://x/y  v1.2.0 ") == ("https://x/y", "v1.2.0", "tag")
    assert pm.parse_install_spec("https://x/y tag:v1") == ("https://x/y", "v1", "tag")
    assert pm.parse_install_spec("https://x/y branch:dev") == ("https://x/y", "dev", "branch")
    assert pm.parse_install_spec("") == ("", None, None)


def test_cleanup_staging(plugins_dir: Path) -> None:
    (plugins_dir / ".staging-abc" / "x").mkdir(parents=True)
    (plugins_dir / ".old-def").mkdir()
    (plugins_dir / "keep").mkdir()
    pm.cleanup_staging(plugins_dir)
    assert leftovers(plugins_dir) == ["keep"]
