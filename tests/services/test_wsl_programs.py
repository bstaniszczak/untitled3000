"""The WSL program probe (services/wsl.WslPrograms) with a fake wsl.exe: the ``--version``
probe of git / the forge CLIs and the ``login`` probe (``command -v`` in the login shell)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from untitled3000.core.claude_target import LOGIN_SCRIPT
from untitled3000.services import process
from untitled3000.services.process import CompletedProcess
from untitled3000.services.wsl import LOCATE_SCRIPT, ProbeResult, WslPrograms


def fake_wsl(monkeypatch: pytest.MonkeyPatch, rc: int, out: bytes = b"") -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    async def run(argv: Sequence[str], **kw: object) -> CompletedProcess:
        calls.append(tuple(argv))
        return CompletedProcess(tuple(argv), rc, out, b"")

    monkeypatch.setattr(process, "run", run)
    return calls


def test_login_probe_locates_through_the_login_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_wsl(monkeypatch, 0, b"motd from .bashrc\n/home/me/.nvm/bin/tool\n")
    res = asyncio.run(WslPrograms(wsl="wsl.exe").probe("Ubuntu", "tool", login=True))
    assert res == ProbeResult("Ubuntu", "tool", True, "/home/me/.nvm/bin/tool")
    assert calls == [
        (
            "wsl.exe", "-d", "Ubuntu", "--cd", "/", "--exec", "env",
            "sh", "-c", LOGIN_SCRIPT, "u3k", "sh", "-c", LOCATE_SCRIPT, "u3k", "tool",
        )
    ]  # fmt: skip


@pytest.mark.parametrize(("login", "rc"), [(True, 1), (True, 127), (False, 127)])
def test_not_installed_is_marked_missing(
    monkeypatch: pytest.MonkeyPatch, login: bool, rc: int
) -> None:
    fake_wsl(monkeypatch, rc)
    res = asyncio.run(WslPrograms(wsl="wsl.exe").probe("Ubuntu", "tool", login=login))
    assert not res.ok and res.missing and res.detail == "tool is not installed in Ubuntu"


def test_a_version_probe_exit_1_is_not_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wsl(monkeypatch, 1, b"")
    res = asyncio.run(WslPrograms(wsl="wsl.exe").probe("Ubuntu", "git"))
    assert not res.ok and not res.missing


def test_login_and_version_probes_are_cached_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_wsl(monkeypatch, 0, b"git version 2.43\n")
    progs = WslPrograms(wsl="wsl.exe")
    asyncio.run(progs.probe("Ubuntu", "git"))
    asyncio.run(progs.probe("Ubuntu", "git", login=True))
    asyncio.run(progs.probe("Ubuntu", "git", login=True))
    assert len(calls) == 2
    assert progs.cached("Ubuntu", "git") is not None
    assert progs.cached("ubuntu", "git", login=True) is not None
    progs.forget()
    assert progs.cached("Ubuntu", "git", login=True) is None


def test_forget_one_distribution(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_wsl(monkeypatch, 0, b"/usr/bin/tool\n")
    progs = WslPrograms(wsl="wsl.exe")
    for distro in ("Ubuntu", "Debian"):
        asyncio.run(progs.probe(distro, "tool", login=True))
    progs.forget("UBUNTU")
    assert progs.cached("Ubuntu", "tool", login=True) is None
    assert progs.cached("Debian", "tool", login=True) is not None
    asyncio.run(progs.probe("Ubuntu", "tool", login=True))
    assert len(calls) == 3
