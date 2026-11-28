"""The ``"git"`` settings section as a typed value (defaults = ``default_settings.jsonc``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Any

from untitled3000.core.wsl import WSL_MODES

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class GitSettings:
    enabled: bool = True
    path: str = ""
    gutter: bool = True
    blame_inline: bool = True
    fetch_interval_minutes: int = 0
    status_debounce_ms: int = 300
    status_poll_seconds: int = 5
    stage_resolved_on_save: bool = True
    command_log_size: int = 200
    trust_wsl_repositories: bool = True
    wsl_mode: str = "inside"  # "inside" | "windows" (core.wsl.parse_wsl_mode)


def settings_from(get: Callable[[str, Any], Any]) -> GitSettings:
    """Read ``git.*`` with ``get(key, default)`` (e.g. ``Settings.get``); values of the wrong
    type are logged and replaced by the default."""
    defaults = GitSettings()
    values: dict[str, Any] = {}
    for f in fields(GitSettings):
        default = getattr(defaults, f.name)
        v = get(f"git.{f.name}", default)
        ok = isinstance(v, type(default)) and not (
            isinstance(default, int) and not isinstance(default, bool) and isinstance(v, bool)
        )
        if isinstance(default, int) and not isinstance(default, bool) and ok:
            ok = v >= 0
        if not ok:
            log.warning("git.%s: invalid value %r, using %r", f.name, v, default)
            v = default
        values[f.name] = v
    if values["wsl_mode"] not in WSL_MODES:
        log.warning("git.wsl_mode: invalid value %r, using %r", values["wsl_mode"], "inside")
        values["wsl_mode"] = defaults.wsl_mode
    return GitSettings(**values)
