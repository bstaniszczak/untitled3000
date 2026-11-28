"""Terminal profiles: parsing, the default profile of a project, and the launch through
``claude_target.launch_spec`` (WSL projects run inside their own distribution)."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from untitled3000.core import jsonc
from untitled3000.core.claude_target import LOGIN_SCRIPT, BridgeEndpoint
from untitled3000.core.paths import package_data_dir
from untitled3000.core.terminal_profiles import (
    Profile,
    available,
    claude_profile_id,
    default_profile_id,
    parse_profiles,
    plan_launch,
    plan_target,
    program_candidates,
    resolve_cwd,
    terminal_env,
)
from untitled3000.platform import IS_WINDOWS

WSL_ROOT = r"\\wsl.localhost\Ubuntu-22.04\home\me\proj"
WIN_ROOT = r"D:\work\proj"


def _defaults() -> dict[str, Profile]:
    text = (package_data_dir() / "default_settings.jsonc").read_text(encoding="utf-8")
    profiles, errors = parse_profiles(jsonc.loads(text)["terminal"]["profiles"])
    assert errors == []
    return profiles


def test_default_profiles() -> None:
    p = _defaults()
    assert [x.id for x in available(p, "windows")] == ["powershell", "wsl", "claude"]
    assert [x.id for x in available(p, "linux")] == ["shell", "claude"]
    assert p["powershell"].command == ("pwsh.exe", "powershell.exe")
    assert p["claude"].kind == "claude" and p["wsl"].kind == "wsl"


def test_parse_reports_and_skips_broken_entries() -> None:
    profiles, errors = parse_profiles(
        {
            "ok": {"name": "Python", "command": "python", "args": ["-q"], "env": {"A": 1}},
            "Bad-Id": {"command": ["x"]},
            "nokind": {"kind": "tmux", "command": ["x"]},
            "nocmd": {"name": "x"},
            "hidden": {"command": ["x"], "enabled": False},
            "claude2": {"kind": "claude"},  # command may be empty for claude / wsl
        }
    )
    assert set(profiles) == {"ok", "hidden", "claude2"}
    assert profiles["ok"].command == ("python",) and profiles["ok"].env == {"A": "1"}
    assert not profiles["hidden"].available_on("windows")
    assert len(errors) == 3
    assert parse_profiles([])[1]


@pytest.mark.parametrize(
    ("root", "project", "user", "platform", "expected"),
    [
        (WIN_ROOT, None, "", "windows", "powershell"),
        (WSL_ROOT, None, "", "windows", "wsl"),  # a project inside WSL → its distro
        (WSL_ROOT, None, "powershell", "windows", "wsl"),  # the auto-default beats the user's
        (WSL_ROOT, {"terminal": {"default_profile": "powershell"}}, "", "windows", "powershell"),
        (WIN_ROOT, {"terminal.default_profile": "wsl"}, "", "windows", "wsl"),  # dotted key
        (WIN_ROOT, {"terminal": {"default_profile": "nope"}}, "wsl", "windows", "wsl"),
        (WIN_ROOT, None, "claude", "windows", "claude"),
        (None, None, "", "windows", "powershell"),
        ("/home/me/p", None, "", "linux", "shell"),
        ("/home/me/p", None, "powershell", "linux", "shell"),  # not offered on Linux
    ],
)
def test_default_profile_id(
    root: str | None, project: dict[str, Any] | None, user: str, platform: str, expected: str
) -> None:
    got = default_profile_id(
        _defaults(), project_root=root, project=project, user_default=user, platform=platform
    )
    assert got == expected


def test_claude_profile_id() -> None:
    p = {**_defaults(), "claude_win": Profile("claude_win", "Claude (Windows)", "claude")}
    assert claude_profile_id(p, platform="windows") == "claude"
    proj = {"terminal": {"claude_profile": "claude_win"}}
    assert claude_profile_id(p, project=proj, platform="windows") == "claude_win"
    assert claude_profile_id(p, user_default="claude_win", platform="windows") == "claude_win"
    only = {"x": Profile("x", "X", "claude")}
    assert claude_profile_id(only, platform="linux") == "x"
    assert claude_profile_id({}, platform="linux") is None


def test_terminal_env_drops_ide_and_editor_variables() -> None:
    env = terminal_env(
        {
            "PATH": "p",
            "U3K_HOME": "x",
            "TERM_PROGRAM": "vscode",
            "VSCODE_PID": "1",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_SSE_PORT": "9",
            "HOME": "/h",
        }
    )
    assert env == {"PATH": "p", "HOME": "/h", "TERM": "xterm-256color", "COLORTERM": "truecolor"}


def test_program_candidates_expand_variables() -> None:
    shell = _defaults()["shell"]
    assert program_candidates(shell, {"SHELL": "/bin/zsh"}) == ["/bin/zsh", "/bin/bash", "/bin/sh"]
    assert program_candidates(shell, {}) == ["/bin/bash", "/bin/sh"]


def test_resolve_cwd(tmp_path: Path) -> None:
    prof = Profile("x", "X", command=("x",))
    assert resolve_cwd(prof, tmp_path / "sub", tmp_path) == tmp_path / "sub"
    rel = Profile("x", "X", command=("x",), cwd="build")
    assert resolve_cwd(rel, tmp_path / "sub", tmp_path) == tmp_path / "build"


# == launches (Windows semantics, pure) ======================================================
def _plan(pid: str, root: str, **kw: Any) -> Any:
    profiles = {**_defaults(), **kw.pop("extra", {})}
    return plan_launch(
        profiles[pid],
        terminal_id="t1",
        project_root=Path(root),
        folder=Path(root),
        base_env={"PATH": r"C:\Windows", "U3K_HOME": "x"},
        is_windows=True,
        **kw,
    )


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_wsl_project_shell_is_the_distros_login_shell() -> None:
    plan = _plan("wsl", WSL_ROOT)
    assert plan.target.kind == "wsl" and plan.target.distro == "Ubuntu-22.04"
    assert plan.spec.argv == ("wsl.exe", "-d", "Ubuntu-22.04", "--cd", "/home/me/proj")
    assert plan.spec.cwd is None
    assert "U3K_HOME" not in plan.spec.env and plan.spec.env["WSL_UTF8"] == "1"


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_wsl_project_claude_runs_inside_the_distro_through_the_login_shell() -> None:
    plan = _plan("claude", WSL_ROOT)
    assert plan.is_claude and plan.target.linux_cwd == "/home/me/proj"
    head = ("wsl.exe", "-d", "Ubuntu-22.04", "--cd", "/home/me/proj", "--exec")
    assert plan.spec.argv == (*head, "sh", "-c", LOGIN_SCRIPT, "u3k", "claude")
    # with the bridge: its variables as env K=V on the command line (never the token)
    target = plan.target.with_bridge(BridgeEndpoint(4711, "secret"), None)
    plan = _plan("claude", WSL_ROOT, target=target)
    env_part = (
        "env",
        "CLAUDE_CODE_SSE_PORT=4711",
        "ENABLE_IDE_INTEGRATION=true",
        "CLAUDE_CODE_IDE_HOST_OVERRIDE=127.0.0.1",  # a WSL claude reaches the host this way
    )
    assert plan.spec.argv == (*head, *env_part, "sh", "-c", LOGIN_SCRIPT, "u3k", "claude")
    assert "secret" not in " ".join(plan.spec.argv)
    wslenv = _plan("claude", WSL_ROOT, target=target, env_via="wslenv")
    assert wslenv.spec.env["CLAUDE_CODE_SSE_PORT"] == "4711"
    assert "CLAUDE_CODE_SSE_PORT/u" in wslenv.spec.env["WSLENV"]


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_windows_project_profiles() -> None:
    ps = _plan("powershell", WIN_ROOT, program=r"C:\pwsh\pwsh.exe")
    assert ps.spec.argv == (r"C:\pwsh\pwsh.exe", "-NoLogo")
    assert ps.target.kind == "windows" and PureWindowsPath(ps.spec.cwd) == PureWindowsPath(WIN_ROOT)
    claude = _plan("claude", WIN_ROOT, program=r"C:\u\.local\bin\claude.exe")
    assert claude.target.kind == "windows" and claude.spec.argv == (r"C:\u\.local\bin\claude.exe",)
    target = claude.target.with_bridge(BridgeEndpoint(4711, "secret"), None)
    claude = _plan("claude", WIN_ROOT, program="claude", target=target)
    assert claude.spec.env["CLAUDE_CODE_SSE_PORT"] == "4711"
    wsl = _plan("wsl", WIN_ROOT)  # the default distribution, in the project folder
    assert wsl.target.kind == "windows" and wsl.spec.argv == ("wsl.exe",)


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_run_in_overrides() -> None:
    extra = {
        "claude_win": Profile("claude_win", "C", "claude", ("claude",), run_in="windows"),
        "claude_wsl": Profile("claude_wsl", "C", "claude", ("claude",), run_in="wsl", distro="Deb"),
        "deb": Profile("deb", "Debian", "wsl", ("wsl.exe",), distro="Deb"),
    }
    win = _plan("claude_win", WSL_ROOT, extra=extra, program=r"C:\c\claude.exe")
    assert win.target.kind == "windows" and win.spec.argv == (r"C:\c\claude.exe",)
    inside = _plan("claude_wsl", WIN_ROOT, extra=extra)
    assert inside.target.distro == "Deb" and inside.target.linux_cwd == "/mnt/d/work/proj"
    deb = _plan("deb", WIN_ROOT, extra=extra)
    assert deb.spec.argv == ("wsl.exe", "-d", "Deb", "--cd", "/mnt/d/work/proj")
    ps = _plan("powershell", WSL_ROOT, program="pwsh.exe")  # a shell stays on Windows
    assert ps.target.kind == "windows" and ps.spec.argv == ("pwsh.exe", "-NoLogo")
    nodistro = Profile("x", "X", "claude", ("claude",), run_in="wsl")
    with pytest.raises(ValueError):
        plan_target(nodistro, terminal_id="t", project_root=Path(WIN_ROOT), folder=Path(WIN_ROOT))


def test_posix_launch() -> None:
    plan = plan_launch(
        _defaults()["shell"],
        terminal_id="t1",
        project_root=Path("/home/me/p"),
        folder=Path("/home/me/p"),
        base_env={"SHELL": "/bin/zsh", "PATH": "/usr/bin"},
        program="/bin/zsh",
        is_windows=False,
    )
    assert plan.target.kind == "posix" and plan.spec.argv == ("/bin/zsh", "-l")
    assert plan.spec.env["TERM"] == "xterm-256color"
