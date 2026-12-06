r"""Claude Code hooks for the agent changes review (pure, stdlib only; no wx).

A ``claude`` the editor starts gets two Claude Code hooks of ``"type": "http"`` through the
command-line flag ``--settings <inline JSON>`` (:func:`hooks_settings_json`) — nothing is
written to any ``.claude/settings*.json``:

* ``UserPromptSubmit`` → ``POST http://HOST:PORT/prompt`` — Claude Code waits for the answer
  before it works on the prompt, so the editor takes a ``prompt`` checkpoint first;
* ``Stop`` → ``POST http://HOST:PORT/stop`` — the turn ended (a ``turn_end`` checkpoint).

``HOST:PORT`` is the hook listener of the terminal's bridge endpoint
(``services/claude_bridge/hook_server.py``); the request carries
``Authorization: Bearer $U3K_HOOK_TOKEN`` — Claude Code fills the variable in from its own
environment (``allowedEnvVars``), so the token is neither on the command line nor in a file.

Verified with Claude Code 2.1.337 inside WSL: the settings document below (given as a file),
the POST reaching the Windows side at the WSL gateway address, the variable interpolation,
the JSON bodies (:func:`parse_hook`), and that Claude Code waits for the answer (a body
``{"decision": "block"}`` blocks the prompt — so the listener never sends a body).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from untitled3000.core.paths import is_inside

#: the environment variable carrying the listener's token into ``claude``
HOOK_TOKEN_ENV = "U3K_HOOK_TOKEN"
#: the listener's paths per hook event
PROMPT_PATH = "/prompt"
STOP_PATH = "/stop"
#: Claude Code's timeout of one hook request (seconds; failing is non-blocking)
HOOK_TIMEOUT_S = 20
#: seconds the listener holds a prompt's answer at most while its checkpoint is taken
PROMPT_ANSWER_CAP_S = 8.0
#: the command-line flag our document is passed with
SETTINGS_FLAG = "--settings"

type HookKind = Literal["prompt", "stop"]

#: path → (event kind, ``hook_event_name`` Claude Code sends)
EVENTS: dict[str, tuple[HookKind, str]] = {
    PROMPT_PATH: ("prompt", "UserPromptSubmit"),
    STOP_PATH: ("stop", "Stop"),
}


class HookPayloadError(ValueError):
    """A hook request body that is not what Claude Code sends."""


@dataclass(frozen=True, slots=True)
class HookEvent:
    """One hook call. ``prompt`` is empty for ``stop``; ``cwd`` is a target path (a Linux
    path for a WSL target)."""

    kind: HookKind
    session_id: str = ""
    prompt: str = ""
    cwd: str = ""
    stop_hook_active: bool = False


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def hooks_settings(host: str, port: int) -> dict[str, Any]:
    """The ``--settings`` document: the two HTTP hooks pointing at ``host:port``."""
    base = f"http://{_url_host(host)}:{int(port)}"

    def entry(path: str) -> list[dict[str, Any]]:
        return [
            {
                "hooks": [
                    {
                        "type": "http",
                        "url": base + path,
                        "timeout": HOOK_TIMEOUT_S,
                        "headers": {"Authorization": f"Bearer ${HOOK_TOKEN_ENV}"},
                        "allowedEnvVars": [HOOK_TOKEN_ENV],
                    }
                ]
            }
        ]

    return {"hooks": {name: entry(path) for path, (_k, name) in EVENTS.items()}}


def hooks_settings_json(host: str, port: int) -> str:
    """:func:`hooks_settings` as one compact line of ASCII JSON (the flag's value)."""
    return json.dumps(hooks_settings(host, port), separators=(",", ":"), ensure_ascii=True)


def has_settings_flag(args: Sequence[str]) -> bool:
    """The profile's own arguments already pass ``--settings`` (then ours is not added:
    how Claude Code combines two of them is not known)."""
    return any(a == SETTINGS_FLAG or a.startswith(SETTINGS_FLAG + "=") for a in args)


def hook_argv(args: Sequence[str], host: str, port: int) -> list[str]:
    """``args`` (a Claude Code profile's arguments) with our ``--settings`` in front —
    unchanged when they have their own (:func:`has_settings_flag`)."""
    if has_settings_flag(args):
        return list(args)
    return [SETTINGS_FLAG, hooks_settings_json(host, port), *args]


def _text(d: Mapping[str, Any], key: str, *, required: bool = False) -> str:
    v = d.get(key)
    if v is None and not required:
        return ""
    if not isinstance(v, str):
        raise HookPayloadError(f"{key!r} must be a string")
    return v


def parse_hook(path: str, body: bytes) -> HookEvent:
    """The event of a hook request to ``path`` with JSON ``body``; raises
    :class:`HookPayloadError` for an unknown path, a body that is no JSON object, a
    ``hook_event_name`` of another path or fields of the wrong type. Unknown keys are
    ignored (Claude Code adds keys between versions)."""
    ev = EVENTS.get(path)
    if ev is None:
        raise HookPayloadError(f"unknown hook path {path!r}")
    kind, name = ev
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise HookPayloadError(f"not JSON: {e}") from None
    if not isinstance(data, dict):
        raise HookPayloadError("not a JSON object")
    if data.get("hook_event_name") != name:
        raise HookPayloadError(f"hook_event_name is not {name!r}")
    prompt = _text(data, "prompt", required=kind == "prompt")
    active = data.get("stop_hook_active", False)
    return HookEvent(
        kind,
        session_id=_text(data, "session_id"),
        prompt=prompt,
        cwd=_text(data, "cwd"),
        stop_hook_active=active is True,
    )


def hook_root(
    cwd: str, to_host: Callable[[str], Path], project_root: str | os.PathLike[str]
) -> Path | None:
    """``project_root`` when the hook's ``cwd`` (a target path; ``to_host`` maps it to an
    editor path, e.g. ``PathMapper.to_host``) is that folder or inside it; ``None`` when it
    is elsewhere or cannot be mapped. An empty ``cwd`` (not sent) counts as the root: the
    listener belongs to one terminal of that project."""
    root = Path(project_root)
    if not cwd:
        return root
    try:
        host = to_host(cwd)
    except ValueError:  # PathNotMappable
        return None
    return root if is_inside(host, root) else None
