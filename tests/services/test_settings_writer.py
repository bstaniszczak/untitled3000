"""The settings writer (``services/settings_writer.py``, Plugin API 1.3.0 ``ctx.settings.set``)
without windows: a setting written into a file keeping its comments, bytes (CRLF, BOM),
in order per file, errors reported."""

from __future__ import annotations

import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from untitled3000.core import jsonc
from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.services.settings_writer import SettingsWriter, write_setting


@pytest.fixture
def runtime() -> Iterator[AsyncRuntime]:
    rt = AsyncRuntime().start()
    yield rt
    rt.shutdown()


def test_write_setting_keeps_bytes_crlf_and_bom(tmp_path: Path) -> None:
    file = tmp_path / "settings.jsonc"
    file.write_bytes('\ufeff{\r\n  // mine\r\n  "a": 1\r\n}\r\n'.encode())
    assert write_setting(file, ["p", "k"], "v", scope="user")
    data = file.read_bytes()
    assert data.startswith('\ufeff{\r\n  // mine\r\n  "a": 1,\r\n'.encode())
    assert jsonc.loads(data.decode("utf-8")) == {"a": 1, "p": {"k": "v"}}
    assert not write_setting(file, ["p", "k"], "v", scope="user")  # unchanged: not written
    missing = tmp_path / "new" / "project.json"
    assert not write_setting(missing, ["p", "k"], None, scope="project", remove=True)
    assert not missing.exists()
    assert write_setting(missing, ["p", "k"], 1, scope="project")
    assert jsonc.loads(missing.read_text(encoding="utf-8")) == {"settings": {"p": {"k": 1}}}


def test_writer_runs_in_order_and_reports_errors(runtime: AsyncRuntime, tmp_path: Path) -> None:
    file = tmp_path / "settings.jsonc"
    writer = SettingsWriter(runtime)
    futures = [writer.write(file, ["p", "n"], n, scope="user") for n in range(20)]
    last = writer.write(file, ["p", "done"], True, scope="user", after=lambda: "read back")
    assert [f.result(10)[0] for f in futures] == [True] * 20
    assert last.result(10) == (True, "read back")
    assert jsonc.loads(file.read_text(encoding="utf-8")) == {"p": {"n": 19, "done": True}}
    file.write_text("{ broken", encoding="utf-8")
    with pytest.raises(jsonc.JsoncError):
        writer.write(file, ["p", "n"], 1, scope="user").result(10)
    assert file.read_text(encoding="utf-8") == "{ broken"


def test_write_setting_keeps_a_symlinked_settings_file_a_link(tmp_path: Path) -> None:
    """``settings.jsonc`` kept in a dotfiles repo stays a link and keeps its mode (D-33)."""
    real = tmp_path / "dotfiles" / "settings.jsonc"
    real.parent.mkdir()
    real.write_bytes(b'{\n  "a": 1\n}\n')
    if sys.platform != "win32":
        real.chmod(0o640)
    link = tmp_path / "config" / "settings.jsonc"
    link.parent.mkdir()
    try:
        link.symlink_to(real)
    except OSError as e:  # Windows without Developer Mode
        pytest.skip(f"cannot create symlinks here: {e}")
    assert write_setting(link, ["b"], 2, scope="user")
    assert link.is_symlink()
    assert jsonc.loads(real.read_text(encoding="utf-8")) == {"a": 1, "b": 2}
    if sys.platform != "win32":
        assert stat.S_IMODE(real.stat().st_mode) == 0o640
    assert sorted(p.name for p in real.parent.iterdir()) == ["settings.jsonc"]
