"""Debugging Python in docker compose containers as a window subsystem (``ui/subsystems.py``):
the controller (``frame.ext.provide("docker_debug", …)``, used by the debugger for
configurations with a ``"docker"`` block), the ``docker.*`` debugging commands in the Debug
menu, the ``docker_debug_service`` context key. Nothing Docker-related runs at startup: the
controller only creates objects; the docker CLI is first called by a command or F5.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from untitled3000.ui.docker_debug.commands import COMMANDS

if TYPE_CHECKING:
    from untitled3000.ui.main_frame import MainFrame

__all__ = ["COMMANDS", "CONTEXT_KEYS", "install"]

CONTEXT_KEYS: dict[str, str] = {
    "docker_debug_service": "true when this window runs a compose service of the shown project "
    "in debug mode (Docker: Run Service in Debug Mode) that has not been run normally again",
}


def install(frame: MainFrame) -> None:
    from untitled3000.core.plugin_manifest import MenuContribution
    from untitled3000.ui.docker_debug.controller import DockerDebugController

    ext = frame.ext
    controller = DockerDebugController(frame)
    ext.provide("docker_debug", controller)

    def keys(_focus: Any) -> dict[str, Any]:
        return controller.context_keys()

    ext.add_context_keys(keys)
    ext.add_menu(
        [
            MenuContribution("Debug", "docker.new_debug_config"),
            MenuContribution("Debug", "docker.debug_service"),
            MenuContribution("Debug", "docker.restart_debug_service"),
            MenuContribution("Debug", "docker.restore_service"),
        ]
    )
    ext.on_close(controller.close)
