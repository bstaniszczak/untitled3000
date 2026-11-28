from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest

from untitled3000.core.wsl import Distro
from untitled3000.services import process, wsl
from untitled3000.services.process import CompletedProcess


def fake_wsl(
    monkeypatch: pytest.MonkeyPatch,
    installed: tuple[int, bytes],
    running: tuple[int, bytes],
    homes: dict[str, tuple[str, ...]] | None = None,
) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    async def run(argv: Sequence[str], **kw: object) -> CompletedProcess:
        calls.append(tuple(argv))
        rc, out = running if "--running" in argv else installed
        return CompletedProcess(tuple(argv), rc, out, b"")

    monkeypatch.setattr(process, "run", run)
    monkeypatch.setattr(wsl, "list_homes", lambda d: (homes or {}).get(d, ()))
    return calls


def u16(*names: str) -> bytes:
    return "".join(n + "\r\n" for n in names).encode("utf-16-le")


def test_list_distros_marks_running_and_lists_their_homes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_wsl(
        monkeypatch,
        installed=(0, u16("Ubuntu-22.04", "docker-desktop", "Debian")),
        running=(0, u16("Ubuntu-22.04", "docker-desktop")),
        homes={"Ubuntu-22.04": ("me",), "Debian": ("never-read",)},
    )
    got = asyncio.run(wsl.list_distros(wsl="wsl.exe"))
    assert got == [Distro("Ubuntu-22.04", True, ("me",)), Distro("Debian", False, ())]
    assert sorted(calls) == [("wsl.exe", "-l", "--running", "-q"), ("wsl.exe", "-l", "-q")]


def test_list_distros_include_internal(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wsl(monkeypatch, (0, u16("docker-desktop")), (1, b""))
    assert asyncio.run(wsl.list_distros(wsl="wsl.exe", include=["docker-desktop"])) == [
        Distro("docker-desktop", False, ())
    ]


def test_list_distros_without_wsl_or_distributions(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wsl(monkeypatch, (-1, u16("Windows Subsystem for Linux has no installed")), (1, b""))
    assert asyncio.run(wsl.list_distros(wsl="wsl.exe")) == []
    monkeypatch.setattr(wsl, "find_wsl", lambda: None)
    assert asyncio.run(wsl.list_distros()) == []


def test_list_distros_wsl_exe_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run(argv: Sequence[str], **kw: object) -> CompletedProcess:
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(process, "run", run)
    assert asyncio.run(wsl.list_distros(wsl="missing-wsl.exe")) == []


def test_list_homes_of_missing_distro_is_empty() -> None:
    assert wsl.list_homes("no-such-distro-u3k") == ()


def _real_distro() -> str | None:
    if wsl.find_wsl() is None:
        return None
    distros = asyncio.run(wsl.list_distros())
    running = [d for d in distros if d.running]
    return running[0].name if running else None


@pytest.mark.skipif(_real_distro() is None, reason="needs a running WSL distribution")
def test_real_wsl_running_distribution_has_a_readable_root() -> None:
    name = _real_distro()
    assert name is not None
    root = Path(rf"\\wsl.localhost\{name}") / ""
    assert root.is_dir()
    assert all((root / "home" / h).is_dir() for h in wsl.list_homes(name))
