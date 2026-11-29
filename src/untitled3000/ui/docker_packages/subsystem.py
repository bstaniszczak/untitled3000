"""Container Python packages as a window subsystem (``ui/subsystems.py``): the status field
with the copy's progress (click = cancel), the workspace hook (project shown → load the
copy, check the image), window activation (check again), the ``docker.*`` commands and the
``docker_sitepackages`` service.

``frame.ext.get("docker_sitepackages")`` stands for the app-wide
:class:`~untitled3000.ui.docker_packages.controller.PackagesController` (created on first
use); other Docker features use it — the debugger for library sources
(``local_path(container_path, root=None) -> Path | None``, ``path_mappings(root)``), the
Docker pane after a rebuild (``image_changed(root)``).

Startup: nothing Docker-related runs or is imported while the window is built; a shown
project is looked at 1 s later (its modules imported in a background thread, then only
file checks in the executor and — for projects that already have a copy — one ``docker
image inspect``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000.ui.docker_packages.commands import COMMANDS

if TYPE_CHECKING:
    from untitled3000.ui.app import Application
    from untitled3000.ui.docker_packages.controller import PackagesController
    from untitled3000.ui.main_frame import MainFrame

__all__ = ["COMMANDS", "CONTEXT_KEYS", "install"]

CONTEXT_KEYS: dict[str, str] = {}
STATUS_FIELD = "docker_packages"  # = controller.STATUS_FIELD (not imported at startup)
SHOW_DELAY_S = 1.0  # after a project is shown (keeps the start path free)


class LazyPackages:
    """``frame.ext.get("docker_sitepackages")``: the app's controller, created on first use."""

    def __init__(self, app: Application) -> None:
        self._app = app

    def get(self) -> PackagesController:
        from untitled3000.ui.docker_packages.controller import controller

        return controller(self._app)

    def created(self) -> PackagesController | None:
        """The controller if it exists (without importing it otherwise)."""
        import sys

        mod = sys.modules.get("untitled3000.ui.docker_packages.controller")
        return mod.existing(self._app) if mod is not None else None

    def local_source(self, project_root: Any, container_path: str) -> Any:
        """The debugger's lookup: the cached copy of a container library file or ``None``.
        Cheap — never calls docker. Creates the controller when a debug session needs it
        before the project's 1 s look (a lookup then starts loading the project's copy)."""
        return self.get().local_source(project_root, container_path)

    def library_note(self, project_root: Any, container_path: str) -> str:
        """Why a library file is shown read-only from the container ("" = no advice)."""
        ctl = self.created()
        return ctl.library_note(project_root, container_path) if ctl is not None else ""

    def __getattr__(self, name: str) -> Any:
        return getattr(self.get(), name)


def _warm_import() -> None:
    import untitled3000.services.docker.sitepackages
    import untitled3000.ui.docker_packages.controller  # noqa: F401


def install(frame: MainFrame) -> None:
    import wx

    from untitled3000.ui.extensions import StatusField, WorkspaceHook

    app = frame.app
    lazy = LazyPackages(app)
    ext = frame.ext
    ext.provide("docker_sitepackages", lazy)

    def clicked(_pos: Any) -> None:
        lazy.field_clicked(frame)  # cancel the running copy, or start the offered one

    ext.add_status_field(
        StatusField(STATUS_FIELD, 300, order=25, collapse_when_empty=True, on_click=clicked)
    )
    from untitled3000.core.plugin_manifest import MenuContribution

    ext.add_menu(
        [
            MenuContribution(
                "Docker", "docker.refresh_python_packages", caption="Copy Python Packages…"
            ),
            MenuContribution(
                "Docker", "docker.clear_python_packages", caption="Clear Python Packages"
            ),
        ]
    )

    def shown(root: Any, _warm: bool) -> None:
        ctl = lazy.created() if lazy_loaded() else None
        if ctl is not None:
            ctl.window_project_changed(frame)  # the field follows the shown project at once
        if root is None:
            return

        def later() -> None:
            if not frame or frame.project_root != root:
                return

            def imported(_f: Any) -> None:
                app.dispatcher.post(lambda: _show(root))

            app.runtime.run_blocking(_warm_import).add_done_callback(imported)

        app.dispatcher.call_later(SHOW_DELAY_S, later)

    def _show(root: Any) -> None:
        if not frame or frame.project_root != root:
            return
        ctl = lazy.get()
        ctl.window_project_changed(frame)
        ctl.project_shown(root)

    def lazy_loaded() -> bool:
        import sys

        return "untitled3000.ui.docker_packages.controller" in sys.modules

    ext.add_workspace_hook(WorkspaceHook(shown=shown))

    def activated(evt: wx.ActivateEvent) -> None:
        evt.Skip()
        if evt.GetActive() and frame and lazy_loaded():
            ctl = lazy.created()
            if ctl is not None:
                ctl.window_activated(frame)

    frame.Bind(wx.EVT_ACTIVATE, activated)

    def closed() -> None:
        if lazy_loaded() and not [w for w in app.windows if w and w is not frame]:
            ctl = lazy.created()
            if ctl is not None:
                ctl.close()

    ext.on_close(closed)
