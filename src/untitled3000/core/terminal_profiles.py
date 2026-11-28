r"""Terminal profiles and which one a project starts (pure: no wx, no file system).

A **profile** (setting ``terminal.profiles.<id>``) is what a new terminal runs: a program
(the first of ``command`` found on ``PATH``) + ``args``, a working folder, extra environment
variables, a name and an icon. ``kind`` adds behaviour:

* ``shell`` — run the command (PowerShell, bash, Python …);
* ``wsl`` — a shell inside WSL: for a project **inside WSL** the login shell of *that*
  distribution in the project's Linux folder (``wsl.exe -d <distro> --cd <linux cwd>``,
  through :func:`~untitled3000.core.claude_target.launch_spec`); elsewhere ``wsl.exe``
  (the default distribution) in the project folder, or ``distro`` when set;
* ``claude`` — Claude Code: the real ``claude`` CLI, a
  :class:`~untitled3000.core.claude_target.ClaudeTarget` the IDE bridge can find; for a
  project inside WSL the distribution's own ``claude`` through the login shell (so an npm /
  nvm / native install on the login ``PATH`` is found).

``run_in`` overrides where a profile runs: ``auto`` (above), ``windows`` (a Windows program
even for a WSL project) or ``wsl`` (inside ``distro`` even for a project on a Windows drive,
cwd through ``/mnt/<drive>``).

**Which profile a new terminal starts** (:func:`default_profile_id`): the project's
``.untitled/project.json`` ``"terminal": {"default_profile": …}`` → for a project inside
WSL the ``wsl`` profile → the setting ``terminal.default_profile`` → ``powershell`` on
Windows, ``shell`` elsewhere. Claude Code commands use :func:`claude_profile_id`
(``"terminal": {"claude_profile": …}``, then ``terminal.claude_profile``).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from untitled3000.core.claude_target import ClaudeTarget, LaunchSpec, launch_spec, make_target
from untitled3000.core.paths import wsl_parts
from untitled3000.platform import IS_MACOS, IS_WINDOWS

type ProfileKind = Literal["shell", "wsl", "claude"]
type RunIn = Literal["auto", "windows", "wsl"]

KINDS: tuple[ProfileKind, ...] = ("shell", "wsl", "claude")
PLATFORMS = ("windows", "linux", "macos")
_ID = re.compile(r"^[a-z0-9_]+$")

#: Environment variables a terminal never inherits from the editor: ours, and those that
#: would make a ``claude`` started here believe it runs inside another IDE or inside
#: another Claude Code session (the editor may have been started from one).
DROPPED_ENV_PREFIXES = ("U3K_", "VSCODE_")
DROPPED_ENV = frozenset(
    {
        "TERM_PROGRAM",
        "TERM_PROGRAM_VERSION",
        "CLAUDECODE",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SSE_PORT",
        "ENABLE_IDE_INTEGRATION",
        "WEBVIEW2_USER_DATA_FOLDER",
    }
)
TERMINAL_ENV = {"TERM": "xterm-256color", "COLORTERM": "truecolor"}


def current_platform() -> str:
    return "windows" if IS_WINDOWS else "macos" if IS_MACOS else "linux"


@dataclass(frozen=True, slots=True)
class Profile:
    id: str
    name: str
    kind: ProfileKind = "shell"
    command: tuple[str, ...] = ()  # alternatives: the first one found wins
    args: tuple[str, ...] = ()
    cwd: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    icon: str = ""
    platforms: tuple[str, ...] = ()
    run_in: RunIn = "auto"
    distro: str = ""
    enabled: bool = True

    def available_on(self, platform: str) -> bool:
        return self.enabled and (not self.platforms or platform in self.platforms)

    @property
    def label(self) -> str:
        return f"{self.icon} {self.name}" if self.icon else self.name


def _strs(v: Any) -> tuple[str, ...]:
    if isinstance(v, str):
        return (v,) if v else ()
    if isinstance(v, list | tuple):
        return tuple(str(x) for x in v if isinstance(x, str | int | float) and str(x))
    return ()


def parse_profiles(obj: Any) -> tuple[dict[str, Profile], list[str]]:
    """``terminal.profiles`` (``{id: {…}}``) → profiles by id, plus readable problems
    (a broken entry is skipped, never fatal)."""
    out: dict[str, Profile] = {}
    errors: list[str] = []
    if not isinstance(obj, dict):
        return out, ["terminal.profiles must be an object of profiles"]
    for pid, raw in obj.items():
        where = f"terminal.profiles.{pid}"
        if not isinstance(pid, str) or not _ID.match(pid):
            errors.append(f"{where}: ids are lower-case letters, digits and _")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{where}: must be an object")
            continue
        kind = raw.get("kind", "shell")
        if kind not in KINDS:
            errors.append(f"{where}.kind: one of {', '.join(KINDS)}")
            continue
        run_in = raw.get("run_in", "auto")
        if run_in not in ("auto", "windows", "wsl"):
            errors.append(f"{where}.run_in: auto, windows or wsl")
            run_in = "auto"
        env = raw.get("env") or {}
        if not isinstance(env, dict):
            errors.append(f"{where}.env: must be an object")
            env = {}
        command = _strs(raw.get("command"))
        if not command and kind == "shell":
            errors.append(f"{where}.command: missing")
            continue
        out[pid] = Profile(
            id=pid,
            name=str(raw.get("name") or pid),
            kind=kind,
            command=command,
            args=_strs(raw.get("args")),
            cwd=str(raw.get("cwd") or ""),
            env={str(k): str(v) for k, v in env.items() if v is not None},
            icon=str(raw.get("icon") or ""),
            platforms=tuple(p for p in _strs(raw.get("platforms")) if p in PLATFORMS),
            run_in=run_in,
            distro=str(raw.get("distro") or ""),
            enabled=raw.get("enabled", True) is not False,
        )
    return out, errors


def available(profiles: Mapping[str, Profile], platform: str | None = None) -> list[Profile]:
    """The profiles offered on ``platform`` (the profile picker, in settings order)."""
    plat = platform or current_platform()
    return [p for p in profiles.values() if p.available_on(plat)]


def _project_terminal(project: Mapping[str, Any] | None) -> dict[str, Any]:
    """The ``terminal`` object of a project.json (dotted top-level keys accepted too)."""
    if not project:
        return {}
    section = project.get("terminal")
    out = dict(section) if isinstance(section, dict) else {}
    for key in ("default_profile", "claude_profile"):
        dotted = project.get(f"terminal.{key}")
        if isinstance(dotted, str):
            out[key] = dotted
    return out


def default_profile_id(
    profiles: Mapping[str, Profile],
    *,
    project_root: str | os.PathLike[str] | None,
    project: Mapping[str, Any] | None = None,
    user_default: str = "",
    platform: str | None = None,
) -> str | None:
    """The profile a new terminal of this project starts (module docstring); ``None`` when
    no profile is available at all."""
    plat = platform or current_platform()

    def ok(pid: Any) -> bool:
        return isinstance(pid, str) and pid in profiles and profiles[pid].available_on(plat)

    chosen = _project_terminal(project).get("default_profile")
    if ok(chosen):
        return chosen
    if project_root is not None and plat == "windows" and wsl_parts(project_root) is not None:
        wsl = next((p.id for p in available(profiles, plat) if p.kind == "wsl"), None)
        if wsl is not None:
            return wsl
    if ok(user_default):
        return user_default
    for pid in ("powershell",) if plat == "windows" else ("shell",):
        if ok(pid):
            return pid
    shells = [p for p in available(profiles, plat) if p.kind != "claude"]
    first = shells[0] if shells else next(iter(available(profiles, plat)), None)
    return first.id if first is not None else None


def claude_profile_id(
    profiles: Mapping[str, Profile],
    *,
    project: Mapping[str, Any] | None = None,
    user_default: str = "claude",
    platform: str | None = None,
) -> str | None:
    """The Claude Code profile of this project (``None``: there is none)."""
    plat = platform or current_platform()
    for pid in (_project_terminal(project).get("claude_profile"), user_default, "claude"):
        if isinstance(pid, str) and pid in profiles and profiles[pid].available_on(plat):
            return pid
    return next((p.id for p in available(profiles, plat) if p.kind == "claude"), None)


# == launching ===============================================================================
def terminal_env(base: Mapping[str, str]) -> dict[str, str]:
    """The editor's environment as a terminal inherits it (:data:`DROPPED_ENV` removed,
    ``TERM`` / ``COLORTERM`` for xterm.js)."""
    out = {
        k: v
        for k, v in base.items()
        if k.upper() not in DROPPED_ENV and not k.upper().startswith(DROPPED_ENV_PREFIXES)
    }
    out.update(TERMINAL_ENV)
    return out


def _expand(value: str, env: Mapping[str, str]) -> str:
    def sub(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2)
        return env.get(name, "")

    return re.sub(r"\$\{(\w+)\}|\$(\w+)", sub, value)


def program_candidates(profile: Profile, env: Mapping[str, str]) -> list[str]:
    """``command`` alternatives with ``$VAR`` / ``${VAR}`` expanded (``$SHELL``); empty
    results dropped."""
    out = []
    for c in profile.command:
        v = _expand(c, env).strip()
        if v and v not in out:
            out.append(v)
    return out


def resolve_cwd(profile: Profile, folder: Path, project_root: Path | None) -> Path:
    """The folder a terminal opens in: the profile's ``cwd`` (``~`` expanded, relative to
    the project) or ``folder`` (the project folder or the folder it was opened from)."""
    if not profile.cwd:
        return folder
    p = Path(os.path.expanduser(profile.cwd))
    if not p.is_absolute() and wsl_parts(str(p)) is None:
        p = (project_root or folder) / p
    return p


@dataclass(frozen=True, slots=True)
class LaunchPlan:
    """How one terminal starts: its target (where it runs) and the PTY launch."""

    profile: Profile
    target: ClaudeTarget
    spec: LaunchSpec

    @property
    def is_claude(self) -> bool:
        return self.profile.kind == "claude"


def plan_launch(
    profile: Profile,
    *,
    terminal_id: str,
    project_root: Path | None,
    folder: Path,
    base_env: Mapping[str, str],
    program: str | None = None,
    target: ClaudeTarget | None = None,
    env_via: Literal["argv", "wslenv"] = "argv",
    is_windows: bool = IS_WINDOWS,
) -> LaunchPlan:
    """The launch of ``profile``.

    ``program`` is the command already looked up on ``PATH`` (the caller's job — it reads
    the file system); without it the first alternative is used. ``target`` is the latest
    version of a Claude Code target (completed by the IDE bridge: its environment is merged
    in by :func:`~untitled3000.core.claude_target.launch_spec`); otherwise the target is
    made here (:func:`plan_target`). Raises ``ValueError`` for impossible combinations
    (e.g. ``run_in: "wsl"`` without a distribution on a Windows drive).
    """
    if target is None:
        target = plan_target(
            profile,
            terminal_id=terminal_id,
            project_root=project_root,
            folder=folder,
            is_windows=is_windows,
        )
    candidates = program_candidates(profile, base_env)
    exe = program or (candidates[0] if candidates else None)
    env = {**terminal_env(base_env)}
    if target.kind == "wsl":
        if profile.kind == "wsl" and not profile.args:
            argv: list[str] | None = None  # the distribution's login shell
        elif profile.kind == "wsl":
            argv = list(profile.args)
        else:
            if exe is None:
                raise ValueError(f"profile {profile.id!r} has no command")
            argv = [exe, *profile.args]
        spec = launch_spec(target, argv, base_env=env, env=profile.env, env_via=env_via)
        return LaunchPlan(profile, target, spec)
    if exe is None:
        exe = "wsl.exe" if profile.kind == "wsl" else None
    if exe is None:
        raise ValueError(f"profile {profile.id!r} has no command")
    spec = launch_spec(target, [exe, *profile.args], base_env=env, env=profile.env)
    return LaunchPlan(profile, target, spec)


def plan_target(
    profile: Profile,
    *,
    terminal_id: str,
    project_root: Path | None,
    folder: Path,
    is_windows: bool = IS_WINDOWS,
) -> ClaudeTarget:
    """Where ``profile`` runs for this project (``make_target``; module docstring)."""
    cwd = resolve_cwd(profile, folder, project_root)
    root = project_root or folder
    distro = profile.distro or None
    if not is_windows:
        return make_target(root, terminal_id, cwd=cwd, kind="posix", is_windows=False)
    in_wsl = wsl_parts(cwd) is not None
    if profile.run_in == "windows":
        return make_target(root, terminal_id, cwd=cwd, kind="windows", is_windows=True)
    if profile.run_in == "wsl":
        if not in_wsl and not distro:
            raise ValueError(f'profile {profile.id!r}: run_in "wsl" needs a distro here')
        return make_target(root, terminal_id, cwd=cwd, kind="wsl", distro=distro, is_windows=True)
    # auto
    if profile.kind == "shell":
        return make_target(root, terminal_id, cwd=cwd, kind="windows", is_windows=True)
    if in_wsl:
        return make_target(root, terminal_id, cwd=cwd, kind="wsl", is_windows=True)
    if profile.kind == "wsl" and distro:
        return make_target(root, terminal_id, cwd=cwd, kind="wsl", distro=distro, is_windows=True)
    return make_target(root, terminal_id, cwd=cwd, kind="windows", is_windows=True)
