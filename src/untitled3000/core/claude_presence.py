"""Is Claude Code installed — and is the editor's Claude integration shown? (pure: no wx,
no file system).

The setting ``claude.enabled`` decides (:func:`parse_enabled`):

* ``"auto"`` (default) — shown when the Claude Code profile's command was found where that
  profile runs (:func:`claude_site`: on ``PATH`` on Windows / Linux / macOS, inside the
  distribution for a project inside WSL), hidden when it is missing; while the check has
  not answered yet (or could not answer: WSL failed) it stays shown;
* ``true`` — always shown (``npx``, a wrapper script, an unusual path);
* ``false`` — always hidden.

A Claude Code terminal that is running in the project shows the integration whatever the
check says (:func:`is_visible`) — but ``false`` is never overruled: it hides it even then.

"Shown" covers the editor's *Claude* submenu, the ``claude.*`` commands in the palette, the
Claude Code terminal profile in the profile pickers (*Terminal: New Claude Code*) and the
Claude status bar fields. The detection itself (file system, ``wsl.exe``) lives in
``services/claude_install.py``; the window's state in ``ui/bridge/presence.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from untitled3000.platform import IS_WINDOWS

if TYPE_CHECKING:
    from untitled3000.core.terminal_profiles import Profile

type Enabled = Literal["auto"] | bool
type Found = Literal["found", "missing", "unknown"]
type SiteKind = Literal["host", "wsl", "none"]

SETTING = "claude.enabled"
FOUND_STATES: tuple[Found, ...] = ("found", "missing", "unknown")

INSTALL_URL = "https://docs.claude.com/claude-code"
WSL_INSTALL = "npm install -g @anthropic-ai/claude-code, or the native installer"


def parse_enabled(value: Any) -> Enabled:
    """The value of ``claude.enabled``: ``true`` / ``false``, else ``"auto"`` (also for a
    value the settings check reports as wrong)."""
    if isinstance(value, bool):
        return value
    return "auto"


def is_visible(enabled: Enabled, found: Found, running: bool) -> bool:
    """Whether the Claude integration is shown (module docstring)."""
    if isinstance(enabled, bool):
        return enabled  # an explicit true / false is never overruled
    if running:
        return True
    return found != "missing"


# == where Claude Code would run ===============================================================
@dataclass(frozen=True, slots=True)
class Site:
    """Where the project's Claude Code profile would start ``claude``.

    ``host``: the editor's machine, ``programs`` = the profile's command alternatives
    (``$VAR`` expanded) looked up on ``PATH`` like the terminal does; ``wsl``: inside
    ``distro``, ``programs`` = the one program the login shell runs there; ``none``: no
    Claude Code profile can start here (``reason``)."""

    kind: SiteKind
    programs: tuple[str, ...] = ()
    distro: str = ""
    profile_id: str = ""
    reason: str = ""

    @property
    def key(self) -> tuple[str, ...]:
        """Equal for checks that would give the same answer."""
        return (self.kind, self.distro.casefold(), self.profile_id, *self.programs)


def claude_site(
    profiles: Mapping[str, Profile],
    *,
    project_root: Path | None,
    project: Mapping[str, Any] | None,
    user_profile: str,
    env: Mapping[str, str],
    home: Path,
    platform: str | None = None,
    is_windows: bool = IS_WINDOWS,
) -> Site:
    """Where *Terminal: New Claude Code* would start ``claude`` for this project: the same
    profile (:func:`~untitled3000.core.terminal_profiles.claude_profile_id`) and the same
    target (:func:`~untitled3000.core.terminal_profiles.plan_target`) as the terminal."""
    from untitled3000.core.terminal_profiles import (
        claude_profile_id,
        plan_target,
        program_candidates,
    )

    pid = claude_profile_id(
        profiles, project=project, user_default=user_profile or "claude", platform=platform
    )
    if pid is None:
        return Site("none", reason="no Claude Code terminal profile (setting terminal.profiles)")
    profile = profiles[pid]
    try:
        target = plan_target(
            profile,
            terminal_id="check",
            project_root=project_root,
            folder=project_root or home,
            is_windows=is_windows,
        )
    except ValueError as e:
        return Site("none", profile_id=pid, reason=str(e))
    candidates = tuple(program_candidates(profile, env))
    if target.kind == "wsl":
        program = candidates[0] if candidates else "claude"
        return Site("wsl", (program,), distro=target.distro or "", profile_id=pid)
    if not candidates:
        return Site("none", profile_id=pid, reason=f"profile {pid!r} has no command")
    return Site("host", candidates, profile_id=pid)


# == the answer ================================================================================
@dataclass(frozen=True, slots=True)
class Detection:
    """The answer of one check: ``found`` (``path`` = where), ``missing`` or ``unknown``
    (``detail`` = why)."""

    site: Site
    state: Found
    path: str = ""
    detail: str = ""


def host_install_hint(profile_id: str) -> str:
    """What to do when the profile's command is not on ``PATH`` (the terminal's message)."""
    return (
        f" — install Claude Code ({INSTALL_URL}) or set "
        f"the profile's command (terminal.profiles.{profile_id}.command)"
    )


def wsl_install_hint(distro: str) -> str:
    """What to do when ``claude`` is missing inside a distribution."""
    return f" — install it in {distro} ({WSL_INSTALL})"


def describe(detection: Detection, enabled: Enabled = "auto") -> str:
    """The status bar text of *Claude: Check Installation*."""
    site = detection.site
    if detection.state == "found":
        where = f" in {site.distro}" if site.kind == "wsl" else ""
        text = f"Claude Code found{where}: {detection.path}"
    elif detection.state == "missing":
        if site.kind == "host":
            names = ", ".join(site.programs)
            hint = host_install_hint(site.profile_id)
            text = f"Claude Code not found: {names} is not on PATH{hint}"
        elif site.kind == "wsl":
            why = detection.detail or f"{site.programs[0]} is not installed in {site.distro}"
            text = f"Claude Code not found: {why}{wsl_install_hint(site.distro)}"
        else:
            text = f"Claude Code cannot start here: {detection.detail or site.reason}"
    else:
        text = f"Could not check for Claude Code: {detection.detail or 'unknown error'}"
    if enabled is True and detection.state != "found":
        text += " (claude.enabled is true: the Claude integration stays shown)"
    elif enabled is False:
        text += " (claude.enabled is false: the Claude integration stays hidden)"
    return text
