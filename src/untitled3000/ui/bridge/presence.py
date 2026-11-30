"""Whether this window shows the Claude integration (``frame.ext.get("claude_presence")``).

The decision is :func:`~untitled3000.core.claude_presence.is_visible`: the setting
``claude.enabled``, the answer of the installation check for the current project and
"a Claude Code terminal is running in it". The check
(:class:`~untitled3000.services.claude_install.ClaudeDetector`) runs on the async loop —
the GUI thread only reads two settings and submits the job:

* only with ``claude.enabled`` = ``"auto"`` (``true`` / ``false`` need no answer);
* for the **current** project only, after it is shown (startup included), so a project
  inside WSL probes its distribution only when it is opened (the WSL answer is cached per
  distribution, ``services/wsl.PROGRAMS``);
* again when ``claude.enabled``, ``terminal.claude_profile`` or ``terminal.profiles``
  change (a project switch changes the project layer too: one debounced check), and with
  *Claude: Check Installation* (:meth:`ClaudePresence.check` with ``report``: the cached WSL
  answer is dropped first, the result goes to the status bar).

Until the first answer arrives the integration stays shown (nothing flickers away for the
users who have Claude Code). Gated by :func:`claude_shown`: the editor's *Claude* submenu
(``ui/bridge/actions/actions.py``), the ``claude.*`` commands and *Terminal: New Claude
Code* (``is_enabled``: hidden from the palette, greyed in the menu bar), the Claude Code
profile in the terminal's profile pickers and the Claude status bar fields; the context key
``claude_enabled`` says the same for ``when`` clauses.

This module is light (imported by the command modules at startup); GUI thread only.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.claude_presence import (
    SETTING,
    Detection,
    Enabled,
    Found,
    describe,
    is_visible,
    parse_enabled,
)
from untitled3000.core.disposable import Disposable
from untitled3000.core.paths import path_key

if TYPE_CHECKING:
    from untitled3000.core.async_bridge import Cancellable
    from untitled3000.services.claude_install import ClaudeDetector
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

SERVICE = "claude_presence"
DEBOUNCE_S = 0.3  # a project switch changes settings and shows a workspace: one check
STARTUP_DELAY_S = 0.5  # the first check, after the window is up
#: settings whose change may move the Claude Code profile (or its command)
WATCHED = ("terminal.claude_profile", "terminal.profiles")


def claude_shown(window: Any) -> bool:
    """Whether ``window`` shows the Claude integration (``True`` without the service: a
    window built without it, tests)."""
    ext = getattr(window, "ext", None)
    if ext is None or not ext.has(SERVICE):
        return True
    presence: ClaudePresence = ext.get(SERVICE)
    return presence.visible()


class ClaudePresence:
    def __init__(self, frame: MainFrame, *, detector: ClaudeDetector | None = None) -> None:
        self.frame = frame
        self.app = frame.app
        self._detector = detector
        self._enabled: Enabled = parse_enabled(self.app.settings.get(SETTING, "auto"))
        self._results: dict[str, Detection] = {}  # project key → the last answer
        self._gen = 0
        self._timer: Cancellable | None = None
        self._listeners: list[Callable[[], None]] = []
        self._closed = False
        self._settings_sub = self.app.settings.subscribe(self._settings_changed)
        self.schedule(STARTUP_DELAY_S)

    @property
    def detector(self) -> ClaudeDetector:
        if self._detector is not None:
            return self._detector
        from untitled3000.services import claude_install

        return claude_install.DETECTOR  # looked up each time: tests replace it

    # -- state ------------------------------------------------------------------------------
    def _key(self) -> str:
        root = self.frame.project_root
        return path_key(root) if root is not None else ""

    def enabled(self) -> Enabled:
        return self._enabled

    def detection(self) -> Detection | None:
        """The last answer for the current project (``None``: not checked yet)."""
        return self._results.get(self._key())

    def found(self) -> Found:
        d = self.detection()
        return d.state if d is not None else "unknown"

    def running(self) -> bool:
        """A Claude Code terminal is running (or starting) in the current project."""
        ext = self.frame.ext
        root = self.frame.project_root
        if ext.has("terminal"):
            fn: Any = getattr(ext.get("terminal"), "claude_running", None)
            if fn is not None and fn(root):
                return True
        if ext.has("claude_targets") and root is not None:
            return bool(ext.get("claude_targets").for_project(root))
        return False

    def visible(self) -> bool:
        return is_visible(self._enabled, self.found(), self.running())

    # -- listeners -----------------------------------------------------------------------
    def on_change(self, fn: Callable[[], None]) -> Disposable:
        """``fn()`` after the visibility may have changed (a check answered, the setting
        changed, a project was shown)."""
        self._listeners.append(fn)

        def remove() -> None:
            if fn in self._listeners:
                self._listeners.remove(fn)

        return Disposable(remove)

    def changed(self) -> None:
        """Tell the listeners (the status fields) to look again."""
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:
                log.exception("claude presence listener failed")

    # -- triggers --------------------------------------------------------------------------
    def _settings_changed(self, keys: set[str]) -> None:
        if self._closed:
            return
        recheck = False
        if SETTING in keys:
            self._enabled = parse_enabled(self.app.settings.get(SETTING, "auto"))
            recheck = True
        if any(k.startswith(WATCHED) for k in keys):
            recheck = True
        if recheck:
            self.schedule()
        self.changed()

    def workspace_shown(self) -> None:
        """A project became the window's current one: check it (debounced)."""
        self.schedule()
        self.changed()

    def schedule(self, delay: float = DEBOUNCE_S) -> None:
        """A background check after ``delay`` (an earlier pending one is replaced); nothing
        unless ``claude.enabled`` is ``"auto"``."""
        if self._closed or self._enabled != "auto":
            return
        if self._timer is not None:
            self._timer.cancel()
        self._timer = self.app.dispatcher.call_later(delay, self._timer_fired)

    def _timer_fired(self) -> None:
        self._timer = None
        if self._enabled == "auto":
            self.check()

    # -- the check -------------------------------------------------------------------------
    def check(self, *, report: bool = False) -> None:
        """Check the current project's Claude Code in the background; ``report``: drop the
        cached WSL answer first and say the result in the status bar."""
        if self._closed:
            return
        import asyncio

        from untitled3000.core.async_bridge import run_async

        self._gen += 1
        gen = self._gen
        root = self.frame.project_root
        key = self._key()
        settings = self.app.settings
        raw = settings.get("terminal.profiles", {})
        user = str(settings.get("terminal.claude_profile", "claude") or "claude")
        env = dict(os.environ)
        detector = self.detector

        def site_of() -> Any:
            from untitled3000.core.claude_presence import claude_site
            from untitled3000.core.project import load_project_config
            from untitled3000.core.terminal_profiles import parse_profiles

            project: dict[str, Any] = {}
            if root is not None:
                cfg, _err = load_project_config(root / ".untitled" / "project.json")
                project = cfg.raw
            profiles, _errors = parse_profiles(raw)
            return claude_site(
                profiles,
                project_root=root,
                project=project,
                user_profile=user,
                env=env,
                home=Path.home(),
            )

        async def job() -> Detection:
            site = await asyncio.to_thread(site_of)
            if report:
                detector.forget(site)
            return await detector.detect(site, env)

        if report:
            self.frame.set_status_message("Checking for Claude Code…", 30)
        run_async(
            self.app.runtime,
            self.app.dispatcher,
            job(),
            on_done=lambda d: self._done(gen, key, d, report),
            on_error=lambda e: self._failed(e, report),
        )

    def _done(self, gen: int, key: str, detection: Detection, report: bool) -> None:
        if self._closed or not self.frame:
            return
        self._results[key] = detection
        log.info(
            "Claude Code check: %s (%s)",
            detection.state,
            detection.path or detection.detail,
        )
        if report:
            self.frame.set_status_message(describe(detection, self._enabled), 15)
        if gen == self._gen:
            self.changed()

    def _failed(self, error: BaseException, report: bool) -> None:
        log.error("Claude Code check failed: %s", error)
        if report and self.frame and not self._closed:
            self.frame.show_error(f"Could not check for Claude Code: {error}")

    def close(self) -> None:
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._settings_sub.dispose()
        self._listeners.clear()
