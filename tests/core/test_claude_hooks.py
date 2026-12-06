"""Claude Code hooks of the agent changes review, the pure part: the ``--settings`` document,
the hook payloads, the project of a hook's ``cwd`` and the launch's argv / environment."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core.claude_hooks import (
    HOOK_TIMEOUT_S,
    HOOK_TOKEN_ENV,
    PROMPT_ANSWER_CAP_S,
    HookEvent,
    HookPayloadError,
    has_settings_flag,
    hook_argv,
    hook_root,
    hooks_settings,
    hooks_settings_json,
    parse_hook,
)
from untitled3000.core.claude_target import LOGIN_SCRIPT, BridgeEndpoint, PathMapper
from untitled3000.core.paths import wsl_path
from untitled3000.core.terminal_profiles import Profile, plan_launch
from untitled3000.platform import IS_WINDOWS

ROOT = Path(r"C:\Work\proj") if IS_WINDOWS else Path("/work/proj")


def test_settings_document_has_the_verified_shape() -> None:
    doc = hooks_settings("172.29.128.1", 4712)
    assert set(doc) == {"hooks"} and set(doc["hooks"]) == {"UserPromptSubmit", "Stop"}
    prompt = doc["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    assert prompt == {
        "type": "http",
        "url": "http://172.29.128.1:4712/prompt",
        "timeout": HOOK_TIMEOUT_S,
        "headers": {"Authorization": "Bearer $U3K_HOOK_TOKEN"},
        "allowedEnvVars": ["U3K_HOOK_TOKEN"],
    }
    assert doc["hooks"]["Stop"][0]["hooks"][0]["url"] == "http://172.29.128.1:4712/stop"
    assert PROMPT_ANSWER_CAP_S < HOOK_TIMEOUT_S / 2  # answered well before Claude gives up
    assert hooks_settings("::1", 5)["hooks"]["Stop"][0]["hooks"][0]["url"] == "http://[::1]:5/stop"


def test_settings_json_is_one_ascii_line_without_the_token() -> None:
    text = hooks_settings_json("127.0.0.1", 4712)
    assert json.loads(text) == hooks_settings("127.0.0.1", 4712)
    assert text.isascii() and "\n" not in text
    assert text.count(" ") == 2  # only in "Bearer $U3K_HOOK_TOKEN" (twice)
    assert "$U3K_HOOK_TOKEN" in text  # a reference only; Claude Code fills it in


def test_own_settings_flag_keeps_the_arguments() -> None:
    assert has_settings_flag(["--model", "x", "--settings", "a.json"])
    assert has_settings_flag(["--settings={}"])
    assert not has_settings_flag(["--setting-sources", "user", "settings"])
    assert hook_argv(["--settings", "mine.json"], "127.0.0.1", 1) == ["--settings", "mine.json"]
    argv = hook_argv(["--resume"], "127.0.0.1", 9)
    assert argv[0] == "--settings" and argv[2:] == ["--resume"]
    assert json.loads(argv[1]) == hooks_settings("127.0.0.1", 9)


PROMPT_BODY = {
    "cwd": "/home/me/proj",
    "hook_event_name": "UserPromptSubmit",
    "permission_mode": "default",
    "prompt": "fix the parser",
    "prompt_id": "p1",
    "session_id": "s1",
    "transcript_path": "/home/me/.claude/projects/x.jsonl",
}
STOP_BODY = {
    "background_tasks": [],
    "cwd": "/home/me/proj",
    "effort": "high",
    "hook_event_name": "Stop",
    "last_assistant_message": "done",
    "permission_mode": "default",
    "prompt_id": "p1",
    "session_crons": [],
    "session_id": "s1",
    "stop_hook_active": False,
    "transcript_path": "/x.jsonl",
}


def _b(d: Any) -> bytes:
    return json.dumps(d).encode()


def test_parse_the_payloads_claude_code_sends() -> None:
    assert parse_hook("/prompt", _b(PROMPT_BODY)) == HookEvent(
        "prompt", session_id="s1", prompt="fix the parser", cwd="/home/me/proj"
    )
    assert parse_hook("/stop", _b(STOP_BODY)) == HookEvent(
        "stop", session_id="s1", cwd="/home/me/proj"
    )
    assert parse_hook("/stop", _b({**STOP_BODY, "stop_hook_active": True})).stop_hook_active
    assert parse_hook("/prompt", _b({**PROMPT_BODY, "new_key": 1})).prompt == "fix the parser"
    long = "ż" * 300_000  # a long prompt, not ASCII
    assert parse_hook("/prompt", _b({**PROMPT_BODY, "prompt": long})).prompt == long


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/other", _b(PROMPT_BODY)),
        ("/stop", _b(PROMPT_BODY)),  # the name of another event
        ("/prompt", b"{not json"),
        ("/prompt", b"\xff\xfe"),
        ("/prompt", b"[1, 2]"),
        ("/prompt", _b({**PROMPT_BODY, "prompt": 5})),
        ("/prompt", _b({k: v for k, v in PROMPT_BODY.items() if k != "prompt"})),
        ("/prompt", _b({**PROMPT_BODY, "cwd": ["x"]})),
    ],
)
def test_bad_payloads_are_refused(path: str, body: bytes) -> None:
    with pytest.raises(HookPayloadError):
        parse_hook(path, body)


def test_hook_root_of_a_host_project() -> None:
    to_host = PathMapper().to_host
    assert hook_root(str(ROOT), to_host, ROOT) == ROOT
    assert hook_root(str(ROOT / "sub"), to_host, ROOT) == ROOT
    assert hook_root("", to_host, ROOT) == ROOT
    assert hook_root(str(ROOT.parent / "proj2"), to_host, ROOT) is None
    assert hook_root("relative", to_host, ROOT) is None  # not mappable


@pytest.mark.skipif(not IS_WINDOWS, reason="WSL paths")
def test_hook_root_of_a_wsl_project_maps_the_linux_cwd() -> None:
    root = wsl_path("Ubuntu-22.04", "/home/me/proj")
    to_host = PathMapper("Ubuntu-22.04").to_host
    assert hook_root("/home/me/proj", to_host, root) == root
    assert hook_root("/home/me/proj/src", to_host, root) == root
    assert hook_root("/home/me/other", to_host, root) is None
    win = Path(r"C:\Work\proj")  # a Windows-drive project run inside WSL
    assert hook_root("/mnt/c/Work/proj", to_host, win) == win


# == the launch =================================================================================
WSL_ROOT = r"\\wsl.localhost\Ubuntu-22.04\home\me\proj"
HOOKED = BridgeEndpoint(
    4711, "ws-secret", "172.29.128.1", "172.29.128.1", hooks_port=4712, hooks_token="hook-secret"
)


def _plan(profile: Profile, root: str, target: Any = None, **kw: Any) -> Any:
    return plan_launch(
        profile,
        terminal_id="t1",
        project_root=Path(root),
        folder=Path(root),
        base_env={"PATH": r"C:\Windows", "WSLENV": "A/u"},
        is_windows=True,
        target=target,
        **kw,
    )


CLAUDE = Profile("claude", "Claude", "claude", ("claude",), args=("--model", "opus"))


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows / WSL paths")
def test_wsl_claude_gets_the_settings_flag_and_the_token_only_in_wslenv() -> None:
    target = _plan(CLAUDE, WSL_ROOT).target.with_bridge(HOOKED, None)
    for via in ("argv", "wslenv"):
        plan = _plan(CLAUDE, WSL_ROOT, target, env_via=via)
        argv = plan.spec.argv
        i = argv.index(LOGIN_SCRIPT)
        assert argv[i + 1 :] == (
            "u3k",
            "claude",
            "--settings",
            hooks_settings_json("172.29.128.1", 4712),
            "--model",
            "opus",
        )
        assert "hook-secret" not in " ".join(argv)  # never on a command line
        assert plan.spec.env[HOOK_TOKEN_ENV] == "hook-secret"
        assert plan.spec.env["WSLENV"].split(":")[:1] == ["A/u"]
        assert f"{HOOK_TOKEN_ENV}/u" in plan.spec.env["WSLENV"].split(":")


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows paths")
def test_windows_claude_gets_the_settings_flag_and_the_token_in_its_environment() -> None:
    root = r"C:\Work\proj"
    target = _plan(CLAUDE, root).target.with_bridge(
        BridgeEndpoint(4711, "ws", hooks_port=4800, hooks_token="tok"), None
    )
    plan = _plan(CLAUDE, root, target, program=r"C:\u\claude.exe")
    assert plan.spec.argv == (
        r"C:\u\claude.exe",
        "--settings",
        hooks_settings_json("127.0.0.1", 4800),
        "--model",
        "opus",
    )
    assert plan.spec.env[HOOK_TOKEN_ENV] == "tok"


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows paths")
def test_no_hooks_without_a_listener_for_own_settings_or_other_profiles(
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = r"C:\Work\proj"
    base = _plan(CLAUDE, root).target
    plain = _plan(CLAUDE, root, base.with_bridge(BridgeEndpoint(4711, "ws"), None), program="c")
    assert plain.spec.argv == ("c", "--model", "opus") and HOOK_TOKEN_ENV not in plain.spec.env
    own = Profile("own", "Own", "claude", ("claude",), args=("--settings", "my.json"))
    caplog.set_level("INFO")
    for _ in range(2):
        p = _plan(own, root, base.with_bridge(HOOKED, None), program="c")
        assert p.spec.argv == ("c", "--settings", "my.json") and HOOK_TOKEN_ENV not in p.spec.env
    assert sum("own --settings" in r.getMessage() for r in caplog.records) == 1  # once
    shell = Profile("sh", "Sh", "shell", ("cmd.exe",))
    s = _plan(shell, root, base.with_bridge(HOOKED, None), program="cmd.exe")
    assert s.spec.argv == ("cmd.exe",) and HOOK_TOKEN_ENV not in s.spec.env
