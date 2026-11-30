"""The Claude Code installation check (services/claude_install.py) with a fake PATH lookup
and a fake wsl.exe — the real ``claude`` is never looked up or run."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence

import pytest

from untitled3000.core.claude_presence import Detection, Site
from untitled3000.core.claude_target import LOGIN_SCRIPT
from untitled3000.services import process
from untitled3000.services.claude_install import ClaudeDetector
from untitled3000.services.process import CompletedProcess
from untitled3000.services.wsl import LOCATE_SCRIPT, ProbeResult, WslPrograms

HOST = Site("host", ("claude-x", "claude"), profile_id="claude")
WSL = Site("wsl", ("claude",), distro="Ubuntu", profile_id="claude")


def fake_path(found: dict[str, str]) -> tuple[list[str], object]:
    asked: list[str] = []

    def find(name: str, env: Mapping[str, str]) -> str | None:
        asked.append(name)
        return found.get(name)

    return asked, find


def test_host_first_alternative_found_on_path() -> None:
    asked, find = fake_path({"claude": r"C:\Users\me\.local\bin\claude.exe"})
    det = asyncio.run(ClaudeDetector(find=find).detect(HOST, {"PATH": "x"}))  # type: ignore[arg-type]
    assert det == Detection(HOST, "found", path=r"C:\Users\me\.local\bin\claude.exe")
    assert asked == ["claude-x", "claude"]


def test_host_missing_is_not_cached() -> None:
    found: dict[str, str] = {}
    _asked, find = fake_path(found)
    d = ClaudeDetector(find=find)  # type: ignore[arg-type]
    assert asyncio.run(d.detect(HOST, {})).state == "missing"
    found["claude"] = "/usr/local/bin/claude"  # installed meanwhile
    assert asyncio.run(d.detect(HOST, {})).state == "found"


def test_no_profile_is_missing_with_the_reason() -> None:
    site = Site("none", reason="no Claude Code terminal profile")
    det = asyncio.run(ClaudeDetector(find=lambda n, e: None).detect(site, {}))
    assert det == Detection(site, "missing", detail="no Claude Code terminal profile")


def test_a_failing_lookup_is_unknown_never_raises() -> None:
    def boom(name: str, env: Mapping[str, str]) -> str | None:
        raise OSError("disk on fire")

    det = asyncio.run(ClaudeDetector(find=boom).detect(HOST, {}))
    assert det.state == "unknown" and "disk on fire" in det.detail


# == inside WSL: the probe through the login shell =============================================
def fake_wsl(monkeypatch: pytest.MonkeyPatch, rc: int, out: bytes = b"") -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    async def run(argv: Sequence[str], **kw: object) -> CompletedProcess:
        calls.append(tuple(argv))
        return CompletedProcess(tuple(argv), rc, out, b"")

    monkeypatch.setattr(process, "run", run)
    return calls


def test_wsl_found_through_the_login_shell_without_running_claude(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_wsl(monkeypatch, 0, b"Welcome from .bashrc\n/home/me/.local/bin/claude\n")
    d = ClaudeDetector(wsl=WslPrograms(wsl="wsl.exe"))
    det = asyncio.run(d.detect(WSL, {}))
    assert det == Detection(WSL, "found", path="/home/me/.local/bin/claude")
    assert calls == [
        (
            "wsl.exe", "-d", "Ubuntu", "--cd", "/", "--exec", "env",
            "sh", "-c", LOGIN_SCRIPT, "u3k", "sh", "-c", LOCATE_SCRIPT, "u3k", "claude",
        )
    ]  # fmt: skip
    assert "--version" not in calls[0]


def test_wsl_answer_is_cached_per_distribution_until_forgotten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_wsl(monkeypatch, 1)
    progs = WslPrograms(wsl="wsl.exe")
    d = ClaudeDetector(wsl=progs)
    det = asyncio.run(d.detect(WSL, {}))
    assert det.state == "missing" and det.detail == "claude is not installed in Ubuntu"
    asyncio.run(d.detect(WSL, {}))
    assert len(calls) == 1  # once per distribution
    other = Site("wsl", ("claude",), distro="Debian", profile_id="claude")
    progs.remember(ProbeResult("Debian", "claude", True, "/usr/bin/claude"), login=True)
    d.forget(WSL)  # Claude: Check Installation
    assert progs.cached("Debian", "claude", login=True) is not None  # others stay
    asyncio.run(d.detect(WSL, {}))
    assert len(calls) == 2
    assert asyncio.run(d.detect(other, {})).state == "found"
    assert len(calls) == 2


def test_wsl_not_found_by_the_shell_127(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wsl(monkeypatch, 127)
    det = asyncio.run(ClaudeDetector(wsl=WslPrograms(wsl="wsl.exe")).detect(WSL, {}))
    assert det.state == "missing"


def test_wsl_failure_is_unknown_so_nothing_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_wsl(monkeypatch, 2, b"something odd")
    det = asyncio.run(ClaudeDetector(wsl=WslPrograms(wsl="wsl.exe")).detect(WSL, {}))
    assert det.state == "unknown" and det.detail == "something odd"

    async def timeout(argv: Sequence[str], **kw: object) -> CompletedProcess:
        raise TimeoutError

    monkeypatch.setattr(process, "run", timeout)
    det = asyncio.run(ClaudeDetector(wsl=WslPrograms(wsl="wsl.exe", timeout=1)).detect(WSL, {}))
    assert det.state == "unknown" and "did not answer" in det.detail
