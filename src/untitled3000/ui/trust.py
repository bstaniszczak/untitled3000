"""Trusted folders in the app: ``app.trust`` (:class:`WorkspaceTrust`).

The model is :mod:`untitled3000.core.trust` (store, containment, what needs trust); this
module ties it to the editor:

* the store lives in ``<data>/trusted_folders.json`` (written in the background);
* on the first start of a version with trusted folders, the folders the editor knew —
  recent projects and the session's open projects — become trusted once (:meth:`migrate`);
* when a project opens (``ProjectOpener``) or its project.json changes, :meth:`check` asks
  once whether to trust the folder — only when it is not trusted and actually names
  something to run (:class:`~untitled3000.core.trust.TrustNeeds`). "Keep Restricted" is
  remembered for the session; the question comes back only when what needs trust changed;
* :meth:`ask_for` is the question of an explicit action (starting a debug session in an
  untrusted folder): asked every time, the action goes on only after "Trust";
* :meth:`trust` / :meth:`untrust` (commands ``project.trust_folder`` /
  ``project.untrust_folder`` / ``project.manage_trusted_folders``) re-apply the project
  settings layer and let every feature that held something back start again (language
  servers, git, forge, the Settings Problems pane).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from untitled3000.core.paths import path_key
from untitled3000.core.settings_scope import machine_project_keys
from untitled3000.core.trust import TRUST_FILE, SessionDecisions, TrustNeeds, TrustStore

if TYPE_CHECKING:
    from untitled3000.ui.app import Application
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

TRUST_HINT = "Project: Trust This Folder"


class WorkspaceTrust:
    def __init__(self, app: Application, data_dir: Path) -> None:
        self.app = app
        self.store = TrustStore(data_dir / TRUST_FILE).load()
        self.decisions = SessionDecisions()
        self._real: dict[str, str] = {}  # path key → the folder's resolved path
        self._programs: dict[str, tuple[str, ...]] = {}  # project key → venv programs found
        self._asking: set[str] = set()  # folders whose question is on screen

    # -- queries (any thread) ----------------------------------------------------------------
    def is_trusted(self, path: str | os.PathLike[str] | None) -> bool:
        """``path`` lies in a trusted folder (None — no project — counts as trusted)."""
        if path is None:
            return True
        return self.store.is_trusted(path, real=self._real.get(path_key(path)))

    def trusted_root(self, path: str | os.PathLike[str]) -> str | None:
        return self.store.trusted_root(path, real=self._real.get(path_key(path)))

    # -- facts gathered off the GUI thread (ProjectOpener.prepare) --------------------------
    def note_folder(self, root: Path, real: str | None, programs: tuple[str, ...]) -> None:
        key = path_key(root)
        if real:
            self._real[key] = real
        self._programs[key] = programs

    def needs(self, root: Path) -> TrustNeeds:
        """What ``root`` (the shown project) needs trust for, from what was read last."""
        loader = self.app.settings_loader
        settings: tuple[str, ...] = ()
        raw = None
        if loader.project_file is not None and path_key(loader.project_file.parent.parent) == (
            path_key(root)
        ):
            settings = tuple(loader.held_back)
        opener_layer = self._layer_raw(root)
        if opener_layer is not None:
            raw = opener_layer
        return TrustNeeds(
            settings=settings,
            project_keys=tuple(machine_project_keys(raw)),
            programs=self._programs.get(path_key(root), ()),
        )

    def _layer_raw(self, root: Path) -> object:
        for w in self.app.windows:
            if w and w.opener is not None:
                layer = w.opener.cached_layer(root)
                if layer is not None:
                    return layer.raw
        return None

    # -- migration ----------------------------------------------------------------------------
    def migrate(self, folders: list[Path]) -> None:
        """First start with trusted folders: the known projects become trusted (once)."""
        if self.store.migrate(folders):
            log.info("trusted folders: trusting the %d known projects once", len(folders))
            self.save()

    def save(self) -> None:
        store = self.store

        def write() -> None:
            try:
                store.save()
            except OSError:
                log.exception("saving the trusted folders failed")

        if self.app.runtime.running:
            self.app.runtime.run_blocking(write)
        else:
            write()

    # -- asking -------------------------------------------------------------------------------
    def check(self, frame: MainFrame, root: Path) -> None:
        """The project ``root`` is shown (or its project.json changed): ask once whether to
        trust it when it is not trusted and names something to run."""
        if self.is_trusted(root):
            return
        needs = self.needs(root)
        if not self.decisions.should_ask(root, needs):
            return
        key = path_key(root)
        if key in self._asking:
            return
        self._asking.add(key)
        self.app.dispatcher.post(lambda: self._ask(frame, root, needs))

    def _ask(self, frame: MainFrame, root: Path, needs: TrustNeeds) -> None:
        from untitled3000.ui import dialogs

        self._asking.discard(path_key(root))
        if (
            not frame
            or frame.project_root is None
            or path_key(frame.project_root) != path_key(root)
        ):
            return  # another project is shown by now: asked when it is shown again
        if self.is_trusted(root):
            return
        if dialogs.ask_trust_folder(frame, str(root), needs.lines()):
            self.trust(root)
            return
        self.decisions.keep_restricted(root, needs)
        self.restricted_notice(frame)

    def restricted_notice(self, frame: MainFrame) -> None:
        frame.set_status_action(
            f"Restricted: this folder is not trusted — click to trust it ({TRUST_HINT})",
            lambda: frame.run_command("project.trust_folder", None, "menu"),
            timeout=30.0,
            polite=True,
        )

    def ask_for(self, frame: MainFrame, root: Path, needs: TrustNeeds) -> bool:
        """An explicit action needs ``root`` trusted (e.g. a debug session): True when it is
        or the user trusts it now."""
        from untitled3000.ui import dialogs

        if self.is_trusted(root):
            return True
        needs = self.needs(root).merged(needs)
        if dialogs.ask_trust_folder(frame, str(root), needs.lines()):
            self.trust(root)
            return True
        self.decisions.keep_restricted(root, needs)
        return False

    # -- changes ------------------------------------------------------------------------------
    def trust(self, root: Path) -> None:
        if self.store.trust(root, real=self._real.get(path_key(root))):
            self.save()
        self.decisions.forget(root)
        log.info("trusted folder: %s", root)
        self.changed()

    def untrust(self, root: Path) -> list[str]:
        removed = self.store.untrust(root, real=self._real.get(path_key(root)))
        if removed:
            self.save()
            log.info("no longer trusted: %s", removed)
            self.changed()
        return removed

    def changed(self) -> None:
        """Trust of some folder changed: every feature that holds things back looks again."""
        app = self.app
        app.settings_loader.reapply_project()  # SettingsChanged → git.path, rg, LSP specs …
        app.settings_problems.project_changed()
        plugins = getattr(app, "plugins", None)
        if plugins is not None:
            plugins.emit_trust_changed()
        for hub_name in ("lsp", "git", "forge"):
            hub = getattr(app, hub_name, None)
            fn = getattr(hub, "trust_changed", None)
            if fn is not None:
                try:
                    fn()
                except Exception:
                    log.exception("%s: trust change failed", hub_name)
