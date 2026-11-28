r"""Where a bridge endpoint listens and where it announces itself, per target environment.

A :class:`Placement` is the answer for one environment (``windows``, ``posix`` or one WSL
distribution): the bind / connect host (from :func:`~untitled3000.core.claude_target.
choose_transport`), the lock directory ``claude`` scans, extra lock-file fields, and the
``PathMapper`` / workspace folders as the target sees them.

A :class:`Placer` computes it. :class:`DefaultPlacer` does what the contract
(``core/claude_target.py``) can compute today:

* ``windows`` / ``posix`` — loopback, ``~/.claude/ide`` (or ``$CLAUDE_CONFIG_DIR/ide``),
  synchronously (:meth:`Placer.place_now`);
* ``wsl`` — asynchronously (:meth:`Placer.place`): one ``wsl.exe -d <distro> --exec sh``
  probe reads the distribution's ``$HOME``, ``wslinfo --networking-mode`` and the default
  gateway (the Windows host address in NAT mode) — :func:`parse_probe`; then
  ``choose_transport("wsl", networking_mode, host_ip)`` and the distribution's
  ``~/.claude/ide`` through ``\\wsl.localhost``. Results are cached per distribution.

The WSL facts (does a Linux ``claude`` also read the Windows user's lock directory? which
host does it connect to? does it drop a lock whose ``pid`` it cannot see?) are verified
separately; a replacement placer plugs in through ``BridgeManager.placer`` without
touching the server.
"""

from __future__ import annotations

import os
import posixpath
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from untitled3000.core.claude_target import (
    ENV_CONFIG_DIR,
    ClaudeTarget,
    PathMapper,
    choose_transport,
    lock_dir,
)


class PlacementError(RuntimeError):
    """The target cannot reach the editor (``str(e)`` is the reason, shown to the user)."""


@dataclass(frozen=True, slots=True)
class Placement:
    key: str  # "windows" | "posix" | "wsl:<distro>" — one endpoint per key and workspace
    bind_host: str
    connect_host: str
    lock_dir: Path
    mapper: PathMapper
    reason: str = ""
    #: fields merged into the lock file's JSON (e.g. a host for NAT-mode WSL, once verified)
    lock_extra: Mapping[str, Any] = field(default_factory=dict)


def env_key(target: ClaudeTarget) -> str:
    return f"wsl:{target.distro}" if target.kind == "wsl" else target.kind


class Placer(Protocol):
    def place_now(self, target: ClaudeTarget) -> Placement | None:
        """The placement when it is known without I/O (GUI thread), else ``None``."""
        ...

    async def place(self, target: ClaudeTarget) -> Placement:
        """The placement (AsyncRuntime loop; may run programs). :class:`PlacementError`
        when ``claude`` could not reach the editor from there."""
        ...


@dataclass(frozen=True, slots=True)
class WslFacts:
    home: str
    networking_mode: str | None
    gateway: str | None


#: Prints $HOME, the networking mode and the default gateway (hex, from /proc/net/route).
PROBE_SCRIPT = (
    'printf "%s\\n" "$HOME"; '
    "(wslinfo --networking-mode 2>/dev/null || echo) | head -n 1; "
    "awk '$2 == \"00000000\" { print $3; exit }' /proc/net/route 2>/dev/null; true"
)


def parse_probe(output: str) -> WslFacts:
    """The probe's three lines → :class:`WslFacts` (gateway as a dotted IPv4 address)."""
    lines = [ln.strip() for ln in output.replace("\r", "").split("\n")]
    lines += [""] * (3 - len(lines))
    home, mode, gw_hex = lines[0], lines[1].lower() or None, lines[2]
    gateway: str | None = None
    if gw_hex:
        try:
            # /proc/net/route stores the address in host byte order (little endian on x86)
            gateway = ".".join(str(b) for b in struct.pack("<I", int(gw_hex, 16)))
        except (ValueError, struct.error):
            gateway = None
    return WslFacts(home, mode, gateway)


#: Test hook: lock files go under this directory instead of the real home directories
#: (``<dir>/.claude/ide`` for local targets, ``<dir>/wsl/<distro>/.claude/ide`` for WSL), so
#: automated runs never touch the user's ``~/.claude`` (set by the GUI test fixture).
ENV_TEST_HOME = "U3K_CLAUDE_HOME"


class DefaultPlacer:
    """See the module docstring. ``home`` overrides the Windows / posix home directory and
    ``environ`` the environment ``CLAUDE_CONFIG_DIR`` / :data:`ENV_TEST_HOME` are read from
    (tests use both)."""

    def __init__(
        self,
        *,
        home: Path | None = None,
        environ: Mapping[str, str] | None = None,
        wsl_exe: str | None = None,
        probe_timeout: float = 20.0,
    ) -> None:
        self.environ = environ if environ is not None else os.environ
        test_home = self.environ.get(ENV_TEST_HOME) or None
        self.test_home = Path(test_home) if test_home else None
        self.home = home if home is not None else self.test_home
        self.wsl_exe = wsl_exe
        self.probe_timeout = probe_timeout
        self._wsl: dict[str, WslFacts] = {}

    def place_now(self, target: ClaudeTarget) -> Placement | None:
        if target.kind == "wsl":
            facts = self._wsl.get((target.distro or "").casefold())
            return None if facts is None else self._wsl_placement(target, facts)
        t = choose_transport(target.kind)
        assert t.bind_host is not None and t.connect_host is not None
        config = None if self.test_home else self.environ.get(ENV_CONFIG_DIR) or None
        return Placement(
            env_key(target),
            t.bind_host,
            t.connect_host,
            lock_dir(target, home=self.home, config_dir=config),
            target.mapper,
            t.reason,
        )

    async def place(self, target: ClaudeTarget) -> Placement:
        now = self.place_now(target)
        if now is not None:
            return now
        assert target.distro is not None
        facts = await self.probe(target.distro)
        self._wsl[target.distro.casefold()] = facts
        return self._wsl_placement(target, facts)

    async def probe(self, distro: str) -> WslFacts:
        from untitled3000.core.wsl import WSL_EXE_ENV, decode_wsl_output
        from untitled3000.services import process
        from untitled3000.services.wsl import find_wsl

        exe = self.wsl_exe or find_wsl()
        if exe is None:
            raise PlacementError("WSL is not installed")
        argv = [exe, "-d", distro, "--cd", "/", "--exec", "sh", "-c", PROBE_SCRIPT]
        try:
            r = await process.run(
                argv, env={**os.environ, **WSL_EXE_ENV}, timeout=self.probe_timeout
            )
        except (OSError, TimeoutError) as e:
            raise PlacementError(f"cannot ask WSL distribution {distro}: {e}") from e
        if r.returncode != 0:
            err = decode_wsl_output(r.stderr).strip() or f"exit code {r.returncode}"
            raise PlacementError(f"cannot ask WSL distribution {distro}: {err}")
        facts = parse_probe(decode_wsl_output(r.stdout))
        if not facts.home.startswith("/"):
            raise PlacementError(f"WSL distribution {distro} reported no home directory")
        return facts

    def _wsl_placement(self, target: ClaudeTarget, facts: WslFacts) -> Placement:
        t = choose_transport("wsl", networking_mode=facts.networking_mode, host_ip=facts.gateway)
        if not t.ok:
            raise PlacementError(t.reason)
        assert t.bind_host is not None and t.connect_host is not None
        assert target.distro is not None
        if self.test_home is not None:
            where = self.test_home / "wsl" / target.distro / ".claude" / "ide"
        else:
            where = lock_dir(target, linux_home=posixpath.normpath(facts.home))
        return Placement(
            env_key(target), t.bind_host, t.connect_host, where, target.mapper, t.reason
        )
