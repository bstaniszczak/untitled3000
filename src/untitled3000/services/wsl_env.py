r"""Detect a WSL distribution's network for the IDE bridge (async, no wx).

:class:`WslEnvironment` (shared instance :data:`ENVIRONMENT`) answers, once per
distribution per run:

* the default user's ``$HOME`` inside the distribution (its ``claude`` scans
  ``~/.claude/ide`` — :func:`untitled3000.core.claude_target.lock_dir`);
* the networking mode — ``wslinfo --networking-mode`` inside the distribution, else
  ``networkingMode`` in ``%USERPROFILE%\.wslconfig``, else WSL's default ``nat``;
* the Windows host address as the distribution sees it (its default gateway) and whether
  that address belongs to this machine (a bind test on the Windows side — no listening
  socket, so no firewall prompt).

One ``wsl.exe`` call (~0.3 s, :data:`~untitled3000.core.wsl_env.DETECT_SCRIPT`). A stopped
distribution is **not** booted unless ``boot=True`` (the result then says "not running"
and is not cached). Never call this on the GUI thread.

:func:`probe_from_distro` tests whether a TCP listener on the Windows side is reachable
from inside the distribution (the bridge calls it after binding, to tell "the Windows
firewall blocks the editor" from other failures); :func:`probe_with_listener` brings its
own short-lived listener. Facts and measurements: ``docs/dev/wsl-networking.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
from pathlib import Path

from untitled3000.core.claude_target import NetworkingMode
from untitled3000.core.wsl import (
    WSL_EXE_ENV,
    decode_wsl_output,
    is_service_error,
    parse_distro_list,
)
from untitled3000.core.wsl_env import (
    DETECT_SCRIPT,
    PROBE_SCRIPT,
    ModeSource,
    Reachability,
    WslNetwork,
    parse_detect_output,
    parse_probe_output,
    parse_wslconfig_mode,
)
from untitled3000.services import process
from untitled3000.services.wsl import find_wsl

log = logging.getLogger(__name__)


def wslconfig_path() -> Path | None:
    r"""``%USERPROFILE%\.wslconfig`` (``None`` off Windows / without a profile)."""
    if os.name != "nt":
        return None
    profile = os.environ.get("USERPROFILE")
    return Path(profile) / ".wslconfig" if profile else None


def read_wslconfig_mode(path: Path | None = None) -> NetworkingMode | None:
    """``networkingMode`` from ``.wslconfig`` (blocking file read; ``None`` when the file
    or the key is missing)."""
    path = path or wslconfig_path()
    if path is None:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    text = (
        data.decode("utf-16")
        if data[:2] in (b"\xff\xfe", b"\xfe\xff")
        else data.decode("utf-8", "replace")
    )
    return parse_wslconfig_mode(text)


def is_local_address(ip: str) -> bool:
    """Whether ``ip`` is assigned to an interface of this machine: a TCP socket can be
    bound to it. No ``listen()``, so the Windows firewall does not prompt."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    family = socket.AF_INET6 if addr.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.bind((str(addr), 0))
    except OSError:
        return False
    return True


async def running_distros(exe: str, *, timeout: float = 5.0) -> set[str] | None:
    """Casefolded names of the running distributions (``None`` when ``wsl.exe`` failed)."""
    try:
        out = await process.run([exe, "-l", "--running", "-q"], timeout=timeout)
    except (OSError, TimeoutError):
        return None
    if out.returncode != 0:
        return set()  # "There are no running distributions." (exit 1)
    return {n.casefold() for n in parse_distro_list(out.stdout, include=["docker-desktop"])}


async def _sh(
    exe: str, distro: str, script: str, *args: str, timeout: float
) -> process.CompletedProcess:
    argv = [exe, "-d", distro, "--cd", "/", "--exec", "sh", "-c", script, "u3k", *args]
    return await process.run(argv, env={**os.environ, **WSL_EXE_ENV}, timeout=timeout)


def _failure(out: process.CompletedProcess) -> str:
    if is_service_error(out.returncode):
        msg = decode_wsl_output(out.stdout).strip() or decode_wsl_output(out.stderr).strip()
        return (msg.splitlines() or ["WSL failed"])[0]
    err = out.stderr.decode("utf-8", "replace").strip()
    return (err.splitlines() or [f"exited with {out.returncode}"])[0]


class WslEnvironment:
    """Per-run cache of :class:`~untitled3000.core.wsl_env.WslNetwork` by distribution.

    :meth:`detect` runs one ``wsl.exe`` call per distribution (concurrent callers share
    it); failures are not cached. :meth:`forget` drops everything (e.g. after
    ``wsl --shutdown`` the VM gets a new address). ``wsl`` replaces ``wsl.exe`` and
    ``wslconfig`` the ``.wslconfig`` path (tests).
    """

    def __init__(
        self, wsl: str | None = None, *, wslconfig: Path | None = None, timeout: float = 60.0
    ) -> None:
        self._wsl = wsl
        self._looked_up = wsl is not None
        self._wslconfig = wslconfig
        self.timeout = timeout
        self._results: dict[str, WslNetwork] = {}
        self._inflight: dict[str, asyncio.Task[WslNetwork]] = {}

    def exe(self) -> str | None:
        if not self._looked_up:
            self._wsl = find_wsl()
            self._looked_up = True
        return self._wsl

    def cached(self, distro: str) -> WslNetwork | None:
        return self._results.get(distro.casefold())

    def forget(self, distro: str | None = None) -> None:
        if distro is None:
            self._results.clear()
            self._inflight.clear()
        else:
            self._results.pop(distro.casefold(), None)
            self._inflight.pop(distro.casefold(), None)

    async def detect(self, distro: str, *, boot: bool = False) -> WslNetwork:
        key = distro.casefold()
        found = self._results.get(key)
        if found is not None:
            return found
        loop = asyncio.get_running_loop()
        task = self._inflight.get(key)
        if task is None or task.get_loop() is not loop:
            task = loop.create_task(self._detect(distro, boot))
            self._inflight[key] = task
        try:
            res = await asyncio.shield(task)
        finally:
            if task.done() and self._inflight.get(key) is task:
                del self._inflight[key]
        if res.ok:
            self._results[key] = res
        log.info(
            "WSL %s network: mode %s (%s), gateway %s (local: %s), home %s%s",
            distro,
            res.mode,
            res.mode_source,
            res.gateway,
            res.gateway_is_local,
            res.home,
            f" — {res.error}" if res.error else "",
        )
        return res

    async def _detect(self, distro: str, boot: bool) -> WslNetwork:
        exe = self.exe()
        if exe is None:
            return WslNetwork(distro, error="wsl.exe not found")
        if not boot:
            up = await running_distros(exe)
            if up is None:
                return WslNetwork(distro, error="wsl.exe failed")
            if distro.casefold() not in up:
                return WslNetwork(distro, error="the distribution is not running")
        try:
            out = await _sh(exe, distro, DETECT_SCRIPT, timeout=self.timeout)
        except TimeoutError:
            return WslNetwork(distro, error=f"wsl.exe did not answer in {self.timeout:g} s")
        except OSError as e:
            return WslNetwork(distro, error=f"wsl.exe failed: {e}")
        if out.returncode != 0:
            return WslNetwork(distro, error=_failure(out))
        parsed = parse_detect_output(out.stdout.decode("utf-8", "replace"))
        mode = parsed.mode
        source: ModeSource = "wslinfo"
        if mode is None:
            loop = asyncio.get_running_loop()
            mode = await loop.run_in_executor(None, read_wslconfig_mode, self._wslconfig)
            source = "wslconfig" if mode is not None else "default"
        local = is_local_address(parsed.gateway) if parsed.gateway else None
        return WslNetwork(
            distro,
            home=parsed.home,
            mode=mode,
            mode_source=source,
            gateway=parsed.gateway,
            gateway_is_local=local,
        )

    async def probe_from_distro(
        self, distro: str, host: str, port: int, *, timeout: float = 2.0
    ) -> Reachability:
        """One TCP connect from inside ``distro`` to ``host:port`` (an existing listener on
        the Windows side, e.g. the bridge). ``timeout`` bounds the connect itself; starting
        ``wsl.exe`` adds ~0.3 s. Boots a stopped distribution — check it runs first."""
        exe = self.exe()
        if exe is None:
            return "error"
        secs = str(max(1, round(timeout)))
        try:
            out = await _sh(
                exe, distro, PROBE_SCRIPT, host, str(port), secs, timeout=timeout + self.timeout
            )
        except (OSError, TimeoutError) as e:
            log.info("WSL %s: reachability probe failed: %s", distro, e)
            return "error"
        if out.returncode != 0:
            log.info("WSL %s: reachability probe failed: %s", distro, _failure(out))
            return "error"
        return parse_probe_output(out.stdout.decode("utf-8", "replace"))

    async def probe_with_listener(
        self, distro: str, host: str, *, timeout: float = 2.0
    ) -> Reachability:
        """:meth:`probe_from_distro` against a short-lived listener on ``host`` (an
        ephemeral port; closed afterwards).

        Listening on a non-loopback address makes Windows Defender Firewall show its "allow
        this app" prompt for the running program when it has no rule yet — call this only
        where that prompt is expected (the bridge would trigger the same prompt anyway).
        """
        accepted = 0

        def on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal accepted
            accepted += 1
            writer.close()

        server = await asyncio.start_server(on_connect, host, 0)
        try:
            port = server.sockets[0].getsockname()[1]
            res = await self.probe_from_distro(distro, host, port, timeout=timeout)
        finally:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        log.info("WSL %s: %s:%s from inside → %s (accepted %d)", distro, host, port, res, accepted)
        return res


#: The app's shared detection cache.
ENVIRONMENT = WslEnvironment()
