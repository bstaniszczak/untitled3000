"""Is Claude Code installed where the project's Claude Code terminal would start it? (no wx)

:meth:`ClaudeDetector.detect` answers for a :class:`~untitled3000.core.claude_presence.Site`
(``core/claude_presence.py`` works out the site from the settings and the project):

* ``host`` — the profile's command alternatives looked up on ``PATH`` with the terminal's
  own lookup (``services/terminal/pty.find_program``: ``PATHEXT`` on Windows, so npm's
  ``claude.cmd`` counts), in a worker thread; nothing is cached (a few ``stat`` calls), so
  an installation made meanwhile is seen at the next check;
* ``wsl`` — the shared WSL program probe (``services/wsl.PROGRAMS``) with ``login=True``:
  ``command -v claude`` through the distribution's login shell, the ``PATH`` a Claude Code
  terminal gets there; ``claude`` itself never runs. The answer is cached per distribution
  for the rest of the run (the first probe may boot a stopped distribution: seconds) —
  :meth:`ClaudeDetector.forget` drops it (*Claude: Check Installation*).

Runs on the async loop, never on the GUI thread. ``find`` and ``wsl`` replace the lookup and
the probe (tests).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from untitled3000.core.claude_presence import Detection, Site

if TYPE_CHECKING:
    from untitled3000.services.wsl import WslPrograms

log = logging.getLogger(__name__)

type FindProgram = Callable[[str, Mapping[str, str]], str | None]


def _find_program(name: str, env: Mapping[str, str]) -> str | None:
    from untitled3000.services.terminal.pty import find_program

    return find_program(name, env)


class ClaudeDetector:
    def __init__(self, *, find: FindProgram | None = None, wsl: WslPrograms | None = None) -> None:
        self._find = find or _find_program
        self._wsl = wsl

    @property
    def wsl(self) -> WslPrograms:
        if self._wsl is None:
            from untitled3000.services.wsl import PROGRAMS

            self._wsl = PROGRAMS
        return self._wsl

    def forget(self, site: Site) -> None:
        """Drop the cached answer for ``site`` (its distribution's probes)."""
        if site.kind == "wsl" and site.distro:
            self.wsl.forget(site.distro)

    async def detect(self, site: Site, env: Mapping[str, str]) -> Detection:
        """``found`` / ``missing`` / ``unknown`` for ``site`` (never raises)."""
        try:
            if site.kind == "none":
                return Detection(site, "missing", detail=site.reason)
            if site.kind == "host":
                return await asyncio.to_thread(self._on_host, site, dict(env))
            return await self._in_wsl(site)
        except Exception as e:  # a check must never break the window
            log.exception("Claude Code check failed")
            return Detection(site, "unknown", detail=str(e) or type(e).__name__)

    def _on_host(self, site: Site, env: Mapping[str, str]) -> Detection:
        for name in site.programs:
            path = self._find(name, env)
            if path is not None:
                return Detection(site, "found", path=path)
        return Detection(site, "missing", detail=f"{', '.join(site.programs)}: not on PATH")

    async def _in_wsl(self, site: Site) -> Detection:
        program = site.programs[0] if site.programs else "claude"
        res = await self.wsl.probe(site.distro, program, login=True)
        if res.ok:
            return Detection(site, "found", path=res.detail)
        return Detection(site, "missing" if res.missing else "unknown", detail=res.detail)


#: The app's detector (the windows share the WSL answers through ``services/wsl.PROGRAMS``).
DETECTOR = ClaudeDetector()
