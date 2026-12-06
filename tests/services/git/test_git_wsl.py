"""WSL transport of the git runner without a real WSL: mode selection, probe caching,
fallback notices, environment, path translation of outputs, the command log form."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from git_helpers import run

from untitled3000.services.git import CommandLog, GitRunner, GitSettings, settings_from
from untitled3000.services.git.repo import _output_path  # pyright: ignore[reportPrivateUsage]
from untitled3000.services.git.runner import GitOutput, wsl_git_env
from untitled3000.services.wsl import ProbeResult, WslPrograms

UNC = "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"


def programs(ok: bool, detail: str = "git version 2.43.0") -> WslPrograms:
    p = WslPrograms(wsl="C:\\nowhere\\wsl.exe")
    p.remember(ProbeResult("Ubuntu", "git", ok, detail))
    return p


def test_target_for_wsl_paths_only() -> None:
    r = GitRunner(wsl=programs(True))
    assert run(r.wsl_target(UNC)) == ("Ubuntu", "/home/me/proj")
    assert run(r.wsl_target("//wsl$/Ubuntu/home/me/proj/sub dir")) == (
        "Ubuntu",
        "/home/me/proj/sub dir",
    )
    assert run(r.wsl_target("C:\\work\\proj")) is None
    assert run(r.wsl_target(None)) is None


def test_windows_mode_never_goes_inside() -> None:
    r = GitRunner(wsl=programs(True), wsl_mode="windows")
    assert run(r.wsl_target(UNC)) is None
    r.set_wsl_mode("inside")
    assert r.wsl_mode == "inside"


def test_probe_failure_falls_back_once_with_a_notice() -> None:
    notices: list[str] = []
    r = GitRunner(wsl=programs(False, "git is not installed in Ubuntu"), on_notice=notices.append)
    assert run(r.wsl_target(UNC)) is None
    assert run(r.wsl_target(UNC + "\\other")) is None
    assert len(notices) == 1
    assert "git is not installed in Ubuntu" in notices[0]
    assert "git.wsl_mode" in notices[0]
    assert r.fallback_reason("ubuntu") == "git is not installed in Ubuntu"


def test_a_wsl_failure_is_tried_again_later(monkeypatch: pytest.MonkeyPatch) -> None:
    from untitled3000.services.git import runner as runner_mod

    now = [1000.0]
    monkeypatch.setattr(runner_mod.time, "monotonic", lambda: now[0])
    notices: list[str] = []
    r = GitRunner(wsl=programs(True), on_notice=notices.append)
    assert run(r.wsl_target(UNC)) == ("Ubuntu", "/home/me/proj")
    r._fall_back("Ubuntu", "no answer", retry=True)  # pyright: ignore[reportPrivateUsage]
    assert run(r.wsl_target(UNC)) is None
    assert r.fallback_reason("Ubuntu") == "no answer"
    now[0] += runner_mod.FALLBACK_RETRY_S - 1
    assert run(r.wsl_target(UNC)) is None
    now[0] += 2  # WSL is back: the distribution's git again
    assert run(r.wsl_target(UNC)) == ("Ubuntu", "/home/me/proj")
    assert r.fallback_reason("Ubuntu") is None
    # it fails again: the user was told once already
    r._fall_back("Ubuntu", "no answer", retry=True)  # pyright: ignore[reportPrivateUsage]
    assert run(r.wsl_target(UNC)) is None
    assert len(notices) == 1


def test_a_missing_git_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from untitled3000.services.git import runner as runner_mod

    now = [1000.0]
    monkeypatch.setattr(runner_mod.time, "monotonic", lambda: now[0])
    r = GitRunner(wsl=programs(False, "git is not installed in Ubuntu"))
    assert run(r.wsl_target(UNC)) is None
    now[0] += runner_mod.FALLBACK_RETRY_S * 10
    assert run(r.wsl_target(UNC)) is None
    assert r.fallback_reason("Ubuntu") == "git is not installed in Ubuntu"


def test_broken_notice_callback_is_harmless() -> None:
    def boom(_msg: str) -> None:
        raise RuntimeError("ui gone")

    r = GitRunner(wsl=programs(False, "nope"), on_notice=boom)
    assert run(r.wsl_target(UNC)) is None


def test_mode_change_forgets_fallback_and_probes() -> None:
    progs = programs(False, "nope")
    r = GitRunner(wsl=progs, wsl_mode="inside")
    run(r.wsl_target(UNC))
    assert r.fallback_reason("Ubuntu") == "nope"
    r.set_wsl_mode("windows")
    assert r.fallback_reason("Ubuntu") is None
    assert progs.cached("Ubuntu", "git") is None


def test_probe_is_cached() -> None:
    calls: list[str] = []

    class Counting(WslPrograms):
        async def _probe(self, distro, program, env, *, login=False):  # type: ignore[override]
            calls.append(distro)
            return ProbeResult(distro, program, True, "git version 2")

    progs = Counting(wsl="C:\\nowhere\\wsl.exe")
    r = GitRunner(wsl=progs)

    async def many() -> None:
        import asyncio

        await asyncio.gather(*(r.wsl_target(UNC) for _ in range(5)))
        await r.wsl_target(UNC)

    run(many())
    assert calls == ["Ubuntu"]


def test_inner_environment() -> None:
    env, unset = wsl_git_env(False, {"GIT_CONFIG_GLOBAL": "/dev/null"})
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["LANGUAGE"] == "C"
    assert env["GIT_EDITOR"] == ":"
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert "GIT_DIR" in unset and "GIT_INDEX_FILE" in unset
    assert "GIT_OPTIONAL_LOCKS" not in unset
    env_w, unset_w = wsl_git_env(True, {})
    assert "GIT_OPTIONAL_LOCKS" not in env_w and "GIT_OPTIONAL_LOCKS" in unset_w
    # no Windows variables leak into the Linux side
    assert "PATH" not in env and "SYSTEMROOT" not in env


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")
def test_output_paths_translated_only_for_wsl_output() -> None:
    inside = GitOutput(("git",), 0, b"", b"", 0.0, "Ubuntu")
    assert _output_path(inside, "/home/me/proj/.git") == Path(UNC + "\\.git")
    windows = GitOutput(("git",), 0, b"", b"", 0.0)
    assert _output_path(windows, "//wsl.localhost/Ubuntu/home/me/proj") == Path(UNC)
    assert _output_path(windows, "C:/work/proj") == Path("C:/work/proj")


def test_command_log_shows_the_wsl_command() -> None:
    log = CommandLog()
    rec = log.start(
        ["wsl.exe", "-d", "Ubuntu", "…"],
        UNC,
        write=False,
        display=("git", "status", "--porcelain=v2"),
        wsl=("Ubuntu", "/home/me/my proj"),
    )
    assert rec.command_line == (
        "wsl.exe -d Ubuntu --cd '/home/me/my proj' git status --porcelain=v2"
    )
    assert rec.tool == "git"


def test_wsl_mode_setting() -> None:
    assert GitSettings().wsl_mode == "inside"
    assert settings_from(lambda k, d: "windows" if k == "git.wsl_mode" else d).wsl_mode == (
        "windows"
    )
    assert settings_from(lambda k, d: "elsewhere" if k == "git.wsl_mode" else d).wsl_mode == (
        "inside"
    )


@pytest.mark.parametrize("mode", ["inside", "windows"])
def test_windows_paths_unaffected(mode: str, repo_path: Path) -> None:
    from untitled3000.services.git import discover

    r = GitRunner(wsl=programs(True), wsl_mode=mode)  # type: ignore[arg-type]
    loc = run(discover(repo_path, r))
    assert loc is not None and loc.root == repo_path
    assert r.log.entries()[-1].wsl is None
