r"""The seam between the integrated terminal and the Claude Code IDE bridge (pure, no wx).

The terminal starts the real ``claude`` CLI; the bridge (an MCP server on a local
WebSocket) is what that CLI talks to. Both sides meet in this module, so neither has to
know the other's internals (ARCHITECTURE §9b "The seam"):

* :class:`ClaudeTarget` — one ``claude`` process the terminal started (or is about to
  start): project, terminal id, pid, where it runs (Windows, a WSL distribution, or a
  native Linux / macOS host), the bridge endpoint it should use and the lock file that
  announces it. Created by the terminal **before** the process is spawned
  (:func:`make_target`), registered in a :class:`TargetRegistry`, completed by the bridge
  (:meth:`ClaudeTarget.with_bridge`) and by the terminal (:meth:`ClaudeTarget.with_pid`).
* :class:`PathMapper` — every path that crosses the protocol (open file, diffs,
  at-mentions, diagnostics, workspace folders) goes through the target's mapper: UNC
  ``\\wsl.localhost\<distro>\…`` / ``\\wsl$\<distro>\…`` ↔ Linux paths for WSL, identity
  elsewhere. Built on :mod:`untitled3000.core.paths` like the git transport.
* :func:`bridge_env` + :func:`launch_spec` — how the bridge's environment reaches
  ``claude``: the PTY environment block on Windows / Linux / macOS; into WSL either
  ``env K=V …`` on the ``wsl.exe --exec`` command line or ``WSLENV``.
* :func:`lock_dir` / :func:`lock_file_path` / :func:`lock_file_content` — where the lock
  file goes and what it contains, as far as it is known.
* :func:`choose_transport` — which address the bridge binds and ``claude`` connects to
  (loopback, or the Windows host address of a NAT-mode WSL VM — never ``0.0.0.0``).
  Detecting the WSL networking mode and that address is not done here.
* :class:`PromptSink` — how the action UI hands a prompt to a running ``claude``: "type
  this when it is idle at its prompt", else queue or refuse. Interface only.

**Known vs. unknown about Claude Code.** The IDE integration protocol is not documented
for third-party editors. What is relied on here comes from the open-source re-implementation
coder/claudecode.nvim (its ``PROTOCOL.md``) and must be re-verified against the pinned
Claude Code version when the bridge is built:

* known: lock file ``~/.claude/ide/<port>.lock`` with ``pid``, ``workspaceFolders``,
  ``ideName``, ``transport`` (``"ws"``) and ``authToken``; the WebSocket handshake carries
  the token in the ``x-claude-code-ide-authorization`` header; the launching IDE sets
  ``CLAUDE_CODE_SSE_PORT`` (the port) and ``ENABLE_IDE_INTEGRATION=true``;
* unknown (marked ``UNVERIFIED`` below): whether the lock directory follows
  ``CLAUDE_CONFIG_DIR``; whether there are further lock-file fields (a host, a
  "running in Windows" flag); whether a ``claude`` inside WSL also scans the Windows
  user's lock directory and how it picks the address to connect to; whether ``pid`` is
  checked for liveness (an editor pid means nothing inside a WSL distribution); which other
  environment variables the official integrations set.
"""

from __future__ import annotations

import ipaddress
import json
import ntpath
import os
import posixpath
import shlex
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from untitled3000.core.disposable import Disposable
from untitled3000.core.paths import normalize_path, path_key, wsl_parts, wsl_path
from untitled3000.core.wsl import WSL_EXE_ENV
from untitled3000.platform import IS_WINDOWS

#: Where ``claude`` runs: a Windows process, inside a WSL distribution (the editor runs on
#: Windows), or a native process on Linux / macOS.
type EnvKind = Literal["windows", "wsl", "posix"]

LOOPBACK = "127.0.0.1"

# -- environment variables (known: set by the IDE integrations that start claude) ----------
ENV_PORT = "CLAUDE_CODE_SSE_PORT"
ENV_ENABLE = "ENABLE_IDE_INTEGRATION"
#: UNVERIFIED: Claude Code keeps its configuration in ``CLAUDE_CONFIG_DIR`` when set; that
#: the IDE lock directory follows it (``$CLAUDE_CONFIG_DIR/ide``) is an assumption.
ENV_CONFIG_DIR = "CLAUDE_CONFIG_DIR"

#: Lock files live in ``<home>/.claude/ide/<port>.lock`` (known).
LOCK_SUBDIR = (".claude", "ide")
LOCK_TRANSPORT = "ws"
IDE_NAME = "Untitled 3000"
#: Header of the WebSocket handshake that carries the lock file's ``authToken`` (known).
AUTH_HEADER = "x-claude-code-ide-authorization"


class PathNotMappable(ValueError):
    """A path that has no counterpart on the other side (another distribution, a network
    share inside a WSL target, a relative path without a working directory …)."""


# == paths ===================================================================================
@dataclass(frozen=True, slots=True)
class PathMapper:
    r"""Translates paths between the editor (host) and the ``claude`` process (target).

    ``distro=None`` is the identity mapper (Windows, Linux and macOS targets: ``claude``
    sees the same file system as the editor; paths are only normalised). For a WSL target:

    * ``to_target``: ``\\wsl.localhost\<distro>\home\me\p`` and ``\\wsl$\<distro>\…`` (any
      slash, ``\\?\UNC\`` prefix, any host case) → ``/home/me/p``; a Windows drive path
      ``C:\Work\x`` → ``/mnt/c/Work/x`` (WSL's automount; ``mount_root`` when
      ``/etc/wsl.conf`` moves it); another distribution or a network share →
      :class:`PathNotMappable`.
    * ``to_host``: ``/home/me/p`` → ``\\wsl.localhost\<distro>\home\me\p`` (canonical form);
      ``/mnt/c/Work/x`` → ``C:\Work\x``; relative paths are taken relative to ``cwd``.

    ``..`` is resolved lexically and never climbs above ``/``. Pure string work — no file
    system access, safe on the GUI thread.
    """

    distro: str | None = None
    mount_root: str = "/mnt"

    @property
    def identity(self) -> bool:
        return self.distro is None

    def to_target(self, path: str | os.PathLike[str]) -> str:
        """The path as ``claude`` must see it (protocol messages, lock file)."""
        s = os.fspath(path)
        if self.distro is None:
            return str(_normalize(s))
        parts = wsl_parts(s)
        if parts is not None:
            if parts[0].casefold() != self.distro.casefold():
                raise PathNotMappable(f"{s} is in WSL distribution {parts[0]}, not {self.distro}")
            return parts[1]
        drive = _drive_path(s)
        if drive is None:
            raise PathNotMappable(f"{s} is not reachable from WSL distribution {self.distro}")
        letter, rest = drive
        root = self.mount_root.strip("/")
        return posixpath.normpath(f"/{root}/{letter.lower()}/{rest}".replace("//", "/"))

    def to_host(self, path: str, *, cwd: str | None = None) -> Path:
        """The editor's path of a path ``claude`` sent (relative ones against ``cwd``, a
        target path)."""
        if self.distro is None:
            if not _is_absolute_host(path):
                if cwd is None:
                    raise PathNotMappable(f"relative path {path!r} without a working directory")
                path = os.path.join(cwd, path)
            return _normalize(path)
        p = path.replace("\\", "/")
        if not p.startswith("/"):
            if cwd is None:
                raise PathNotMappable(f"relative path {path!r} without a working directory")
            p = posixpath.join(cwd, p)
        p = posixpath.normpath("/" + p.lstrip("/"))
        root = posixpath.normpath("/" + self.mount_root.strip("/"))
        prefix = root.rstrip("/") + "/"
        if p.startswith(prefix):
            first, _, rest = p[len(prefix) :].partition("/")
            if len(first) == 1 and first.isalpha():
                return Path(f"{first.upper()}:\\" + rest.replace("/", "\\"))
        return wsl_path(self.distro, p)


def _normalize(path: str) -> Path:
    # like core.paths.normalize_path, but WSL paths get their canonical spelling on any OS
    parts = wsl_parts(path)
    return wsl_path(*parts) if parts is not None else normalize_path(path)


def _drive_path(s: str) -> tuple[str, str] | None:
    r"""``("C", "Work/x")`` for ``C:\Work\x`` / ``C:/Work/x`` / ``\\?\C:\Work\x``."""
    t = s.replace("/", "\\")
    if t[:4] == "\\\\?\\":
        t = t[4:]
    drive, rest = ntpath.splitdrive(t)
    if len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha():
        return None
    return drive[0], rest.replace("\\", "/").strip("/")


def _is_absolute_host(path: str) -> bool:
    return os.path.isabs(path) or wsl_parts(path) is not None or _drive_path(path) is not None


# == the target ==============================================================================
@dataclass(frozen=True, slots=True)
class BridgeEndpoint:
    """Where the bridge listens (``bind_host``) and what ``claude`` connects to
    (``connect_host``) — see :func:`choose_transport`. The token never appears in reprs or
    in the environment; it is written to the lock file only."""

    port: int
    auth_token: str = field(repr=False)
    bind_host: str = LOOPBACK
    connect_host: str = LOOPBACK


@dataclass(frozen=True, slots=True)
class ClaudeTarget:
    r"""One ``claude`` process started by the terminal.

    * ``project_root`` / ``cwd`` — editor paths (``cwd`` = the folder the terminal opens in:
      the project root or a folder inside it);
    * ``terminal_id`` — the terminal's id for the PTY (unique per window);
    * ``kind`` — ``windows`` | ``wsl`` | ``posix``; for ``wsl`` also ``distro`` and
      ``linux_cwd`` (the cwd as the distribution sees it);
    * ``pid`` — of the spawned process, once known;
    * ``bridge`` / ``lock_file`` — filled in by the bridge before the spawn;
    * ``mapper`` — translates every protocol path (:class:`PathMapper`).

    Immutable: ``with_pid`` / ``with_bridge`` return updated copies; the
    :class:`TargetRegistry` holds the current one.
    """

    project_root: Path
    terminal_id: str
    kind: EnvKind
    cwd: Path
    mapper: PathMapper
    distro: str | None = None
    linux_cwd: str | None = None
    pid: int | None = None
    bridge: BridgeEndpoint | None = None
    lock_file: Path | None = None

    def __post_init__(self) -> None:
        if self.kind == "wsl":
            if not self.distro or not self.linux_cwd or self.mapper.distro != self.distro:
                raise ValueError("a WSL target needs a distro, a Linux cwd and its mapper")
        elif self.distro is not None or not self.mapper.identity:
            raise ValueError(f"a {self.kind} target has no WSL distribution")

    @property
    def target_cwd(self) -> str:
        """The working directory as ``claude`` sees it."""
        return self.linux_cwd if self.linux_cwd is not None else str(self.cwd)

    @property
    def workspace_folders(self) -> list[str]:
        """``workspaceFolders`` of the lock file: the project root as the target sees it."""
        return [self.mapper.to_target(self.project_root)]

    def with_pid(self, pid: int | None) -> ClaudeTarget:
        return replace(self, pid=pid)

    def with_bridge(self, bridge: BridgeEndpoint | None, lock_file: Path | None) -> ClaudeTarget:
        return replace(self, bridge=bridge, lock_file=lock_file)


def make_target(
    project_root: str | os.PathLike[str],
    terminal_id: str,
    *,
    cwd: str | os.PathLike[str] | None = None,
    kind: EnvKind | None = None,
    distro: str | None = None,
    mount_root: str = "/mnt",
    is_windows: bool = IS_WINDOWS,
) -> ClaudeTarget:
    r"""The target for a Claude Code (or shell) profile started in ``cwd`` (default: the
    project root).

    Without ``kind`` the location decides: a WSL path (``\\wsl.localhost\<distro>\…``,
    ``\\wsl$\<distro>\…``) → ``wsl`` in **that** distribution (never wsl.exe's default),
    anything else → ``windows`` on Windows, ``posix`` elsewhere. Overrides (from the
    project's settings): ``kind="windows"`` runs the Windows ``claude`` even on a WSL path;
    ``kind="wsl"`` with ``distro`` runs a Windows-drive project inside that distribution
    (cwd via ``/mnt/<drive>``). Inconsistent combinations raise :class:`ValueError`.
    """
    root = _normalize(os.fspath(project_root))
    where = _normalize(os.fspath(cwd)) if cwd is not None else root
    in_wsl = wsl_parts(where)
    if kind is None:
        kind = "posix" if not is_windows else "wsl" if in_wsl is not None else "windows"
    if kind == "posix" and is_windows:
        raise ValueError("posix targets exist only on Linux / macOS")
    if kind in ("windows", "wsl") and not is_windows:
        raise ValueError(f"{kind} targets exist only on Windows")
    if kind != "wsl":
        if distro is not None:
            raise ValueError(f"a {kind} target has no WSL distribution")
        return ClaudeTarget(root, terminal_id, kind, where, PathMapper())
    if in_wsl is not None:
        if distro is not None and distro.casefold() != in_wsl[0].casefold():
            raise ValueError(f"{where} is in WSL distribution {in_wsl[0]}, not {distro}")
        distro = in_wsl[0]
    if not distro:
        raise ValueError("a WSL target outside a WSL path needs a distribution")
    mapper = PathMapper(distro, mount_root)
    return ClaudeTarget(
        root, terminal_id, "wsl", where, mapper, distro=distro, linux_cwd=mapper.to_target(where)
    )


class TargetRegistry:
    """The live targets of a window, by terminal id — where the bridge finds the ``claude``
    processes the terminal started (and the action UI the target of a project).

    The terminal adds a target before spawning, updates it (pid, bridge) and removes it
    when the process ends. Listeners get ``(old, new)``: ``old is None`` on
    add, ``new is None`` on remove. GUI thread only.
    """

    def __init__(self) -> None:
        self._targets: dict[str, ClaudeTarget] = {}
        self._listeners: list[Callable[[ClaudeTarget | None, ClaudeTarget | None], None]] = []

    def add(self, target: ClaudeTarget) -> None:
        if target.terminal_id in self._targets:
            raise ValueError(f"terminal {target.terminal_id!r} already has a target")
        self._targets[target.terminal_id] = target
        self._notify(None, target)

    def update(self, target: ClaudeTarget) -> None:
        old = self._targets.get(target.terminal_id)
        if old is None:
            raise KeyError(target.terminal_id)
        self._targets[target.terminal_id] = target
        self._notify(old, target)

    def remove(self, terminal_id: str) -> ClaudeTarget | None:
        old = self._targets.pop(terminal_id, None)
        if old is not None:
            self._notify(old, None)
        return old

    def get(self, terminal_id: str) -> ClaudeTarget | None:
        return self._targets.get(terminal_id)

    def all(self) -> list[ClaudeTarget]:
        return list(self._targets.values())

    def for_project(self, root: str | os.PathLike[str] | None) -> list[ClaudeTarget]:
        """Targets of one project, oldest first."""
        if root is None:
            return []
        key = path_key(_normalize(os.fspath(root)))
        return [t for t in self._targets.values() if path_key(t.project_root) == key]

    def on_change(
        self, listener: Callable[[ClaudeTarget | None, ClaudeTarget | None], None]
    ) -> Disposable:
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return Disposable(remove)

    def _notify(self, old: ClaudeTarget | None, new: ClaudeTarget | None) -> None:
        for fn in list(self._listeners):
            fn(old, new)


# == environment and command lines ===========================================================
def bridge_env(target: ClaudeTarget) -> dict[str, str]:
    """Environment that makes ``claude`` connect to the target's bridge without ``/ide``:
    ``CLAUDE_CODE_SSE_PORT`` + ``ENABLE_IDE_INTEGRATION=true`` (known). Empty without a
    bridge. Never contains the auth token (``claude`` reads it from the lock file)."""
    if target.bridge is None:
        return {}
    return {ENV_PORT: str(target.bridge.port), ENV_ENABLE: "true"}


#: Runs ``argv`` (``"$@"``) through the user's login shell inside WSL, so the PATH set up in
#: ``~/.profile`` / ``~/.bashrc`` applies (``claude`` installed via npm / nvm or the native
#: installer is usually only on that PATH; ``wsl.exe --exec`` starts no shell at all).
#: ``sh -c LOGIN_SCRIPT u3k claude …`` → ``$SHELL -l -i -c 'exec "$0" "$@"' claude …``.
#: UNVERIFIED: ``-i`` (needed for an nvm set up in ``~/.bashrc``) and non-POSIX login
#: shells (fish has no ``$0`` / ``"$@"``).
LOGIN_SCRIPT = 'exec "${SHELL:-/bin/sh}" -l -i -c \'exec "$0" "$@"\' "$@"'


def wslenv(names: Iterable[str], existing: str | None = None) -> str:
    """``WSLENV`` value forwarding ``names`` from the Windows environment into WSL
    (``NAME/u``: only Windows → WSL), appended to ``existing`` entries without duplicates."""
    entries = [e for e in (existing or "").split(":") if e]
    have = {e.split("/", 1)[0] for e in entries}
    for name in names:
        if name not in have:
            entries.append(f"{name}/u")
            have.add(name)
    return ":".join(entries)


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """What the terminal hands to the PTY: argv, the complete environment block and the
    cwd of the spawned process (``None`` = inherit; WSL targets get their Linux cwd from
    ``--cd``). ``display`` is a readable command line for logs / titles."""

    argv: tuple[str, ...]
    env: dict[str, str]
    cwd: Path | None
    display: str


def launch_spec(
    target: ClaudeTarget,
    argv: Sequence[str] | None,
    *,
    base_env: Mapping[str, str],
    env: Mapping[str, str] | None = None,
    wsl_exe: str = "wsl.exe",
    env_via: Literal["argv", "wslenv"] = "argv",
    login: bool = True,
) -> LaunchSpec:
    """The PTY launch of ``argv`` (a Claude Code or shell profile) for ``target``.

    ``env`` (the profile's variables) and :func:`bridge_env` are merged over ``base_env``.

    * ``windows`` / ``posix``: ``argv`` unchanged, the variables in the environment block,
      cwd = ``target.cwd``.
    * ``wsl``: ``wsl.exe -d <distro> --cd <linux cwd> --exec …``. Windows variables do not
      reach Linux programs, so ours cross either as ``env K=V …`` on the command line
      (``env_via="argv"``, the mechanism the git transport uses) or through ``WSLENV``
      (``"wslenv"``). ``login`` runs ``argv`` through the login shell
      (:data:`LOGIN_SCRIPT`). ``argv=None`` = the distribution's login shell itself
      (``wsl.exe -d <distro> --cd <cwd>``; variables via ``WSLENV``). ``WSL_UTF8=1`` keeps
      wsl.exe's own messages readable in the terminal.
    """
    extra = {**(env or {}), **bridge_env(target)}
    if target.kind != "wsl":
        if not argv:
            raise ValueError("a non-WSL launch needs a command")
        return LaunchSpec(tuple(argv), {**base_env, **extra}, target.cwd, shlex.join(argv))
    assert target.distro is not None and target.linux_cwd is not None
    head = [wsl_exe, "-d", target.distro, "--cd", target.linux_cwd]
    block = {**base_env, **WSL_EXE_ENV}
    shown = ["wsl.exe", "-d", target.distro, "--cd", target.linux_cwd]
    if argv is None or env_via == "wslenv":
        if extra:
            block.update(extra)
            block["WSLENV"] = wslenv(extra, base_env.get("WSLENV"))
        pairs: list[str] = []
    else:
        pairs = [f"{k}={v}" for k, v in extra.items()]
    if argv is None:
        return LaunchSpec(tuple(head), block, None, shlex.join(shown))
    tail = ["sh", "-c", LOGIN_SCRIPT, "u3k", *argv] if login else list(argv)
    full = [*head, "--exec", *(["env", *pairs] if pairs else []), *tail]
    return LaunchSpec(tuple(full), block, None, shlex.join([*shown, *argv]))


# == lock file ===============================================================================
def lock_dir(
    target: ClaudeTarget,
    *,
    home: str | os.PathLike[str] | None = None,
    linux_home: str | None = None,
    config_dir: str | None = None,
) -> Path:
    r"""Directory ``claude`` scans for lock files, as an editor path.

    * ``windows`` — ``%USERPROFILE%\.claude\ide`` (``home`` defaults to ``Path.home()``);
    * ``posix`` — ``~/.claude/ide``;
    * ``wsl`` — the distribution's ``~/.claude/ide`` through
      ``\\wsl.localhost\<distro>\…``; ``linux_home`` is the distribution user's ``$HOME``
      (asked inside the distribution — not here, it may boot it).

    ``config_dir`` (UNVERIFIED: the value of ``CLAUDE_CONFIG_DIR`` in ``claude``'s
    environment; a Linux path for WSL) replaces ``~/.claude``.
    """
    if target.kind == "wsl":
        assert target.distro is not None
        if config_dir is None:
            if not linux_home or not linux_home.startswith("/"):
                raise ValueError("a WSL lock directory needs the distribution's $HOME")
            config_dir = posixpath.join(linux_home, LOCK_SUBDIR[0])
        return wsl_path(target.distro, posixpath.join(config_dir, LOCK_SUBDIR[1]))
    base = Path(config_dir) if config_dir else Path(home or Path.home()) / LOCK_SUBDIR[0]
    return base / LOCK_SUBDIR[1]


def lock_file_path(
    target: ClaudeTarget,
    port: int,
    *,
    home: str | os.PathLike[str] | None = None,
    linux_home: str | None = None,
    config_dir: str | None = None,
) -> Path:
    """``<lock dir>/<port>.lock`` (see :func:`lock_dir`)."""
    d = lock_dir(target, home=home, linux_home=linux_home, config_dir=config_dir)
    return d / f"{port}.lock"


def lock_file_content(
    target: ClaudeTarget, *, editor_pid: int, ide_name: str = IDE_NAME
) -> dict[str, Any]:
    """The lock file's JSON object — the known fields only: ``pid`` (the editor's process),
    ``workspaceFolders`` (as the target sees them: Linux paths for WSL), ``ideName``,
    ``transport`` (``"ws"``), ``authToken``.

    UNVERIFIED (not written until checked against the real CLI): a host field for a
    non-loopback ``connect_host`` (NAT-mode WSL); a "running in Windows" flag; whether
    ``claude`` drops a lock whose ``pid`` it cannot see (a Windows pid inside WSL).
    """
    if target.bridge is None:
        raise ValueError("the target has no bridge endpoint yet")
    return {
        "pid": editor_pid,
        "workspaceFolders": target.workspace_folders,
        "ideName": ide_name,
        "transport": LOCK_TRANSPORT,
        "authToken": target.bridge.auth_token,
    }


def lock_file_text(target: ClaudeTarget, *, editor_pid: int, ide_name: str = IDE_NAME) -> str:
    return json.dumps(lock_file_content(target, editor_pid=editor_pid, ide_name=ide_name))


# == transport ===============================================================================
#: WSL networking modes as ``wslinfo --networking-mode`` reports them (``None`` = unknown).
type NetworkingMode = Literal["nat", "mirrored", "virtioproxy", "none"]


@dataclass(frozen=True, slots=True)
class Transport:
    """Decision of :func:`choose_transport`: ``bind_host`` / ``connect_host`` are ``None``
    when ``claude`` cannot reach the editor (``reason`` says why — tell the user)."""

    bind_host: str | None
    connect_host: str | None
    reason: str

    @property
    def ok(self) -> bool:
        return self.bind_host is not None


def choose_transport(
    kind: EnvKind,
    *,
    networking_mode: str | None = None,
    host_ip: str | None = None,
) -> Transport:
    """Where the bridge listens and what ``claude`` connects to. The auth token is
    mandatory in every case.

    ===========================  =====================================================
    target                       decision
    ===========================  =====================================================
    windows / posix              127.0.0.1 (same machine)
    wsl, ``mirrored``            127.0.0.1 (shared by Windows and the VM)
    wsl, ``none``                unreachable (the distribution has no network)
    wsl, ``nat`` / other / None  ``host_ip`` = the Windows host's address on the WSL
                                 virtual network (the VM's default gateway), bound on
                                 that interface only; unreachable without a usable one
    ===========================  =====================================================

    A usable ``host_ip`` is a unicast address — never ``0.0.0.0`` / ``::`` (all
    interfaces), loopback (not reachable from a NAT VM), multicast or broadcast.
    Detecting the mode and the address is the caller's job.
    """
    if kind != "wsl":
        return Transport(LOOPBACK, LOOPBACK, "local process")
    mode = (networking_mode or "").strip().lower() or None
    if mode == "mirrored":
        return Transport(LOOPBACK, LOOPBACK, "WSL mirrored networking shares 127.0.0.1")
    if mode == "none":
        return Transport(None, None, "the WSL distribution has no networking")
    label = mode or "unknown"
    if not host_ip:
        return Transport(None, None, f"WSL {label} networking: the Windows host address is unknown")
    try:
        ip = ipaddress.ip_address(host_ip.strip())
    except ValueError:
        return Transport(None, None, f"not an IP address: {host_ip!r}")
    bad = (
        ip.is_unspecified
        or ip.is_loopback
        or ip.is_multicast
        or (ip.version == 4 and int(ip) == 0xFFFFFFFF)
    )
    if bad:
        return Transport(None, None, f"{ip} cannot be used as the WSL host address")
    return Transport(str(ip), str(ip), f"WSL {label} networking: the Windows host address")


# == prompt injection ========================================================================
type SendStatus = Literal["sent", "queued", "refused"]


@dataclass(frozen=True, slots=True)
class SendResult:
    """``sent`` (typed into the PTY now), ``queued`` (typed once ``claude`` is idle at its
    prompt again) or ``refused`` (``reason``: no such terminal, process ended, busy and
    queueing not allowed …)."""

    status: SendStatus
    reason: str = ""


class PromptSink(Protocol):
    """The terminal's side of prompt injection — the only way the action UI reaches a
    running ``claude``.

    ``send_when_idle`` types ``text`` into the target's PTY only while ``claude`` is idle
    at its prompt (as one bracketed paste, never interleaved with its own input handling);
    when it is busy the text is queued (``queue=True``) or refused. Implementations live
    with the terminal; GUI thread only, never blocks.
    """

    def send_when_idle(
        self, target: ClaudeTarget, text: str, *, queue: bool = True
    ) -> SendResult: ...


class RefusingPromptSink:
    """A :class:`PromptSink` without a terminal: refuses everything (before the terminal
    exists, and for tests of the action UI)."""

    def __init__(self, reason: str = "no terminal is running Claude Code") -> None:
        self.reason = reason
        self.calls: list[tuple[str, str]] = []

    def send_when_idle(self, target: ClaudeTarget, text: str, *, queue: bool = True) -> SendResult:
        self.calls.append((target.terminal_id, text))
        return SendResult("refused", self.reason)
