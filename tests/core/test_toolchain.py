"""Finding native toolchain programs (core/toolchain.py): lookup order, PE imports, the
Python DLL that LLVM's lldb needs on Windows."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

import pytest

from untitled3000.core import toolchain
from untitled3000.core.toolchain import (
    find_dll_dir,
    find_program,
    llvm_bin_dirs,
    pe_imports,
    python_dll_dirs,
    python_dll_needed,
)

IS_WINDOWS = sys.platform == "win32"


def _exe(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / (name + (".exe" if IS_WINDOWS else ""))
    p.write_bytes(b"")
    if not IS_WINDOWS:
        p.chmod(0o755)
    return p


def test_find_program_order(tmp_path: Path) -> None:
    on_path, llvm = tmp_path / "path", tmp_path / "llvm"
    in_llvm = _exe(llvm, "lldb-dap")
    found = find_program("lldb-dap", extra_dirs=[llvm], search_path=str(on_path))
    assert found is not None and Path(found) == in_llvm
    in_path = _exe(on_path, "lldb-dap")
    found = find_program("lldb-dap", extra_dirs=[llvm], search_path=str(on_path))
    assert found is not None and Path(found) == in_path  # PATH first
    # a later name is tried in every folder before the next folder
    old = _exe(tmp_path / "old", "lldb-vscode")
    found = find_program(("lldb-dap", "lldb-vscode"), extra_dirs=[old.parent], search_path="")
    assert found is not None and Path(found) == old
    assert find_program("nothing-here", extra_dirs=[llvm], search_path=str(on_path)) is None


def test_find_program_configured_is_not_a_fallback(tmp_path: Path) -> None:
    tool = _exe(tmp_path / "bin", "gdb")
    found = find_program("gdb", configured=str(tool), search_path="")
    assert found is not None and Path(found) == tool
    rel = find_program("gdb", configured="bin/" + tool.name, root=tmp_path, search_path="")
    assert rel is not None and Path(rel) == tool
    # a bare configured name is looked up on PATH (a cross gdb such as xtensa-esp32-elf-gdb)
    cross = _exe(tmp_path / "esp", "xtensa-esp32-elf-gdb")
    found = find_program("gdb", configured="xtensa-esp32-elf-gdb", search_path=str(cross.parent))
    assert found is not None and Path(found) == cross
    missing = str(tmp_path / "nope" / "gdb")
    assert find_program("gdb", configured=missing, extra_dirs=[tool.parent]) is None


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows install folders")
def test_llvm_bin_dirs_windows(tmp_path: Path) -> None:
    pf = tmp_path / "pf"
    (pf / "LLVM" / "bin").mkdir(parents=True)
    scoop = tmp_path / "home" / "scoop" / "apps" / "llvm" / "current" / "bin"
    scoop.mkdir(parents=True)
    env = {"ProgramFiles": str(pf), "USERPROFILE": str(tmp_path / "home")}
    dirs = llvm_bin_dirs(env)
    assert dirs[:2] == [pf / "LLVM" / "bin", scoop]


def test_llvm_bin_dirs_only_existing() -> None:
    assert all(d.is_dir() for d in llvm_bin_dirs())


def _fake_pe(path: Path, dlls: list[str]) -> None:
    """A minimal PE32+ file: DOS header, PE header, optional header with the import
    directory, one section holding the import descriptors and the DLL names."""
    sec_rva, sec_raw = 0x1000, 0x200
    names_off = 20 * (len(dlls) + 1)
    blob = bytearray()
    name_rvas = []
    strings = bytearray()
    for d in dlls:
        name_rvas.append(sec_rva + names_off + len(strings))
        strings += d.encode() + b"\0"
    for rva in name_rvas:
        blob += struct.pack("<IIIII", 1, 0, 0, rva, 1)
    blob += b"\0" * 20 + strings
    pe = 0x80
    opt_size = 112 + 16 * 8
    head = bytearray(sec_raw)
    head[0:2] = b"MZ"
    head[0x3C:0x40] = struct.pack("<I", pe)
    head[pe : pe + 4] = b"PE\0\0"
    head[pe + 4 : pe + 24] = struct.pack("<HHIIIHH", 0x8664, 1, 0, 0, 0, opt_size, 0)
    opt = pe + 24
    head[opt : opt + 2] = struct.pack("<H", 0x20B)
    head[opt + 112 + 8 : opt + 112 + 16] = struct.pack("<II", sec_rva, len(blob))
    sec = opt + opt_size
    head[sec : sec + 8] = b".idata\0\0"
    head[sec + 8 : sec + 24] = struct.pack("<IIII", len(blob), sec_rva, len(blob), sec_raw)
    path.write_bytes(bytes(head) + bytes(blob))


def test_pe_imports(tmp_path: Path) -> None:
    lib = tmp_path / "liblldb.dll"
    _fake_pe(lib, ["python310.dll", "KERNEL32.dll"])
    assert pe_imports(lib) == ["python310.dll", "KERNEL32.dll"]
    assert python_dll_needed(tmp_path) == "python310.dll"
    _fake_pe(lib, ["KERNEL32.dll"])
    assert python_dll_needed(tmp_path) is None
    assert python_dll_needed(tmp_path / "none") is None
    junk = tmp_path / "junk.dll"
    junk.write_bytes(b"MZ" + b"\0" * 10)  # truncated
    assert pe_imports(junk) == []
    (tmp_path / "text.dll").write_text("not a PE file", encoding="utf-8")
    assert pe_imports(tmp_path / "text.dll") == []
    assert pe_imports(tmp_path / "missing.dll") == []


@pytest.mark.skipif(not IS_WINDOWS, reason="a real PE file")
def test_pe_imports_of_the_python_executable() -> None:
    # python.exe of a venv is a launcher (imports KERNEL32 only); the base one links pythonXY
    assert "kernel32.dll" in [n.lower() for n in pe_imports(sys.executable)]
    base = getattr(sys, "_base_executable", sys.executable)
    imports = [n.lower() for n in pe_imports(base)]
    assert f"python3{sys.version_info.minor}.dll" in imports or "kernel32.dll" in imports


def test_python_dll_dirs_and_find_dll_dir(tmp_path: Path) -> None:
    local, roaming = tmp_path / "local", tmp_path / "roaming"
    user = local / "Programs" / "Python" / "Python310"
    uv = roaming / "uv" / "python" / "cpython-3.10.18-windows-x86_64-none"
    other_uv = roaming / "uv" / "python" / "cpython-3.12.1-windows-x86_64-none"
    for d in (user, uv, other_uv):
        d.mkdir(parents=True)
    env = {"LOCALAPPDATA": str(local), "APPDATA": str(roaming), "PATH": ""}
    assert python_dll_dirs("python310.dll", env) == [user, uv]
    assert python_dll_dirs("kernel32.dll", env) == []
    assert find_dll_dir("python310.dll", env=env) == (None, False)
    (uv / "python310.dll").write_bytes(b"")
    assert find_dll_dir("python310.dll", env=env) == (uv, False)
    (user / "python310.dll").write_bytes(b"")
    assert find_dll_dir("python310.dll", env=env) == (user, False)
    on_path = tmp_path / "onpath"
    on_path.mkdir()
    (on_path / "python310.dll").write_bytes(b"")
    env["PATH"] = os.pathsep.join([str(tmp_path / "x"), str(on_path)])
    assert find_dll_dir("python310.dll", env=env) == (on_path, True)
    # a configured folder is the only place looked at
    assert find_dll_dir("python310.dll", configured=str(tmp_path / "x"), env=env) == (None, False)
    assert find_dll_dir("python310.dll", configured=str(uv), env=env) == (uv, False)


def test_toolchain_is_platform_neutral() -> None:
    assert (".exe" if IS_WINDOWS else "") == toolchain.EXE_SUFFIX


def test_python_dll_dirs_skip_folders_other_users_can_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review B-8: any user may create C:/Python3XY; a DLL planted there would be loaded into
    lldb-dap. Only the user's own and administrator-owned install folders are candidates."""
    monkeypatch.setattr(Path, "is_dir", lambda self: True)
    env = {"LOCALAPPDATA": str(tmp_path), "ProgramFiles": str(tmp_path / "pf")}
    dirs = python_dll_dirs("python310.dll", env)
    assert Path("C:/Python310") not in dirs
    assert tmp_path / "Programs" / "Python" / "Python310" in dirs
    assert tmp_path / "pf" / "Python310" in dirs
