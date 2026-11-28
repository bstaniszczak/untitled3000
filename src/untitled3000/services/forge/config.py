"""The ``"forge"`` settings section as a typed value (defaults = ``default_settings.jsonc``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Any

from untitled3000.core.wsl import WSL_MODES

log = logging.getLogger(__name__)

REVIEW_POLL_MIN = 60  # s, the shortest interval of the review request poll
REVIEW_NOTIFY = ("off", "status", "desktop")


@dataclass(frozen=True, slots=True)
class ForgeSettings:
    enabled: bool = True
    gh_path: str = ""
    glab_path: str = ""
    github_hosts: tuple[str, ...] = ()
    gitlab_hosts: tuple[str, ...] = ()
    refresh_seconds: int = 120
    list_limit: int = 30
    gh_wsl_mode: str = "windows"  # WSL repositories: "inside" | "windows" (core.wsl)
    glab_wsl_mode: str = "inside"
    # review requests waiting for me (services/forge/reviews.py)
    review_poll_seconds: int = 300  # 0 = off; less than REVIEW_POLL_MIN counts as the minimum
    review_team_requests: bool = True  # GitHub: also requests to my teams
    review_notify: str = "off"  # "off" | "status" | "desktop" (REVIEW_NOTIFY)


def settings_from(get: Callable[[str, Any], Any]) -> ForgeSettings:
    """Read ``forge.*`` with ``get(key, default)`` (e.g. ``Settings.get``); values of the
    wrong type are logged and replaced by the default."""
    defaults = ForgeSettings()
    values: dict[str, Any] = {}
    for f in fields(ForgeSettings):
        default = getattr(defaults, f.name)
        v = get(f"forge.{f.name}", list(default) if isinstance(default, tuple) else default)
        if isinstance(default, tuple):
            ok = isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v)
            v = tuple(x.strip() for x in v if x.strip()) if ok else v
        elif isinstance(default, bool):
            ok = isinstance(v, bool)
        elif isinstance(default, int):
            ok = isinstance(v, int) and not isinstance(v, bool) and v >= 0
        else:
            ok = isinstance(v, type(default))
        if not ok:
            log.warning("forge.%s: invalid value %r, using %r", f.name, v, default)
            v = default
        values[f.name] = v
    if values["list_limit"] < 1:
        values["list_limit"] = defaults.list_limit
    for key in ("gh_wsl_mode", "glab_wsl_mode"):
        if values[key] not in WSL_MODES:
            log.warning(
                "forge.%s: invalid value %r, using %r", key, values[key], getattr(defaults, key)
            )
            values[key] = getattr(defaults, key)
    if values["review_notify"] not in REVIEW_NOTIFY:
        log.warning("forge.review_notify: invalid value %r, using 'off'", values["review_notify"])
        values["review_notify"] = "off"
    return ForgeSettings(**values)
