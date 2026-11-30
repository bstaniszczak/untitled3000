"""A project with its own virtual environment whose language server is a console script.

Support for the ``lsp_venv`` check of ``--self-test`` (:mod:`untitled3000.ui.selftest`) and
its tests: :func:`make_project` makes ``<folder>/.venv`` with ``uv venv`` and installs a tiny
wheel built here (no network, no build backend) whose console script
``basedpyright-langserver`` is a minimal language server: it answers ``initialize``
(``serverInfo.name`` = :data:`SERVER_NAME`), ``null`` to any other request, ignores
notifications and quits on ``exit``. On Windows ``uv`` writes console scripts as its
launcher ``.exe``, which starts the venv's ``python.exe``, which in turn starts the base
Python named in ``pyvenv.cfg``.

With ``via_link`` the base Python is reached through a directory link the way uv's own
Pythons are (``…/uv/python/cpython-3.x-…`` is a junction to ``cpython-3.x.y-…``): an editor
running with Windows' RedirectionGuard (:func:`untitled3000.platform.redirection_guard`)
cannot start such a server — the launcher fails with "failed to spawn Python child
process … entity not found (os error 2)" or "No Python at …".

Blocking (subprocesses): call it off the GUI thread, or from a self-test run.
"""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from untitled3000.platform import make_directory_link
from untitled3000.services.process import popen_kwargs

PACKAGE = "u3k_selftest_lsp"
VERSION = "0.1.0"
SCRIPT = "basedpyright-langserver"  # the default Python server's command: found in the venv
SERVER_NAME = "u3k-selftest-lsp"

SERVER_SOURCE = f'''"""Minimal language server for the Untitled 3000 self-test (stdio, JSON-RPC)."""

import json
import sys


def main():
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    while True:
        length = None
        while True:
            line = inp.readline()
            if not line:
                return 0
            line = line.strip()
            if not line:
                break
            key, _, value = line.partition(b":")
            if key.strip().lower() == b"content-length":
                length = int(value)
        if length is None:
            continue
        msg = json.loads(inp.read(length))
        method = msg.get("method")
        if method == "exit":
            return 0
        if method is None or "id" not in msg:
            continue
        result = None
        if method == "initialize":
            result = {{"capabilities": {{}}, "serverInfo": {{"name": "{SERVER_NAME}"}}}}
        body = json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": result}}).encode()
        out.write(b"Content-Length: %d\\r\\n\\r\\n" % len(body) + body)
        out.flush()
'''


def _record_hash(data: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode()


def write_wheel(dest_dir: Path) -> Path:
    """Write the server's wheel (``py3-none-any``) into ``dest_dir``; returns its path."""
    dist_info = f"{PACKAGE}-{VERSION}.dist-info"
    files = {
        f"{PACKAGE}/__init__.py": SERVER_SOURCE.encode(),
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: {PACKAGE}\nVersion: {VERSION}\n"
        ).encode(),
        f"{dist_info}/WHEEL": (
            b"Wheel-Version: 1.0\nGenerator: untitled3000\nRoot-Is-Purelib: true\n"
            b"Tag: py3-none-any\n"
        ),
        f"{dist_info}/entry_points.txt": (
            f"[console_scripts]\n{SCRIPT} = {PACKAGE}:main\n"
        ).encode(),
    }
    record = [f"{name},{_record_hash(data)},{len(data)}" for name, data in files.items()]
    record.append(f"{dist_info}/RECORD,,")
    files[f"{dist_info}/RECORD"] = ("\n".join(record) + "\n").encode()
    dest_dir.mkdir(parents=True, exist_ok=True)
    wheel = dest_dir / f"{PACKAGE}-{VERSION}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return wheel


def uv_env(cache_dir: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for the ``uv`` calls: a private cache, no project / active venv."""
    env = {k: v for k, v in (os.environ if base is None else base).items()}
    for key in ("VIRTUAL_ENV", "UV_PYTHON", "UV_PROJECT_ENVIRONMENT", "CONDA_PREFIX"):
        env.pop(key, None)
    env["UV_CACHE_DIR"] = str(cache_dir)
    env["UV_NO_CONFIG"] = "1"
    return env


def venv_script(folder: Path) -> Path:
    """Where :func:`make_project` puts the server's console script."""
    if os.name == "nt":
        return folder / ".venv" / "Scripts" / f"{SCRIPT}.exe"
    return folder / ".venv" / "bin" / SCRIPT


def make_project(
    folder: Path, uv: str, python: str, *, via_link: bool = False, timeout: float = 120.0
) -> Path:
    """``<folder>/.venv`` (``uv venv --python <python>``) with the server installed, offline;
    returns the console script. ``via_link``: afterwards the venv's ``home`` (``pyvenv.cfg``)
    is a directory link (``<folder>/.u3k-selftest/python-link``) to the base Python's folder
    — made after uv ran, so uv itself never has to follow it. Raises ``OSError``,
    ``subprocess.CalledProcessError`` / ``TimeoutExpired``."""
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / ".u3k-selftest"
    wheel = write_wheel(work)
    env = uv_env(work / "uv-cache")
    venv = folder / ".venv"
    no_console: Any = popen_kwargs()
    for args in (
        ["venv", "--offline", "--python", python, str(venv)],
        ["pip", "install", "--offline", "--python", str(venv), str(wheel)],
    ):
        subprocess.run(
            [uv, *args], env=env, check=True, capture_output=True, timeout=timeout, **no_console
        )
    if via_link:
        link_home(venv, work / "python-link")
    return venv_script(folder)


def link_home(venv: Path, link: Path) -> Path:
    """Point ``venv``'s ``pyvenv.cfg`` ``home`` at ``link``, a new directory link to the
    current home; returns the old home. Raises ``OSError`` / ``ValueError`` (no home)."""
    cfg = venv / "pyvenv.cfg"
    lines = cfg.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "home":
            home = Path(value.strip())
            make_directory_link(home, link)
            lines[i] = f"home = {link}"
            cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return home
    raise ValueError(f"no home in {cfg}")
