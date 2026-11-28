"""Fixtures for the MicroPython service tests: a fake board per test."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from untitled3000.services.micropython.fake import FakeBoard


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "u3k-home"))


@pytest.fixture
def board() -> Iterator[FakeBoard]:
    b = FakeBoard(
        files={
            "/main.py": "print('main ran')\n",
            "/lib/sensor.py": "def read(x):\n    return 10 // x\n",
        },
        reset_delay=0.2,
    )
    yield b
    b.close()
