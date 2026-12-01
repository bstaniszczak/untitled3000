"""The programs bundled with an installed build (``core.bundled``) and the lookups that fall
back to them: language servers, Python language-server interpreter, debuggee Python,
ripgrep, git. Always the user's / project's / PATH copy first, the bundle last, nothing
when running from source."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import bundled
from untitled3000.core.file_index import resolve_rg
from untitled3000.services.dap.python import resolve_interpreter
from untitled3000.services.git import GitNotFound, GitRunner
from untitled3000.services.lsp.servers import (
    ServerSpec,
    effective_settings,
    fallback_python,
    resolve_command,
)

IS_WINDOWS = os.name == "nt"
EXE = ".exe" if IS_WINDOWS else ""


def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    if not IS_WINDOWS:
        path.chmod(0o755)
    return path


def _fake_bundle(tmp_path: Path) -> Path:
    tools = tmp_path / "bundle" / "tools"
    for argv in bundled.layout().values():
        for rel in argv:
            _exe(tools / rel)
    manifest = {"format": 1, "tools": {"ruff": {"version": "0.17.6"}, "node": {"version": "24"}}}
    (tools / bundled.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return tools


def _fake_venv_tool(root: Path, name: str) -> Path:
    bin_dir = root / ".venv" / ("Scripts" if IS_WINDOWS else "bin")
    (root / ".venv" / "pyvenv.cfg").parent.mkdir(parents=True, exist_ok=True)
    (root / ".venv" / "pyvenv.cfg").write_text("", encoding="utf-8")
    return _exe(bin_dir / f"{name}{EXE}")


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake bundle that ``core.bundled`` reports as the installed build's."""
    t = _fake_bundle(tmp_path)
    monkeypatch.setattr(bundled, "tools_dir", lambda: t)
    return t


@pytest.fixture
def empty_path(tmp_path: Path) -> str:
    d = tmp_path / "empty-path"
    d.mkdir()
    return str(d)


# == core.bundled ===============================================================================
def test_no_bundle_when_running_from_source() -> None:
    bundled.tools_dir.cache_clear()
    assert bundled.tools_dir() is None
    assert bundled.program("ruff") is None
    assert bundled.versions() == {}
    assert not bundled.is_bundled(sys.executable)


def test_tools_dir_of_a_frozen_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    meipass = tmp_path / "app" / "_internal"
    (meipass / "tools").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    bundled.tools_dir.cache_clear()
    try:
        assert bundled.tools_dir() is None  # no manifest: not a bundle
        (meipass / "tools" / bundled.MANIFEST).write_text("{}", encoding="utf-8")
        bundled.tools_dir.cache_clear()
        assert bundled.tools_dir() == meipass / "tools"
        # macOS: _MEIPASS is Contents/Frameworks, the tools are in Contents/Resources
        frameworks = tmp_path / "X.app" / "Contents" / "Frameworks"
        frameworks.mkdir(parents=True)
        res = tmp_path / "X.app" / "Contents" / "Resources" / "tools"
        res.mkdir(parents=True)
        (res / bundled.MANIFEST).write_text("{}", encoding="utf-8")
        monkeypatch.setattr(sys, "_MEIPASS", str(frameworks), raising=False)
        bundled.tools_dir.cache_clear()
        assert bundled.tools_dir() == res
    finally:
        bundled.tools_dir.cache_clear()


def test_program_and_names(tools: Path) -> None:
    assert bundled.program("ruff") == [str(tools / "ruff" / f"ruff{EXE}")]
    bp = bundled.program("basedpyright-langserver")
    assert bp == [
        str(tools / "node" / f"node{EXE}"),
        str(tools / "basedpyright" / "langserver.index.js"),
    ]
    assert bundled.program("python3") == bundled.program("python")
    assert bundled.program("unknown-tool") is None
    if IS_WINDOWS:
        assert bundled.program("Ruff.EXE") == bundled.program("ruff")
        assert bundled.program("git") == [str(tools / "git" / "cmd" / "git.exe")]
    else:
        assert bundled.program("git") is None  # MinGit is Windows only
    (tools / "ruff" / f"ruff{EXE}").unlink()
    assert bundled.program("ruff") is None  # files missing: not offered


def test_is_bundled_and_versions(tools: Path, tmp_path: Path) -> None:
    assert bundled.is_bundled(tools / "node" / f"node{EXE}")
    assert not bundled.is_bundled(tmp_path / "elsewhere" / "node")
    assert not bundled.is_bundled(None)
    assert bundled.versions() == {"ruff": "0.17.6", "node": "24"}


def test_layout_matches_the_build_script() -> None:
    """``packaging/bundle_tools.py`` lays the folder out from ``bundled.layout()``."""
    text = (Path(__file__).resolve().parents[1] / "packaging" / "bundle_tools.py").read_text(
        encoding="utf-8"
    )
    for name in bundled.layout(windows=True):
        assert f'"{name}"' in text, name


# == language servers ===========================================================================
def test_resolution_order_venv_path_bundle(tools: Path, tmp_path: Path, empty_path: str) -> None:
    root = tmp_path / "project"
    root.mkdir()
    # nothing else: the bundled copy, configured arguments kept
    assert resolve_command(["ruff", "server"], root, search_path=empty_path) == [
        str(tools / "ruff" / f"ruff{EXE}"),
        "server",
    ]
    assert resolve_command(
        ["basedpyright-langserver", "--stdio"], root, search_path=empty_path
    ) == [
        str(tools / "node" / f"node{EXE}"),
        str(tools / "basedpyright" / "langserver.index.js"),
        "--stdio",
    ]
    # PATH beats the bundle
    on_path = _exe(tmp_path / "path-bin" / f"ruff{EXE}")
    found = resolve_command(["ruff", "server"], root, search_path=str(on_path.parent))
    assert found is not None and Path(found[0]).parent == on_path.parent
    # the project's venv beats PATH — in a trusted folder only
    in_venv = _fake_venv_tool(root, "ruff")
    found = resolve_command(["ruff", "server"], root, search_path=str(on_path.parent))
    assert found is not None and Path(found[0]).parent == on_path.parent
    found = resolve_command(
        ["ruff", "server"], root, search_path=str(on_path.parent), trusted=True
    )
    assert found is not None and Path(found[0]).parent == in_venv.parent


def test_a_configured_path_is_never_replaced(tools: Path, tmp_path: Path, empty_path: str) -> None:
    missing = tmp_path / "my-tools" / f"ruff{EXE}"
    assert resolve_command([str(missing), "server"], tmp_path, search_path=empty_path) is None
    own = _exe(tmp_path / "my-tools" / f"ruff{EXE}")
    found = resolve_command([str(own), "server"], tmp_path, search_path=empty_path)
    assert found is not None and Path(found[0]) == own
    assert not bundled.is_bundled(found[0])


def test_no_bundle_no_fallback(tmp_path: Path, empty_path: str) -> None:
    bundled.tools_dir.cache_clear()
    assert bundled.program("basedpyright-langserver") is None
    # (the editor's own environment may still have it: a source checkout's .venv)
    found = resolve_command(["basedpyright-langserver"], tmp_path, search_path=empty_path)
    assert found is None or len(found) == 1
    # an explicit fake bundle folder works without a frozen build (what the tests above do)
    t = _fake_bundle(tmp_path)
    found = resolve_command(["ruff"], tmp_path, search_path=empty_path, tools=t)
    assert found == [str(t / "ruff" / f"ruff{EXE}")]


def test_python_path_for_the_language_server(tools: Path, tmp_path: Path, empty_path: str) -> None:
    root = tmp_path / "project"
    root.mkdir()
    spec = ServerSpec("basedpyright", ("x",), ("python",))
    py = str(tools / bundled.layout()["python"][0])
    # no venv, no python on PATH: the bundled interpreter
    assert fallback_python(root, search_path=empty_path) == py
    assert effective_settings(spec, root, search_path=empty_path) == {"python": {"pythonPath": py}}
    # python on PATH: the server finds it itself (trusted folder); an untrusted folder
    # names it, so the server never looks for one inside the folder
    on_path = _exe(tmp_path / "py-bin" / ("python.exe" if IS_WINDOWS else "python3"))
    assert fallback_python(root, search_path=str(on_path.parent), trusted=True) is None
    assert effective_settings(spec, root, search_path=str(on_path.parent), trusted=True) == {}
    found = fallback_python(root, search_path=str(on_path.parent))
    assert found is not None and Path(found) == on_path
    # the project's venv wins over both — in a trusted folder only
    venv_py = _fake_venv_tool(root, "python")
    assert fallback_python(root, search_path=empty_path, trusted=True) == str(venv_py)
    assert fallback_python(root, search_path=empty_path) == py
    # a configured pythonPath is kept
    own = ServerSpec("b", ("x",), ("python",), settings={"python": {"pythonPath": "/my/py"}})
    assert effective_settings(own, root, search_path=empty_path)["python"]["pythonPath"] == "/my/py"


# == debuggee interpreter ======================================================================
def test_debuggee_python_falls_back_to_the_bundle(
    tools: Path, tmp_path: Path, empty_path: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    interp = resolve_interpreter(root, search_path=empty_path)
    assert interp.source == "bundled" and bundled.is_bundled(interp.path)
    on_path = _exe(tmp_path / "py-bin" / ("python.exe" if IS_WINDOWS else "python3"))
    assert resolve_interpreter(root, search_path=str(on_path.parent)).source == "path"
    _fake_venv_tool(root, "python")
    assert resolve_interpreter(root, search_path=empty_path).source == "venv"


# == ripgrep ===================================================================================
def test_rg_setting_path_then_bundle(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, empty_path: str
) -> None:
    monkeypatch.setenv("PATH", empty_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-winget"))
    assert resolve_rg() == str(tools / "rg" / f"rg{EXE}")
    on_path = _exe(tmp_path / "rg-bin" / f"rg{EXE}")
    monkeypatch.setenv("PATH", str(on_path.parent))
    found = resolve_rg()
    assert found is not None and Path(found).parent == on_path.parent
    own = _exe(tmp_path / "mine" / f"rg{EXE}")
    assert resolve_rg(str(own)) == str(own)


# == git =======================================================================================
@pytest.mark.skipif(not IS_WINDOWS, reason="MinGit is bundled on Windows only")
def test_git_falls_back_to_the_bundled_mingit(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, empty_path: str
) -> None:
    monkeypatch.setenv("PATH", empty_path)
    assert GitRunner().executable() == str(tools / "git" / "cmd" / "git.exe")
    on_path = _exe(tmp_path / "git-bin" / "git.exe")
    monkeypatch.setenv("PATH", str(on_path.parent))
    assert Path(GitRunner().executable()).parent == on_path.parent
    # a configured git.path that does not exist is an error, never the bundle
    with pytest.raises(GitNotFound):
        GitRunner(str(tmp_path / "nope" / "git.exe")).executable()


def test_bundled_stdlib_is_precompiled_with_unchecked_hashes() -> None:
    """macOS / Linux: the bundled Python's stdlib is byte-compiled at build time with
    ``unchecked-hash`` .pyc files, so the installed app never writes ``__pycache__`` into
    its (signed / read-only) bundle — a write would break the macOS signature."""
    text = (Path(__file__).resolve().parents[1] / "packaging" / "bundle_tools.py").read_text(
        encoding="utf-8"
    )
    assert "def precompile_stdlib(" in text
    assert '"--invalidation-mode", "unchecked-hash"' in text
    assert "if not IS_WIN:\n        precompile_stdlib(dst_exe, out)" in text


@pytest.mark.parametrize("version", ["3.12", "3.15"])
def test_bundled_stdlib_folder_is_found_for_any_version(tmp_path: Path, version: str) -> None:
    """``precompile_stdlib`` and the copy filter find ``lib/python3.N`` whatever version
    ``PYTHON_REQUEST`` bundles (the fallback Python is independent of the editor's own)."""
    path = Path(__file__).resolve().parents[1] / "packaging" / "bundle_tools.py"
    spec = importlib.util.spec_from_file_location("u3k_bundle_tools", path)
    assert spec is not None and spec.loader is not None
    bt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bt)
    lib = tmp_path / "lib"
    (lib / f"python{version}").mkdir(parents=True)
    (lib / f"libpython{version}.so.1.0").write_bytes(b"")  # files and other folders: ignored
    (lib / "python3.pc").write_bytes(b"")
    (lib / "pkgconfig").mkdir()
    assert bt.stdlib_dir(tmp_path) == lib / f"python{version}"
    (lib / "python3.99").mkdir()
    with pytest.raises(SystemExit):
        bt.stdlib_dir(tmp_path)


# == uv (plugin environments) ===================================================================
def _bundle_tools_module() -> object:
    path = Path(__file__).resolve().parents[1] / "packaging" / "bundle_tools.py"
    spec = importlib.util.spec_from_file_location("u3k_bundle_tools_uv", path)
    assert spec is not None and spec.loader is not None
    bt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bt)
    return bt


def test_uv_is_bundled_on_every_platform_with_a_pinned_checksum() -> None:
    """uv is part of every build (Windows / Linux / macOS, like ripgrep): a pinned release
    asset with the SHA-256 the release publishes, in the layout of both OS families."""
    bt: Any = _bundle_tools_module()
    assert bundled.layout(windows=True)["uv"] == ("uv/uv.exe",)
    assert bundled.layout(windows=False)["uv"] == ("uv/uv",)
    assert set(bt.UV_ASSETS) == set(bt.RIPGREP_ASSETS)  # the platforms the builds target
    assert re.fullmatch(r"\d+\.\d+\.\d+", bt.UV_VERSION)
    for (os_name, _machine), (asset, sha) in bt.UV_ASSETS.items():
        assert re.fullmatch(r"[0-9a-f]{64}", sha), asset
        assert asset.startswith("uv-") and asset.endswith(
            ".zip" if os_name == "windows" else ".tar.gz"
        )
        if os_name == "linux":
            assert "musl" in asset  # static: no glibc requirement (the AppImage's check)
    text = Path(bt.__file__).read_text(encoding="utf-8")
    assert '("uv", lambda: bundle_uv(tools, lic, cache), ["uv"])' in text
    assert '("uv", [*map(str, _rel(tools, "uv")), "--version"])' in text
    assert "LICENSE-MIT" in text and "LICENSE-APACHE" in text


def test_uv_is_listed_in_the_third_party_notices() -> None:
    bt: Any = _bundle_tools_module()
    notices = (Path(__file__).resolve().parents[1] / "THIRD-PARTY-NOTICES.md").read_text(
        encoding="utf-8"
    )
    row = next(ln for ln in notices.splitlines() if ln.startswith("| uv "))
    assert f"| {bt.UV_VERSION} |" in row and "MIT" in row and "Apache-2.0" in row


@pytest.mark.parametrize("kind", ["zip", "tar"])
def test_extract_uv_takes_only_the_uv_binary(tmp_path: Path, kind: str) -> None:
    bt: Any = _bundle_tools_module()
    exe = f"uv{bt.EXE}"
    if kind == "zip":
        archive = tmp_path / "uv-x.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(exe, b"UV")
            z.writestr(f"uvx{bt.EXE}", b"UVX")
    else:
        archive = tmp_path / "uv-x.tar.gz"
        with tarfile.open(archive, "w:gz") as t:
            for name, data in ((f"uv-x/{exe}", b"UV"), (f"uv-x/uvx{bt.EXE}", b"UVX")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    dst = tmp_path / "tools" / "uv" / exe
    bt.extract_uv(archive, dst)
    assert dst.read_bytes() == b"UV"
    assert sorted(p.name for p in dst.parent.iterdir()) == [exe]
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("README.md", b"")
    if kind == "zip":
        with pytest.raises(SystemExit):
            bt.extract_uv(empty, tmp_path / "other" / exe)
