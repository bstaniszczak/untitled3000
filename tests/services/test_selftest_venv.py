"""services.selftest_venv: the fake language server and the project venv of the
``lsp_venv`` self-test check."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Mapping
from pathlib import Path

import pytest

from untitled3000.services import selftest_venv

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
SHUTDOWN = {"jsonrpc": "2.0", "id": 2, "method": "shutdown"}
NOTE = {"jsonrpc": "2.0", "method": "initialized", "params": {}}
EXIT = {"jsonrpc": "2.0", "method": "exit"}


def _frames(*messages: Mapping[str, object]) -> bytes:
    out = b""
    for m in messages:
        body = json.dumps(m).encode()
        out += b"Content-Length: %d\r\n\r\n" % len(body) + body
    return out


def _responses(data: bytes) -> list[dict[str, object]]:
    out = []
    while data:
        head, _, rest = data.partition(b"\r\n\r\n")
        length = int(head.split(b":")[1])
        out.append(json.loads(rest[:length]))
        data = rest[length:]
    return out


def _talk(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv, input=_frames(INIT, NOTE, SHUTDOWN, EXIT), capture_output=True, timeout=60
    )


def test_wheel_has_the_console_script_and_a_valid_record(tmp_path: Path) -> None:
    wheel = selftest_venv.write_wheel(tmp_path)
    assert wheel.name == "u3k_selftest_lsp-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
        entry_points = z.read("u3k_selftest_lsp-0.1.0.dist-info/entry_points.txt").decode()
        record = z.read("u3k_selftest_lsp-0.1.0.dist-info/RECORD").decode().splitlines()
    assert "basedpyright-langserver = u3k_selftest_lsp:main" in entry_points
    assert {line.split(",")[0] for line in record} == names


def test_server_answers_initialize_and_quits_on_exit(tmp_path: Path) -> None:
    (tmp_path / "srv.py").write_text(
        selftest_venv.SERVER_SOURCE + "\nraise SystemExit(main())\n", encoding="utf-8"
    )
    r = _talk([sys.executable, str(tmp_path / "srv.py")])
    assert r.returncode == 0, r.stderr
    init, shutdown = _responses(r.stdout)
    assert init["id"] == 1
    assert init["result"] == {"capabilities": {}, "serverInfo": {"name": "u3k-selftest-lsp"}}
    assert shutdown == {"jsonrpc": "2.0", "id": 2, "result": None}


def test_uv_env_drops_the_active_venv(tmp_path: Path) -> None:
    env = selftest_venv.uv_env(
        tmp_path, {"PATH": "x", "VIRTUAL_ENV": "/v", "UV_PYTHON": "3.15", "UV_CACHE_DIR": "/c"}
    )
    assert env == {"PATH": "x", "UV_CACHE_DIR": str(tmp_path), "UV_NO_CONFIG": "1"}


def test_link_home_points_pyvenv_cfg_at_a_link(tmp_path: Path) -> None:
    home = tmp_path / "base"
    home.mkdir()
    (home / "marker").write_text("x", encoding="utf-8")
    venv = tmp_path / ".venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text(f"home = {home}\nversion_info = 3.15\n", encoding="utf-8")
    link = tmp_path / "link"
    assert selftest_venv.link_home(venv, link) == home
    assert (link / "marker").read_text(encoding="utf-8") == "x"
    cfg = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
    assert cfg == f"home = {link}\nversion_info = 3.15\n"


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_project_venv_console_script_runs_the_server(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    assert uv is not None
    script = selftest_venv.make_project(tmp_path / "proj", uv, sys.executable, via_link=True)
    assert script == selftest_venv.venv_script(tmp_path / "proj")
    r = _talk([str(script), "--stdio"])
    assert r.returncode == 0, r.stderr
    assert _responses(r.stdout)[0]["result"]["serverInfo"]["name"] == "u3k-selftest-lsp"  # pyright: ignore[reportIndexIssue, reportArgumentType, reportCallIssue]
