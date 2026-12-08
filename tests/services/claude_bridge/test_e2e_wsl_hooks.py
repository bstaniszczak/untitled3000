r"""End to end: the ``--settings`` value of the Claude Code hooks crosses ``wsl.exe`` intact.

Opt-in like ``tests/services/agent_changes/test_e2e_wsl.py`` (``U3K_TEST_WSL_DISTRO=<distro>``;
skipped otherwise). The exact launch the terminal makes for a Claude Code profile in a WSL
project (``plan_launch`` → ``windows_command`` → ``CreateProcess``, through the login shell)
runs with a stand-in program instead of ``claude``: a script printing its arguments one per
line and ``$U3K_HOOK_TOKEN``. The inline JSON must arrive byte-identical and the token must
arrive through ``WSLENV`` (it is never on the command line), with both ``claude.env_via``
modes. The stand-in lives in ``/tmp/u3k-e2e-<random>`` inside the distribution (never
``/home``), removed afterwards. ``claude`` itself is never run.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from untitled3000.core.claude_hooks import HOOK_TOKEN_ENV, hooks_settings_json
from untitled3000.core.claude_target import BridgeEndpoint
from untitled3000.core.paths import wsl_path
from untitled3000.core.terminal_profiles import Profile, plan_launch
from untitled3000.services.terminal.pty import windows_command

DISTRO = os.environ.get("U3K_TEST_WSL_DISTRO", "").strip()
WSL_EXE = shutil.which("wsl.exe") if os.name == "nt" else None
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

pytestmark = [
    pytest.mark.wsl_e2e,
    pytest.mark.skipif(
        not DISTRO or WSL_EXE is None,
        reason="set U3K_TEST_WSL_DISTRO to a WSL distribution (Windows with wsl.exe only)",
    ),
]

STANDIN = """#!/bin/sh
printf 'U3K-BEGIN\\n'
printf '%s\\n' "$@"
printf 'U3K-TOKEN=%s\\n' "$U3K_HOOK_TOKEN"
printf 'U3K-END\\n'
"""


def wsl(*argv: str, stdin: bytes = b"") -> str:
    assert WSL_EXE is not None
    r = subprocess.run(
        [WSL_EXE, "-d", DISTRO, "--cd", "/", "--exec", *argv],
        input=stdin,
        capture_output=True,
        timeout=120,
        check=False,
        creationflags=NO_WINDOW,
    )
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return r.stdout.decode("utf-8")


@pytest.fixture
def standin() -> Iterator[str]:
    folder = wsl("mktemp", "-d", "/tmp/u3k-e2e-XXXXXXXX").strip()
    assert folder.startswith("/tmp/u3k-e2e-") and "/" not in folder[len("/tmp/") :]
    try:
        wsl(
            "sh",
            "-c",
            'cat > "$1/claude" && chmod +x "$1/claude"',
            "sh",
            folder,
            stdin=STANDIN.encode(),
        )
        yield folder
    finally:
        wsl("rm", "-rf", "--", folder)


@pytest.mark.parametrize("env_via", ["argv", "wslenv"])
def test_settings_json_and_token_reach_the_program_unchanged(standin: str, env_via: str) -> None:
    assert WSL_EXE is not None
    root = wsl_path(DISTRO, standin)
    profile = Profile("claude", "Claude", "claude", ("claude",), args=("--model", "opus"))
    host = "172.29.128.1"
    token = "0123456789abcdef" * 2

    def plan(target: object = None) -> object:
        return plan_launch(
            profile,
            terminal_id="t1",
            project_root=Path(root),
            folder=Path(root),
            base_env=dict(os.environ),
            program=f"{standin}/claude",
            target=target,  # type: ignore[arg-type]
            env_via=env_via,  # type: ignore[arg-type]
            is_windows=True,
        )

    first = plan()
    ep = BridgeEndpoint(4711, "ws-token", host, host, hooks_port=4712, hooks_token=token)
    spec = plan(first.target.with_bridge(ep, None)).spec  # type: ignore[attr-defined]
    assert token not in " ".join(spec.argv)
    app, cmdline = windows_command(WSL_EXE, list(spec.argv[1:]), spec.env)
    r = subprocess.run(
        f'"{app}"{cmdline}',
        executable=app,
        env=spec.env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=120,
        check=False,
        creationflags=NO_WINDOW,
    )
    out = r.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    assert "U3K-BEGIN\n" in out and "U3K-END" in out, (out, r.stderr)
    lines = out.split("U3K-BEGIN\n", 1)[1].split("U3K-END", 1)[0].splitlines()
    settings = hooks_settings_json(host, 4712, "t1")
    assert lines == ["--model", "opus", "--settings", settings, f"U3K-TOKEN={token}"]
    assert HOOK_TOKEN_ENV in spec.env and f"{HOOK_TOKEN_ENV}/u" in spec.env["WSLENV"]
