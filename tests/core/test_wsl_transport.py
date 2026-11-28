"""Pure parts of running programs inside WSL (``core/wsl.py``): argv, display, paths, modes."""

from __future__ import annotations

import pytest

from untitled3000.core.wsl import (
    RUN_SCRIPT,
    WSL_SERVICE_ERROR,
    host_path,
    is_service_error,
    parse_wsl_mode,
    wsl_command,
    wsl_display,
)


def test_wsl_command_layout() -> None:
    argv = wsl_command(
        r"C:\Windows\System32\wsl.exe",
        "Ubuntu-22.04",
        "/home/me/my project",
        ["git", "status", ":(literal)dir with space/zażółć.txt", ""],
        env={"LC_ALL": "C.UTF-8", "GIT_TERMINAL_PROMPT": "0"},
        unset=["GIT_DIR", "GIT_INDEX_FILE"],
    )
    assert argv[:7] == [
        r"C:\Windows\System32\wsl.exe",
        "-d",
        "Ubuntu-22.04",
        "--cd",
        "/",
        "--exec",
        "env",
    ]
    rest = argv[7:]
    assert rest[:4] == ["-u", "GIT_DIR", "-u", "GIT_INDEX_FILE"]
    assert rest[4:6] == ["LC_ALL=C.UTF-8", "GIT_TERMINAL_PROMPT=0"]
    i = rest.index("sh")
    assert rest[i : i + 3] == ["sh", "-c", RUN_SCRIPT]
    # $0, the working directory, then the program's argv untouched (no quoting at all)
    assert rest[i + 3 :] == [
        "u3k",
        "/home/me/my project",
        "git",
        "status",
        ":(literal)dir with space/zażółć.txt",
        "",
    ]


def test_wsl_command_without_env() -> None:
    argv = wsl_command("wsl.exe", "Debian", "/", ["glab", "--version"])
    assert argv[argv.index("env") + 1] == "sh"
    assert argv[-2:] == ["glab", "--version"]


def test_run_script_shape() -> None:
    # the parts the transport depends on (see the RUN_SCRIPT comment)
    assert RUN_SCRIPT.startswith('cd -- "$1" || exit 128\nshift\n')
    assert 'setsid "$@" <&3 3<&- &' in RUN_SCRIPT
    assert 'kill -TERM "-$p"' in RUN_SCRIPT  # dash's kill does not take "--"
    assert "HUP INT TERM" in RUN_SCRIPT


def test_wsl_display() -> None:
    line = wsl_display("Ubuntu-22.04", "/home/me/p q", ["git", "commit", "-F", "-"])
    assert line == "wsl.exe -d Ubuntu-22.04 --cd '/home/me/p q' git commit -F -"


@pytest.mark.parametrize(
    ("linux", "expected"),
    [
        ("/home/me/proj", "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj"),
        ("/home/me/proj/.git", "\\\\wsl.localhost\\Ubuntu\\home\\me\\proj\\.git"),
        ("/tmp/zażółć dir/", "\\\\wsl.localhost\\Ubuntu\\tmp\\zażółć dir"),
        ("/", "\\\\wsl.localhost\\Ubuntu\\"),
        ("relative/path", "relative/path"),
        ("", ""),
    ],
)
def test_host_path(linux: str, expected: str) -> None:
    assert host_path("Ubuntu", linux) == expected


@pytest.mark.parametrize(
    ("value", "default", "expected"),
    [
        ("inside", "windows", "inside"),
        (" Windows ", "inside", "windows"),
        ("bogus", "inside", "inside"),
        (None, "windows", "windows"),
        (1, "inside", "inside"),
    ],
)
def test_parse_wsl_mode(value: object, default: str, expected: str) -> None:
    assert parse_wsl_mode(value, default) == expected  # type: ignore[arg-type]


def test_is_service_error() -> None:
    assert is_service_error(WSL_SERVICE_ERROR)
    assert is_service_error(-1)
    assert not is_service_error(0)
    assert not is_service_error(128)
    assert not is_service_error(None)
