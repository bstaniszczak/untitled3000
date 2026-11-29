"""Docker support as a window subsystem (``ui/subsystems.py``, docs/dev/docker.md): the
Docker pane, its context keys, the workspace hooks that stop docker streams on a project
switch, the Docker menu, the resolver of ``compose`` terminal profiles and the shutdown —
all through the window's extension points (``ui/extensions.py``).

The per-window :class:`~untitled3000.ui.docker.controller.DockerController` is provided as
``frame.ext.get("docker")``.

Startup: only the (empty) pane panel and the controller are created; nothing talks to
docker until the pane is shown or a ``docker.*`` command runs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000.ui.docker.commands import COMMANDS

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

__all__ = ["COMMANDS", "CONTEXT_KEYS", "install"]

CONTEXT_KEYS: dict[str, str] = {
    "docker_focus": "true when the keyboard focus is in the Docker pane",
    "docker_ready": "true when Docker was checked for the current project and can be used "
    "(a compose file, the docker CLI, a running engine, Compose v2); false until the Docker "
    "pane was shown or a docker command ran",
}


def install(frame: MainFrame) -> None:
    from untitled3000.core.plugin_manifest import MenuContribution
    from untitled3000.ui.docker.controller import PANE, DockerController
    from untitled3000.ui.docker.pane import DockerPane
    from untitled3000.ui.extensions import WorkspaceHook
    from untitled3000.ui.panes import PaneSpec

    ext = frame.ext
    pane = DockerPane(frame, frame)
    controller = DockerController(frame, pane)
    ext.add_pane(
        PaneSpec(PANE, "Docker", "bottom", (700, 280), visible=False),
        pane,
        on_shown=controller.on_pane_shown,
    )
    ext.provide("docker", controller)
    if ext.has("terminal"):
        ext.get("terminal").add_profile_resolver("compose", controller.resolve_compose)

    def keys(focus: Any) -> dict[str, Any]:
        return {
            "docker_focus": pane.built and pane.has_focus(focus),
            "docker_ready": controller.ready_here(),
        }

    ext.add_context_keys(keys)
    ext.add_workspace_hook(
        WorkspaceHook(
            shown=controller.workspace_shown,
            parked=controller.workspace_parked,
            discarded=controller.workspace_discarded,
        )
    )
    ext.add_menu(
        [
            MenuContribution("Docker", "docker.toggle_pane", caption="Docker Pane"),
            MenuContribution("Docker", "docker.refresh", caption="Refresh"),
            MenuContribution("Docker", "docker.configure_project", caption="Configure Project…"),
            MenuContribution("Docker", "docker.open_shell", caption="Open Shell…"),
            MenuContribution("Docker", "docker.run_in_service", caption="Run Command…"),
            MenuContribution("Docker", "docker.run_tests", caption="Run Tests in Container"),
            MenuContribution("Docker", "docker.show_logs", caption="Show Logs…"),
            MenuContribution("Docker", "docker.start_all", caption="Start All Services"),
            MenuContribution("Docker", "docker.stop_all", caption="Stop All Services"),
            MenuContribution("Docker", "docker.rebuild_service", caption="Rebuild Service…"),
            MenuContribution("Docker", "docker.cancel_operation", caption="Cancel Operation"),
        ]
    )
    ext.on_theme(pane.apply_theme)
    ext.on_layout_change(controller.on_layout_change)
    ext.on_close(controller.close)
    pane.apply_theme(frame.app.theme)
