r"""Discover WSL distributions for the Open Folder picker (runs on the async loop).

Two quick ``wsl.exe`` calls (~50 ms each, measured): ``-l -q`` (installed) and
``-l --running -q`` (running). Neither starts a distribution. For the *running* ones the user
folders are read from ``\\wsl.localhost\<distro>\home`` — a plain directory listing over the
WSL file share, much cheaper than asking a shell for ``$HOME`` (``wsl -d X -e sh -c 'echo
$HOME'`` costs ~1 s cold and boots a stopped distribution). Stopped distributions are not
touched at all: any access to their files would boot them.

:class:`WslPrograms` (shared instance :data:`PROGRAMS`) answers "does ``git`` / ``glab`` /
``gh`` run inside this distribution?" once per run, for the git and forge runners' WSL
transport (``docs/dev/git.md``); with ``login=True`` it answers "is ``claude`` on the login
shell's ``PATH`` there?" without running it (the Claude Code installation check).
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from untitled3000.core import programs
from untitled3000.core.claude_target import LOGIN_SCRIPT
from untitled3000.core.paths import wsl_path
from untitled3000.core.wsl import (
    WSL_EXE_ENV,
    Distro,
    decode_wsl_output,
    is_service_error,
    parse_distro_list,
)
from untitled3000.services import process

log = logging.getLogger(__name__)

MAX_HOMES = 8  # user folders listed per distribution


def find_wsl() -> str | None:
    """Path of ``wsl.exe``, ``None`` when WSL is not installed (or not on Windows)."""
    if os.name != "nt":
        return None
    found = programs.which("wsl.exe")
    if found:
        return found
    system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "wsl.exe"
    return str(system) if system.is_file() else None


def list_homes(distro: str) -> tuple[str, ...]:
    """Folder names under ``/home`` of ``distro`` (blocking file system access)."""
    try:
        with os.scandir(wsl_path(distro, "/home")) as it:
            names = sorted(
                e.name for e in it if not e.name.startswith(".") and e.is_dir(follow_symlinks=True)
            )
    except OSError:
        return ()
    return tuple(names[:MAX_HOMES])


async def list_distros(
    *,
    include: Iterable[str] = (),
    timeout: float = 5.0,
    homes_timeout: float = 2.0,
    wsl: str | None = None,
) -> list[Distro]:
    """Installed distributions (internal ones skipped unless in ``include``), each marked
    running or not, with ``/home`` folders for the running ones. ``[]`` without WSL, with no
    distributions, or when ``wsl.exe`` fails."""
    exe = wsl or find_wsl()
    if exe is None:
        return []
    include = list(include)
    try:
        installed, running = await asyncio.gather(
            process.run([exe, "-l", "-q"], timeout=timeout),
            process.run([exe, "-l", "--running", "-q"], timeout=timeout),
        )
    except (OSError, TimeoutError) as e:
        log.info("wsl.exe failed: %s", e)
        return []
    if installed.returncode != 0:  # e.g. WSL present but no distribution installed
        return []
    names = parse_distro_list(installed.stdout, include=include)
    up = (
        {n.casefold() for n in parse_distro_list(running.stdout, include=include)}
        if running.returncode == 0
        else set()
    )
    loop = asyncio.get_running_loop()

    async def homes(name: str) -> tuple[str, ...]:
        if name.casefold() not in up:
            return ()
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, list_homes, name), homes_timeout
            )
        except TimeoutError:
            return ()

    found = await asyncio.gather(*(homes(n) for n in names))
    return [Distro(n, n.casefold() in up, h) for n, h in zip(names, found, strict=True)]


# --- programs inside a distribution -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Whether ``program`` runs inside ``distro``; ``detail`` = its ``--version`` line (a
    ``login`` probe: its path) or why not; ``missing`` = the distribution answered and the
    program is not installed there (not: WSL failed, a time-out)."""

    distro: str
    program: str
    ok: bool
    detail: str
    missing: bool = False


type _Key = tuple[str, str, tuple[tuple[str, str], ...], bool]

#: ``login`` probes: ``command -v`` in the login shell (:data:`LOGIN_SCRIPT`) — the program
#: is found on the PATH the user's ``~/.profile`` / ``~/.bashrc`` set up, and never run.
LOCATE_SCRIPT = 'command -v "$1"'


class WslPrograms:
    """Which programs (git, glab, gh) can run inside which distribution.

    :meth:`probe` runs ``wsl.exe -d <distro> --cd / --exec env [K=V…] <program> --version``
    (with ``login=True``: ``command -v <program>`` through the login shell, the way a Claude
    Code terminal starts ``claude`` there) once per (distribution, program, environment,
    kind) and caches the answer for the rest of the run (:meth:`forget` clears it, e.g. after
    a settings change, or only one distribution's answers). Runs on the async loop —
    never on the GUI thread: the first call boots a stopped distribution (seconds).
    ``wsl`` replaces ``wsl.exe`` (tests).
    """

    def __init__(self, wsl: str | None = None, *, timeout: float = 60.0) -> None:
        self._wsl = wsl
        self._looked_up = wsl is not None
        self.timeout = timeout
        self._results: dict[_Key, ProbeResult] = {}
        self._inflight: dict[_Key, asyncio.Task[ProbeResult]] = {}

    def exe(self) -> str | None:
        """``wsl.exe`` (looked up once), None without WSL."""
        if not self._looked_up:
            self._wsl = find_wsl()
            self._looked_up = True
        return self._wsl

    def cached(self, distro: str, program: str, *, login: bool = False) -> ProbeResult | None:
        for (d, p, _env, lg), res in self._results.items():
            if d == distro.casefold() and p == program and lg == login:
                return res
        return None

    def forget(self, distro: str | None = None) -> None:
        """Drop the cached answers (only those of ``distro`` when given)."""
        if distro is None:
            self._results.clear()
            self._inflight.clear()
            return
        d = distro.casefold()
        for store in (self._results, self._inflight):
            for key in [k for k in store if k[0] == d]:
                del store[key]

    def remember(
        self, result: ProbeResult, env: Mapping[str, str] | None = None, *, login: bool = False
    ) -> None:
        """Store a result (a failure noticed while running, or a test's override)."""
        key = (result.distro.casefold(), result.program, tuple(sorted((env or {}).items())), login)
        self._results[key] = result

    async def probe(
        self,
        distro: str,
        program: str,
        *,
        env: Mapping[str, str] | None = None,
        login: bool = False,
    ) -> ProbeResult:
        key = (distro.casefold(), program, tuple(sorted((env or {}).items())), login)
        found = self._results.get(key)
        if found is not None:
            return found
        loop = asyncio.get_running_loop()
        task = self._inflight.get(key)
        if task is None or task.get_loop() is not loop:  # one probe at a time per key
            task = loop.create_task(self._probe(distro, program, env or {}, login=login))
            self._inflight[key] = task
        try:
            res = await asyncio.shield(task)
        finally:
            if task.done() and self._inflight.get(key) is task:
                del self._inflight[key]
        self._results[key] = res
        log.info("WSL %s: %s %s (%s)", distro, program, "ok" if res.ok else "unusable", res.detail)
        return res

    async def _probe(
        self, distro: str, program: str, env: Mapping[str, str], *, login: bool = False
    ) -> ProbeResult:
        exe = self.exe()
        if exe is None:
            return ProbeResult(distro, program, False, "wsl.exe not found")
        argv = [exe, "-d", distro, "--cd", "/", "--exec", "env"]
        argv += [f"{k}={v}" for k, v in env.items()]
        if login:
            argv += ["sh", "-c", LOGIN_SCRIPT, "u3k", "sh", "-c", LOCATE_SCRIPT, "u3k", program]
        else:
            argv += [program, "--version"]
        try:
            out = await process.run(argv, env={**os.environ, **WSL_EXE_ENV}, timeout=self.timeout)
        except TimeoutError:
            return ProbeResult(
                distro, program, False, f"wsl.exe did not answer in {self.timeout:g} s"
            )
        except OSError as e:
            return ProbeResult(distro, program, False, f"wsl.exe failed: {e}")
        text = out.stdout.decode("utf-8", "replace").strip()
        if out.returncode == 0 and text:
            # a login shell may print its own lines first (~/.bashrc): the path is the last
            line = text.splitlines()[-1 if login else 0].strip()
            return ProbeResult(distro, program, True, line)
        if is_service_error(out.returncode):
            msg = decode_wsl_output(out.stdout).strip() or decode_wsl_output(out.stderr).strip()
            return ProbeResult(distro, program, False, (msg.splitlines() or ["WSL failed"])[0])
        if out.returncode == 127 or (login and out.returncode == 1):
            return ProbeResult(
                distro, program, False, f"{program} is not installed in {distro}", missing=True
            )
        err = out.stderr.decode("utf-8", "replace").strip()
        first = (err or text).splitlines()[0] if (err or text) else ""
        return ProbeResult(
            distro, program, False, first or f"{program} --version exited with {out.returncode}"
        )


#: The app's shared probe cache (git and the forge CLIs use it unless given their own).
PROGRAMS = WslPrograms()
