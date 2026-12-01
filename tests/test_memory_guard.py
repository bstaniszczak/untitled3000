"""The test-process memory cap (tests/_memory_guard.py)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _memory_guard as guard

ROOT = Path(__file__).resolve().parent.parent


def test_limit_from_the_environment_value() -> None:
    assert guard.limit_bytes("") == 16 * 1024**3
    assert guard.limit_bytes("2") == 2 * 1024**3
    assert guard.limit_bytes("0.5") == 512 * 1024**2
    assert guard.limit_bytes("junk") == 16 * 1024**3
    for off in ("0", "off", "OFF", "no", "false", "-1"):
        assert guard.limit_bytes(off) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object cap")
def test_an_allocation_over_the_cap_fails_instead_of_growing() -> None:
    code = (
        "from tests import _memory_guard as g\n"
        "assert g.install()\n"
        "try:\n"
        "    bytearray(1024**3)\n"
        "except MemoryError:\n"
        "    raise SystemExit(7)\n"
        "raise SystemExit(0)\n"
    )
    env = {**os.environ, guard.ENV: "0.25"}
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, timeout=60, check=False)
    assert proc.returncode == 7
